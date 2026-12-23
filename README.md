<div align="center">

<img src="docs/assets/vein.svg" alt="Vein" width="300">

**Python 3 syntax, compiled straight to [Blood](https://blood-lang.org).**

[Get started](#get-started) · [Examples](#examples) · [Language mapping](#language-mapping) · [CLI](#cli) · [Limits](#limits)

</div>

> [!WARNING]
> **Vein is early pre-alpha — just like [Blood](https://blood-lang.org) — and will change a lot, with no backward compatibility before 1.0.**
> Vein targets Blood `0.0.19` and inherits Blood's pre-alpha caveats and compiler/ownership gaps. **Do not use it in production.**

Vein is a high-level programming language with Python 3 syntax that lowers to idiomatic [Blood](https://github.com/anomalyco/blood) source code and compiles to native machine code through the `blood` toolchain.

- **Real Python 3 syntax.** Indentation, `def`, `class`, `match`/`case`, f-strings, list/dict/set comprehensions, negative indexing, and type annotations — parsed with Python 3's own grammar.
- **Native Blood output.** `vein emit` generates readable `.blood` code; `vein run` and `vein build` compile to native binaries with no Python runtime and no garbage collector.
- **Ownership without lifetime noise.** `mut[T]`, `move[T]`, and `view[T]` map directly onto Blood's borrow checker. Mutable `self` receivers and `@derive(Copy)` structs are inferred automatically.
- **Typed effects and errors.** `@needs`, `@fails`, `raise`, `try`/`except`, and `with provide(...)` lower to Blood's effect system, with `std.sys.Stdio` propagated automatically whenever a function calls `print`.
- **Refinement types and contracts.** `Refined[T, lambda self: ...]`, `@requires`, and `@ensures` compile to Blood `where` types and checked contracts.
- **Native tests and REPL.** `@test` functions run via `blood test`, and `vein repl` compiles and evaluates snippets interactively.

## Get started

Install [Blood](https://github.com/anomalyco/blood#get-started) (`0.0.19+`), then install Vein:

```sh
git clone https://github.com/bhavnicksm/vein && cd vein
pip install -e .

vein run examples/showcase.vein
vein test examples/fibonacci.vein
vein emit examples/wordcount.vein
```

| Requirement | Version |
|---|---|
| Python | 3.10+ |
| Blood | 0.0.19+ (`blood` on `PATH`) |
| Native linker/CC | Clang 16+ & `lld` on Linux, or Xcode Command Line Tools on macOS (required by `blood`) |

## Examples

### Structs, enums, and pattern matching

```python
@derive(Copy, Eq)
class Point:
    x: int
    y: int = 0

    def translate(self, dx: int, dy: int):
        self.x += dx
        self.y += dy


@derive(Copy)
class Shape(Enum):
    Dot = None
    def Circle(r: int): ...
    def Rect(w: int, h: int): ...

    def area(self) -> int:
        match self:
            case Shape.Dot:
                return 0
            case Shape.Circle(r=r):
                return 3 * r * r
            case Shape.Rect(w=w, h=h):
                return w * h
```

### Typed errors, contracts, and refinement types

```python
Month = Refined[u8, lambda self: 1 <= self <= 12]


class DivZero(Error):
    pass


@fails(DivZero)
@requires(a >= 0)
def safe_div(a: int, b: int) -> int:
    if b == 0:
        raise DivZero()
    return a // b


res = 0
try:
    res = safe_div(10, 0)
except DivZero:
    res = -1
print(f"res={res} valid={Month.check(u8(12)).is_some()}")
```

### Ownership and native tests

```python
def append_fibs(out: mut[list[int]], count: int):
    a = 0
    b = 1
    for _ in range(count):
        out.append(a)
        nxt = a + b
        a = b
        b = nxt


@test("fibonacci")
def test_fib():
    seq: list[int] = []
    append_fibs(seq, 7)
    assert len(seq) == 7
    assert seq[-1] == 8
```

Run with `vein test examples/fibonacci.vein` to execute directly on `blood test`.

## Language mapping

| Vein (Python 3 syntax) | Blood (`0.0.19`) |
|---|---|
| `int`, `float`, `bool`, `str` | `i64`, `f64`, `bool`, `str` |
| `u8..u64`, `i8..i64`, `f32`, `f64` | `u8..u64`, `i8..i64`, `f32`, `f64` |
| `list[T]`, `dict[K, V]`, `set[T]` | `Vec<T>`, `Map<K, V>`, `Set<T>` |
| `Optional[T]` / `T \| None` | `Option<T>` |
| `mut[T]`, `move[T]`, `view[T]` | `mut x: T`, `move x: T`, `view T` |
| `class Point:` | `struct Point { ... }` + `fn Point.method(...)` |
| `class Shape(Enum):` | `enum Shape { ... }` |
| `class MyErr(Error):` | `struct MyErr { ... }` |
| `Month = Refined[u8, lambda self: ...]` | `type Month = u8 where ...` |
| `@needs(Fs)` / `@fails(IoError)` | `needs { std.sys.Fs }` / `fails { std.sys.IoError }` |
| `@requires(cond)` / `@ensures(lambda r: ...)` | `requires cond` / `ensures { r => ... }` |
| `with provide(Host):` / `with defer(f()):` | `provide { std.sys.Host } { ... }` / `defer f()` |
| `raise E(...)` / `try: ... except E:` | `fail E { ... }` / `try { ... } catch { E { .. } => ... }` |
| `@test("name")` | `test "name" { ... }` |

## CLI

```sh
vein run <file.vein> [--release] [--emit-blood] [-- ARGS...]
vein emit <file.vein> [-o out.blood]
vein check <file.vein>
vein test <file.vein> [--engine native|vm] [--show-output]
vein build <file.vein> -o <binary> [--release]
vein repl
```

Compiler errors from `blood` are mapped back to the originating `.vein` source line.

## Repository

| Directory | Contents |
|---|---|
| [`vein/`](vein/) | Type system, analyzer, Blood codegen, toolchain runner, REPL, CLI |
| [`examples/`](examples/) | Runnable `.vein` programs ([`showcase.vein`](examples/showcase.vein), [`fibonacci.vein`](examples/fibonacci.vein), [`wordcount.vein`](examples/wordcount.vein)) |
| [`tests/`](tests/) | End-to-end tests compiled and executed through `blood 0.0.19` |

Run the test suite:

```sh
python3 -m unittest discover -s tests -v
```

## Limits

- Single-file programs only; multi-file module imports are not implemented yet.
- Classes map to Blood structs/enums; Python class inheritance and dynamic dispatch are not supported.
- First-class lambdas/closures, generators (`yield`), and `async`/`await` are not implemented yet.
- Empty dicts (`{}`) and empty sets (`set()`) require a type annotation (e.g. `d: dict[str, int] = {}`).

## License

Vein is [MIT licensed](LICENSE).
