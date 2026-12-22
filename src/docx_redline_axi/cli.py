"""Dispatch, and the single place where results and errors become TOON on stdout."""

from __future__ import annotations

import os
import sys
import traceback

from . import __version__
from .argspec import HELP_FLAGS, PROG, Command
from .errors import EXIT_ERROR, AxiError, usage
from .toon import encode

#: Set to any value to print tracebacks of internal errors on stderr.
DEBUG_VARIABLE = "DOCX_REDLINE_AXI_DEBUG"


def commands() -> dict[str, Command]:
    from . import commands as document_commands
    from . import home, hooks

    return {command.name: command for command in (*home.COMMANDS, *document_commands.COMMANDS, *hooks.COMMANDS)}


def top_help(table: dict[str, Command]) -> dict:
    from .home import DESCRIPTION, executable

    return {
        "bin": executable(),
        "description": DESCRIPTION,
        "version": __version__,
        "commands": [{"command": c.usage().removeprefix(f"{PROG} "), "help": c.summary} for c in table.values()],
        "examples": [
            f"{PROG} read paper.docx",
            f"{PROG} apply paper.docx --findings findings.jsonl --out paper_redlined.docx",
        ],
    }


def dispatch(argv: list[str]) -> dict:
    if any(flag in argv for flag in ("-v", "-V", "--version")) and all(token.startswith("-") for token in argv):
        return {"version": __version__}
    table = commands()
    if not argv:
        return table["home"].handler(table["home"].parse([]))
    if argv[0] in (*HELP_FLAGS, "help"):
        return top_help(table)
    if argv[0].startswith("-"):
        raise usage(f"unknown flag {argv[0]}", [f"name a command first: {', '.join(table)}"])

    name, rest = argv[0], argv[1:]
    if name == "setup":
        group = {key: value for key, value in table.items() if key.startswith("setup ")}
        if rest and f"setup {rest[0]}" in group:
            name, rest = f"setup {rest[0]}", rest[1:]
        elif rest and rest[0] in HELP_FLAGS:
            return {"commands": [{"command": c.usage(), "help": c.summary} for c in group.values()]}
        else:
            given = f"unknown subcommand {rest[0]!r} for `setup`" if rest else "`setup` needs a subcommand"
            raise usage(given, [f"{PROG} {key}" for key in group])
    command = table.get(name)
    if command is None:
        raise usage(f"unknown command {name!r}", [f"valid commands: {', '.join(table)}"])
    if any(flag in rest for flag in HELP_FLAGS):
        return command.help_document()
    return command.handler(command.parse(rest))


def run(argv: list[str]) -> int:
    code = 0
    try:
        document = dispatch(argv)
    except AxiError as exc:
        document, code = exc.document(), exc.exit_code
    except Exception as exc:  # noqa: BLE001 - agents get a structured error, never a traceback
        if os.environ.get(DEBUG_VARIABLE):
            traceback.print_exc()
        document = {
            "error": f"internal error ({type(exc).__name__})",
            "code": "INTERNAL_ERROR",
            "help": [f"set {DEBUG_VARIABLE}=1 and rerun to get a traceback on stderr for a bug report"],
        }
        code = EXIT_ERROR
    if list(document) == ["version"]:
        text = document["version"]
    else:
        text = encode(document)
    if text:
        # Always UTF-8, whatever the locale or the Windows code page.
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()
    return code
