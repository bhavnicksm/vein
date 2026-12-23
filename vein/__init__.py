"""Vein: a Python 3-syntax high-level language targeting Blood."""

from .codegen import compile_source, CompileResult, CompileError

__all__ = ["compile_source", "CompileResult", "CompileError"]
__version__ = "0.1.0"
