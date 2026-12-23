"""Driver for invoking the Blood 0.0.19 toolchain from Vein."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .codegen import CompileResult, compile_source


_BLOOD_LOC_RE = re.compile(r"(main\.blood|src/app\.blood):(\d+):(\d+)")


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    blood_code: str


def find_blood_bin() -> str:
    found = shutil.which("blood")
    if found:
        return found
    fallback = Path.home() / ".local" / "blood" / "blood"
    if fallback.exists():
        return str(fallback)
    raise FileNotFoundError(
        "Could not find `blood` compiler on PATH. Install Blood from https://blood-lang.org/"
    )


def map_diagnostics(output: str, result: CompileResult, source_name: str) -> str:
    """Annotate Blood compiler locations with original Vein source lines."""
    def _repl(match: re.Match[str]) -> str:
        blood_line = int(match.group(2))
        col = match.group(3)
        vein_line = result.line_map.get(blood_line)
        if vein_line:
            return f"{source_name}:{vein_line} (blood:{blood_line}:{col})"
        return match.group(0)

    return _BLOOD_LOC_RE.sub(_repl, output)


def _create_temp_package(
    blood_code: str,
    pkg_name: str = "vein_app",
    has_main: bool = False,
) -> tempfile.TemporaryDirectory:
    tmpdir = tempfile.TemporaryDirectory(prefix="vein_blood_")
    root = Path(tmpdir.name)
    if has_main:
        pkg_toml = f'Package {{ name: "{pkg_name}", entry: "{pkg_name}.main" }}\n'
    else:
        pkg_toml = f'Package {{ name: "{pkg_name}" }}\n'
    (root / "package.blood").write_text(pkg_toml, encoding="utf-8")
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    # Blood package files start with `namespace <pkg>;` if not already specified
    if not blood_code.lstrip().startswith("namespace "):
        blood_code = f"namespace {pkg_name};\n\n" + blood_code
    (src_dir / f"{pkg_name}.blood").write_text(blood_code, encoding="utf-8")
    return tmpdir


def run_vein_source(
    source: str,
    filename: str = "<stdin>",
    release: bool = False,
    args: Optional[list[str]] = None,
) -> RunResult:
    """Compile Vein source to Blood and execute via `blood run`."""
    res = compile_source(source, filename=filename)
    blood_bin = find_blood_bin()

    with tempfile.TemporaryDirectory(prefix="vein_run_") as tmpdir:
        script_path = Path(tmpdir) / "main.blood"
        script_path.write_text(res.blood_code, encoding="utf-8")
        cmd = [blood_bin, "run"]
        if release:
            cmd.append("--release")
        cmd.append(str(script_path))
        if args:
            cmd.append("--")
            cmd.extend(args)

        proc = subprocess.run(cmd, capture_output=True, text=True)
        stderr = map_diagnostics(proc.stderr, res, filename)
        return RunResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=stderr,
            blood_code=res.blood_code,
        )


def check_vein_source(source: str, filename: str = "<stdin>") -> RunResult:
    """Compile Vein source to Blood and type-check via `blood check`."""
    res = compile_source(source, filename=filename)
    blood_bin = find_blood_bin()
    tmpdir = _create_temp_package(res.blood_code)
    try:
        proc = subprocess.run(
            [blood_bin, "check"],
            cwd=tmpdir.name,
            capture_output=True,
            text=True,
        )
        stderr = map_diagnostics(proc.stderr, res, filename)
        return RunResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=stderr,
            blood_code=res.blood_code,
        )
    finally:
        tmpdir.cleanup()


def test_vein_source(
    source: str,
    filename: str = "<stdin>",
    engine: Optional[str] = None,
    show_output: bool = False,
) -> RunResult:
    """Compile Vein source to Blood and run `@test` blocks via `blood test`."""
    res = compile_source(source, filename=filename)
    blood_bin = find_blood_bin()
    tmpdir = _create_temp_package(res.blood_code)
    try:
        cmd = [blood_bin, "test"]
        if engine:
            cmd.extend(["--engine", engine])
        if show_output:
            cmd.append("--show-output")
        proc = subprocess.run(
            cmd,
            cwd=tmpdir.name,
            capture_output=True,
            text=True,
        )
        stderr = map_diagnostics(proc.stderr, res, filename)
        return RunResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=stderr,
            blood_code=res.blood_code,
        )
    finally:
        tmpdir.cleanup()


def build_vein_source(
    source: str,
    output_path: str,
    filename: str = "<stdin>",
    release: bool = False,
) -> RunResult:
    """Compile Vein source to a native binary via `blood build`."""
    res = compile_source(source, filename=filename)
    blood_bin = find_blood_bin()
    abs_out = os.path.abspath(output_path)
    tmpdir = _create_temp_package(res.blood_code, has_main=res.has_main)
    try:
        cmd = [blood_bin, "build", "-o", abs_out]
        if release:
            cmd.append("--opt")
        proc = subprocess.run(
            cmd,
            cwd=tmpdir.name,
            capture_output=True,
            text=True,
        )
        stderr = map_diagnostics(proc.stderr, res, filename)
        return RunResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=stderr,
            blood_code=res.blood_code,
        )
    finally:
        tmpdir.cleanup()
