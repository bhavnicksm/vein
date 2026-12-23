"""Interactive REPL for Vein (compiles & executes via Blood)."""

from __future__ import annotations

import ast
import sys

from .analyzer import CompileError
from .codegen import compile_source
from .runner import run_vein_source


class VeinRepl:
    def __init__(self) -> None:
        self.decls: list[str] = []
        self.stmts: list[str] = []

    def _assemble(self, extra_stmt: str = "") -> str:
        parts: list[str] = []
        parts.extend(self.decls)
        parts.extend(self.stmts)
        if extra_stmt:
            parts.append(extra_stmt)
        return "\n".join(parts) + "\n"

    def eval_snippet(self, snippet: str) -> tuple[bool, str]:
        """Evaluate a snippet in the REPL session. Returns (ok, output_or_error)."""
        stripped = snippet.strip()
        if not stripped:
            return True, ""

        try:
            tree = ast.parse(stripped)
        except SyntaxError as e:
            return False, f"SyntaxError: {e.msg}"

        if not tree.body:
            return True, ""

        first = tree.body[0]
        is_decl = isinstance(first, (ast.FunctionDef, ast.ClassDef))
        is_bare_expr = len(tree.body) == 1 and isinstance(first, ast.Expr) and not (
            isinstance(first.value, ast.Call)
            and isinstance(first.value.func, ast.Name)
            and first.value.func.id == "print"
        )

        # Compute baseline stdout length from prior statements so we only display new output
        baseline_len = 0
        if self.stmts:
            base_res = run_vein_source(self._assemble(), filename="<repl>")
            if base_res.returncode == 0:
                baseline_len = len(base_res.stdout)

        if is_decl:
            self.decls.append(stripped)
            try:
                test_src = self._assemble()
                # Check compilation by running an empty main if no stmts yet
                if not self.stmts:
                    test_src += "\npass\n"
                res = run_vein_source(test_src, filename="<repl>")
            except CompileError as e:
                self.decls.pop()
                return False, f"CompileError: {e}"
            if res.returncode != 0:
                self.decls.pop()
                return False, res.stderr.strip() or "Blood compilation failed"
            return True, ""

        if is_bare_expr:
            probe = f"print({stripped})"
            try:
                res = run_vein_source(self._assemble(probe), filename="<repl>")
            except CompileError as e:
                return False, f"CompileError: {e}"
            if res.returncode != 0:
                return False, res.stderr.strip() or "Blood execution failed"
            return True, res.stdout[baseline_len:]

        self.stmts.append(stripped)
        try:
            res = run_vein_source(self._assemble(), filename="<repl>")
        except CompileError as e:
            self.stmts.pop()
            return False, f"CompileError: {e}"
        if res.returncode != 0:
            self.stmts.pop()
            return False, res.stderr.strip() or "Blood execution failed"
        return True, res.stdout[baseline_len:]

    def show_blood(self) -> str:
        src = self._assemble()
        if not src.strip():
            return "// (empty session)"
        return compile_source(src, filename="<repl>").blood_code


def start_repl() -> int:
    repl = VeinRepl()
    print("Vein 0.1.0 REPL (targeting Blood 0.0.19)")
    print("Commands: :blood (show emitted Blood), :reset, :quit")

    buf: list[str] = []
    while True:
        prompt = "... " if buf else "vein> "
        try:
            line = input(prompt)
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            buf.clear()
            continue

        if not buf and line.strip().startswith(":"):
            cmd = line.strip()
            if cmd in (":q", ":quit", ":exit"):
                break
            if cmd == ":reset":
                repl = VeinRepl()
                print("Session reset.")
                continue
            if cmd == ":blood":
                try:
                    print(repl.show_blood())
                except CompileError as e:
                    print(f"CompileError: {e}")
                continue
            print(f"Unknown command: {cmd}")
            continue

        # Multi-line block handling (lines ending with `:` or indented)
        if buf:
            if line.strip() == "":
                snippet = "\n".join(buf)
                buf.clear()
            else:
                buf.append(line)
                continue
        else:
            if line.rstrip().endswith(":"):
                buf.append(line)
                continue
            snippet = line

        ok, out = repl.eval_snippet(snippet)
        if out:
            stream = sys.stdout if ok else sys.stderr
            print(out, end="" if out.endswith("\n") else "\n", file=stream)
    return 0
