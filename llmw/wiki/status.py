"""llmw status — 展示 CLI / Wiki Format 版本、tmux 前端与客户端当前关联的 OpenCode session。

tmux 窗口表是前端真源；@llmw_opencode_client 是 TUI 插件写入的临时报告。
server 提供执行状态；两者只在展示层组合，不建立持久 session 映射。
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from llmw import WIKI_FORMAT_VERSION, __version__, textutil
from llmw.errors import LlmwError, OpenCodeRequestFailed, OpenCodeSessionNotFound
from llmw.wiki import byobu, opencode

_STATE_DISPLAY = {"dead": "✗", "shell": "⚠ shell", "open": "● open"}
_SESSION_STATE_DISPLAY = {
    "working": "⚙ working",
    "idle": "⏳ idle",
    "missing": "✗ missing",
    "unreported": "? unreported",
    "invalid": "! invalid",
    "unavailable": "! unavailable",
    "none": "-",
}
_SHELL_CMDS = frozenset({"fish", "bash", "zsh", "sh", "dash", "ash"})
_STATE_ORDER = {"shell": 0, "open": 1, "dead": 2}
_TITLE_WIDTH = 48


def _classify_state(d: Dict) -> str:
    if d["dead"]:
        return "dead"
    pcmd = (d.get("pcmd") or "").lower()
    if pcmd in _SHELL_CMDS:
        return "shell"
    return "open"


def _fmt_dur(seconds: float) -> str:
    if seconds < 60:
        return "now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours = int(minutes // 60)
    if hours < 24:
        return f"{hours}h"
    return f"{int(hours // 24)}d"


def _fmt_dur_ago(seconds: float) -> str:
    return f"✗ exited {_fmt_dur(seconds)} ago"


def _to_int(s: str) -> Optional[int]:
    try:
        return int(s) if s else None
    except ValueError:
        return None


def _pcmd_basename(s: str) -> str:
    s = s.strip()
    return os.path.basename(s) if s else ""


def _row_to_dict(row: byobu.WindowRow, now: float) -> Optional[Dict]:
    wiki = row.wiki
    if not wiki:
        return None
    dead = row.dead == byobu.DEAD_FLAG
    started = _to_int(row.started)
    dead_time = _to_int(row.dead_time)
    activity = _to_int(row.activity)

    pcmd = _pcmd_basename(row.pcmd)
    out = {
        "wiki": wiki,
        "wiki_root": row.wiki_root,
        "window": row.window_name,
        "window_id": row.window_id,
        "tmux_session": row.session,
        "dead": dead,
        "started_at": started,
        "activity_at": activity,
        "dead_at": dead_time,
        "backend": row.backend.strip() or pcmd,
        "pcmd": pcmd,
        "_client_report": row.opencode_client,
    }
    if dead:
        died_at = dead_time if dead_time is not None else activity
        if died_at is not None:
            out["dead_at"] = died_at
            out["dead_seconds_ago"] = max(0, now - died_at)
            if started is not None:
                out["uptime_seconds"] = max(0, died_at - started)
    else:
        if started is not None:
            out["uptime_seconds"] = max(0, now - started)
        if activity is not None:
            out["inactive_seconds"] = max(0, now - activity)
    return out


def _print_table(title: str, headers: Dict[str, str], rows: List[Dict]) -> None:
    print(title, file=sys.stdout)
    if not rows:
        print("# (none)", file=sys.stdout)
        return
    width = {
        key: max(len(str(row.get(key, ""))) for row in rows + [headers])
        for key in headers
    }
    for values in [headers] + rows:
        print(
            "  ".join(str(values.get(key, "")).ljust(width[key]) for key in headers),
            file=sys.stdout,
        )


def _frontend_cells(rows: List[Dict]) -> List[Dict]:
    cells = []
    for row in rows:
        if row["dead"]:
            inactive = (
                _fmt_dur_ago(row["dead_seconds_ago"])
                if "dead_seconds_ago" in row
                else "✗ exited"
            )
        else:
            inactive = (
                _fmt_dur(row["inactive_seconds"]) if "inactive_seconds" in row else "-"
            )
        cells.append(
            {
                "window": row["window"],
                "tmux_session": row["tmux_session"],
                "state": _STATE_DISPLAY.get(row["state"], "?"),
                "uptime": _fmt_dur(row["uptime_seconds"])
                if "uptime_seconds" in row
                else "-",
                "inactive": inactive,
            }
        )
    return cells


def _display_title(title: str) -> str:
    title = textutil.sanitize_terminal_text(title)
    return title if len(title) <= _TITLE_WIDTH else title[: _TITLE_WIDTH - 1] + "…"


def _display_directory(directory: str) -> str:
    if not directory:
        return "-"
    return textutil.sanitize_terminal_text(str(Path(directory).resolve()))


def _session_cells(rows: List[Dict]) -> List[Dict]:
    cells = []
    for row in rows:
        cells.append(
            {
                "directory": _display_directory(row["directory"]),
                "window": row["window"],
                "session_id": row["session_id"] or "-",
                "focused": "yes" if row["focused"] else "no",
                "scope": row["scope"],
                "state": _SESSION_STATE_DISPLAY.get(row["state"], "?"),
                "title": _display_title(row["title"]),
            }
        )
    return cells


def _print_versions(view: Dict) -> None:
    headers = {"component": "COMPONENT", "version": "VERSION"}
    rows = [
        {"component": "CLI", "version": view["cli_version"]},
        {"component": "WIKI_FORMAT", "version": view["wiki_format_version"]},
    ]
    _print_table("VERSIONS", headers, rows)
    print(file=sys.stdout)


def _render_status(view: Dict) -> None:
    frontend_headers = {
        "window": "WINDOW",
        "tmux_session": "TMUX_SESSION",
        "state": "FRONTEND",
        "uptime": "UPTIME",
        "inactive": "LAST_ACTIVITY",
    }
    session_headers = {
        "window": "WINDOW",
        "directory": "DIRECTORY",
        "session_id": "SESSION_ID",
        "focused": "CURRENT",
        "scope": "SCOPE",
        "state": "SESSION",
        "title": "TITLE",
    }
    _print_versions(view)
    _print_table("FRONTENDS", frontend_headers, _frontend_cells(view["frontends"]))
    print(file=sys.stdout)
    _print_table("OPENCODE SESSIONS", session_headers, _session_cells(view["sessions"]))
    if view["server_error"]:
        print(
            f"[llmw] warning: OpenCode server 状态不可用: {view['server_error']}",
            file=sys.stderr,
        )


def _enumerate(now: float) -> List[Dict]:
    rows = [r for r in byobu.list_windows() if r.wiki]
    rows.sort(key=lambda r: (r.wiki, r.window_name))
    dicts = [d for d in (_row_to_dict(r, now) for r in rows) if d is not None]
    for d in dicts:
        d["state"] = _classify_state(d)
    return dicts


def _state_sorted(dicts: List[Dict]) -> List[Dict]:
    return sorted(
        dicts,
        key=lambda d: (_STATE_ORDER.get(d.get("state"), 1), d["wiki"], d["window"]),
    )


def render_tmux_line(dicts: List[Dict]) -> None:
    running = sum(1 for d in dicts if not d["dead"])
    dead = sum(1 for d in dicts if d["dead"])
    line = f"●{running}"
    if dead:
        line += f" ✗{dead}"
    print(line, file=sys.stdout)


def _parse_report(raw: str):
    try:
        return byobu.parse_client_report(raw), ""
    except (ValueError, KeyError, TypeError) as e:
        return None, str(e)


def _session_base(frontend: Dict, session_id: str, state: str) -> Dict:
    return {
        "wiki": frontend["wiki"],
        "window": frontend["window"],
        "tmux_session": frontend["tmux_session"],
        "session_id": session_id,
        "focused": False,
        "scope": "unknown",
        "state": state,
        "directory": frontend["wiki_root"],
        "title": "",
        "error": "",
    }


def _reported_session_row(
    frontend: Dict, session_id: str, focused: bool, data: Dict
) -> Dict:
    row = _session_base(frontend, session_id, data["states"][session_id])
    row["focused"] = focused
    info = data["infos"].get(session_id)
    if info is None:
        row["error"] = data["errors"].get(session_id, "")
        return row
    directory = info.get("location", {}).get("directory", "")
    wiki_root = data["roots"].get(session_id)
    expected_root = frontend.get("wiki_root")
    same_wiki = bool(
        wiki_root and expected_root and wiki_root == Path(expected_root).resolve()
    )
    row.update(
        {
            "wiki": wiki_root.name if wiki_root else "",
            "scope": "wiki" if same_wiki else "external",
            "directory": directory,
            "title": info.get("title") or "",
        }
    )
    return row


def _rows_for_frontend(
    frontend: Dict, report, report_error: str, data: Dict
) -> List[Dict]:
    if report is None:
        state = "invalid" if report_error else "unreported"
        return [_session_base(frontend, "", state)]
    session_ids = _reported_ids(report)
    if not session_ids:
        return [_session_base(frontend, "", "none")]
    current = report["current"]
    return [
        _reported_session_row(frontend, session_id, session_id == current, data)
        for session_id in session_ids
    ]


def _reported_ids(report) -> List[str]:
    """上报里的会话 ID：当前会话在前，其余是已打开的 tabs（去重）。"""
    if not report:
        return []
    current = report["current"]
    opened = [item for item in report["open"] if item != current]
    return ([current] if current else []) + opened


def _query_sessions(session_ids: List[str]):
    data = {
        "active": {},
        "infos": {},
        "roots": {},
        "states": {},
        "errors": {},
    }
    server_error = ""
    if session_ids:
        try:
            data["active"] = opencode.active_sessions()
        except LlmwError as e:
            server_error = str(e)

    for session_id in session_ids:
        if server_error:
            data["states"][session_id] = "unavailable"
            data["errors"][session_id] = server_error
            continue
        try:
            info = opencode.get_session(session_id)
            data["roots"][session_id] = opencode.session_wiki_root(info)
            data["infos"][session_id] = info
            active = session_id in data["active"]
            data["states"][session_id] = "working" if active else "idle"
        except OpenCodeSessionNotFound:
            data["states"][session_id] = "missing"
        except OpenCodeRequestFailed as e:
            data["states"][session_id] = "unavailable"
            data["errors"][session_id] = str(e)
    return data, server_error


def build_view(frontends: List[Dict]) -> Dict:
    reports = {
        d["window_id"]: _parse_report(d.get("_client_report", "")) for d in frontends
    }
    public_frontends = [
        {key: value for key, value in d.items() if key != "_client_report"}
        for d in frontends
    ]
    open_frontends = [d for d in public_frontends if d["state"] == "open"]
    session_ids = sorted(
        {
            session_id
            for frontend in open_frontends
            for session_id in _reported_ids(reports[frontend["window_id"]][0])
        }
    )
    session_data, server_error = _query_sessions(session_ids)

    sessions = []
    for frontend in open_frontends:
        report, report_error = reports[frontend["window_id"]]
        sessions.extend(
            _rows_for_frontend(frontend, report, report_error, session_data)
        )
    errors = [server_error] + list(session_data["errors"].values())
    return {
        "cli_version": __version__,
        "wiki_format_version": WIKI_FORMAT_VERSION,
        "frontends": public_frontends,
        "sessions": sessions,
        "server_error": "; ".join(dict.fromkeys(errors)) or None,
    }


def load_frontends() -> List[Dict]:
    return _state_sorted(_enumerate(time.time()))


def print_view(view: Dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(view, ensure_ascii=False, indent=2))
    else:
        _render_status(view)


def view_exit_code(view: Dict) -> int:
    return 2 if view["server_error"] else 0


def status(as_json: bool = False, tmux_line: bool = False) -> int:
    byobu.require_available()
    frontends = load_frontends()
    if tmux_line:
        render_tmux_line(frontends)
        return 0

    view = build_view(frontends)
    print_view(view, as_json)
    return view_exit_code(view)
