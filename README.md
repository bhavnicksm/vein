<div align="center">

<img src="docs/assets/vein.svg" alt="Vein" width="212">

**Python 3 syntax, compiled straight to Blood.**

[Get started](#get-started) · [Examples](#examples) · [Mapping](#language-mapping) · [CLI](#cli)

</div>

> [!WARNING]
> **Vein is early pre-alpha, like Blood, and will change without backward compatibility before 1.0.**
> Targets Blood 0.0.19 and inherits its ownership gaps. **Do not use it in production.**

Vein is a high-level language with Python 3 syntax. It lowers to [Blood](https://github.com/anomalyco/blood) and compiles to native code.

- **Real Python 3 syntax.** Indentation, classes, pattern matching, f-strings, comprehensions, and type annotations, parsed with Python's own grammar.
- **Native Blood output.** `vein emit` prints readable Blood code, and `vein build` compiles standalone native binaries with no Python runtime and no GC.
- **Compile-time ownership.** Mutable borrows, moves, and views map directly onto Blood's ownership checker with no lifetime parameters.
- **Typed effects and errors.** Functions declare the services they need and the errors they can raise, so tests can swap them cleanly.
- **Refinement types and contracts.** Predicates, preconditions, and postconditions compile to Blood checked contracts and `where` types.
- **Native tests and REPL.** Built-in tests run through `blood test`, and `vein repl` compiles and evaluates snippets interactively.

## Get started

Install [Blood](https://github.com/anomalyco/blood#get-started) (`0.0.19+`), then install Vein:

```sh
git clone https://github.com/bhavnicksm/vein && cd vein
pip install -e .

vein run examples/basics.vein
vein test examples/fibonacci.vein
vein emit examples/wordcount.vein
```

| Requirement | Version |
|---|---|
| Python | 3.10+ |
| Blood | 0.0.19+ (`blood` on `PATH`) |
| Native linker/CC | Clang 16+ & `lld` on Linux, or Xcode Command Line Tools on macOS (required by `blood`) |

## Examples

### Basics: functions, `if`/`elif`/`else`, `for`, and `while`

```python
def fizzbuzz(n: int):
    for i in range(1, n + 1):
        if i % 15 == 0:
            print("fizzbuzz")
        elif i % 3 == 0:
            print("fizz")
        elif i % 5 == 0:
            print("buzz")
        else:
            print(i)


def gcd(a: int, b: int) -> int:
    x = a
    y = b
    while y != 0:
        tmp = x % y
        x = y
        y = tmp
    return x


fizzbuzz(15)
print(f"gcd(48, 18) = {gcd(48, 18)}")
```

### Lists, dicts, and comprehensions

```python
nums = [3, 7, 2, 9, 4, 10]
evens = [x * x for x in nums if x % 2 == 0]

total = 0
for i, val in enumerate(evens):
    total += val
    print(f"even[{i}] = {val}")

counts: dict[str, int] = {}
for word in "blood runs fast and vein runs on blood".split(" "):
    counts[word] = counts.get(word, 0) + 1

if counts.get("blood", 0) > 1:
    print(f"unique={len(counts)} blood={counts.get('blood', 0)} total={total}")
```

### Classes, errors, and native tests

```python
class Point:
    x: int
    y: int = 0

    def move_by(self, dx: int, dy: int):
        self.x += dx
        self.y += dy


class DivZero(Error):
    pass


@fails(DivZero)
def safe_div(a: int, b: int) -> int:
    if b == 0:
        raise DivZero()
    return a // b


@test("point and errors")
def test_basics():
    p = Point(3, 4)
    p.move_by(1, 2)
    assert p.x == 4 and p.y == 6

    res = 0
    try:
        res = safe_div(10, 0)
    except DivZero:
        res = -1
    assert res == -1
```

Run with `vein run examples/basics.vein` or `vein test examples/fibonacci.vein` to execute directly on `blood`.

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
| [`examples/`](examples/) | Runnable `.vein` programs ([`basics.vein`](examples/basics.vein), [`fibonacci.vein`](examples/fibonacci.vein), [`wordcount.vein`](examples/wordcount.vein), [`showcase.vein`](examples/showcase.vein)) |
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
