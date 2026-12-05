"""llmw status — 分别展示 tmux 前端与客户端当前关联的 OpenCode session。

tmux 窗口表是前端真源；@llmw_opencode_client 是 TUI 插件写入的临时报告。
server 提供执行状态；两者只在展示层组合，不建立持久 session 映射。
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from llmw.errors import (
    ByobuNotFound,
    LlmwError,
    OpenCodeRequestFailed,
    OpenCodeSessionNotFound,
)
from llmw.wiki import byobu, opencode
from llmw.wiki.confirm import prompt_yes_no

_ORPHAN_CLEAN_HINT = (
    "[llmw] hint: TTY 下运行 `llmw status` 可交互清理缺失 workspace 下的残留窗口，"
    "或手动 `byobu-tmux kill-window -t @N`"
)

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
                "wiki": row["wiki"],
                "window": row["window"],
                "tmux_session": row["tmux_session"],
                "backend": row.get("backend") or "-",
                "state": _STATE_DISPLAY.get(row["state"], "?"),
                "uptime": _fmt_dur(row["uptime_seconds"])
                if "uptime_seconds" in row
                else "-",
                "inactive": inactive,
            }
        )
    return cells


def _display_title(title: str) -> str:
    title = opencode.sanitize_terminal_text(title)
    return title if len(title) <= _TITLE_WIDTH else title[: _TITLE_WIDTH - 1] + "…"


def _session_cells(rows: List[Dict]) -> List[Dict]:
    cells = []
    for row in rows:
        cells.append(
            {
                "wiki_or_directory": opencode.sanitize_terminal_text(row["directory"])
                if row["scope"] == "external"
                else row["wiki"],
                "window": row["window"],
                "session_id": row["session_id"] or "-",
                "focused": "yes" if row["focused"] else "no",
                "scope": row["scope"],
                "state": _SESSION_STATE_DISPLAY.get(row["state"], "?"),
                "title": _display_title(row["title"]),
            }
        )
    return cells


def _render_status(view: Dict) -> None:
    frontend_headers = {
        "wiki": "WIKI",
        "window": "WINDOW",
        "tmux_session": "TMUX_SESSION",
        "backend": "BACKEND",
        "state": "STATE",
        "uptime": "UPTIME",
        "inactive": "INACTIVE",
    }
    session_headers = {
        "wiki_or_directory": "WIKI_OR_DIRECTORY",
        "window": "WINDOW",
        "session_id": "SESSION_ID",
        "focused": "FOCUSED",
        "scope": "SCOPE",
        "state": "STATE",
        "title": "TITLE",
    }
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


def _render_tmux_line(dicts: List[Dict]) -> None:
    running = sum(1 for d in dicts if not d["dead"])
    dead = sum(1 for d in dicts if d["dead"])
    line = f"●{running}"
    if dead:
        line += f" ✗{dead}"
    print(line, file=sys.stdout)


def _parse_report(raw: str):
    try:
        return opencode.parse_client_report(raw), ""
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
    current = report["current"]
    opened = report["open"]
    session_ids = ([current] if current else []) + [
        item for item in opened if item != current
    ]
    if not session_ids:
        return [_session_base(frontend, "", "none")]
    return [
        _reported_session_row(frontend, session_id, session_id == current, data)
        for session_id in session_ids
    ]


def _reported_ids(report) -> List[str]:
    if not report:
        return []
    current = report["current"]
    return ([current] if current else []) + report["open"]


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


def _build_view(frontends: List[Dict]) -> Dict:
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
        "frontends": public_frontends,
        "sessions": sessions,
        "server_error": "; ".join(dict.fromkeys(errors)) or None,
    }


def _load_frontends() -> List[Dict]:
    return _state_sorted(_enumerate(time.time()))


def _print_view(view: Dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(view, ensure_ascii=False, indent=2))
    else:
        _render_status(view)


def _view_exit_code(view: Dict) -> int:
    return 2 if view["server_error"] else 0


def status(as_json: bool = False, tmux_line: bool = False) -> int:
    if not byobu.byobu_available():
        raise ByobuNotFound(
            "byobu-tmux 不在 PATH",
            hint="安装 byobu（如 apt install byobu / brew install byobu）",
        )
    frontends = _load_frontends()
    if tmux_line:
        _render_tmux_line(frontends)
        return 0

    view = _build_view(frontends)
    _print_view(view, as_json)
    return _view_exit_code(view)


def _is_under(path_str: str, root: Path) -> bool:
    try:
        Path(path_str).relative_to(root)
    except ValueError:
        return False
    return True


def _print_orphan_scope(skipped: int, in_scope: List[Dict]) -> None:
    if skipped:
        print(
            f"[llmw] {skipped} 个窗口不属于缺失的 workspace（其他 workspace / 旧版未打标），"
            "不自动清理",
            file=sys.stderr,
        )
    if not in_scope:
        print("[llmw] 无缺失 workspace 下的窗口可清理", file=sys.stderr)


def _confirm_orphan_cleanup(in_scope: List[Dict]) -> bool:
    if not sys.stdin.isatty():
        print(_ORPHAN_CLEAN_HINT, file=sys.stderr)
        return False
    running_scope = sum(1 for d in in_scope if not d["dead"])
    prompt = (
        f"将清理缺失 workspace 下的 {len(in_scope)} 个窗口"
        f"（{running_scope} 个打开的前端将被关闭 / "
        f"{len(in_scope) - running_scope} 个已退出残留），"
        "确认？[y/N]: "
    )
    if not prompt_yes_no(prompt):
        print("[llmw] 取消")
        return False
    return True


def _kill_orphan_windows(in_scope: List[Dict]) -> None:
    killed = 0
    for d in in_scope:
        if byobu.kill_window(d["window_id"]):
            killed += 1
        else:
            print(
                f"[llmw] warning: kill-window 失败 ({d['window_id']} {d['window']})",
                file=sys.stderr,
            )
    print(f"[llmw] ✓ 已清理 {killed}/{len(in_scope)} 个残留窗口", file=sys.stdout)


def status_orphan(
    ws_path: Path,
    err: LlmwError,
    as_json: bool = False,
    tmux_line: bool = False,
) -> int:
    """workspace 缺失时的降级路径（仅隐式默认路径解析失败时；显式路径仍硬报错）。"""
    if not byobu.byobu_available():
        raise err
    frontends = _load_frontends()
    if not frontends:
        raise err

    running = sum(1 for d in frontends if not d["dead"])
    dead = len(frontends) - running
    print(
        f"[llmw] warning: workspace 未找到: {ws_path}；"
        f"tmux 中发现 {len(frontends)} 个残留前端（{running} 打开 / {dead} 已退出）",
        file=sys.stderr,
    )

    in_scope = [
        d
        for d in frontends
        if d.get("wiki_root") and _is_under(d["wiki_root"], ws_path)
    ]
    skipped = len(frontends) - len(in_scope)

    if tmux_line:
        _render_tmux_line(frontends)
        print(_ORPHAN_CLEAN_HINT, file=sys.stderr)
        return 0

    view = _build_view(frontends)
    exit_code = _view_exit_code(view)
    _print_view(view, as_json)
    if as_json:
        print(_ORPHAN_CLEAN_HINT, file=sys.stderr)
        return exit_code

    _print_orphan_scope(skipped, in_scope)
    if not in_scope:
        return exit_code
    if not _confirm_orphan_cleanup(in_scope):
        return exit_code
    _kill_orphan_windows(in_scope)
    return exit_code
