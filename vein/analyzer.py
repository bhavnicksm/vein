"""Semantic analyzer, type resolver, and effect inference for Vein."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Optional

from .types import (
    COPY_PRIMITIVES,
    EnumInfo,
    EnumVariant,
    FuncInfo,
    ParamInfo,
    PRIMITIVE_MAP,
    RefinementInfo,
    StructField,
    StructInfo,
    T_BOOL,
    T_F64,
    T_I64,
    T_STR,
    T_U64,
    T_UNIT,
    T_UNKNOWN,
    VeinType,
    resolve_derive,
    resolve_error,
    resolve_service,
    t_map,
    t_option,
    t_set,
    t_tuple,
    t_vec,
)


class CompileError(Exception):
    """Error raised during Vein analysis or lowering."""

    def __init__(self, message: str, lineno: int = 0, col: int = 0):
        self.message = message
        self.lineno = lineno
        self.col = col
        loc = f"line {lineno}" + (f":{col}" if col else "") if lineno else ""
        super().__init__(f"{loc}: {message}" if loc else message)


@dataclass
class ModuleInfo:
    tree: ast.Module
    structs: dict[str, StructInfo] = field(default_factory=dict)
    enums: dict[str, EnumInfo] = field(default_factory=dict)
    refinements: dict[str, RefinementInfo] = field(default_factory=dict)
    functions: dict[str, FuncInfo] = field(default_factory=dict)
    tests: list[tuple[FuncInfo, ast.FunctionDef]] = field(default_factory=list)
    func_nodes: dict[str, ast.FunctionDef] = field(default_factory=dict)
    method_nodes: dict[tuple[str, str], ast.FunctionDef] = field(default_factory=dict)
    top_level_stmts: list[ast.stmt] = field(default_factory=list)
    decl_order: list[tuple[str, str]] = field(default_factory=list)  # (kind, name)
    copy_types: set[str] = field(default_factory=set)
    has_main: bool = False
    namespace: Optional[str] = None


def dotted_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted_name(node.value)}.{node.attr}"
    raise CompileError(f"Expected name or attribute, got {type(node).__name__}", getattr(node, "lineno", 0))


def parse_type_and_mode(node: Optional[ast.expr]) -> tuple[VeinType, str]:
    """Parse a Python type annotation into (VeinType, ownership_mode)."""
    if node is None:
        return T_UNKNOWN, "borrow"

    # mut[T], move[T], view[T]
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        wrapper = node.value.id
        if wrapper in ("mut", "move"):
            inner_ty, _ = parse_type_and_mode(node.slice)
            return inner_ty, wrapper
        if wrapper == "view":
            inner_ty, _ = parse_type_and_mode(node.slice)
            return VeinType(
                inner_ty.name,
                inner_ty.args,
                is_view=True,
                is_tuple=inner_ty.is_tuple,
                is_slice=inner_ty.is_slice,
            ), "borrow"

    return parse_type(node), "borrow"


def parse_type(node: Optional[ast.expr]) -> VeinType:
    """Parse a Python type annotation AST node into a VeinType."""
    if node is None:
        return T_UNKNOWN

    if isinstance(node, ast.Constant):
        if node.value is None:
            return T_UNIT
        if isinstance(node.value, str):
            # Forward reference string like "Node"
            return VeinType(PRIMITIVE_MAP.get(node.value, node.value))
        raise CompileError(f"Unsupported constant in type annotation: {node.value!r}", node.lineno)

    if isinstance(node, ast.Name):
        mapped = PRIMITIVE_MAP.get(node.id, node.id)
        return VeinType(mapped)

    if isinstance(node, ast.Attribute):
        return VeinType(dotted_name(node))

    # T | None  or  None | T
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = parse_type(node.left)
        right = parse_type(node.right)
        if right.is_unit():
            return t_option(left)
        if left.is_unit():
            return t_option(right)
        raise CompileError(
            "Union types other than `T | None` are not supported; use an Enum class instead",
            node.lineno,
        )

    if isinstance(node, ast.Subscript):
        base = dotted_name(node.value)
        if isinstance(node.slice, ast.Tuple):
            raw_args = list(node.slice.elts)
        else:
            raw_args = [node.slice]
        args = tuple(parse_type(a) for a in raw_args)

        if base in ("list", "Vec"):
            if len(args) != 1:
                raise CompileError("list[T] expects 1 type argument", node.lineno)
            return t_vec(args[0])
        if base in ("dict", "Map"):
            if len(args) != 2:
                raise CompileError("dict[K, V] expects 2 type arguments", node.lineno)
            return t_map(args[0], args[1])
        if base in ("set", "Set"):
            if len(args) != 1:
                raise CompileError("set[T] expects 1 type argument", node.lineno)
            return t_set(args[0])
        if base in ("Optional", "Option"):
            if len(args) != 1:
                raise CompileError("Optional[T] expects 1 type argument", node.lineno)
            return t_option(args[0])
        if base == "Result":
            if len(args) != 2:
                raise CompileError("Result[T, E] expects 2 type arguments", node.lineno)
            return VeinType("Result", args)
        if base == "tuple":
            return t_tuple(*args)
        if base == "slice":
            if len(args) != 1:
                raise CompileError("slice[T] expects 1 type argument", node.lineno)
            return VeinType("slice", args, is_slice=True)
        if base == "view":
            inner = args[0]
            return VeinType(inner.name, inner.args, is_view=True, is_tuple=inner.is_tuple, is_slice=inner.is_slice)
        return VeinType(base, args)

    raise CompileError(f"Unsupported type annotation: {ast.dump(node)}", getattr(node, "lineno", 0))


def _mutates_self(fn: ast.FunctionDef, self_name: str = "self") -> bool:
    """Return True if the method mutates `self` (field assign or mutating method call)."""
    mutating_methods = {
        "append", "push", "pop", "clear", "sort", "reverse", "insert",
        "remove", "add", "update", "push_str", "push_byte", "push_bytes",
        "push_i64", "push_u64",
    }

    for node in ast.walk(fn):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if _targets_var(t, self_name):
                    return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in mutating_methods and _targets_var(node.func.value, self_name):
                return True
    return False


def _targets_var(node: ast.expr, var_name: str) -> bool:
    cur = node
    while isinstance(cur, (ast.Attribute, ast.Subscript)):
        cur = cur.value
    return isinstance(cur, ast.Name) and cur.id == var_name


def _extract_decorators(decs: list[ast.expr]) -> dict[str, list]:
    info: dict[str, list] = {
        "derives": [],
        "needs": [],
        "fails": [],
        "requires": [],
        "ensures": [],
        "test": [],
        "priv": [],
    }
    for dec in decs:
        if isinstance(dec, ast.Name):
            if dec.id == "priv":
                info["priv"].append(True)
            elif dec.id == "test":
                info["test"].append("")
        elif isinstance(dec, ast.Call):
            name = dotted_name(dec.func)
            if name == "derive":
                for arg in dec.args:
                    info["derives"].append(resolve_derive(dotted_name(arg)))
            elif name == "needs":
                for arg in dec.args:
                    info["needs"].append(resolve_service(dotted_name(arg)))
            elif name == "fails":
                for arg in dec.args:
                    info["fails"].append(resolve_error(dotted_name(arg)))
            elif name == "requires":
                for arg in dec.args:
                    info["requires"].append(arg)
            elif name == "ensures":
                for arg in dec.args:
                    if isinstance(arg, ast.Lambda) and len(arg.args.args) == 1:
                        info["ensures"].append((arg.args.args[0].arg, arg.body))
                    else:
                        info["ensures"].append(("r", arg))
            elif name == "test":
                if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                    info["test"].append(dec.args[0].value)
                else:
                    info["test"].append("")
    return info


def _is_refined_assign(stmt: ast.stmt) -> Optional[tuple[str, ast.Subscript]]:
    """Detect `Month = Refined[u8, lambda self: ...]`."""
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and isinstance(stmt.value, ast.Subscript)
        and isinstance(stmt.value.value, ast.Name)
        and stmt.value.value.id == "Refined"
    ):
        return stmt.targets[0].id, stmt.value
    return None


def analyze_module(source: str, filename: str = "<string>") -> ModuleInfo:
    """Parse and analyze a Vein module."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as e:
        raise CompileError(f"Syntax error: {e.msg}", e.lineno or 0, e.offset or 0) from e

    mod = ModuleInfo(tree=tree)

    # Pass 1: Collect top-level declarations
    for stmt in tree.body:
        # Ignore module docstring
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue

        # Ignore `from vein import ...` / `from typing import ...` type-hint helper imports
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            if isinstance(stmt, ast.ImportFrom) and stmt.module in ("vein", "typing", "enum", "dataclasses", "__future__"):
                continue
            continue

        # Optional `namespace = "foo.bar"` directive
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == "__namespace__"
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            mod.namespace = stmt.value.value
            continue

        refined = _is_refined_assign(stmt)
        if refined is not None:
            name, sub = refined
            if not isinstance(sub.slice, ast.Tuple) or len(sub.slice.elts) != 2:
                raise CompileError("Refined[BaseType, lambda self: pred] requires 2 arguments", stmt.lineno)
            base_ty = parse_type(sub.slice.elts[0])
            pred_node = sub.slice.elts[1]
            if isinstance(pred_node, ast.Lambda):
                pred_expr = pred_node.body
            else:
                pred_expr = pred_node
            mod.refinements[name] = RefinementInfo(
                name=name,
                base_ty=base_ty,
                predicate=pred_expr,
                lineno=stmt.lineno,
            )
            mod.decl_order.append(("refinement", name))
            continue

        if isinstance(stmt, ast.ClassDef):
            _analyze_class(mod, stmt)
            continue

        if isinstance(stmt, ast.FunctionDef):
            fn_info = _analyze_function(stmt)
            if fn_info.is_test:
                mod.tests.append((fn_info, stmt))
            else:
                mod.functions[fn_info.name] = fn_info
                mod.func_nodes[fn_info.name] = stmt
                mod.decl_order.append(("function", fn_info.name))
                if fn_info.name == "main":
                    mod.has_main = True
            continue

        mod.top_level_stmts.append(stmt)

    # Pass 2: Determine Copy types
    _compute_copy_types(mod)

    # Pass 3: Automatic effect propagation (e.g. `print` -> `std.sys.Stdio`)
    _propagate_effects(mod)

    return mod


def _analyze_class(mod: ModuleInfo, cls: ast.ClassDef) -> None:
    decs = _extract_decorators(cls.decorator_list)
    base_names = [dotted_name(b) for b in cls.bases]
    is_pub = not bool(decs["priv"])

    if "Enum" in base_names:
        enum_info = EnumInfo(
            name=cls.name,
            derives=decs["derives"],
            is_pub=is_pub,
            lineno=cls.lineno,
        )
        for item in cls.body:
            if isinstance(item, ast.Pass):
                continue
            if isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
                continue
            if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
                # Unit variant: `Dot = None` or `Dot = ...`
                enum_info.variants.append(EnumVariant(name=item.targets[0].id))
            elif isinstance(item, ast.FunctionDef):
                # Distinguish enum variant definition (`def Circle(r: int): ...`) vs method (`def area(self) -> int:`)
                if item.args.args and item.args.args[0].arg == "self":
                    m_info = _analyze_function(item, owner_type=cls.name)
                    enum_info.methods[m_info.name] = m_info
                    mod.method_nodes[(cls.name, m_info.name)] = item
                else:
                    v_fields: list[StructField] = []
                    defaults = [None] * (len(item.args.args) - len(item.args.defaults)) + list(item.args.defaults)
                    for arg, dflt in zip(item.args.args, defaults):
                        ft = parse_type(arg.annotation)
                        if ft.is_unknown():
                            raise CompileError(
                                f"Enum variant field `{arg.arg}` in `{cls.name}.{item.name}` requires a type annotation",
                                arg.lineno,
                            )
                        v_fields.append(StructField(name=arg.arg, ty=ft, default=dflt))
                    enum_info.variants.append(EnumVariant(name=item.name, fields=v_fields))
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                # Unit variant with annotation like `Dot: Unit`
                enum_info.variants.append(EnumVariant(name=item.target.id))
            else:
                raise CompileError(
                    f"Unsupported item in Enum `{cls.name}`: {type(item).__name__}",
                    getattr(item, "lineno", cls.lineno),
                )
        mod.enums[cls.name] = enum_info
        mod.decl_order.append(("enum", cls.name))
        return

    is_error = any(b in ("Error", "Exception") for b in base_names)
    struct_info = StructInfo(
        name=cls.name,
        derives=decs["derives"],
        is_error=is_error,
        is_pub=is_pub,
        lineno=cls.lineno,
    )
    for item in cls.body:
        if isinstance(item, ast.Pass):
            continue
        if isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
            continue
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            ft = parse_type(item.annotation)
            if ft.is_unknown():
                raise CompileError(
                    f"Field `{item.target.id}` in class `{cls.name}` requires a type annotation",
                    item.lineno,
                )
            struct_info.fields.append(StructField(name=item.target.id, ty=ft, default=item.value))
        elif isinstance(item, ast.FunctionDef):
            m_info = _analyze_function(item, owner_type=cls.name)
            struct_info.methods[m_info.name] = m_info
            mod.method_nodes[(cls.name, m_info.name)] = item
        else:
            raise CompileError(
                f"Unsupported item in class `{cls.name}`: {type(item).__name__}",
                getattr(item, "lineno", cls.lineno),
            )

    mod.structs[cls.name] = struct_info
    mod.decl_order.append(("struct", cls.name))


def _analyze_function(fn: ast.FunctionDef, owner_type: Optional[str] = None) -> FuncInfo:
    decs = _extract_decorators(fn.decorator_list)
    is_test = bool(decs["test"])
    test_name = decs["test"][0] if is_test else ""
    if is_test and not test_name:
        test_name = fn.name

    ret_ty = parse_type(fn.returns) if fn.returns is not None else T_UNIT
    params: list[ParamInfo] = []
    defaults = [None] * (len(fn.args.args) - len(fn.args.defaults)) + list(fn.args.defaults)

    self_mut = False
    for idx, (arg, dflt) in enumerate(zip(fn.args.args, defaults)):
        if owner_type and idx == 0 and arg.arg == "self":
            self_mut = _mutates_self(fn, "self")
            mode = "mut" if self_mut else "borrow"
            params.append(ParamInfo(name="self", ty=VeinType(owner_type), mode=mode, default=None))
            continue
        ty, mode = parse_type_and_mode(arg.annotation)
        if ty.is_unknown():
            ty = T_I64  # default unannotated param to i64
        params.append(ParamInfo(name=arg.arg, ty=ty, mode=mode, default=dflt))

    return FuncInfo(
        name=fn.name,
        params=params,
        ret_ty=ret_ty,
        needs=list(decs["needs"]),
        fails=list(decs["fails"]),
        requires=list(decs["requires"]),
        ensures=list(decs["ensures"]),
        is_pub=not bool(decs["priv"]),
        is_test=is_test,
        test_name=test_name,
        owner_type=owner_type,
        self_mut=self_mut,
        lineno=fn.lineno,
    )


def _compute_copy_types(mod: ModuleInfo) -> None:
    copy_types: set[str] = set(COPY_PRIMITIVES)

    # Refinement types over Copy base types are Copy
    for name, ref in mod.refinements.items():
        if ref.base_ty.name in COPY_PRIMITIVES:
            copy_types.add(name)

    # Explicit @derive(Copy)
    for name, st in mod.structs.items():
        if "Copy" in st.derives:
            copy_types.add(name)
    for name, en in mod.enums.items():
        if "Copy" in en.derives:
            copy_types.add(name)

    # Fixed-point: auto-derive Copy for structs/enums whose fields are all Copy
    changed = True
    while changed:
        changed = False
        for name, st in mod.structs.items():
            if name not in copy_types:
                if all(f.ty.is_copy(copy_types) for f in st.fields):
                    copy_types.add(name)
                    if "Copy" not in st.derives:
                        st.derives.append("Copy")
                    changed = True
        for name, en in mod.enums.items():
            if name not in copy_types:
                if all(
                    all(f.ty.is_copy(copy_types) for f in v.fields)
                    for v in en.variants
                ):
                    copy_types.add(name)
                    if "Copy" not in en.derives:
                        en.derives.append("Copy")
                    changed = True

    mod.copy_types = copy_types


def _collect_direct_needs_and_calls(node: ast.AST) -> tuple[set[str], set[str]]:
    """Collect direct effect needs (e.g. print -> Stdio) and called function names."""
    direct_needs: set[str] = set()
    called: set[str] = set()

    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                cname = sub.func.id
                if cname == "print":
                    direct_needs.add("std.sys.Stdio")
                else:
                    called.add(cname)
            elif isinstance(sub.func, ast.Attribute):
                called.add(sub.func.attr)
                try:
                    dn = dotted_name(sub.func)
                    if dn.startswith("std.sys.Fs.") or dn.startswith("Fs."):
                        direct_needs.add("std.sys.Fs")
                    elif dn.startswith("std.sys.Stdio.") or dn.startswith("Stdio."):
                        direct_needs.add("std.sys.Stdio")
                    elif dn.startswith("std.sys.Env.") or dn.startswith("Env."):
                        direct_needs.add("std.sys.Env")
                    elif dn.startswith("std.sys.Clock.") or dn.startswith("Clock."):
                        direct_needs.add("std.sys.Clock")
                except CompileError:
                    pass
    return direct_needs, called


def _propagate_effects(mod: ModuleInfo) -> None:
    """Propagate inferred `needs` up the call graph (excluding `main` and tests)."""
    all_funcs: dict[str, tuple[FuncInfo, ast.FunctionDef]] = {}
    for name, fn_node in mod.func_nodes.items():
        all_funcs[name] = (mod.functions[name], fn_node)
    for (owner, mname), m_node in mod.method_nodes.items():
        st_or_en = mod.structs.get(owner) or mod.enums.get(owner)
        if st_or_en and mname in st_or_en.methods:
            all_funcs[f"{owner}.{mname}"] = (st_or_en.methods[mname], m_node)

    call_graph: dict[str, set[str]] = {}
    for key, (finfo, fnode) in all_funcs.items():
        if finfo.name == "main" and finfo.owner_type is None:
            continue
        direct, called = _collect_direct_needs_and_calls(fnode)
        for s in sorted(direct):
            if s not in finfo.needs:
                finfo.needs.append(s)
        call_graph[key] = called

    # Fixed-point propagation
    changed = True
    while changed:
        changed = False
        for key, (finfo, _) in all_funcs.items():
            if finfo.name == "main" and finfo.owner_type is None:
                continue
            for callee_name in call_graph.get(key, ()):
                callee = mod.functions.get(callee_name)
                if callee is None:
                    # Also check methods by name
                    for (_, mname), mnode in mod.method_nodes.items():
                        if mname == callee_name:
                            for st_or_en in list(mod.structs.values()) + list(mod.enums.values()):
                                if mname in st_or_en.methods:
                                    for s in st_or_en.methods[mname].needs:
                                        if s not in finfo.needs:
                                            finfo.needs.append(s)
                                            changed = True
                    continue
                for s in callee.needs:
                    if s not in finfo.needs:
                        finfo.needs.append(s)
                        changed = True
