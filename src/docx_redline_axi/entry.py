"""Console entry point.  A bare version flag is answered before anything else loads."""

import sys

from . import __version__

VERSION_FLAGS = ("-v", "-V", "--version")


def main() -> int:
    argv = sys.argv[1:]
    if len(argv) == 1 and argv[0] in VERSION_FLAGS:
        print(__version__)
        return 0
    from .cli import run

    return run(argv)
