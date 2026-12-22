"""The one exception type the CLI turns into a structured error on stdout."""

from __future__ import annotations

EXIT_ERROR = 1
EXIT_USAGE = 2


class AxiError(Exception):
    """``help`` lines are complete commands or concrete fixes, never "see --help"."""

    def __init__(self, message: str, code: str, help: list[str] | None = None, exit_code: int = EXIT_ERROR, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.help = list(help or [])
        self.exit_code = exit_code
        #: More fields for the error document, e.g. ``errors`` from ``diff``.
        self.extra = extra

    def document(self) -> dict:
        out = {"error": self.message, "code": self.code, **self.extra}
        if self.help:
            out["help"] = self.help
        return out


def usage(message: str, help: list[str] | None = None) -> AxiError:
    return AxiError(message, "VALIDATION_ERROR", help, EXIT_USAGE)
