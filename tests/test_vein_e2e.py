"""End-to-end tests compiling and executing Vein programs via Blood 0.0.19."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from vein.analyzer import CompileError
from vein.codegen import compile_source
from vein.repl import VeinRepl
from vein.runner import (
    build_vein_source,
    check_vein_source,
    run_vein_source,
    test_vein_source,
)


class VeinEndToEndTests(unittest.TestCase):
    def assert_runs_with(self, source: str, expected_stdout: str) -> None:
        res = run_vein_source(source, filename="test.vein")
        self.assertEqual(
            res.returncode,
            0,
            f"Blood run failed:\nSTDERR:\n{res.stderr}\nEMITTED BLOOD:\n{res.blood_code}",
        )
        self.assertEqual(res.stdout, expected_stdout)

    def test_arithmetic_and_python_operators(self) -> None:
        src = """
a = -7 // 2
b = -7 % 2
c = 2 ** 10
d = 10 if c > 500 else 0
e = 1 <= 5 <= 10
print(f"a={a} b={b} c={c} d={d} e={e}")
"""
        self.assert_runs_with(src, "a=-4 b=1 c=1024 d=10 e=true\n")

    def test_strings_and_fstrings(self) -> None:
        src = """
s = "  hello world  ".strip()
parts = s.split(" ")
joined = "-".join(parts)
greeting = "hi " + joined
cost = "$5"
print(f"{greeting} start={s.startswith('hel')} end={s.endswith('ld')} slice={s[0:5]} cost={cost}")
"""
        self.assert_runs_with(src, "hi hello-world start=true end=true slice=hello cost=$5\n")

    def test_lists_dicts_sets_and_comprehensions(self) -> None:
        src = """
nums = [1, 2, 3, 4, 5]
nums.append(6)
squares = [x * x for x in nums if x % 2 == 0]
sub = nums[1:4]
d = {f"k{i}": i * 10 for i in range(1, 4)}
s = {x % 3 for x in range(10)}
print(f"last={nums[-1]} sq={sum(squares)} sub={len(sub)} k2={d.get('k2', 0)} set={len(s)} has2={2 in s}")
"""
        self.assert_runs_with(src, "last=6 sq=56 sub=3 k2=20 set=3 has2=true\n")

    def test_control_flow_and_loops(self) -> None:
        src = """
total = 0
for i in range(10, 0, -2):
    if i == 6:
        continue
    if i == 2:
        break
    total += i

items = ["a", "b", "c"]
out = ""
for idx, val in enumerate(items):
    out += f"{idx}:{val},"
print(f"total={total} out={out}")
"""
        self.assert_runs_with(src, "total=22 out=0:a,1:b,2:c,\n")

    def test_structs_methods_and_ownership(self) -> None:
        src = """
@derive(Copy, Eq)
class Counter:
    val: int = 0

    def inc(self, n: int):
        self.val += n

    def get(self) -> int:
        return self.val

def bump_twice(c: mut[Counter], step: int):
    c.inc(step)
    c.inc(step)

c = Counter()
bump_twice(c, 5)
print(f"val={c.get()}")
"""
        self.assert_runs_with(src, "val=10\n")

    def test_enums_and_match_case(self) -> None:
        src = """
@derive(Copy)
class Expr(Enum):
    Zero = None
    def Lit(n: int): ...
    def Pair(a: int, b: int): ...

def eval_expr(e: Expr) -> int:
    match e:
        case Expr.Zero:
            return 0
        case Expr.Lit(n=n) if n < 0:
            return -n
        case Expr.Lit(n=n):
            return n
        case Expr.Pair(a=a, b=b):
            return a + b

print(eval_expr(Expr.Zero), eval_expr(Expr.Lit(-7)), eval_expr(Expr.Pair(3, 4)))
"""
        self.assert_runs_with(src, "0 7 7\n")

    def test_typed_errors_and_try_except(self) -> None:
        src = """
class RangeErr(Error):
    code: int

@fails(RangeErr)
def check_pos(x: int) -> int:
    if x < 0:
        raise RangeErr(code=400)
    return x * 2

out = 0
try:
    out = check_pos(-3)
except RangeErr as e:
    out = e.code
print(f"out={out}")
"""
        self.assert_runs_with(src, "out=400\n")

    def test_refinement_types_and_contracts(self) -> None:
        src = """
Pct = Refined[u8, lambda self: self <= 100]

@requires(n >= 0)
@ensures(lambda r: r >= 0)
def double_pos(n: int) -> int:
    return n * 2

ok_v = Pct.check(u8(50))
bad_v = Pct.check(u8(150))
print(f"d={double_pos(21)} ok={ok_v.is_some()} bad={bad_v.is_none()}")
"""
        self.assert_runs_with(src, "d=42 ok=true bad=true\n")

    def test_effect_propagation_for_print(self) -> None:
        src = """
def log_value(label: str, n: int):
    print(f"{label}={n}")

def wrapper(n: int):
    log_value("wrapped", n + 1)

wrapper(41)
"""
        self.assert_runs_with(src, "wrapped=42\n")

    def test_blood_test_runner(self) -> None:
        src = """
def add(a: int, b: int) -> int:
    return a + b

@test("addition works")
def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0
"""
        res = test_vein_source(src, filename="math_test.vein")
        self.assertEqual(res.returncode, 0, res.stderr + "\n" + res.blood_code)
        self.assertIn("passed=1", res.stdout)

    def test_blood_check_and_native_build(self) -> None:
        src = """
def greet(name: str) -> str:
    return f"hello {name}"

print(greet("blood"))
"""
        chk = check_vein_source(src, filename="greet.vein")
        self.assertEqual(chk.returncode, 0, chk.stderr)

        with tempfile.TemporaryDirectory() as tmpdir:
            bin_path = str(Path(tmpdir) / "greet_bin")
            bld = build_vein_source(src, output_path=bin_path, filename="greet.vein")
            self.assertEqual(bld.returncode, 0, bld.stderr)
            self.assertTrue(os.path.exists(bin_path))
            proc = subprocess.run([bin_path], capture_output=True, text=True, check=True)
            self.assertEqual(proc.stdout, "hello blood\n")

    def test_repl_session(self) -> None:
        repl = VeinRepl()
        ok, out = repl.eval_snippet("def sq(n: int) -> int:\n    return n * n")
        self.assertTrue(ok, out)
        ok, out = repl.eval_snippet("x = 7")
        self.assertTrue(ok, out)
        ok, out = repl.eval_snippet("sq(x)")
        self.assertTrue(ok, out)
        self.assertEqual(out.strip(), "49")

    def test_examples_run_cleanly(self) -> None:
        examples_dir = Path(__file__).resolve().parent.parent / "examples"
        for name, expected_sub in [
            ("basics.vein", "gcd(48, 18) = 6"),
            ("showcase.vein", "valid_month=12"),
            ("fibonacci.vein", "fib(9)=34 sum=88"),
            ("wordcount.vein", "unique=6 blood=2 runs=2 vein=1"),
        ]:
            src = (examples_dir / name).read_text(encoding="utf-8")
            res = run_vein_source(src, filename=name)
            self.assertEqual(res.returncode, 0, f"{name} failed:\n{res.stderr}\n{res.blood_code}")
            self.assertIn(expected_sub, res.stdout)

    def test_syntax_error_reports_line(self) -> None:
        with self.assertRaises(CompileError) as ctx:
            compile_source("def broken(:\n    pass\n", filename="bad.vein")
        self.assertEqual(ctx.exception.lineno, 1)


if __name__ == "__main__":
    unittest.main()
