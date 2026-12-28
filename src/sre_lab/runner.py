"""Runs external commands. Tests swap in their own Runner."""

import subprocess
from pathlib import Path
from typing import Protocol


class CommandError(RuntimeError):
    def __init__(self, args: list[str], returncode: int, stderr: str):
        super().__init__(f"`{' '.join(args)}` failed with code {returncode}: {stderr.strip()}")
        self.returncode = returncode
        self.stderr = stderr


class Runner(Protocol):
    def run(self, args: list[str], cwd: Path | None = None, stdin: str | None = None) -> str: ...


class SubprocessRunner:
    def run(self, args: list[str], cwd: Path | None = None, stdin: str | None = None) -> str:
        result = subprocess.run(
            args, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if result.returncode != 0:
            raise CommandError(args, result.returncode, result.stderr)
        return result.stdout
