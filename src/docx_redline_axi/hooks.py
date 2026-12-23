"""``setup``: opt-in session-start hooks for Claude Code, Codex and OpenCode.

Nothing here runs unless the user runs ``docx-redline-axi setup hooks``.  Only
entries that carry this tool's name are ever changed or removed.  A settings
file that cannot be parsed is left alone and reported.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .argspec import PROG, Command, Flag
from .commands import save, short_path
from .errors import AxiError

AGENTS = ("claude", "codex", "opencode")
TIMEOUT_SECONDS = 10
PLUGIN_MARK = f"managed by {PROG}"


@dataclass(frozen=True)
class Targets:
    claude: Path
    codex: Path
    codex_config: Path
    opencode: Path

    @classmethod
    def of(cls, scope: str) -> Targets:
        home = Path.home()
        project = scope == "project"
        root = Path.cwd() if project else home
        opencode = root / ".opencode" if project else home / ".config" / "opencode"
        return cls(
            root / ".claude" / "settings.json",
            root / ".codex" / "hooks.json",
            home / ".codex" / "config.toml",  # the feature flag is always per user
            opencode / "plugins" / f"{PROG}.js",
        )


# --- the command a hook runs -------------------------------------------------


def hook_argv() -> list[str]:
    """The bare name if PATH resolves it to this very executable, else its full path."""
    current = Path(sys.argv[0]).absolute()
    if not current.is_file() or current.name == "__main__.py":
        raise _not_installed("it is not running from an installed command")
    real = current.resolve()
    # uvx and pipx run put the tool in a cache that is cleaned up later.
    if any(part in ("archive-v0", "environments-v2") or part == ".cache" for part in (*current.parts, *real.parts)):
        raise _not_installed("it is running from a temporary uvx or pipx environment")
    found = shutil.which(PROG)
    portable = found is not None and Path(found).resolve() == real
    return [PROG if portable else str(current), "context"]


def _not_installed(why: str) -> AxiError:
    return AxiError(
        f"hooks need a permanent install, but {why}",
        "NOT_INSTALLED",
        [f"Run `uv tool install {PROG}` or `pipx install {PROG}`, then `{PROG} setup hooks`"],
    )


# --- Claude Code and Codex: JSON settings ------------------------------------


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        settings = json.loads(path.read_text(encoding="utf-8") or "{}")
        groups = settings.get("hooks", {}).get("SessionStart", [])
        if not isinstance(groups, list):
            raise ValueError("hooks.SessionStart is not a list")
    except (ValueError, AttributeError) as exc:
        raise AxiError(
            f"{short_path(path)} is not a settings file this tool can edit: {exc}",
            "INVALID_SETTINGS",
            ["fix the file by hand, then run the command again; it was not changed"],
        ) from exc
    return settings


def _is_ours(hook) -> bool:
    return isinstance(hook, dict) and PROG in str(hook.get("command", ""))


def _ours(settings: dict) -> list[dict]:
    groups = settings.get("hooks", {}).get("SessionStart", [])
    return [h for g in groups if isinstance(g, dict) for h in g.get("hooks") or [] if _is_ours(h)]


def _without_ours(settings: dict) -> dict:
    settings = json.loads(json.dumps(settings))
    groups = []
    for group in settings.get("hooks", {}).get("SessionStart", []):
        if isinstance(group, dict) and any(map(_is_ours, group.get("hooks") or [])):
            group["hooks"] = [hook for hook in group["hooks"] if not _is_ours(hook)]
            if not group["hooks"]:
                continue
        groups.append(group)
    if groups:
        settings["hooks"]["SessionStart"] = groups
    elif "hooks" in settings:
        settings["hooks"].pop("SessionStart", None)
        if not settings["hooks"]:
            del settings["hooks"]
    return settings


def _wanted_hook(argv: list[str]) -> dict:
    return {"type": "command", "command": shlex.join(argv), "timeout": TIMEOUT_SECONDS}


def _write(path: Path, text: str) -> None:
    # Settings are often symlinks into a dotfiles folder: write the real file.
    save(text.encode("utf-8"), Path(os.path.realpath(path)))


def _install_json(path: Path, argv: list[str]) -> bool:
    settings = _read_json(path)
    wanted = _wanted_hook(argv)
    if _ours(settings) == [wanted]:
        return False
    settings = _without_ours(settings)
    settings.setdefault("hooks", {}).setdefault("SessionStart", []).append({"matcher": "", "hooks": [wanted]})
    _write(path, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    return True


def _remove_json(path: Path) -> bool:
    settings = _read_json(path)
    if not _ours(settings):
        return False
    _write(path, json.dumps(_without_ours(settings), ensure_ascii=False, indent=2) + "\n")
    return True


def _json_state(path: Path, argv: list[str] | None) -> str:
    ours = _ours(_read_json(path))
    if not ours:
        return "missing"
    return "installed" if argv is None or ours == [_wanted_hook(argv)] else "stale"


# --- Codex: the feature flag -------------------------------------------------


def _enable_codex_hooks(path: Path) -> bool:
    """Set ``[features] hooks = true``, keeping every other line as it is."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""

    def enabled(content: str) -> bool:
        return tomllib.loads(content).get("features", {}).get("hooks") is True

    try:
        if enabled(text):
            return False
        header = re.search(r"^[ \t]*\[features\][^\n]*(?:\n|\Z)", text, re.MULTILINE)
        if header is None:
            gap = "" if not text else "\n" if text.endswith("\n") else "\n\n"
            updated = f"{text}{gap}[features]\nhooks = true\n"
        else:
            following = re.search(r"^[ \t]*\[", text[header.end() :], re.MULTILINE)
            end = header.end() + following.start() if following else len(text)
            table, count = re.subn(
                r"^([ \t]*hooks[ \t]*=[ \t]*)false\b", r"\g<1>true", text[header.end() : end], flags=re.MULTILINE
            )
            head = text[: header.end()] + ("" if text[: header.end()].endswith("\n") else "\n")
            updated = head + ("" if count else "hooks = true\n") + table + text[end:]
        if not enabled(updated):
            raise ValueError("the features table has an unexpected form")
    except (ValueError, AttributeError) as exc:
        raise AxiError(
            f"{short_path(path)} could not be updated: {exc}",
            "INVALID_SETTINGS",
            ["add hooks = true under [features] by hand; the file was not changed"],
        ) from exc
    _write(path, updated)
    return True


# --- OpenCode: a plugin file -------------------------------------------------


def _plugin_source(argv: list[str]) -> str:
    return f"""// {PLUGIN_MARK}: `{PROG} setup remove` deletes this file.
import {{ execFile }} from "node:child_process";

const [command, ...args] = {json.dumps(argv)};

function contextFor(directory) {{
  const sessions = new Map();
  return (sessionID) => {{
    const key = sessionID ?? "";
    if (!sessions.has(key)) {{
      sessions.set(key, new Promise((resolve) => {{
        const options = {{ cwd: directory || process.cwd(), timeout: {TIMEOUT_SECONDS * 1000} }};
        execFile(command, args, options, (error, stdout) => resolve(error ? "" : stdout.trim()));
      }}));
    }}
    return sessions.get(key);
  }};
}}

export default {{
  id: "{PROG}",
  // OpenCode 2
  async setup(ctx) {{
    const context = contextFor(ctx.location.directory);
    await ctx.session.hook("context", async (event) => {{
      const text = await context(event.sessionID);
      if (text) event.system.push({{ type: "text", text }});
    }});
  }},
  // OpenCode 1
  async server({{ directory }}) {{
    const context = contextFor(directory);
    return {{
      "experimental.chat.system.transform": async (input, output) => {{
        const text = await context(input.sessionID);
        if (text) output.system.push(text);
      }},
    }};
  }},
}};
"""


def _read_plugin(path: Path) -> str | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    if PLUGIN_MARK not in text:
        raise AxiError(
            f"{short_path(path)} exists but was not written by this tool",
            "INVALID_SETTINGS",
            ["move that file away, then run the command again; it was not changed"],
        )
    return text


# --- commands ----------------------------------------------------------------


def _refuse_escape(path: Path) -> None:
    """A cloned project could hold a symlink that points a write at a file elsewhere."""
    if not Path(os.path.realpath(path)).is_relative_to(os.path.realpath(Path.cwd())):
        raise AxiError(
            f"{short_path(path)} is a link that leads out of this project",
            "INVALID_SETTINGS",
            ["replace the link with a real file, or use --scope user; nothing was changed there"],
        )


def _each(args: dict, act: Callable[[str, Targets], str]) -> dict:
    """Run ``act`` for each agent.  One agent's broken settings do not stop the others."""
    targets = Targets.of(args["scope"])
    rows, problems = [], []
    for agent in args["agent"] or AGENTS:
        try:
            if args["scope"] == "project":
                _refuse_escape(getattr(targets, agent))
            state = act(agent, targets)
        except AxiError as exc:
            state = "failed"
            problems.append(exc)
        rows.append({"agent": agent, "state": state, "path": short_path(getattr(targets, agent))})
    if problems:
        raise AxiError(
            "; ".join(p.message for p in problems),
            problems[0].code,
            list(dict.fromkeys(line for p in problems for line in p.help)),
            hooks=rows,
        )
    return {"hooks": rows}


def install(args: dict) -> dict:
    argv = hook_argv()

    def act(agent: str, targets: Targets) -> str:
        if agent == "opencode":
            source = _plugin_source(argv)
            if _read_plugin(targets.opencode) == source:
                return "already installed (no-op)"
            _write(targets.opencode, source)
            return "installed"
        changed = _install_json(getattr(targets, agent), argv)
        if agent == "codex":
            changed = _enable_codex_hooks(targets.codex_config) or changed
        return "installed" if changed else "already installed (no-op)"

    return {"command": shlex.join(argv), **_each(args, act)}


def status(args: dict) -> dict:
    try:
        argv = hook_argv()
    except AxiError:
        argv = None  # still report what is there

    def act(agent: str, targets: Targets) -> str:
        if agent == "opencode":
            source = _read_plugin(targets.opencode)
            if source is None:
                return "missing"
            return "installed" if argv is None or source == _plugin_source(argv) else "stale"
        return _json_state(getattr(targets, agent), argv)

    out = _each(args, act)
    if any(row["state"] != "installed" for row in out["hooks"]):
        out["help"] = [f"Run `{PROG} setup hooks --scope {args['scope']}` to install or repair them"]
    return out


def remove(args: dict) -> dict:
    def act(agent: str, targets: Targets) -> str:
        if agent == "opencode":
            if _read_plugin(targets.opencode) is None:
                return "not installed (no-op)"
            targets.opencode.unlink()
            return "removed"
        return "removed" if _remove_json(getattr(targets, agent)) else "not installed (no-op)"

    return _each(args, act)


_FLAGS = (
    Flag("--agent", "only this agent", "<agent>", shown="all three", repeat=True, choices=AGENTS),
    Flag("--scope", "your home settings, or the current folder's", "<scope>", "user", choices=("user", "project")),
)

COMMANDS = (
    Command(
        "setup hooks",
        "Show the .docx files of the working folder at the start of each agent session",
        install,
        flags=_FLAGS,
        examples=("setup hooks", "setup hooks --agent claude --scope project"),
        notes=("Codex also needs hooks = true under [features] in ~/.codex/config.toml; this command sets it",),
    ),
    Command(
        "setup status",
        "Report whether the session hooks are installed, stale or missing",
        status,
        flags=_FLAGS,
        examples=("setup status", "setup status --agent codex"),
    ),
    Command(
        "setup remove",
        "Remove the session hooks this tool installed",
        remove,
        flags=_FLAGS,
        examples=("setup remove", "setup remove --scope project"),
    ),
)
