"""Command-line interface for the Vein language."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .analyzer import CompileError
from .codegen import compile_source
from .repl import start_repl
from .runner import (
    build_vein_source,
    check_vein_source,
    run_vein_source,
    test_vein_source,
)


def _read_source(path: str) -> str:
    p = Path(path)
    if not p.exists():
        print(f"vein: file not found: {path}", file=sys.stderr)
        sys.exit(2)
    return p.read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vein",
        description="Vein: Python 3-syntax high-level language targeting Blood.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Compile and run a .vein file via Blood")
    p_run.add_argument("file", help="Path to .vein source file")
    p_run.add_argument("--release", action="store_true", help="Run with Blood release optimizations")
    p_run.add_argument("--emit-blood", action="store_true", help="Print generated Blood code before running")
    p_run.add_argument("args", nargs=argparse.REMAINDER, help="Arguments passed to the program")

    p_emit = sub.add_parser("emit", help="Transpile a .vein file to Blood source code")
    p_emit.add_argument("file", help="Path to .vein source file")
    p_emit.add_argument("-o", "--output", help="Write Blood code to file instead of stdout")

    p_check = sub.add_parser("check", help="Type-check a .vein file via `blood check`")
    p_check.add_argument("file", help="Path to .vein source file")

    p_test = sub.add_parser("test", help="Run @test functions via `blood test`")
    p_test.add_argument("file", help="Path to .vein source file")
    p_test.add_argument("--engine", choices=["native", "vm"], default=None, help="Blood test engine")
    p_test.add_argument("--show-output", action="store_true", help="Show test stdout")

    p_build = sub.add_parser("build", help="Compile a .vein file to a native binary via `blood build`")
    p_build.add_argument("file", help="Path to .vein source file")
    p_build.add_argument("-o", "--output", required=True, help="Output binary path")
    p_build.add_argument("--release", action="store_true", help="Build with optimizations")

    sub.add_parser("repl", help="Start interactive Vein REPL")

    ns = parser.parse_args(argv)

    if ns.command == "repl":
        return start_repl()

    source = _read_source(ns.file)

    try:
        if ns.command == "emit":
            res = compile_source(source, filename=ns.file)
            if ns.output:
                Path(ns.output).write_text(res.blood_code, encoding="utf-8")
            else:
                sys.stdout.write(res.blood_code)
            return 0

        if ns.command == "run":
            prog_args = ns.args[1:] if ns.args and ns.args[0] == "--" else ns.args
            if ns.emit_blood:
                res = compile_source(source, filename=ns.file)
                sys.stderr.write(res.blood_code + "\n--- output ---\n")
            run_res = run_vein_source(source, filename=ns.file, release=ns.release, args=prog_args)
            if run_res.stdout:
                sys.stdout.write(run_res.stdout)
            if run_res.stderr:
                sys.stderr.write(run_res.stderr)
            return run_res.returncode

        if ns.command == "check":
            run_res = check_vein_source(source, filename=ns.file)
            if run_res.stdout:
                sys.stdout.write(run_res.stdout)
            if run_res.stderr:
                sys.stderr.write(run_res.stderr)
            if run_res.returncode == 0:
                print(f"ok: {ns.file}")
            return run_res.returncode

        if ns.command == "test":
            run_res = test_vein_source(
                source, filename=ns.file, engine=ns.engine, show_output=ns.show_output
            )
            if run_res.stdout:
                sys.stdout.write(run_res.stdout)
            if run_res.stderr:
                sys.stderr.write(run_res.stderr)
            return run_res.returncode

        if ns.command == "build":
            run_res = build_vein_source(
                source, output_path=ns.output, filename=ns.file, release=ns.release
            )
            if run_res.stdout:
                sys.stdout.write(run_res.stdout)
            if run_res.stderr:
                sys.stderr.write(run_res.stderr)
            return run_res.returncode

    except CompileError as e:
        print(f"vein: {ns.file}:{e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:
        print(f"vein: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
