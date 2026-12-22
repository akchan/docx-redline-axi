"""Command and flag declarations, and the parser that enforces them.

Every command declares its flags.  Anything else on the command line is an
error that names the bad flag and lists the valid ones.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field

from .errors import AxiError, usage

PROG = "docx-redline-axi"
HELP_FLAGS = ("--help", "-h")


@dataclass(frozen=True)
class Flag:
    name: str
    help: str
    metavar: str | None = None  # None: a switch
    default: str | None = None
    required: bool = False
    repeat: bool = False
    choices: tuple[str, ...] = ()
    #: What --help shows as the default when ``default`` is None.
    shown: str | None = None

    @property
    def key(self) -> str:
        return self.name.lstrip("-").replace("-", "_")

    def usage(self) -> str:
        return self.name if self.metavar is None else f"{self.name} {self.metavar}"


@dataclass(frozen=True)
class Command:
    name: str
    summary: str
    handler: Callable[[dict], dict]
    positional: str | None = None
    flags: tuple[Flag, ...] = ()
    examples: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    #: Flags other tools use for the same thing, with what to write instead.
    hints: dict[str, str] = field(default_factory=dict)

    def usage(self) -> str:
        parts = [PROG, self.name]
        if self.positional:
            parts.append(self.positional)
        parts += [flag.usage() for flag in self.flags if flag.required]
        if any(not flag.required for flag in self.flags):
            parts.append("[flags]")
        return " ".join(parts)

    def help_document(self) -> dict:
        out: dict = {"command": f"{PROG} {self.name}", "description": self.summary, "usage": self.usage()}
        if self.flags:
            out["flags"] = [
                {"flag": f.usage(), "default": "required" if f.required else f.default or f.shown or ("off" if f.metavar is None else "none"), "help": _describe(f)}
                for f in self.flags
            ]
        if self.notes:
            out["notes"] = list(self.notes)
        out["examples"] = [f"{PROG} {example}" for example in self.examples]
        return out

    def _unknown(self, name: str) -> AxiError:
        valid = ", ".join(flag.name for flag in self.flags) or "none"
        message = f"unknown flag {name} for `{self.name}`"
        if name in self.hints:
            return usage(message, [self.hints[name]])
        close = difflib.get_close_matches(name, [flag.name for flag in self.flags], n=1)
        lead = f"did you mean {close[0]}? " if close else ""
        return usage(message, [f"{lead}valid flags for `{self.name}`: {valid} (--help always allowed)"])

    def parse(self, argv: list[str]) -> dict:
        by_name = {flag.name: flag for flag in self.flags}
        values: dict = {flag.key: [] if flag.repeat else flag.default for flag in self.flags}
        values.update({flag.key: False for flag in self.flags if flag.metavar is None})
        positionals: list[str] = []
        given: set[str] = set()
        rest = list(argv)
        literal = False
        while rest:
            token = rest.pop(0)
            if token == "--" and not literal:
                literal = True
                continue
            if literal or not token.startswith("-") or token == "-":
                positionals.append(token)
                continue
            name, eq, inline = token.partition("=")
            flag = by_name.get(name)
            if flag is None:
                raise self._unknown(name)
            if name in given and not flag.repeat:
                raise usage(f"{name} was given more than once", [f"pass {name} once"])
            given.add(name)
            if flag.metavar is None:
                if eq:
                    raise usage(f"{name} takes no value", [f"write {name} on its own"])
                values[flag.key] = True
                continue
            if eq:
                value = inline
            elif rest and rest[0].split("=")[0] not in by_name:
                value = rest.pop(0)
            else:
                raise usage(f"{name} needs a value", [f"write {flag.usage()}"])
            if flag.choices and value not in flag.choices:
                raise usage(f"{name} cannot be {value!r}", [f"valid values: {', '.join(flag.choices)}"])
            if flag.repeat:
                values[flag.key].append(value)
            else:
                values[flag.key] = value

        if self.positional and not positionals:
            raise usage(f"{self.positional} is required for `{self.name}`", [self.usage()])
        if len(positionals) > (1 if self.positional else 0):
            extra = positionals[1 if self.positional else 0]
            raise usage(f"unexpected argument {extra!r} for `{self.name}`", [self.usage()])
        missing = [flag.name for flag in self.flags if flag.required and flag.name not in given]
        if missing:
            raise usage(f"{', '.join(missing)} is required for `{self.name}`", [self.usage()])
        if self.positional:
            values["file"] = positionals[0]
        return values


def _describe(flag: Flag) -> str:
    text = flag.help
    if flag.choices:
        text += f" ({' | '.join(flag.choices)})"
    return text + (" (repeatable)" if flag.repeat else "")


def integer(value: str, name: str, minimum: int = 1) -> int:
    try:
        number = int(value)
    except ValueError:
        number = minimum - 1
    if number < minimum:
        raise usage(f"{name} must be a whole number of at least {minimum}, not {value!r}", [f"write {name} 50"])
    return number
