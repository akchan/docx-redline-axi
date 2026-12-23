"""``setup`` against a temporary home directory."""

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from docx_redline_axi import hooks
from docx_redline_axi.errors import AxiError

ARGS = {"agent": [], "scope": "user"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    binary = tmp_path / "bin" / "docx-redline-axi"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(binary.parent))
    monkeypatch.setattr("sys.argv", [str(binary)])
    monkeypatch.chdir(tmp_path)
    return tmp_path


def states(document):
    return {row["agent"]: row["state"] for row in document["hooks"]}


def test_install_status_repeat_remove(home):
    assert set(states(hooks.status(ARGS)).values()) == {"missing"}
    assert set(states(hooks.install(ARGS)).values()) == {"installed"}
    assert set(states(hooks.status(ARGS)).values()) == {"installed"}
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    assert set(states(hooks.install(ARGS)).values()) == {"already installed (no-op)"}
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    assert set(states(hooks.remove(ARGS)).values()) == {"removed"}
    assert set(states(hooks.remove(ARGS)).values()) == {"not installed (no-op)"}


def test_other_settings_survive(home):
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    original = {"model": "x", "hooks": {"SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "other"}]}]}}
    path.write_text(json.dumps(original))
    hooks.install(ARGS)
    commands = [h["command"] for g in json.loads(path.read_text())["hooks"]["SessionStart"] for h in g["hooks"]]
    assert commands == ["other", "docx-redline-axi context"]
    hooks.remove(ARGS)
    assert json.loads(path.read_text()) == original


def test_a_symlinked_settings_file_stays_a_symlink(home):
    real = home / "dotfiles.json"
    real.write_text("{}")
    link = home / ".claude" / "settings.json"
    link.parent.mkdir()
    link.symlink_to(real)
    hooks.install(ARGS)
    assert link.is_symlink() and "docx-redline-axi" in real.read_text()


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_a_private_settings_file_stays_private(home, mode):
    for path, text in ((home / ".claude" / "settings.json", "{}"), (home / ".codex" / "config.toml", "")):
        path.parent.mkdir()
        path.write_text(text)
        path.chmod(mode)
    hooks.install(ARGS)
    assert (home / ".claude" / "settings.json").stat().st_mode & 0o777 == mode
    assert (home / ".codex" / "config.toml").stat().st_mode & 0o777 == mode


def test_a_binary_off_the_path_is_named_in_full_and_a_move_is_repaired(home, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    assert hooks.install(ARGS)["command"] == f"{home}/bin/docx-redline-axi context"
    monkeypatch.setenv("PATH", str(home / "bin"))
    assert set(states(hooks.status(ARGS)).values()) == {"stale"}
    assert hooks.install(ARGS)["command"] == "docx-redline-axi context"
    assert set(states(hooks.status(ARGS)).values()) == {"installed"}


def test_broken_settings_are_reported_and_left_alone(home):
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text("{oops")
    with pytest.raises(AxiError) as caught:
        hooks.install(ARGS)
    assert path.read_text() == "{oops"
    assert states(caught.value.extra) == {"claude": "failed", "codex": "installed", "opencode": "installed"}


@pytest.mark.parametrize(
    "before",
    ["", 'model = "x"', "[features]\nhooks = false # off\nother = true\n", "[features]\nother = true\n\n[tui]\nhooks = false\n",
     "[tui]\nx = 1\n[features]"],
)
def test_codex_flag_is_set_and_the_rest_is_kept(home, before):
    path = home / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text(before)
    hooks.install({"agent": ["codex"], "scope": "user"})
    after = tomllib.loads(path.read_text())
    expected = tomllib.loads(before)
    expected.setdefault("features", {})["hooks"] = True
    assert after == expected


def test_a_foreign_plugin_file_is_not_overwritten(home):
    path = home / ".config" / "opencode" / "plugins" / "docx-redline-axi.js"
    path.parent.mkdir(parents=True)
    path.write_text("// mine")
    with pytest.raises(AxiError):
        hooks.install({"agent": ["opencode"], "scope": "user"})
    assert path.read_text() == "// mine"


def test_project_scope_stays_in_the_project(home, monkeypatch):
    project = home / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    hooks.install({"agent": ["claude"], "scope": "project"})
    assert (project / ".claude" / "settings.json").is_file()
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("linked", ["file", "folder"])
def test_a_project_link_cannot_redirect_a_write(home, monkeypatch, linked):
    project, outside = home / "work", home / "outside"
    project.mkdir()
    outside.mkdir()
    settings = outside / "settings.json"
    settings.write_text("{}")
    if linked == "file":
        (project / ".claude").mkdir()
        (project / ".claude" / "settings.json").symlink_to(settings)
    else:
        (project / ".claude").symlink_to(outside)
    (project / ".opencode" / "plugins").mkdir(parents=True)
    (project / ".opencode" / "plugins" / "docx-redline-axi.js").symlink_to(outside / "new.js")
    monkeypatch.chdir(project)
    with pytest.raises(AxiError) as caught:
        hooks.install({"agent": [], "scope": "project"})
    rows = {row["agent"]: row["state"] for row in caught.value.extra["hooks"]}
    assert rows == {"claude": "failed", "codex": "installed", "opencode": "failed"}
    assert settings.read_text() == "{}" and not (outside / "new.js").exists()


def test_a_temporary_uvx_environment_is_refused(home, monkeypatch):
    temporary = home / ".cache" / "uv" / "archive-v0" / "x" / "bin" / "docx-redline-axi"
    temporary.parent.mkdir(parents=True)
    temporary.write_text("")
    monkeypatch.setattr("sys.argv", [str(temporary)])
    with pytest.raises(AxiError) as caught:
        hooks.install(ARGS)
    assert caught.value.code == "NOT_INSTALLED"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_opencode_plugin_runs(tmp_path):
    tool = tmp_path / "tool"
    tool.write_text("#!/bin/sh\necho \"seen: $1 in $(basename $PWD)\"\n")
    tool.chmod(0o755)
    (tmp_path / "work").mkdir()
    (tmp_path / "plugin.mjs").write_text(hooks._plugin_source([str(tool), "context"]))
    (tmp_path / "run.mjs").write_text(
        'import plugin from "./plugin.mjs";\n'
        f"const directory = {json.dumps(str(tmp_path / 'work'))};\n"
        "const v1 = { system: [] };\n"
        'await (await plugin.server({ directory }))["experimental.chat.system.transform"]({ sessionID: "a" }, v1);\n'
        "let hook; const v2 = { sessionID: 'a', system: [] };\n"
        "await plugin.setup({ location: { directory }, session: { hook: async (_, f) => { hook = f; } } });\n"
        "await hook(v2);\n"
        "console.log(JSON.stringify([v1.system[0], v2.system[0].text]));\n"
    )
    done = subprocess.run([shutil.which("node"), str(tmp_path / "run.mjs")], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == ["seen: context in work"] * 2
    assert Path(tmp_path / "work").is_dir()
