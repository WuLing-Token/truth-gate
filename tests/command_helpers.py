"""Host-shell command construction for subprocess integration tests."""
import os
import shlex
import subprocess
import sys


def shell_command(*args: str) -> str:
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def python_command(code: str) -> str:
    return shell_command(sys.executable, "-c", code)
