"""llmw status 前端状态与 OpenCode 客户端关联的纯函数测试。"""

import json
import subprocess

import pytest

from llmw import WIKI_FORMAT_VERSION, __version__
from llmw.errors import (
    ByobuCommandFailed,
    OpenCodeRequestFailed,
    OpenCodeSessionNotFound,
)
from llmw.wiki import byobu, opencode
from llmw.wiki.status import (
    build_view,
    _classify_state,
    _rows_for_frontend,
    _state_sorted,
    print_view,
    view_exit_code,
)


def _state_dict(**kw):
    base = {"dead": False, "pcmd": "opencode", "window_id": "@1"}
    base.update(kw)
    return base


# Goal: Cover frontend-only state classification.
# Case: dead, shell, and OpenCode frontends are classified.
# Checks: no screen capture and no inferred agent state.
def test_classify_frontend_states_without_capture(monkeypatch):
    calls = []

    def boom(*a, **k):
        calls.append(1)
        return ""

    monkeypatch.setattr(byobu, "capture_pane_tail", boom, raising=False)
    assert _classify_state(_state_dict(dead=True)) == "dead"
    assert _classify_state(_state_dict(pcmd="zsh")) == "shell"
    assert _classify_state(_state_dict()) == "open"
    assert calls == []


# Goal: Cover actionable frontend ordering.
# Case: open, shell, and dead windows are mixed.
# Checks: shell precedes open and dead is last.
def test_state_sorted_shell_open_dead():
    rows = [
        {"wiki": "a", "window": "a-main", "state": "open"},
        {"wiki": "b", "window": "b-main", "state": "dead"},
        {"wiki": "c", "window": "c-main", "state": "shell"},
    ]
    assert [r["wiki"] for r in _state_sorted(rows)] == ["c", "a", "b"]


# Goal: Cover TUI client report parsing.
# Case: empty, valid, and malformed tag values.
# Checks: empty is unreported and malformed values fail explicitly.
def test_parse_client_report():
    assert byobu.parse_client_report("") is None
    report = {"current": "ses_a", "open": ["ses_a", "ses_b"]}
    assert byobu.parse_client_report(json.dumps(report)) == report
    with pytest.raises(ValueError):
        byobu.parse_client_report(json.dumps({"current": "ses_a", "open": "ses_b"}))


def _frontend(raw=""):
    return {
        "wiki": "foo",
        "wiki_root": "/workspace/foo",
        "window": "foo-main",
        "tmux_session": "main",
        "window_id": "@0",
        "state": "open",
        "_client_report": raw,
    }


def _data(infos, active=()):
    return {
        "active": set(active),
        "infos": infos,
        "roots": {
            session_id: opencode.session_wiki_root(info)
            for session_id, info in infos.items()
        },
        "states": {
            session_id: ("working" if session_id in active else "idle")
            for session_id in infos
        },
        "errors": {},
    }


# Goal: Cover current and open tab rows.
# Case: current session is also open and another tab is idle.
# Checks: focused flag, working/idle state, and row count.
def test_rows_for_current_and_open_sessions():
    infos = {
        "ses_a": {"location": {"directory": "/other/a"}, "title": "A"},
        "ses_b": {"location": {"directory": "/other/b"}, "title": "B"},
    }
    rows = _rows_for_frontend(
        _frontend(),
        {"current": "ses_a", "open": ["ses_a", "ses_b"]},
        "",
        _data(infos, active={"ses_a"}),
    )
    assert [(r["session_id"], r["focused"], r["state"]) for r in rows] == [
        ("ses_a", True, "working"),
        ("ses_b", False, "idle"),
    ]
    assert all(r["scope"] == "external" for r in rows)


# Goal: Cover same-wiki and external scope.
# Case: one session is under the frontend wiki and another is elsewhere.
# Checks: same-wiki scope is wiki and other session is external.
def test_session_scope_uses_session_directory(tmp_path):
    wiki_root = tmp_path / "foo"
    wiki_root.mkdir()
    (wiki_root / "wiki_metadata.toml").write_text("", encoding="utf-8")
    frontend = _frontend()
    frontend["wiki_root"] = str(wiki_root)
    infos = {
        "ses_a": {"location": {"directory": str(wiki_root)}, "title": "A"},
        "ses_b": {"location": {"directory": str(tmp_path / "bar")}, "title": "B"},
    }
    rows = _rows_for_frontend(
        frontend,
        {"current": "ses_a", "open": ["ses_b"]},
        "",
        _data(infos),
    )
    assert [r["scope"] for r in rows] == ["wiki", "external"]
    assert rows[1]["directory"] == str(tmp_path / "bar")


# Goal: Cover absent and invalid client reports.
# Case: no tag, malformed tag, and an empty valid report.
# Checks: unreported, invalid, and none are distinct.
def test_absent_invalid_and_empty_reports():
    data = _data({})
    unreported = _rows_for_frontend(_frontend(), None, "", data)
    invalid = _rows_for_frontend(_frontend(), None, "invalid", data)
    empty = _rows_for_frontend(
        _frontend(json.dumps({"current": "", "open": []})),
        {"current": "", "open": []},
        "",
        data,
    )
    assert unreported[0]["state"] == "unreported"
    assert invalid[0]["state"] == "invalid"
    assert empty[0]["state"] == "none"


# Goal: Ensure empty reports do not start server queries.
# Case: no frontend has a reported session.
# Checks: active_sessions is not called and no server error is invented.
def test_build_view_without_reports_skips_server(monkeypatch):
    def boom():
        raise AssertionError("server must not be queried")

    monkeypatch.setattr(opencode, "active_sessions", boom)
    frontends = [_frontend()]
    view = build_view(frontends)
    assert view["server_error"] is None
    assert view["sessions"][0]["state"] == "unreported"
    assert "_client_report" in frontends[0]


# Goal: Cover installed CLI and supported wiki format reporting.
# Case: text and JSON views rendered from the same status snapshot.
# Checks: both outputs expose both versions.
def test_print_view_reports_versions(capsys):
    view = build_view([])
    assert view["cli_version"] == __version__
    assert view["wiki_format_version"] == WIKI_FORMAT_VERSION

    print_view(view, as_json=False)
    text_lines = capsys.readouterr().out.splitlines()
    assert any(line.split() == ["CLI", __version__] for line in text_lines)
    assert any(
        line.split() == ["WIKI_FORMAT", WIKI_FORMAT_VERSION] for line in text_lines
    )

    print_view(view, as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["cli_version"] == __version__
    assert payload["wiki_format_version"] == WIKI_FORMAT_VERSION


# Goal: Cover server failure without false idle states.
# Case: active session lookup fails.
# Checks: reported session is unavailable and exit status has an error.
def test_build_view_server_failure_is_unavailable(monkeypatch):
    def fail():
        raise OpenCodeRequestFailed("offline")

    monkeypatch.setattr(opencode, "active_sessions", fail)
    raw = json.dumps({"current": "ses_a", "open": []})
    view = build_view([_frontend(raw)])
    assert view["sessions"][0]["state"] == "unavailable"
    assert "offline" in view["server_error"]
    assert view_exit_code(view) == 2


# Goal: Cover a session deleted after the TUI report.
# Case: server returns SessionNotFound for a reported ID.
# Checks: state is missing and no server error is reported.
def test_build_view_missing_session(monkeypatch):
    monkeypatch.setattr(opencode, "active_sessions", lambda: {})

    def missing(session_id):
        raise OpenCodeSessionNotFound("missing")

    monkeypatch.setattr(opencode, "get_session", missing)
    raw = json.dumps({"current": "ses_a", "open": []})
    view = build_view([_frontend(raw)])
    assert view["sessions"][0]["state"] == "missing"
    assert view["server_error"] is None


# Goal: Cover malformed session location data.
# Case: server returns a session without a valid location.directory.
# Checks: session is unavailable instead of aborting status.
@pytest.mark.parametrize(
    "session",
    [
        {"location": {}},
        {"location": {"directory": None}},
        {"location": {"directory": 123}},
        {"location": {"directory": []}},
    ],
)
def test_build_view_malformed_session_is_unavailable(monkeypatch, session):
    monkeypatch.setattr(opencode, "active_sessions", lambda: {})
    monkeypatch.setattr(opencode, "get_session", lambda session_id: session)
    raw = json.dumps({"current": "ses_a", "open": []})
    view = build_view([_frontend(raw)])
    assert view["sessions"][0]["state"] == "unavailable"
    assert "location.directory" in view["server_error"]


# Goal: Guard standard tag values against silent truncation.
# Case: a new frontend is tagged with metadata and a clean client report.
# Checks: report is cleared first and only the four metadata tags receive values.
def test_tag_window_separates_metadata_from_client_report(monkeypatch):
    commands = []

    def record(args):
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(byobu, "_run", record)
    byobu.tag_window("@0", "foo", "opencode", "/workspace/foo")
    assert commands[0] == [
        "set-option",
        "-w",
        "-u",
        "-t",
        "@0",
        "@llmw_opencode_client",
    ]
    assert [args[4] for args in commands[1:]] == list(byobu._WINDOW_META_TAGS)


# Goal: Make client report cleanup failures visible.
# Case: tmux rejects the unset operation.
# Checks: ByobuCommandFailed is raised instead of leaving a stale report.
def test_clear_client_report_failure_is_explicit(monkeypatch):
    monkeypatch.setattr(
        byobu,
        "_run",
        lambda args: subprocess.CompletedProcess(args, 1, "", "denied"),
    )
    with pytest.raises(ByobuCommandFailed):
        byobu._clear_client_report("@0")
