"""Write skills/docx-redline-axi/SKILL.md; with --check, fail if it is stale."""

import sys
from pathlib import Path

from docx_redline_axi.skill import render

TARGET = Path(__file__).resolve().parents[1] / "skills" / "docx-redline-axi" / "SKILL.md"

if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != render():
            sys.exit(f"{TARGET} is stale: run python scripts/build_skill.py")
    else:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(render(), encoding="utf-8")
