"""Code generator lowering analyzed Vein AST into idiomatic Blood 0.0.19."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Optional

from .analyzer import CompileError, ModuleInfo, analyze_module, dotted_name, parse_type
from .types import (
    EnumInfo,
    FuncInfo,
    INT_TYPES,
    ParamInfo,
    RefinementInfo,
    StructInfo,
    T_BOOL,
    T_F64,
    T_I64,
    T_STR,
    T_U64,
    T_U8,
    T_UNIT,
    T_UNKNOWN,
    VeinType,
    resolve_error,
    resolve_service,
    sanitize_ident,
    t_map,
    t_option,
    t_set,
    t_tuple,
    t_vec,
)


@dataclass
class CompileResult:
    blood_code: str
    line_map: dict[int, int]  # blood_line (1-based) -> vein_line (1-based)
    has_tests: bool
    has_main: bool


class Scope:
    def __init__(self, parent: Optional[Scope] = None):
        self.parent = parent
        self.vars: dict[str, VeinType] = {}

    def lookup(self, name: str) -> Optional[VeinType]:
        if name in self.vars:
            return self.vars[name]
        if self.parent is not None:
            return self.parent.lookup(name)
        return None

    def is_declared(self, name: str) -> bool:
        return self.lookup(name) is not None

    def declare(self, name: str, ty: VeinType) -> None:
        self.vars[name] = ty


def escape_blood_str(s: str) -> str:
    out: list[str] = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "$":
            out.append("$$")
        else:
            out.append(ch)
    return "".join(out)


class BloodCodegen:
    def __init__(self, mod: ModuleInfo):
        self.mod = mod
        self.lines: list[str] = []
        self.line_map: dict[int, int] = {}
        self.indent: int = 0
        self.tmp_counter: int = 0
        self.current_fn: Optional[FuncInfo] = None
        self.in_try: bool = False
        self.used_helpers: set[str] = set()

    def fresh(self, prefix: str = "_t") -> str:
        self.tmp_counter += 1
        return f"{prefix}{self.tmp_counter}"

    def emit(self, text: str = "", vein_line: int = 0) -> None:
        if text == "":
            self.lines.append("")
        else:
            self.lines.append(("    " * self.indent) + text)
        if vein_line:
            self.line_map[len(self.lines)] = vein_line

    def generate(self) -> CompileResult:
        # Generate body first into a buffer so we know which runtime helpers are used
        body_lines: list[str] = []
        body_map: dict[int, int] = {}

        if self.mod.namespace:
            self.emit(f"namespace {self.mod.namespace}")
            self.emit()

        # Emit declarations in source order
        for kind, name in self.mod.decl_order:
            if kind == "refinement":
                self._emit_refinement(self.mod.refinements[name])
            elif kind == "struct":
                self._emit_struct(self.mod.structs[name])
            elif kind == "enum":
                self._emit_enum(self.mod.enums[name])
            elif kind == "function":
                fn_info = self.mod.functions[name]
                fn_node = self.mod.func_nodes[name]
                self._emit_function(fn_info, fn_node)
            self.emit()

        # Emit @test blocks
        for fn_info, fn_node in self.mod.tests:
            self._emit_test(fn_info, fn_node)
            self.emit()

        # Emit synthesized main() if there are top-level statements and no explicit def main()
        has_main = self.mod.has_main
        if self.mod.top_level_stmts and not self.mod.has_main:
            has_main = True
            self._emit_synthesized_main(self.mod.top_level_stmts)
            self.emit()

        body_lines = self.lines
        body_map = self.line_map

        # Prepend only the runtime helpers actually used
        helper_lines = self._build_helpers()
        if helper_lines:
            # Place helpers after optional `namespace` line
            insert_at = 2 if self.mod.namespace else 0
            shift = len(helper_lines)
            final_lines = body_lines[:insert_at] + helper_lines + body_lines[insert_at:]
            final_map: dict[int, int] = {}
            for bl, vl in body_map.items():
                if bl <= insert_at:
                    final_map[bl] = vl
                else:
                    final_map[bl + shift] = vl
        else:
            final_lines = body_lines
            final_map = body_map

        blood_code = "\n".join(final_lines).rstrip() + "\n"
        return CompileResult(
            blood_code=blood_code,
            line_map=final_map,
            has_tests=bool(self.mod.tests),
            has_main=has_main,
        )

    def _build_helpers(self) -> list[str]:
        out: list[str] = []
        if "print" in self.used_helpers:
            out.extend([
                "fn _vein_print(s: str) needs { std.sys.Stdio } {",
                "    let b = std.bytes.Bytes.new()",
                "    b.push_str(s)",
                "    b.push_byte(10u8)",
                "    try { std.sys.Stdio.write_out(b.view_of())? } catch { std.sys.IoError { .. } => () }",
                "}",
                "",
            ])
        if "idx" in self.used_helpers:
            out.extend([
                "fn _vein_idx(i: i64, n: u64) -> u64 {",
                "    if i < 0 { (n.to_i64() + i).to_u64() } else { i.to_u64() }",
                "}",
                "",
            ])
        if "floordiv" in self.used_helpers:
            out.extend([
                "fn _vein_floordiv(a: i64, b: i64) -> i64 {",
                "    let q: i64 = a / b",
                "    let r: i64 = a % b",
                "    if r != 0 && ((r < 0) != (b < 0)) { q - 1 } else { q }",
                "}",
                "",
            ])
        if "mod" in self.used_helpers:
            out.extend([
                "fn _vein_mod(a: i64, b: i64) -> i64 {",
                "    let r: i64 = a % b",
                "    if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }",
                "}",
                "",
            ])
        if "pow_i64" in self.used_helpers:
            out.extend([
                "fn _vein_pow_i64(base: i64, exp: i64) -> i64 {",
                "    let res: i64 = 1",
                "    let b: i64 = base",
                "    let e: i64 = exp",
                "    while e > 0 {",
                "        if (e % 2) != 0 { res = res * b }",
                "        b = b * b",
                "        e = e / 2",
                "    }",
                "    res",
                "}",
                "",
            ])
        if "sum_i64" in self.used_helpers:
            out.extend([
                "fn _vein_sum_i64(xs: Vec<i64>) -> i64 {",
                "    let acc: i64 = 0",
                "    for x in xs { acc = acc + x }",
                "    acc",
                "}",
                "",
            ])
        if "sum_f64" in self.used_helpers:
            out.extend([
                "fn _vein_sum_f64(xs: Vec<f64>) -> f64 {",
                "    let acc: f64 = 0.0",
                "    for x in xs { acc = acc + x }",
                "    acc",
                "}",
                "",
            ])
        return out

    # ------------------------------------------------------------------
    # Top-level declarations
    # ------------------------------------------------------------------

    def _emit_refinement(self, ref: RefinementInfo) -> None:
        scope = Scope()
        scope.declare("self", ref.base_ty)
        pred_str = self._emit_expr(ref.predicate, scope, keep_self=True)
        pub = "pub " if ref.is_pub else ""
        self.emit(f"{pub}type {ref.name} = {ref.base_ty.to_blood()} where {pred_str}", ref.lineno)

    def _emit_struct(self, st: StructInfo) -> None:
        if st.derives:
            self.emit(f"@derive({', '.join(st.derives)})", st.lineno)
        pub = "pub " if st.is_pub else ""
        if not st.fields:
            self.emit(f"{pub}struct {st.name} {{}}", st.lineno)
        else:
            parts: list[str] = []
            empty_scope = Scope()
            for f in st.fields:
                fname = sanitize_ident(f.name)
                if f.default is not None:
                    dval = self._emit_expr(f.default, empty_scope, expected=f.ty)
                    parts.append(f"{fname}: {f.ty.to_blood()} = {dval}")
                else:
                    parts.append(f"{fname}: {f.ty.to_blood()}")
            self.emit(f"{pub}struct {st.name} {{ {', '.join(parts)} }}", st.lineno)

        for mname, minfo in st.methods.items():
            self.emit()
            self._emit_function(minfo, self.mod.method_nodes[(st.name, mname)])

    def _emit_enum(self, en: EnumInfo) -> None:
        if en.derives:
            self.emit(f"@derive({', '.join(en.derives)})", en.lineno)
        pub = "pub " if en.is_pub else ""
        self.emit(f"{pub}enum {en.name} {{", en.lineno)
        self.indent += 1
        empty_scope = Scope()
        for v in en.variants:
            if not v.fields:
                self.emit(f"{v.name},")
            else:
                fparts: list[str] = []
                for f in v.fields:
                    fname = sanitize_ident(f.name)
                    if f.default is not None:
                        dval = self._emit_expr(f.default, empty_scope, expected=f.ty)
                        fparts.append(f"{fname}: {f.ty.to_blood()} = {dval}")
                    else:
                        fparts.append(f"{fname}: {f.ty.to_blood()}")
                self.emit(f"{v.name} {{ {', '.join(fparts)} }},")
        self.indent -= 1
        self.emit("}")

        for mname, minfo in en.methods.items():
            self.emit()
            self._emit_function(minfo, self.mod.method_nodes[(en.name, mname)])

    def _emit_function(self, fn_info: FuncInfo, fn_node: ast.FunctionDef) -> None:
        prev_fn = self.current_fn
        self.current_fn = fn_info

        scope = Scope()
        param_strs: list[str] = []
        empty_scope = Scope()
        for p in fn_info.params:
            pname = sanitize_ident(p.name)
            scope.declare(p.name, p.ty)
            prefix = f"{p.mode} " if p.mode in ("mut", "move") else ""
            if p.default is not None:
                dval = self._emit_expr(p.default, empty_scope, expected=p.ty)
                param_strs.append(f"{prefix}{pname}: {p.ty.to_blood()} = {dval}")
            else:
                param_strs.append(f"{prefix}{pname}: {p.ty.to_blood()}")

        is_main = fn_info.name == "main" and fn_info.owner_type is None
        pub = "" if is_main else ("pub " if fn_info.is_pub else "priv ")
        qname = f"{fn_info.owner_type}.{sanitize_ident(fn_info.name)}" if fn_info.owner_type else sanitize_ident(fn_info.name)

        sig = f"{pub}fn {qname}({', '.join(param_strs)})"
        if not fn_info.ret_ty.is_unit():
            sig += f" -> {fn_info.ret_ty.to_blood()}"
        if fn_info.needs and not is_main:
            sig += f" needs {{ {', '.join(fn_info.needs)} }}"
        if fn_info.fails:
            sig += f" fails {{ {', '.join(fn_info.fails)} }}"

        for req in fn_info.requires:
            req_s = self._emit_expr(req, scope)
            sig += f" requires {req_s}"
        for rname, ens in fn_info.ensures:
            ens_scope = Scope(scope)
            ens_scope.declare(rname, fn_info.ret_ty)
            ens_s = self._emit_expr(ens, ens_scope)
            sig += f" ensures {{ {sanitize_ident(rname)} => {ens_s} }}"

        self.emit(f"{sig} {{", fn_node.lineno)
        self.indent += 1

        stmts = self._strip_docstring(fn_node.body)
        wrap_host = is_main and not self._has_explicit_provide(stmts)
        if wrap_host:
            self.emit("provide { std.sys.Host } {")
            self.indent += 1

        self._emit_block_stmts(stmts, scope)

        if wrap_host:
            self.indent -= 1
            self.emit("}")

        self.indent -= 1
        self.emit("}")
        self.current_fn = prev_fn

    def _emit_test(self, fn_info: FuncInfo, fn_node: ast.FunctionDef) -> None:
        prev_fn = self.current_fn
        self.current_fn = fn_info
        scope = Scope()
        tname = escape_blood_str(fn_info.test_name)
        self.emit(f'test "{tname}" {{', fn_node.lineno)
        self.indent += 1
        stmts = self._strip_docstring(fn_node.body)
        wrap_host = not self._has_explicit_provide(stmts) and bool(fn_info.needs)
        if wrap_host:
            self.emit("provide { std.sys.Host } {")
            self.indent += 1
        self._emit_block_stmts(stmts, scope)
        if wrap_host:
            self.indent -= 1
            self.emit("}")
        self.indent -= 1
        self.emit("}")
        self.current_fn = prev_fn

    def _emit_synthesized_main(self, stmts: list[ast.stmt]) -> None:
        synth = FuncInfo(name="main", ret_ty=T_UNIT)
        prev_fn = self.current_fn
        self.current_fn = synth
        scope = Scope()
        self.emit("fn main() {")
        self.indent += 1
        wrap_host = not self._has_explicit_provide(stmts)
        if wrap_host:
            self.emit("provide { std.sys.Host } {")
            self.indent += 1
        self._emit_block_stmts(stmts, scope)
        if wrap_host:
            self.indent -= 1
            self.emit("}")
        self.indent -= 1
        self.emit("}")
        self.current_fn = prev_fn

    def _strip_docstring(self, stmts: list[ast.stmt]) -> list[ast.stmt]:
        if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
            return stmts[1:]
        return stmts

    def _has_explicit_provide(self, stmts: list[ast.stmt]) -> bool:
        for s in stmts:
            if isinstance(s, ast.With):
                for item in s.items:
                    if isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Name) and item.context_expr.func.id == "provide":
                        return True
        return False

    # ------------------------------------------------------------------
    # Statements
    # ------------------------------------------------------------------

    def _emit_block_stmts(self, stmts: list[ast.stmt], scope: Scope) -> None:
        for s in stmts:
            self._emit_stmt(s, scope)

    def _emit_stmt(self, stmt: ast.stmt, scope: Scope) -> None:
        lineno = getattr(stmt, "lineno", 0)

        if isinstance(stmt, ast.Pass):
            return

        if isinstance(stmt, ast.Return):
            if stmt.value is None:
                self.emit("return", lineno)
            else:
                expected = self.current_fn.ret_ty if self.current_fn else T_UNKNOWN
                val = self._emit_expr(stmt.value, scope, expected=expected)
                self.emit(f"return {val}", lineno)
            return

        if isinstance(stmt, ast.Break):
            self.emit("break", lineno)
            return

        if isinstance(stmt, ast.Continue):
            self.emit("continue", lineno)
            return

        if isinstance(stmt, ast.Assert):
            test_s = self._emit_expr(stmt.test, scope, expected=T_BOOL)
            self.emit(f"assert {test_s}", lineno)
            return

        if isinstance(stmt, ast.Raise):
            if stmt.exc is None:
                raise CompileError("Bare `raise` is not supported; specify an error value", lineno)
            exc_s = self._emit_expr(stmt.exc, scope)
            self.emit(f"fail {exc_s}", lineno)
            return

        if isinstance(stmt, ast.AnnAssign):
            ty = parse_type(stmt.annotation)
            if isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                bname = sanitize_ident(name)
                if stmt.value is None:
                    scope.declare(name, ty)
                    return
                val_s = self._emit_expr(stmt.value, scope, expected=ty)
                if scope.is_declared(name):
                    self.emit(f"{bname} = {val_s}", lineno)
                else:
                    scope.declare(name, ty)
                    self.emit(f"let {bname}: {ty.to_blood()} = {val_s}", lineno)
                return
            raise CompileError("Annotated assignment target must be a variable name", lineno)

        if isinstance(stmt, ast.Assign):
            if len(stmt.targets) != 1:
                # Chained assignment `a = b = expr`
                tmp = self.fresh("_val")
                inferred = self._infer_type(stmt.value, scope)
                val_s = self._emit_expr(stmt.value, scope, expected=inferred)
                ty_ann = f": {inferred.to_blood()}" if not inferred.is_unknown() else ""
                self.emit(f"let {tmp}{ty_ann} = {val_s}", lineno)
                for tgt in stmt.targets:
                    self._emit_assign_target(tgt, tmp, inferred, scope, lineno)
                return
            tgt = stmt.targets[0]
            inferred = self._infer_type(stmt.value, scope)
            # If assigning to an already-declared variable, use its declared type as expected
            expected = inferred
            if isinstance(tgt, ast.Name):
                prev_ty = scope.lookup(tgt.id)
                if prev_ty is not None and not prev_ty.is_unknown():
                    expected = prev_ty
            val_s = self._emit_expr(stmt.value, scope, expected=expected)
            if inferred.is_unknown() and not expected.is_unknown():
                inferred = expected
            self._emit_assign_target(tgt, val_s, inferred, scope, lineno)
            return

        if isinstance(stmt, ast.AugAssign):
            tgt_ty = self._infer_type(stmt.target, scope)
            tgt_s = self._emit_expr(stmt.target, scope)
            rhs_s = self._emit_expr(stmt.value, scope, expected=tgt_ty)
            if isinstance(stmt.op, ast.FloorDiv):
                self.used_helpers.add("floordiv")
                self.emit(f"{tgt_s} = _vein_floordiv({tgt_s}, {rhs_s})", lineno)
            elif isinstance(stmt.op, ast.Pow):
                self.used_helpers.add("pow_i64")
                self.emit(f"{tgt_s} = _vein_pow_i64({tgt_s}, {rhs_s})", lineno)
            elif isinstance(stmt.op, ast.Add) and tgt_ty == T_STR:
                self.emit(f"{tgt_s}.push({rhs_s})", lineno)
            else:
                op_s = self._binop_symbol(stmt.op, lineno)
                self.emit(f"{tgt_s} = {tgt_s} {op_s} {rhs_s}", lineno)
            return

        if isinstance(stmt, ast.If):
            self._emit_if(stmt, scope)
            return

        if isinstance(stmt, ast.While):
            cond_s = self._emit_expr(stmt.test, scope, expected=T_BOOL)
            self.emit(f"while {cond_s} {{", lineno)
            self.indent += 1
            self._emit_block_stmts(stmt.body, Scope(scope))
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, ast.For):
            self._emit_for(stmt, scope)
            return

        if isinstance(stmt, ast.Match):
            self._emit_match(stmt, scope)
            return

        if isinstance(stmt, ast.Try):
            self._emit_try(stmt, scope)
            return

        if isinstance(stmt, ast.With):
            self._emit_with(stmt, scope)
            return

        if isinstance(stmt, ast.Expr):
            # Ignore standalone string expressions (e.g. inline docstrings)
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                return
            expr_s = self._emit_expr(stmt.value, scope)
            self.emit(expr_s, lineno)
            return

        raise CompileError(f"Unsupported statement `{type(stmt).__name__}`", lineno)

    def _emit_assign_target(
        self,
        tgt: ast.expr,
        val_s: str,
        val_ty: VeinType,
        scope: Scope,
        lineno: int,
    ) -> None:
        if isinstance(tgt, ast.Name):
            name = tgt.id
            bname = sanitize_ident(name)
            if scope.is_declared(name):
                self.emit(f"{bname} = {val_s}", lineno)
            else:
                scope.declare(name, val_ty)
                if not val_ty.is_unknown() and not val_ty.is_unit():
                    self.emit(f"let {bname}: {val_ty.to_blood()} = {val_s}", lineno)
                else:
                    self.emit(f"let {bname} = {val_s}", lineno)
            return

        if isinstance(tgt, ast.Attribute):
            obj_s = self._emit_expr(tgt.value, scope)
            self.emit(f"{obj_s}.{sanitize_ident(tgt.attr)} = {val_s}", lineno)
            return

        if isinstance(tgt, ast.Subscript):
            container_ty = self._infer_type(tgt.value, scope)
            obj_s = self._emit_expr(tgt.value, scope)
            if container_ty.name == "Map":
                k_ty = container_ty.args[0] if len(container_ty.args) > 0 else T_UNKNOWN
                v_ty = container_ty.args[1] if len(container_ty.args) > 1 else val_ty
                key_s = self._emit_owned_arg(tgt.slice, scope, expected=k_ty)
                val_owned = self._ensure_owned_str(val_s, v_ty, is_local_var=False)
                self.emit(f"{obj_s}.insert({key_s}, {val_owned})", lineno)
                return
            idx_s = self._emit_index(tgt.slice, obj_s, scope)
            self.emit(f"{obj_s}[{idx_s}] = {val_s}", lineno)
            return

        if isinstance(tgt, ast.Tuple):
            names: list[str] = []
            elem_tys = val_ty.args if val_ty.is_tuple else ()
            for i, elt in enumerate(tgt.elts):
                if not isinstance(elt, ast.Name):
                    raise CompileError("Only simple variable names are supported in tuple unpacking", lineno)
                ety = elem_tys[i] if i < len(elem_tys) else T_UNKNOWN
                scope.declare(elt.id, ety)
                names.append(sanitize_ident(elt.id))
            self.emit(f"let ({', '.join(names)}) = {val_s}", lineno)
            return

        raise CompileError(f"Unsupported assignment target `{type(tgt).__name__}`", lineno)

    def _emit_if(self, stmt: ast.If, scope: Scope, is_elif: bool = False) -> None:
        cond_s = self._emit_expr(stmt.test, scope, expected=T_BOOL)
        kw = "} else if" if is_elif else "if"
        self.emit(f"{kw} {cond_s} {{", stmt.lineno)
        self.indent += 1
        self._emit_block_stmts(stmt.body, Scope(scope))
        self.indent -= 1
        if stmt.orelse:
            if len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
                self._emit_if(stmt.orelse[0], scope, is_elif=True)
            else:
                self.emit("} else {")
                self.indent += 1
                self._emit_block_stmts(stmt.orelse, Scope(scope))
                self.indent -= 1
                self.emit("}")
        else:
            self.emit("}")

    def _emit_for(self, stmt: ast.For, scope: Scope) -> None:
        lineno = stmt.lineno
        # 1. `for i in range(...)`
        if (
            isinstance(stmt.iter, ast.Call)
            and isinstance(stmt.iter.func, ast.Name)
            and stmt.iter.func.id == "range"
            and isinstance(stmt.target, ast.Name)
        ):
            args = stmt.iter.args
            var = sanitize_ident(stmt.target.id)
            body_scope = Scope(scope)
            body_scope.declare(stmt.target.id, T_I64)
            if len(args) == 1:
                stop_s = self._emit_expr(args[0], scope, expected=T_I64)
                ctr = self.fresh("_i")
                end_v = self.fresh("_end")
                self.emit(f"let {ctr}: i64 = 0", lineno)
                self.emit(f"let {end_v}: i64 = {stop_s}", lineno)
                self.emit(f"while {ctr} < {end_v} {{", lineno)
                self.indent += 1
                self.emit(f"let {var}: i64 = {ctr}", lineno)
                self.emit(f"{ctr} = {ctr} + 1", lineno)
                self._emit_block_stmts(stmt.body, body_scope)
                self.indent -= 1
                self.emit("}")
                return
            if len(args) == 2:
                start_s = self._emit_expr(args[0], scope, expected=T_I64)
                stop_s = self._emit_expr(args[1], scope, expected=T_I64)
                ctr = self.fresh("_i")
                end_v = self.fresh("_end")
                self.emit(f"let {ctr}: i64 = {start_s}", lineno)
                self.emit(f"let {end_v}: i64 = {stop_s}", lineno)
                self.emit(f"while {ctr} < {end_v} {{", lineno)
                self.indent += 1
                self.emit(f"let {var}: i64 = {ctr}", lineno)
                self.emit(f"{ctr} = {ctr} + 1", lineno)
                self._emit_block_stmts(stmt.body, body_scope)
                self.indent -= 1
                self.emit("}")
                return
            if len(args) == 3:
                start_s = self._emit_expr(args[0], scope, expected=T_I64)
                stop_s = self._emit_expr(args[1], scope, expected=T_I64)
                step_s = self._emit_expr(args[2], scope, expected=T_I64)
                ctr = self.fresh("_i")
                end_v = self.fresh("_end")
                step_v = self.fresh("_step")
                self.emit(f"let {ctr}: i64 = {start_s}", lineno)
                self.emit(f"let {end_v}: i64 = {stop_s}", lineno)
                self.emit(f"let {step_v}: i64 = {step_s}", lineno)
                self.emit(f"while (if {step_v} > 0 {{ {ctr} < {end_v} }} else {{ {ctr} > {end_v} }}) {{", lineno)
                self.indent += 1
                self.emit(f"let {var}: i64 = {ctr}", lineno)
                self.emit(f"{ctr} = {ctr} + {step_v}", lineno)
                self._emit_block_stmts(stmt.body, body_scope)
                self.indent -= 1
                self.emit("}")
                return

        # 2. `for i, x in enumerate(xs):`
        if (
            isinstance(stmt.iter, ast.Call)
            and isinstance(stmt.iter.func, ast.Name)
            and stmt.iter.func.id == "enumerate"
            and len(stmt.iter.args) == 1
            and isinstance(stmt.target, ast.Tuple)
            and len(stmt.target.elts) == 2
            and isinstance(stmt.target.elts[0], ast.Name)
            and isinstance(stmt.target.elts[1], ast.Name)
        ):
            idx_name = stmt.target.elts[0].id
            val_name = stmt.target.elts[1].id
            iter_node = stmt.iter.args[0]
            iter_ty = self._infer_type(iter_node, scope)
            elem_ty = iter_ty.args[0] if iter_ty.args else T_UNKNOWN
            iter_s = self._emit_expr(iter_node, scope)
            ctr = self.fresh("_idx")
            self.emit(f"let {ctr}: i64 = 0", lineno)
            self.emit(f"for {sanitize_ident(val_name)} in {iter_s} {{", lineno)
            self.indent += 1
            body_scope = Scope(scope)
            body_scope.declare(idx_name, T_I64)
            body_scope.declare(val_name, elem_ty)
            self.emit(f"let {sanitize_ident(idx_name)}: i64 = {ctr}", lineno)
            self.emit(f"{ctr} = {ctr} + 1", lineno)
            self._emit_block_stmts(stmt.body, body_scope)
            self.indent -= 1
            self.emit("}")
            return

        # 3. `for x in xs:`
        if isinstance(stmt.target, ast.Name):
            iter_ty = self._infer_type(stmt.iter, scope)
            elem_ty = iter_ty.args[0] if iter_ty.args else T_UNKNOWN
            iter_s = self._emit_expr(stmt.iter, scope)
            body_scope = Scope(scope)
            body_scope.declare(stmt.target.id, elem_ty)
            self.emit(f"for {sanitize_ident(stmt.target.id)} in {iter_s} {{", lineno)
            self.indent += 1
            self._emit_block_stmts(stmt.body, body_scope)
            self.indent -= 1
            self.emit("}")
            return

        raise CompileError("Unsupported `for` loop target", lineno)

    def _emit_match(self, stmt: ast.Match, scope: Scope) -> None:
        subj_ty = self._infer_type(stmt.subject, scope)
        subj_s = self._emit_expr(stmt.subject, scope)
        self.emit(f"match {subj_s} {{", stmt.lineno)
        self.indent += 1
        for case in stmt.cases:
            case_scope = Scope(scope)
            pat_s = self._emit_pattern(case.pattern, subj_ty, case_scope)
            if case.guard is not None:
                guard_s = self._emit_expr(case.guard, case_scope, expected=T_BOOL)
                pat_s = f"{pat_s} if {guard_s}"
            self.emit(f"{pat_s} => {{", getattr(case.pattern, "lineno", stmt.lineno))
            self.indent += 1
            self._emit_block_stmts(case.body, case_scope)
            self.indent -= 1
            self.emit("},")
        self.indent -= 1
        self.emit("}")

    def _emit_pattern(self, pat: ast.pattern, subj_ty: VeinType, scope: Scope) -> str:
        if isinstance(pat, ast.MatchAs):
            if pat.pattern is None:
                if pat.name is None:
                    return "_"
                scope.declare(pat.name, subj_ty)
                return sanitize_ident(pat.name)
            return self._emit_pattern(pat.pattern, subj_ty, scope)

        if isinstance(pat, ast.MatchValue):
            return self._emit_expr(pat.value, scope, expected=subj_ty)

        if isinstance(pat, ast.MatchSingleton):
            if pat.value is True:
                return "true"
            if pat.value is False:
                return "false"
            if pat.value is None:
                return ".None"
            return str(pat.value)

        if isinstance(pat, ast.MatchOr):
            return " | ".join(self._emit_pattern(p, subj_ty, scope) for p in pat.patterns)

        if isinstance(pat, ast.MatchClass):
            cname = dotted_name(pat.cls)
            if cname == "Some":
                if len(pat.patterns) == 1:
                    inner_ty = subj_ty.args[0] if subj_ty.args else T_UNKNOWN
                    inner = self._emit_pattern(pat.patterns[0], inner_ty, scope)
                    return f".Some({inner})"
                return ".Some(_)"
            if cname == "Ok":
                inner_ty = subj_ty.args[0] if subj_ty.args else T_UNKNOWN
                inner = self._emit_pattern(pat.patterns[0], inner_ty, scope) if pat.patterns else "_"
                return f".Ok({inner})"
            if cname == "Err":
                inner_ty = subj_ty.args[1] if len(subj_ty.args) > 1 else T_UNKNOWN
                inner = self._emit_pattern(pat.patterns[0], inner_ty, scope) if pat.patterns else "_"
                return f".Err({inner})"

            # Enum variant pattern: `Shape.Circle(r=r)` or `Shape.Circle(r)`
            v_fields: list = []
            if "." in cname:
                ename, vname = cname.split(".", 1)
                if ename in self.mod.enums:
                    for v in self.mod.enums[ename].variants:
                        if v.name == vname:
                            v_fields = v.fields
                            break
            elif cname in self.mod.structs:
                v_fields = self.mod.structs[cname].fields

            bindings: list[str] = []
            # Positional patterns mapped to variant fields
            for i, p in enumerate(pat.patterns):
                if i < len(v_fields):
                    fname = sanitize_ident(v_fields[i].name)
                    fty = v_fields[i].ty
                    if isinstance(p, ast.MatchAs) and p.pattern is None and p.name == v_fields[i].name:
                        scope.declare(p.name, fty)
                        bindings.append(fname)
                    else:
                        ps = self._emit_pattern(p, fty, scope)
                        bindings.append(f"{fname}: {ps}")
            # Keyword patterns
            for attr, p in zip(pat.kwd_attrs, pat.kwd_patterns):
                fty = T_UNKNOWN
                for vf in v_fields:
                    if vf.name == attr:
                        fty = vf.ty
                        break
                fname = sanitize_ident(attr)
                if isinstance(p, ast.MatchAs) and p.pattern is None and p.name == attr:
                    scope.declare(p.name, fty)
                    bindings.append(fname)
                else:
                    ps = self._emit_pattern(p, fty, scope)
                    bindings.append(f"{fname}: {ps}")

            if not bindings:
                return f"{cname} {{ .. }}"
            return f"{cname} {{ {', '.join(bindings)} }}"

        raise CompileError(f"Unsupported match pattern `{type(pat).__name__}`", getattr(pat, "lineno", 0))

    def _emit_try(self, stmt: ast.Try, scope: Scope) -> None:
        self.emit("try {", stmt.lineno)
        self.indent += 1
        prev_try = self.in_try
        self.in_try = True
        self._emit_block_stmts(stmt.body, Scope(scope))
        self.in_try = prev_try
        self.indent -= 1
        self.emit("} catch {")
        self.indent += 1
        for handler in stmt.handlers:
            h_scope = Scope(scope)
            if handler.type is None:
                pat = "_"
            else:
                ename = resolve_error(dotted_name(handler.type))
                if handler.name:
                    bname = sanitize_ident(handler.name)
                    h_scope.declare(handler.name, VeinType(ename))
                    # Blood binds struct error fields or whole error via `e @ Err { .. }`?
                    # Actually in Blood catch arms: `ErrType { .. } => ...` or `ErrType { field } => ...`
                    # If the user binds `as e`, bind fields or check if error is a known struct
                    st = self.mod.structs.get(ename)
                    if st and st.fields:
                        fnames = ", ".join(sanitize_ident(f.name) for f in st.fields)
                        pat = f"{ename} {{ {fnames} }}"
                    else:
                        pat = f"{ename} {{ .. }}"
                else:
                    pat = f"{ename} {{ .. }}"
            self.emit(f"{pat} => {{", handler.lineno)
            self.indent += 1
            if handler.name and handler.type is not None:
                ename = resolve_error(dotted_name(handler.type))
                st = self.mod.structs.get(ename)
                if st:
                    inits = ", ".join(f"{sanitize_ident(f.name)}" for f in st.fields)
                    self.emit(f"let {sanitize_ident(handler.name)} = {ename} {{ {inits} }}")
            self._emit_block_stmts(handler.body, h_scope)
            self.indent -= 1
            self.emit("},")
        self.indent -= 1
        self.emit("}")

    def _emit_with(self, stmt: ast.With, scope: Scope) -> None:
        if len(stmt.items) != 1:
            raise CompileError("`with` statement supports 1 context manager per statement", stmt.lineno)
        ctx = stmt.items[0].context_expr
        if isinstance(ctx, ast.Call) and isinstance(ctx.func, ast.Name):
            if ctx.func.id == "provide":
                layers = [resolve_service(dotted_name(a)) for a in ctx.args]
                self.emit(f"provide {{ {', '.join(layers)} }} {{", stmt.lineno)
                self.indent += 1
                self._emit_block_stmts(stmt.body, Scope(scope))
                self.indent -= 1
                self.emit("}")
                return
            if ctx.func.id == "defer":
                if len(ctx.args) != 1:
                    raise CompileError("`defer(action)` expects 1 argument", stmt.lineno)
                act_s = self._emit_expr(ctx.args[0], scope)
                self.emit(f"defer {act_s}", stmt.lineno)
                self._emit_block_stmts(stmt.body, scope)
                return
        raise CompileError("Only `with provide(...)` and `with defer(...)` are supported", stmt.lineno)

    # ------------------------------------------------------------------
    # Expressions & Type Inference
    # ------------------------------------------------------------------

    def _infer_type(self, node: ast.expr, scope: Scope) -> VeinType:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return T_BOOL
            if isinstance(node.value, int):
                return T_I64
            if isinstance(node.value, float):
                return T_F64
            if isinstance(node.value, str):
                return T_STR
            if node.value is None:
                return T_UNKNOWN
            return T_UNKNOWN

        if isinstance(node, ast.JoinedStr):
            return T_STR

        if isinstance(node, ast.Name):
            if node.id in ("True", "False"):
                return T_BOOL
            if node.id in self.mod.structs:
                return VeinType(node.id)
            if node.id in self.mod.enums:
                return VeinType(node.id)
            ty = scope.lookup(node.id)
            return ty if ty is not None else T_UNKNOWN

        if isinstance(node, ast.Attribute):
            # Enum unit variant: `Shape.Dot`
            if isinstance(node.value, ast.Name) and node.value.id in self.mod.enums:
                return VeinType(node.value.id)
            base_ty = self._infer_type(node.value, scope)
            if base_ty.name in self.mod.structs:
                for f in self.mod.structs[base_ty.name].fields:
                    if f.name == node.attr:
                        return f.ty
            return T_UNKNOWN

        if isinstance(node, ast.List):
            if node.elts:
                et = self._infer_type(node.elts[0], scope)
                if not et.is_unknown():
                    return t_vec(et)
            return T_UNKNOWN

        if isinstance(node, ast.Dict):
            if node.keys and node.values and node.keys[0] is not None:
                kt = self._infer_type(node.keys[0], scope)
                vt = self._infer_type(node.values[0], scope)
                if not kt.is_unknown() and not vt.is_unknown():
                    return t_map(kt, vt)
            return T_UNKNOWN

        if isinstance(node, ast.Set):
            if node.elts:
                et = self._infer_type(node.elts[0], scope)
                if not et.is_unknown():
                    return t_set(et)
            return T_UNKNOWN

        if isinstance(node, ast.Tuple):
            return t_tuple(*(self._infer_type(e, scope) for e in node.elts))

        if isinstance(node, ast.ListComp):
            comp_scope = self._comp_scope(node.generators, scope)
            et = self._infer_type(node.elt, comp_scope)
            return t_vec(et) if not et.is_unknown() else T_UNKNOWN

        if isinstance(node, ast.SetComp):
            comp_scope = self._comp_scope(node.generators, scope)
            et = self._infer_type(node.elt, comp_scope)
            return t_set(et) if not et.is_unknown() else T_UNKNOWN

        if isinstance(node, ast.DictComp):
            comp_scope = self._comp_scope(node.generators, scope)
            kt = self._infer_type(node.key, comp_scope)
            vt = self._infer_type(node.value, comp_scope)
            if not kt.is_unknown() and not vt.is_unknown():
                return t_map(kt, vt)
            return T_UNKNOWN

        if isinstance(node, ast.BinOp):
            lt = self._infer_type(node.left, scope)
            rt = self._infer_type(node.right, scope)
            if isinstance(node.op, ast.Add) and (lt == T_STR or rt == T_STR):
                return T_STR
            if lt.is_float() or rt.is_float():
                return T_F64
            if not lt.is_unknown():
                return lt
            return rt

        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return T_BOOL
            return self._infer_type(node.operand, scope)

        if isinstance(node, (ast.Compare, ast.BoolOp)):
            return T_BOOL

        if isinstance(node, ast.IfExp):
            bt = self._infer_type(node.body, scope)
            return bt if not bt.is_unknown() else self._infer_type(node.orelse, scope)

        if isinstance(node, ast.Subscript):
            ct = self._infer_type(node.value, scope)
            if isinstance(node.slice, ast.Slice):
                return ct
            if ct.name == "Vec" and ct.args:
                return ct.args[0]
            if ct.name == "Map" and len(ct.args) == 2:
                return ct.args[1]
            if ct.is_tuple and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
                idx = node.slice.value
                if 0 <= idx < len(ct.args):
                    return ct.args[idx]
            return T_UNKNOWN

        if isinstance(node, ast.Call):
            return self._infer_call_type(node, scope)

        return T_UNKNOWN

    def _infer_call_type(self, node: ast.Call, scope: Scope) -> VeinType:
        if isinstance(node.func, ast.Name):
            cname = node.func.id
            if cname == "len":
                return T_I64
            if cname == "str":
                return T_STR
            if cname in ("int", "i64"):
                return T_I64
            if cname in ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "f32", "f64"):
                return VeinType(cname)
            if cname == "float":
                return T_F64
            if cname == "bool":
                return T_BOOL
            if cname in ("abs", "min", "max") and node.args:
                return self._infer_type(node.args[0], scope)
            if cname == "sum" and node.args:
                at = self._infer_type(node.args[0], scope)
                return at.args[0] if at.args else T_I64
            if cname == "Some" and node.args:
                return t_option(self._infer_type(node.args[0], scope))
            if cname in ("move", "mut", "clone") and node.args:
                return self._infer_type(node.args[0], scope)
            if cname in self.mod.structs:
                return VeinType(cname)
            if cname in self.mod.functions:
                return self.mod.functions[cname].ret_ty
            return T_UNKNOWN

        if isinstance(node.func, ast.Attribute):
            # Enum constructor: `Shape.Circle(...)`
            if isinstance(node.func.value, ast.Name):
                ename = node.func.value.id
                if ename in self.mod.enums:
                    return VeinType(ename)
                if ename in self.mod.refinements and node.func.attr == "check":
                    return t_option(VeinType(ename))
            recv_ty = self._infer_type(node.func.value, scope)
            mname = node.func.attr
            if recv_ty.name in self.mod.structs:
                st = self.mod.structs[recv_ty.name]
                if mname in st.methods:
                    return st.methods[mname].ret_ty
            if recv_ty.name in self.mod.enums:
                en = self.mod.enums[recv_ty.name]
                if mname in en.methods:
                    return en.methods[mname].ret_ty
            if recv_ty.name == "Map" and mname == "get" and len(recv_ty.args) == 2:
                return recv_ty.args[1]
            if recv_ty.name == "Map" and mname == "lookup" and len(recv_ty.args) == 2:
                return t_option(recv_ty.args[1])
            if recv_ty == T_STR:
                if mname in ("strip", "trim", "replace", "join"):
                    return T_STR
                if mname in ("split", "lines"):
                    return t_vec(T_STR)
                if mname in ("startswith", "endswith", "starts_with", "ends_with", "contains", "is_empty"):
                    return T_BOOL
            if mname == "clone":
                return recv_ty
        return T_UNKNOWN

    def _comp_scope(self, generators: list[ast.comprehension], parent: Scope) -> Scope:
        s = Scope(parent)
        for gen in generators:
            if isinstance(gen.target, ast.Name):
                if (
                    isinstance(gen.iter, ast.Call)
                    and isinstance(gen.iter.func, ast.Name)
                    and gen.iter.func.id == "range"
                ):
                    s.declare(gen.target.id, T_I64)
                else:
                    it_ty = self._infer_type(gen.iter, s)
                    s.declare(gen.target.id, it_ty.args[0] if it_ty.args else T_UNKNOWN)
        return s

    def _emit_expr(
        self,
        node: ast.expr,
        scope: Scope,
        expected: VeinType = T_UNKNOWN,
        keep_self: bool = False,
    ) -> str:
        lineno = getattr(node, "lineno", 0)

        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return "true" if node.value else "false"
            if isinstance(node.value, int):
                if expected.is_int():
                    return f"{node.value}{expected.name}"
                return f"{node.value}i64" if expected.is_unknown() else str(node.value)
            if isinstance(node.value, float):
                return repr(node.value)
            if isinstance(node.value, str):
                return f'"{escape_blood_str(node.value)}"'
            if node.value is None:
                if expected.name == "Option":
                    return ".None"
                if expected.is_unit():
                    return "()"
                return "Option.None"
            raise CompileError(f"Unsupported constant: {node.value!r}", lineno)

        if isinstance(node, ast.Name):
            if node.id == "True":
                return "true"
            if node.id == "False":
                return "false"
            if node.id == "None":
                return ".None" if expected.name == "Option" else "Option.None"
            if keep_self and node.id == "self":
                return "self"
            return sanitize_ident(node.id)

        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(escape_blood_str(v.value))
                elif isinstance(v, ast.FormattedValue):
                    et = self._infer_type(v.value, scope)
                    es = self._emit_expr(v.value, scope, keep_self=keep_self)
                    # Refinement types don't derive Show automatically; widen to printable base
                    if et.name in self.mod.refinements:
                        base = self.mod.refinements[et.name].base_ty.name
                        cast = "to_i64" if base.startswith("i") else ("to_f64" if base.startswith("f") else "to_u64")
                        es = f"{es}.{cast}()"
                    parts.append(f"${{{es}}}")
            return '"' + "".join(parts) + '"'

        if isinstance(node, ast.Attribute):
            # Enum unit variant: `Shape.Dot`
            if isinstance(node.value, ast.Name) and node.value.id in self.mod.enums:
                return f"{node.value.id}.{node.attr}"
            obj_s = self._emit_expr(node.value, scope, keep_self=keep_self)
            return f"{obj_s}.{sanitize_ident(node.attr)}"

        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return f"!({self._emit_expr(node.operand, scope, expected=T_BOOL, keep_self=keep_self)})"
            if isinstance(node.op, ast.USub):
                # Fold negative literal directly so `-1` isn't `-(1i64)` when typed
                if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
                    if isinstance(node.operand.value, int):
                        if expected.is_int() and expected.name != "i64":
                            return f"-{node.operand.value}{expected.name}"
                        return f"-{node.operand.value}i64" if expected.is_unknown() else f"-{node.operand.value}"
                    return f"-{repr(node.operand.value)}"
                return f"-({self._emit_expr(node.operand, scope, expected=expected, keep_self=keep_self)})"
            if isinstance(node.op, ast.UAdd):
                return self._emit_expr(node.operand, scope, expected=expected, keep_self=keep_self)
            if isinstance(node.op, ast.Invert):
                return f"!({self._emit_expr(node.operand, scope, expected=expected, keep_self=keep_self)})"
            raise CompileError(f"Unsupported unary op `{type(node.op).__name__}`", lineno)

        if isinstance(node, ast.BinOp):
            lt = self._infer_type(node.left, scope)
            rt = self._infer_type(node.right, scope)
            if isinstance(node.op, ast.Add) and (lt == T_STR or rt == T_STR):
                ls = self._emit_expr(node.left, scope, keep_self=keep_self)
                rs = self._emit_expr(node.right, scope, keep_self=keep_self)
                return f'"${{{ls}}}${{{rs}}}"'
            if isinstance(node.op, ast.FloorDiv):
                self.used_helpers.add("floordiv")
                ls = self._emit_expr(node.left, scope, expected=T_I64, keep_self=keep_self)
                rs = self._emit_expr(node.right, scope, expected=T_I64, keep_self=keep_self)
                return f"_vein_floordiv({ls}, {rs})"
            if isinstance(node.op, ast.Mod) and (lt.is_int() or rt.is_int() or expected.is_int()):
                self.used_helpers.add("mod")
                ls = self._emit_expr(node.left, scope, expected=T_I64, keep_self=keep_self)
                rs = self._emit_expr(node.right, scope, expected=T_I64, keep_self=keep_self)
                return f"_vein_mod({ls}, {rs})"
            if isinstance(node.op, ast.Pow):
                self.used_helpers.add("pow_i64")
                ls = self._emit_expr(node.left, scope, expected=T_I64, keep_self=keep_self)
                rs = self._emit_expr(node.right, scope, expected=T_I64, keep_self=keep_self)
                return f"_vein_pow_i64({ls}, {rs})"

            op_exp = expected if not expected.is_unknown() else (lt if not lt.is_unknown() else rt)
            ls = self._emit_expr(node.left, scope, expected=op_exp, keep_self=keep_self)
            rs = self._emit_expr(node.right, scope, expected=op_exp, keep_self=keep_self)
            op_s = self._binop_symbol(node.op, lineno)
            return f"({ls} {op_s} {rs})"

        if isinstance(node, ast.BoolOp):
            op_s = " && " if isinstance(node.op, ast.And) else " || "
            parts = [f"({self._emit_expr(v, scope, expected=T_BOOL, keep_self=keep_self)})" for v in node.values]
            return "(" + op_s.join(parts) + ")"

        if isinstance(node, ast.Compare):
            clauses: list[str] = []
            left_node = node.left
            for op, right_node in zip(node.ops, node.comparators):
                lt = self._infer_type(left_node, scope)
                rt = self._infer_type(right_node, scope)
                if isinstance(left_node, ast.Constant) and not rt.is_unknown():
                    cmp_exp = rt
                elif not lt.is_unknown():
                    cmp_exp = lt
                else:
                    cmp_exp = rt
                if isinstance(op, ast.In):
                    ls = self._emit_expr(left_node, scope, keep_self=keep_self)
                    rs = self._emit_expr(right_node, scope, keep_self=keep_self)
                    clauses.append(f"{rs}.contains({ls})")
                elif isinstance(op, ast.NotIn):
                    ls = self._emit_expr(left_node, scope, keep_self=keep_self)
                    rs = self._emit_expr(right_node, scope, keep_self=keep_self)
                    clauses.append(f"!({rs}.contains({ls}))")
                elif isinstance(op, ast.Is) and isinstance(right_node, ast.Constant) and right_node.value is None:
                    ls = self._emit_expr(left_node, scope, keep_self=keep_self)
                    clauses.append(f"{ls}.is_none()")
                elif isinstance(op, ast.IsNot) and isinstance(right_node, ast.Constant) and right_node.value is None:
                    ls = self._emit_expr(left_node, scope, keep_self=keep_self)
                    clauses.append(f"{ls}.is_some()")
                else:
                    ls = self._emit_expr(left_node, scope, expected=cmp_exp, keep_self=keep_self)
                    rs = self._emit_expr(right_node, scope, expected=cmp_exp, keep_self=keep_self)
                    op_s = self._cmpop_symbol(op, lineno)
                    clauses.append(f"({ls} {op_s} {rs})")
                left_node = right_node
            return clauses[0] if len(clauses) == 1 else "(" + " && ".join(clauses) + ")"

        if isinstance(node, ast.IfExp):
            cond_s = self._emit_expr(node.test, scope, expected=T_BOOL, keep_self=keep_self)
            bt = expected if not expected.is_unknown() else self._infer_type(node.body, scope)
            body_s = self._emit_expr(node.body, scope, expected=bt, keep_self=keep_self)
            else_s = self._emit_expr(node.orelse, scope, expected=bt, keep_self=keep_self)
            return f"(if {cond_s} {{ {body_s} }} else {{ {else_s} }})"

        if isinstance(node, ast.List):
            elem_ty = expected.args[0] if (expected.name == "Vec" and expected.args) else (
                self._infer_type(node.elts[0], scope) if node.elts else T_UNKNOWN
            )
            if not node.elts:
                if not elem_ty.is_unknown():
                    return f"Vec.new<{elem_ty.to_blood()}>()"
                return "[]"
            elts_s = [self._emit_owned_arg(e, scope, expected=elem_ty) for e in node.elts]
            if expected.name == "Vec":
                return f"[{', '.join(elts_s)}]"
            if not elem_ty.is_unknown():
                tmp = self.fresh("_v")
                return f"{{ let {tmp}: Vec<{elem_ty.to_blood()}> = [{', '.join(elts_s)}]; {tmp} }}"
            return f"[{', '.join(elts_s)}]"

        if isinstance(node, ast.Dict):
            k_ty = expected.args[0] if (expected.name == "Map" and len(expected.args) == 2) else (
                self._infer_type(node.keys[0], scope) if (node.keys and node.keys[0] is not None) else T_UNKNOWN
            )
            v_ty = expected.args[1] if (expected.name == "Map" and len(expected.args) == 2) else (
                self._infer_type(node.values[0], scope) if node.values else T_UNKNOWN
            )
            if not node.keys:
                if not k_ty.is_unknown() and not v_ty.is_unknown():
                    return f"Map.new<{k_ty.to_blood()}, {v_ty.to_blood()}>()"
                raise CompileError("Empty dict literal `{}` requires a type annotation like `d: dict[str, int] = {}`", lineno)
            tmp = self.fresh("_m")
            stmts_s = [f"let {tmp} = Map.new<{k_ty.to_blood()}, {v_ty.to_blood()}>()"]
            for k, v in zip(node.keys, node.values):
                if k is None:
                    raise CompileError("Dict unpacking `**d` is not supported", lineno)
                ks = self._emit_owned_arg(k, scope, expected=k_ty)
                vs = self._emit_owned_arg(v, scope, expected=v_ty)
                stmts_s.append(f"{tmp}.insert({ks}, {vs})")
            stmts_s.append(tmp)
            return "{ " + "; ".join(stmts_s) + " }"

        if isinstance(node, ast.Set):
            elem_ty = expected.args[0] if (expected.name == "Set" and expected.args) else (
                self._infer_type(node.elts[0], scope) if node.elts else T_UNKNOWN
            )
            tmp = self.fresh("_s")
            stmts_s = [f"let {tmp} = Set.new<{elem_ty.to_blood()}>()"]
            for e in node.elts:
                es = self._emit_owned_arg(e, scope, expected=elem_ty)
                stmts_s.append(f"{tmp}.insert({es})")
            stmts_s.append(tmp)
            return "{ " + "; ".join(stmts_s) + " }"

        if isinstance(node, ast.Tuple):
            elem_tys = expected.args if expected.is_tuple else ()
            parts = [
                self._emit_expr(e, scope, expected=elem_tys[i] if i < len(elem_tys) else T_UNKNOWN, keep_self=keep_self)
                for i, e in enumerate(node.elts)
            ]
            return f"({', '.join(parts)})"

        if isinstance(node, ast.ListComp):
            return self._emit_list_comp(node, scope, expected)

        if isinstance(node, ast.SetComp):
            return self._emit_set_comp(node, scope, expected)

        if isinstance(node, ast.DictComp):
            return self._emit_dict_comp(node, scope, expected)

        if isinstance(node, ast.Subscript):
            return self._emit_subscript(node, scope)

        if isinstance(node, ast.Call):
            return self._emit_call(node, scope, expected)

        raise CompileError(f"Unsupported expression `{type(node).__name__}`", lineno)

    def _emit_list_comp(self, node: ast.ListComp, scope: Scope, expected: VeinType) -> str:
        comp_scope = self._comp_scope(node.generators, scope)
        elem_ty = expected.args[0] if (expected.name == "Vec" and expected.args) else self._infer_type(node.elt, comp_scope)
        if elem_ty.is_unknown():
            elem_ty = T_I64
        res = self.fresh("_lc")
        elt_s = self._emit_owned_arg(node.elt, comp_scope, expected=elem_ty)
        body = f"{res}.push({elt_s})"
        body = self._wrap_comprehension_loops(node.generators, body, scope, comp_scope)
        return f"{{ let {res} = Vec.new<{elem_ty.to_blood()}>(); {body}; {res} }}"

    def _emit_set_comp(self, node: ast.SetComp, scope: Scope, expected: VeinType) -> str:
        comp_scope = self._comp_scope(node.generators, scope)
        elem_ty = expected.args[0] if (expected.name == "Set" and expected.args) else self._infer_type(node.elt, comp_scope)
        if elem_ty.is_unknown():
            elem_ty = T_I64
        res = self.fresh("_sc")
        elt_s = self._emit_owned_arg(node.elt, comp_scope, expected=elem_ty)
        body = f"{res}.insert({elt_s})"
        body = self._wrap_comprehension_loops(node.generators, body, scope, comp_scope)
        return f"{{ let {res} = Set.new<{elem_ty.to_blood()}>(); {body}; {res} }}"

    def _emit_dict_comp(self, node: ast.DictComp, scope: Scope, expected: VeinType) -> str:
        comp_scope = self._comp_scope(node.generators, scope)
        k_ty = expected.args[0] if (expected.name == "Map" and len(expected.args) == 2) else self._infer_type(node.key, comp_scope)
        v_ty = expected.args[1] if (expected.name == "Map" and len(expected.args) == 2) else self._infer_type(node.value, comp_scope)
        if k_ty.is_unknown():
            k_ty = T_STR
        if v_ty.is_unknown():
            v_ty = T_I64
        res = self.fresh("_dc")
        ks = self._emit_owned_arg(node.key, comp_scope, expected=k_ty)
        vs = self._emit_owned_arg(node.value, comp_scope, expected=v_ty)
        body = f"{res}.insert({ks}, {vs})"
        body = self._wrap_comprehension_loops(node.generators, body, scope, comp_scope)
        return f"{{ let {res} = Map.new<{k_ty.to_blood()}, {v_ty.to_blood()}>(); {body}; {res} }}"

    def _wrap_comprehension_loops(
        self,
        generators: list[ast.comprehension],
        inner_body: str,
        outer_scope: Scope,
        comp_scope: Scope,
    ) -> str:
        code = inner_body
        for gen in reversed(generators):
            for cond in reversed(gen.ifs):
                cs = self._emit_expr(cond, comp_scope, expected=T_BOOL)
                code = f"if {cs} {{ {code} }}"
            if not isinstance(gen.target, ast.Name):
                raise CompileError("Only simple variable targets are supported in comprehensions")
            var = sanitize_ident(gen.target.id)
            if (
                isinstance(gen.iter, ast.Call)
                and isinstance(gen.iter.func, ast.Name)
                and gen.iter.func.id == "range"
            ):
                rargs = gen.iter.args
                ctr = self.fresh("_ci")
                end_v = self.fresh("_ce")
                if len(rargs) == 1:
                    stop_s = self._emit_expr(rargs[0], outer_scope, expected=T_I64)
                    code = f"{{ let {ctr}: i64 = 0; let {end_v}: i64 = {stop_s}; while {ctr} < {end_v} {{ let {var}: i64 = {ctr}; {ctr} = {ctr} + 1; {code} }} }}"
                elif len(rargs) == 2:
                    start_s = self._emit_expr(rargs[0], outer_scope, expected=T_I64)
                    stop_s = self._emit_expr(rargs[1], outer_scope, expected=T_I64)
                    code = f"{{ let {ctr}: i64 = {start_s}; let {end_v}: i64 = {stop_s}; while {ctr} < {end_v} {{ let {var}: i64 = {ctr}; {ctr} = {ctr} + 1; {code} }} }}"
                else:
                    raise CompileError("3-argument range() in comprehension is not yet supported")
            else:
                it_s = self._emit_expr(gen.iter, outer_scope)
                code = f"for {var} in {it_s} {{ {code} }}"
        return code

    def _emit_subscript(self, node: ast.Subscript, scope: Scope) -> str:
        ct = self._infer_type(node.value, scope)
        obj_s = self._emit_expr(node.value, scope)

        # Slice `xs[a:b]`
        if isinstance(node.slice, ast.Slice):
            lo = self._emit_index(node.slice.lower, obj_s, scope) if node.slice.lower is not None else "0u64"
            hi = self._emit_index(node.slice.upper, obj_s, scope) if node.slice.upper is not None else f"{obj_s}.len()"
            if ct == T_STR:
                return f"{obj_s}[{lo}..{hi}]"
            return f"{obj_s}.slice({lo}, {hi})"

        # Tuple index `t[0]`
        if ct.is_tuple and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
            return f"{obj_s}.{node.slice.value}"

        # Map lookup `d[k]`
        if ct.name == "Map":
            k_ty = ct.args[0] if ct.args else T_UNKNOWN
            ks = self._emit_expr(node.slice, scope, expected=k_ty)
            return f"{obj_s}.get({ks})?"

        # Vec index `xs[i]`
        idx_s = self._emit_index(node.slice, obj_s, scope)
        return f"{obj_s}[{idx_s}]"

    def _emit_index(self, idx_node: ast.expr, container_s: str, scope: Scope) -> str:
        if isinstance(idx_node, ast.Constant) and isinstance(idx_node.value, int) and idx_node.value >= 0:
            return f"{idx_node.value}u64"
        idx_ty = self._infer_type(idx_node, scope)
        if idx_ty == T_U64:
            return self._emit_expr(idx_node, scope, expected=T_U64)
        self.used_helpers.add("idx")
        idx_s = self._emit_expr(idx_node, scope, expected=T_I64)
        return f"_vein_idx({idx_s}, {container_s}.len())"

    def _emit_call(self, node: ast.Call, scope: Scope, expected: VeinType) -> str:
        lineno = node.lineno

        # Direct function / builtin / struct constructor calls
        if isinstance(node.func, ast.Name):
            cname = node.func.id

            if cname == "print":
                self.used_helpers.add("print")
                if not node.args:
                    return '_vein_print("")'
                if len(node.args) == 1:
                    at = self._infer_type(node.args[0], scope)
                    a_s = self._emit_expr(node.args[0], scope)
                    if at == T_STR:
                        return f"_vein_print({a_s})"
                    if at.name in self.mod.refinements:
                        base = self.mod.refinements[at.name].base_ty.name
                        cast = "to_i64" if base.startswith("i") else ("to_f64" if base.startswith("f") else "to_u64")
                        return f'_vein_print("${{{a_s}.{cast}()}}")'
                    return f'_vein_print("${{{a_s}}}")'
                parts = []
                for a in node.args:
                    at = self._infer_type(a, scope)
                    a_s = self._emit_expr(a, scope)
                    if at.name in self.mod.refinements:
                        base = self.mod.refinements[at.name].base_ty.name
                        cast = "to_i64" if base.startswith("i") else ("to_f64" if base.startswith("f") else "to_u64")
                        parts.append(f"${{{a_s}.{cast}()}}")
                    else:
                        parts.append(f"${{{a_s}}}")
                return f'_vein_print("{" ".join(parts)}")'

            if cname == "len":
                a_s = self._emit_expr(node.args[0], scope)
                return f"{a_s}.len().to_i64()"

            if cname == "str":
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope)
                if at == T_STR:
                    return a_s
                return f'"${{{a_s}}}"'

            if cname in ("int", "i64"):
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope)
                if at == T_STR:
                    return f"std.num.parse_i64({a_s})?"
                return f"{a_s}.to_i64()"

            if cname in ("float", "f64"):
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope)
                if at == T_STR:
                    return f"std.num.parse_f64({a_s})?"
                return f"{a_s}.to_f64()"

            if cname in ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "f32"):
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, int) and not isinstance(node.args[0].value, bool):
                    return f"{node.args[0].value}{cname}"
                a_s = self._emit_expr(node.args[0], scope)
                return f"{a_s}.to_{cname}()"

            if cname == "abs":
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope, expected=at)
                zero = "0.0" if at.is_float() else "0"
                return f"(if {a_s} < {zero} {{ -({a_s}) }} else {{ {a_s} }})"

            if cname == "min" and len(node.args) == 2:
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope, expected=at)
                b_s = self._emit_expr(node.args[1], scope, expected=at)
                return f"(if {a_s} < {b_s} {{ {a_s} }} else {{ {b_s} }})"

            if cname == "max" and len(node.args) == 2:
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope, expected=at)
                b_s = self._emit_expr(node.args[1], scope, expected=at)
                return f"(if {a_s} > {b_s} {{ {a_s} }} else {{ {b_s} }})"

            if cname == "sum" and len(node.args) == 1:
                at = self._infer_type(node.args[0], scope)
                a_s = self._emit_expr(node.args[0], scope)
                if at.args and at.args[0].is_float():
                    self.used_helpers.add("sum_f64")
                    return f"_vein_sum_f64({a_s})"
                self.used_helpers.add("sum_i64")
                return f"_vein_sum_i64({a_s})"

            if cname == "Some" and len(node.args) == 1:
                inner_exp = expected.args[0] if (expected.name == "Option" and expected.args) else T_UNKNOWN
                a_s = self._emit_owned_arg(node.args[0], scope, expected=inner_exp)
                return f"Option.Some({a_s})"

            if cname == "Ok" and len(node.args) == 1:
                inner_exp = expected.args[0] if (expected.name == "Result" and expected.args) else T_UNKNOWN
                a_s = self._emit_owned_arg(node.args[0], scope, expected=inner_exp)
                return f"Result.Ok({a_s})"

            if cname == "Err" and len(node.args) == 1:
                inner_exp = expected.args[1] if (expected.name == "Result" and len(expected.args) > 1) else T_UNKNOWN
                a_s = self._emit_owned_arg(node.args[0], scope, expected=inner_exp)
                return f"Result.Err({a_s})"

            if cname == "move" and len(node.args) == 1:
                return f"move {self._emit_expr(node.args[0], scope)}"

            if cname == "mut" and len(node.args) == 1:
                return f"mut {self._emit_expr(node.args[0], scope)}"

            if cname == "clone" and len(node.args) == 1:
                return f"{self._emit_expr(node.args[0], scope)}.clone()"

            if cname == "set" and not node.args:
                if expected.name == "Set" and expected.args:
                    return f"Set.new<{expected.args[0].to_blood()}>()"
                raise CompileError("`set()` requires a type annotation like `s: set[int] = set()`", lineno)

            # Struct constructor: `Point(1, 2)` or `Point(x=1, y=2)`
            if cname in self.mod.structs:
                st = self.mod.structs[cname]
                return self._emit_struct_init(cname, st.fields, node.args, node.keywords, scope, lineno)

            # User-defined function call
            if cname in self.mod.functions:
                finfo = self.mod.functions[cname]
                args_s = self._emit_func_args(finfo.params, node.args, node.keywords, scope, lineno)
                call_s = f"{sanitize_ident(cname)}({', '.join(args_s)})"
                if finfo.fails and self._should_propagate():
                    call_s += "?"
                return call_s

            # Fallback external / stdlib call
            args_s = [self._emit_expr(a, scope) for a in node.args]
            return f"{sanitize_ident(cname)}({', '.join(args_s)})"

        # Method / Attribute calls
        if isinstance(node.func, ast.Attribute):
            mname = node.func.attr

            # Enum variant constructor: `Shape.Circle(5)` or `Shape.Circle(r=5)`
            if isinstance(node.func.value, ast.Name) and node.func.value.id in self.mod.enums:
                ename = node.func.value.id
                en = self.mod.enums[ename]
                for v in en.variants:
                    if v.name == mname:
                        if not v.fields:
                            return f"{ename}.{v.name}"
                        return self._emit_struct_init(f"{ename}.{v.name}", v.fields, node.args, node.keywords, scope, lineno)

            # Refinement check: `Month.check(n)`
            if isinstance(node.func.value, ast.Name) and node.func.value.id in self.mod.refinements and mname == "check":
                ref = self.mod.refinements[node.func.value.id]
                arg_s = self._emit_expr(node.args[0], scope, expected=ref.base_ty)
                return f"{ref.name}.check({arg_s})"

            # Service alias calls: `Fs.read_text(...)`, `Env.var(...)`, `Clock.now()`
            if isinstance(node.func.value, ast.Name) and node.func.value.id in ("Fs", "Env", "Stdio", "Clock"):
                svc = resolve_service(node.func.value.id)
                args_s = [self._emit_expr(a, scope) for a in node.args]
                call_s = f"{svc}.{mname}({', '.join(args_s)})"
                if self._should_propagate() and node.func.value.id == "Fs":
                    call_s += "?"
                return call_s

            recv_ty = self._infer_type(node.func.value, scope)
            recv_s = self._emit_expr(node.func.value, scope)

            # Vec methods
            if recv_ty.name == "Vec":
                elem_ty = recv_ty.args[0] if recv_ty.args else T_UNKNOWN
                if mname in ("append", "push") and len(node.args) == 1:
                    arg_s = self._emit_owned_arg(node.args[0], scope, expected=elem_ty)
                    return f"{recv_s}.push({arg_s})"
                if mname == "pop" and not node.args:
                    return f"{recv_s}.pop()?"

            # Map methods
            if recv_ty.name == "Map":
                k_ty = recv_ty.args[0] if len(recv_ty.args) > 0 else T_UNKNOWN
                v_ty = recv_ty.args[1] if len(recv_ty.args) > 1 else T_UNKNOWN
                if mname == "get" and len(node.args) == 2:
                    ks = self._emit_expr(node.args[0], scope, expected=k_ty)
                    ds = self._emit_expr(node.args[1], scope, expected=v_ty)
                    return f"try {{ {recv_s}.get({ks})? }} catch {{ std.NotFound => {ds} }}"
                if mname == "get" and len(node.args) == 1:
                    ks = self._emit_expr(node.args[0], scope, expected=k_ty)
                    return f"{recv_s}.lookup({ks})"

            # Set methods
            if recv_ty.name == "Set":
                elem_ty = recv_ty.args[0] if recv_ty.args else T_UNKNOWN
                if mname in ("add", "insert") and len(node.args) == 1:
                    arg_s = self._emit_owned_arg(node.args[0], scope, expected=elem_ty)
                    return f"{recv_s}.insert({arg_s})"

            # str methods
            if recv_ty == T_STR:
                if mname == "strip" and not node.args:
                    return f"{recv_s}.trim()"
                if mname == "startswith" and len(node.args) == 1:
                    return f"{recv_s}.starts_with({self._emit_expr(node.args[0], scope, expected=T_STR)})"
                if mname == "endswith" and len(node.args) == 1:
                    return f"{recv_s}.ends_with({self._emit_expr(node.args[0], scope, expected=T_STR)})"
                if mname == "join" and len(node.args) == 1:
                    return f"std.text.join({self._emit_expr(node.args[0], scope)}, {recv_s})"

            # User-defined struct/enum methods
            owner_def = self.mod.structs.get(recv_ty.name) or self.mod.enums.get(recv_ty.name)
            if owner_def and mname in owner_def.methods:
                minfo = owner_def.methods[mname]
                # Skip `self` parameter when binding call args
                call_params = minfo.params[1:] if (minfo.params and minfo.params[0].name == "self") else minfo.params
                args_s = self._emit_func_args(call_params, node.args, node.keywords, scope, lineno)
                call_s = f"{recv_s}.{sanitize_ident(mname)}({', '.join(args_s)})"
                if minfo.fails and self._should_propagate():
                    call_s += "?"
                return call_s

            # Generic method fallback
            args_s = [self._emit_expr(a, scope) for a in node.args]
            return f"{recv_s}.{sanitize_ident(mname)}({', '.join(args_s)})"

        raise CompileError("Unsupported call target", lineno)

    def _emit_struct_init(
        self,
        type_name: str,
        fields: list,
        pos_args: list[ast.expr],
        kw_args: list[ast.keyword],
        scope: Scope,
        lineno: int,
    ) -> str:
        if not fields:
            return f"{type_name} {{}}"
        provided: dict[str, ast.expr] = {}
        for i, arg in enumerate(pos_args):
            if i >= len(fields):
                raise CompileError(f"Too many positional arguments for `{type_name}`", lineno)
            provided[fields[i].name] = arg
        for kw in kw_args:
            if kw.arg is None:
                raise CompileError("Keyword unpacking `**kwargs` is not supported", lineno)
            provided[kw.arg] = kw.value

        parts: list[str] = []
        for f in fields:
            if f.name in provided:
                val_s = self._emit_owned_arg(provided[f.name], scope, expected=f.ty)
                parts.append(f"{sanitize_ident(f.name)}: {val_s}")
            elif f.default is not None:
                continue  # Blood fills struct field default
            else:
                raise CompileError(f"Missing required field `{f.name}` in `{type_name}`", lineno)
        return f"{type_name} {{ {', '.join(parts)} }}"

    def _emit_func_args(
        self,
        params: list[ParamInfo],
        pos_args: list[ast.expr],
        kw_args: list[ast.keyword],
        scope: Scope,
        lineno: int,
    ) -> list[str]:
        bound: dict[str, ast.expr] = {}
        for i, arg in enumerate(pos_args):
            if i >= len(params):
                raise CompileError("Too many positional arguments", lineno)
            bound[params[i].name] = arg
        for kw in kw_args:
            if kw.arg is None:
                raise CompileError("Keyword unpacking `**kwargs` is not supported", lineno)
            bound[kw.arg] = kw.value

        out: list[str] = []
        for p in params:
            if p.name not in bound:
                if p.default is not None:
                    continue
                raise CompileError(f"Missing required argument `{p.name}`", lineno)
            arg_node = bound[p.name]
            if p.mode == "mut":
                out.append(f"mut {self._emit_expr(arg_node, scope, expected=p.ty)}")
            elif p.mode == "move":
                out.append(f"move {self._emit_owned_arg(arg_node, scope, expected=p.ty)}")
            else:
                out.append(self._emit_expr(arg_node, scope, expected=p.ty))
        return out

    def _emit_owned_arg(self, node: ast.expr, scope: Scope, expected: VeinType = T_UNKNOWN) -> str:
        """Emit an expression for an owning sink (Vec.push, Map.insert, struct field).

        If the expression is a local variable of a non-Copy type, clone it so Python-style
        reuse of the local variable never triggers Blood's `use_after_move`.
        """
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "move":
            return f"move {self._emit_expr(node.args[0], scope, expected=expected)}"
        ty = self._infer_type(node, scope)
        if ty.is_unknown():
            ty = expected
        expr_s = self._emit_expr(node, scope, expected=expected)
        is_local = isinstance(node, (ast.Name, ast.Attribute, ast.Subscript))
        return self._ensure_owned_str(expr_s, ty, is_local_var=is_local)

    def _ensure_owned_str(self, expr_s: str, ty: VeinType, is_local_var: bool) -> str:
        if not is_local_var:
            return expr_s
        if ty.is_unknown() or ty.is_copy(self.mod.copy_types):
            return expr_s
        if expr_s.startswith("move "):
            return expr_s
        return f"{expr_s}.clone()"

    def _should_propagate(self) -> bool:
        if self.in_try:
            return True
        if self.current_fn is not None:
            if self.current_fn.is_test or bool(self.current_fn.fails):
                return True
        return False

    def _binop_symbol(self, op: ast.operator, lineno: int) -> str:
        mapping = {
            ast.Add: "+",
            ast.Sub: "-",
            ast.Mult: "*",
            ast.Div: "/",
            ast.Mod: "%",
            ast.BitAnd: "&",
            ast.BitOr: "|",
            ast.BitXor: "^",
            ast.LShift: "<<",
            ast.RShift: ">>",
        }
        sym = mapping.get(type(op))
        if sym is None:
            raise CompileError(f"Unsupported binary operator `{type(op).__name__}`", lineno)
        return sym

    def _cmpop_symbol(self, op: ast.cmpop, lineno: int) -> str:
        mapping = {
            ast.Eq: "==",
            ast.NotEq: "!=",
            ast.Lt: "<",
            ast.LtE: "<=",
            ast.Gt: ">",
            ast.GtE: ">=",
        }
        sym = mapping.get(type(op))
        if sym is None:
            raise CompileError(f"Unsupported comparison operator `{type(op).__name__}`", lineno)
        return sym


def compile_source(source: str, filename: str = "<string>") -> CompileResult:
    """Compile Vein (Python 3 syntax) source code to Blood 0.0.19."""
    mod = analyze_module(source, filename=filename)
    return BloodCodegen(mod).generate()
