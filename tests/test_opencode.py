"""OpenCode API wrapper 与 interrupt 安全边界测试。"""

import json
import subprocess
import sys

import pytest

from llmw import textutil
from llmw.cli import build_parser
from llmw.errors import (
    ConfirmationRequired,
    OpenCodeRequestFailed,
    OpenCodeSessionNotFound,
    SessionNotReported,
    SessionOutsideWiki,
    WikiNotFound,
)
from llmw.wiki import byobu, frontend, opencode


def _completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(
        args=["opencode", "api"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# Goal: Cover API response and error handling.
# Case: successful interrupt, missing session, and malformed JSON.
# Checks: boolean result and typed failures.
def test_opencode_api_wrapper(monkeypatch):
    monkeypatch.setattr(
        opencode.subprocess,
        "run",
        lambda *a, **k: _completed('{"interrupted":true}'),
    )
    assert opencode.interrupt("ses_a") is True

    monkeypatch.setattr(
        opencode.subprocess,
        "run",
        lambda *a, **k: _completed(returncode=1, stderr="SessionNotFoundError"),
    )
    with pytest.raises(OpenCodeSessionNotFound):
        opencode.get_session("ses_missing")

    monkeypatch.setattr(
        opencode.subprocess,
        "run",
        lambda *a, **k: _completed("not-json"),
    )
    with pytest.raises(OpenCodeRequestFailed):
        opencode.active_sessions()

    def denied(*a, **k):
        raise PermissionError("denied")

    monkeypatch.setattr(opencode.subprocess, "run", denied)
    with pytest.raises(OpenCodeRequestFailed, match="denied"):
        opencode.active_sessions()


def _row(raw):
    return byobu.WindowRow(
        session="main",
        window_id="@0",
        window_name="foo-main",
        activity="",
        dead="0",
        dead_time="",
        wiki="foo",
        started="",
        backend="opencode",
        pcmd="opencode",
        wiki_root="/workspace/foo",
        opencode_client=raw,
    )


# Goal: Cover the normal interrupt path.
# Case: current session belongs to the target wiki and --yes is set.
# Checks: the reported ID is sent to interrupt and the window is untouched.
def test_interrupt_current_session(monkeypatch, workspace_with_wiki, capsys):
    root = workspace_with_wiki / "foo"
    row = _row(json.dumps({"current": "ses_a", "open": ["ses_a"]}))
    monkeypatch.setattr(frontend, "matching_windows", lambda *a: [row])
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda session_id: {"location": {"directory": str(root)}, "title": "A"},
    )
    calls = []
    monkeypatch.setattr(
        opencode,
        "interrupt",
        lambda session_id: calls.append(session_id) or True,
    )
    assert frontend.interrupt(workspace_with_wiki, "foo", yes=True) == 0
    assert calls == ["ses_a"]
    assert "前端窗口保留" in capsys.readouterr().out


# Goal: Prevent interrupting another project's session.
# Case: TUI switched to a directory outside the target wiki.
# Checks: SessionOutsideWiki is raised before the interrupt API.
def test_interrupt_rejects_external_session(monkeypatch, workspace_with_wiki, tmp_path):
    row = _row(json.dumps({"current": "ses_a", "open": []}))
    monkeypatch.setattr(frontend, "matching_windows", lambda *a: [row])
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda session_id: {"location": {"directory": str(tmp_path / "other")}},
    )
    monkeypatch.setattr(
        opencode,
        "interrupt",
        lambda session_id: pytest.fail("external session must not be interrupted"),
    )
    with pytest.raises(SessionOutsideWiki):
        frontend.interrupt(workspace_with_wiki, "foo", yes=True)


# Goal: Cover an unreported current session.
# Case: TUI has not written a client report.
# Checks: no session lookup or interrupt is attempted.
def test_interrupt_requires_reported_session(monkeypatch, workspace_with_wiki):
    row = _row("")
    monkeypatch.setattr(frontend, "matching_windows", lambda *a: [row])
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda session_id: pytest.fail("missing report must not be looked up"),
    )
    with pytest.raises(SessionNotReported):
        frontend.interrupt(workspace_with_wiki, "foo", yes=True)


# Goal: Cover noninteractive confirmation.
# Case: interrupt runs without a TTY or --yes.
# Checks: ConfirmationRequired is raised before the interrupt API.
def test_interrupt_requires_yes_outside_tty(monkeypatch, workspace_with_wiki):
    root = workspace_with_wiki / "foo"
    row = _row(json.dumps({"current": "ses_a", "open": []}))
    monkeypatch.setattr(frontend, "matching_windows", lambda *a: [row])
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda session_id: {"location": {"directory": str(root)}, "title": "A"},
    )
    monkeypatch.setattr(
        opencode,
        "interrupt",
        lambda session_id: pytest.fail("unconfirmed interrupt must not run"),
    )
    with pytest.raises(ConfirmationRequired):
        frontend.interrupt(workspace_with_wiki, "foo")


# Goal: Strip unsafe terminal sequences from external session text.
# Case: title contains ANSI CSI, OSC, and C0/C1 control characters.
# Checks: display text keeps printable content and normalizes whitespace.
def test_sanitize_terminal_text():
    text = "\x1b[31mred\x1b[0m \x1b]8;;link\x07\x1b\\ title\x1b[0m\n\x85next"
    assert textutil.sanitize_terminal_text(text) == "red title next"


# Goal: Validate local wiki registration before tmux or server access.
# Case: interrupt targets a name missing from the registry.
# Checks: WikiNotFound is raised without candidate enumeration or API calls.
def test_interrupt_validates_wiki_before_server(monkeypatch, workspace_with_wiki):
    monkeypatch.setattr(
        frontend,
        "matching_windows",
        lambda *a: pytest.fail("unregistered wiki must not enumerate tmux"),
    )
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda *a: pytest.fail("unregistered wiki must not query server"),
    )
    with pytest.raises(WikiNotFound):
        frontend.interrupt(workspace_with_wiki, "missing", yes=True)


# Goal: Keep ANSI sequences out of the interrupt confirmation.
# Case: current session title contains terminal escape sequences.
# Checks: confirmation prompt contains only sanitized title text.
def test_interrupt_confirmation_sanitizes_title(monkeypatch, workspace_with_wiki):
    root = workspace_with_wiki / "foo"
    row = _row(json.dumps({"current": "ses_a", "open": []}))
    monkeypatch.setattr(frontend, "matching_windows", lambda *a: [row])
    monkeypatch.setattr(
        opencode,
        "get_session",
        lambda session_id: {
            "location": {"directory": str(root)},
            "title": "\x1b[31mevil\x1b[0m title",
        },
    )
    monkeypatch.setattr(
        opencode,
        "interrupt",
        lambda session_id: pytest.fail("cancelled confirmation must not interrupt"),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "n")
    assert frontend.interrupt(workspace_with_wiki, "foo") == 0
    assert "\x1b" not in prompts[0]
    assert "evil title" in prompts[0]


# Goal: Keep frontend command flags aligned.
# Case: close, interrupt, and stop accept the same suffix and confirmation flags.
# Checks: shared parser wiring produces the same namespace fields.
def test_frontend_parsers_share_flags():
    for action in ("close", "interrupt", "stop"):
        args = build_parser().parse_args(
            ["wiki", "--name=foo", action, "--window-suffix=main", "--yes"]
        )
        assert args.window_suffix == "main"
        assert args.yes is True
