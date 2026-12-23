"""Type system representations for Vein -> Blood lowering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


PRIMITIVE_MAP: dict[str, str] = {
    "int": "i64",
    "i8": "i8",
    "i16": "i16",
    "i32": "i32",
    "i64": "i64",
    "u8": "u8",
    "u16": "u16",
    "u32": "u32",
    "u64": "u64",
    "float": "f64",
    "f32": "f32",
    "f64": "f64",
    "bool": "bool",
    "str": "str",
    "None": "()",
    "unit": "()",
    "Bytes": "std.bytes.Bytes",
}

COPY_PRIMITIVES: set[str] = {
    "i8", "i16", "i32", "i64",
    "u8", "u16", "u32", "u64",
    "f32", "f64",
    "bool", "()",
}

INT_TYPES: set[str] = {"i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64"}
SIGNED_INT_TYPES: set[str] = {"i8", "i16", "i32", "i64"}
UNSIGNED_INT_TYPES: set[str] = {"u8", "u16", "u32", "u64"}
FLOAT_TYPES: set[str] = {"f32", "f64"}

SERVICE_ALIASES: dict[str, str] = {
    "Host": "std.sys.Host",
    "Fs": "std.sys.Fs",
    "Env": "std.sys.Env",
    "Stdio": "std.sys.Stdio",
    "Clock": "std.sys.Clock",
    "MemFs": "std.sys.MemFs",
    "Arena": "std.mem.Arena",
    "Libc": "std.os.Libc",
}

ERROR_ALIASES: dict[str, str] = {
    "IoError": "std.sys.IoError",
    "Malformed": "std.Malformed",
    "NotFound": "std.NotFound",
    "Overflow": "std.Overflow",
    "Errno": "std.os.Errno",
    "JsonBad": "std.json.Bad",
}

DERIVE_ALIASES: dict[str, str] = {
    "Copy": "Copy",
    "Eq": "Eq",
    "Ord": "Ord",
    "Hash": "Hash",
    "Show": "std.Show",
    "Json": "std.Json",
    "Pack": "bind.Pack",
}

# Blood reserved keywords that cannot be used as bare identifiers
BLOOD_KEYWORDS: set[str] = {
    "fn", "let", "mut", "move", "view", "struct", "enum", "type", "trait",
    "impl", "pub", "priv", "match", "if", "else", "for", "in", "while",
    "loop", "break", "continue", "return", "true", "false", "needs", "fails",
    "fail", "try", "catch", "provide", "service", "layer", "bundle", "defer",
    "errdefer", "assert", "test", "where", "self", "requires", "ensures",
    "linear", "region", "recur", "namespace", "is", "extern", "fork",
}


def sanitize_ident(name: str) -> str:
    """Escape Blood reserved keywords with r# unless it's a Vein-internal name."""
    if name == "self":
        return "_self"
    if name in BLOOD_KEYWORDS:
        return f"r#{name}"
    return name


def resolve_service(name: str) -> str:
    return SERVICE_ALIASES.get(name, name)


def resolve_error(name: str) -> str:
    return ERROR_ALIASES.get(name, name)


def resolve_derive(name: str) -> str:
    return DERIVE_ALIASES.get(name, name)


@dataclass(frozen=True)
class VeinType:
    """Represents a resolved type in Vein/Blood."""
    name: str
    args: tuple[VeinType, ...] = ()
    is_view: bool = False
    is_tuple: bool = False
    is_slice: bool = False

    def to_blood(self) -> str:
        if self.is_tuple:
            if not self.args:
                return "()"
            inner = ", ".join(a.to_blood() for a in self.args)
            return f"({inner})"
        if self.is_slice:
            inner = self.args[0].to_blood() if self.args else "u8"
            return f"[{inner}]"
        base = self.name
        if self.args:
            inner = ", ".join(a.to_blood() for a in self.args)
            rendered = f"{base}<{inner}>"
        else:
            rendered = base
        if self.is_view:
            return f"view {rendered}"
        return rendered

    def is_copy(self, copy_types: set[str]) -> bool:
        if self.is_view:
            return True
        if self.is_tuple:
            return all(a.is_copy(copy_types) for a in self.args)
        if self.is_slice:
            return False
        if self.name in COPY_PRIMITIVES:
            return True
        if self.name == "Option" and self.args:
            return self.args[0].is_copy(copy_types)
        return self.name in copy_types

    def is_int(self) -> bool:
        return self.name in INT_TYPES and not self.args

    def is_float(self) -> bool:
        return self.name in FLOAT_TYPES and not self.args

    def is_numeric(self) -> bool:
        return self.is_int() or self.is_float()

    def is_unit(self) -> bool:
        return self.name == "()" and not self.args

    def is_unknown(self) -> bool:
        return self.name == "unknown"


T_UNKNOWN = VeinType("unknown")
T_UNIT = VeinType("()")
T_I64 = VeinType("i64")
T_U64 = VeinType("u64")
T_U8 = VeinType("u8")
T_F64 = VeinType("f64")
T_BOOL = VeinType("bool")
T_STR = VeinType("str")


def t_vec(elem: VeinType) -> VeinType:
    return VeinType("Vec", (elem,))


def t_map(k: VeinType, v: VeinType) -> VeinType:
    return VeinType("Map", (k, v))


def t_set(elem: VeinType) -> VeinType:
    return VeinType("Set", (elem,))


def t_option(inner: VeinType) -> VeinType:
    return VeinType("Option", (inner,))


def t_tuple(*elems: VeinType) -> VeinType:
    return VeinType("tuple", tuple(elems), is_tuple=True)


@dataclass
class ParamInfo:
    name: str
    ty: VeinType
    mode: str = "borrow"  # "borrow" | "mut" | "move"
    default: Optional[object] = None  # ast.expr


@dataclass
class StructField:
    name: str
    ty: VeinType
    default: Optional[object] = None  # ast.expr
    is_pub: bool = True


@dataclass
class StructInfo:
    name: str
    fields: list[StructField] = field(default_factory=list)
    derives: list[str] = field(default_factory=list)
    is_error: bool = False
    is_pub: bool = True
    methods: dict[str, FuncInfo] = field(default_factory=dict)
    lineno: int = 0


@dataclass
class EnumVariant:
    name: str
    fields: list[StructField] = field(default_factory=list)  # empty => unit variant


@dataclass
class EnumInfo:
    name: str
    variants: list[EnumVariant] = field(default_factory=list)
    derives: list[str] = field(default_factory=list)
    is_pub: bool = True
    methods: dict[str, FuncInfo] = field(default_factory=dict)
    lineno: int = 0


@dataclass
class RefinementInfo:
    name: str
    base_ty: VeinType
    predicate: object  # ast.expr
    is_pub: bool = True
    lineno: int = 0


@dataclass
class FuncInfo:
    name: str
    params: list[ParamInfo] = field(default_factory=list)
    ret_ty: VeinType = T_UNIT
    needs: list[str] = field(default_factory=list)
    fails: list[str] = field(default_factory=list)
    requires: list[object] = field(default_factory=list)
    ensures: list[tuple[str, object]] = field(default_factory=list)
    is_pub: bool = True
    is_test: bool = False
    test_name: str = ""
    owner_type: Optional[str] = None
    self_mut: bool = False
    lineno: int = 0
