"""Runs the CLI for the engine tests, which were written for a flag-only script.

``--docx X`` becomes the positional argument, and a call without a subcommand
means ``apply``.  The engine tests are about the .docx and the report; the
command line itself is covered by ``test_cli.py``.
"""

import sys

from docx_redline_axi.cli import run

COMMANDS = ("apply", "locate", "read", "extract", "diff")

if __name__ == "__main__":
    argv = sys.argv[1:]
    command = argv.pop(0) if argv and argv[0] in COMMANDS else "apply"
    if "--docx" in argv:
        at = argv.index("--docx")
        argv[at : at + 2] = [argv[at + 1]]
    raise SystemExit(run([command, *argv]))
