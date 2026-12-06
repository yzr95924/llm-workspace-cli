"""OpenCode 前端窗口操作：close / interrupt，以及 rename 前的活跃窗口预检。

tmux 窗口表是前端真源（@llmw_* 标签）；interrupt 只对当前聚焦且仍属于目标 wiki 的 session 生效。
"""

import sys
from typing import List, Optional

from llmw import textutil
from llmw.errors import (
    ByobuCommandFailed,
    ConfirmationRequired,
    MultipleMatchingWindows,
    NoMatchingWindow,
    SessionNotReported,
    SessionOutsideWiki,
    WikiSessionActive,
)
from llmw.wiki import byobu, opencode
from llmw.wiki.confirm import prompt_yes_no
from llmw.wiki.registry import resolve_wiki_path


def format_window_list(rows: List[byobu.WindowRow], session_label: str) -> str:
    return "\n".join(
        f"  {row.window_name}  ({session_label} {row.session}, {row.window_id})"
        for row in rows
    )


def matching_windows(name: str, window_suffix: Optional[str]) -> List[byobu.WindowRow]:
    """按 wiki 名（可选 --window-suffix）定位前端窗口；0 个或多个都报错。"""
    byobu.require_available()
    window_name = byobu.window_name_for(name, window_suffix) if window_suffix else None
    candidates = [
        row
        for row in byobu.list_windows()
        if row.wiki == name and (window_name is None or row.window_name == window_name)
    ]
    if not candidates:
        raise NoMatchingWindow(
            f"wiki '{name}' 没有匹配的前端窗口",
            hint="运行 `llmw status` 查看所有前端",
        )
    if len(candidates) > 1:
        raise MultipleMatchingWindows(
            f"wiki '{name}' 有 {len(candidates)} 个匹配的前端窗口：\n"
            f"{format_window_list(candidates, 'tmux session')}",
            hint="加 --window-suffix=SUFFIX 指定目标窗口（如 --window-suffix=ingest）",
        )
    return candidates


def ensure_no_active_windows(old: str) -> None:
    """rename 预检硬阻断：tmux 窗口带 @llmw_wiki 标，rename 后标签失联（close/status
    定位不到），且窗内 agent 持旧 cwd 会往 registry 不再认识的路径持续写入。"""
    if not byobu.byobu_available():
        return
    active = [row for row in byobu.list_windows() if row.wiki == old]
    if not active:
        return
    raise WikiSessionActive(
        f"wiki '{old}' 有 {len(active)} 个前端窗口（含已退出残留）:\n"
        f"{format_window_list(active, 'session')}",
        hint=f"先运行 `llmw wiki --name={old} close`（多窗口用 --window-suffix 消歧）再 rename",
    )


def _confirm_action(prompt: str, non_tty_message: str) -> bool:
    if not sys.stdin.isatty():
        raise ConfirmationRequired(
            non_tty_message,
            hint="加 --yes 或在 TTY 下手动确认",
        )
    return prompt_yes_no(prompt)


def close(
    name: str,
    window_suffix: Optional[str] = None,
    yes: bool = False,
) -> int:
    row = matching_windows(name, window_suffix)[0]
    wid, wname, session = row.window_id, row.window_name, row.session
    dead = row.dead == byobu.DEAD_FLAG

    status_desc = "清理已退出残留" if dead else "关闭客户端"
    prompt = (
        f"将关闭前端窗口 '{wname}'（wiki '{name}'，{status_desc}），"
        "不调用 OpenCode interrupt/delete，确认？[y/N]: "
    )
    if not yes and not _confirm_action(prompt, "非 TTY 下 close 需要 --yes 确认"):
        print("[llmw] 取消")
        return 0
    if not byobu.kill_window(wid):
        raise ByobuCommandFailed(
            f"kill-window 失败 (window={wid})",
            hint="窗口可能已被外部关闭；运行 `llmw status` 确认",
        )
    suffix_note = "（已退出残留）" if dead else ""
    print(
        f"[llmw] ✓ 已关闭前端窗口 '{wname}' (tmux session '{session}'){suffix_note}；"
        "未调用 OpenCode interrupt/delete",
        file=sys.stdout,
    )
    return 0


def _current_session_id(row: byobu.WindowRow) -> str:
    if row.dead == byobu.DEAD_FLAG:
        raise SessionNotReported(
            "前端窗口已退出，没有可中断的当前 session",
            hint="运行 `llmw status` 确认前端状态",
        )
    try:
        report = byobu.parse_client_report(row.opencode_client)
    except (ValueError, KeyError, TypeError) as e:
        raise SessionNotReported(
            "当前 session 报告无效",
            hint="确认 llmw-wiki TUI 插件已加载，并重新打开前端",
        ) from e
    if not report or not report["current"]:
        raise SessionNotReported(
            "客户端尚未上报当前 OpenCode session",
            hint="确认当前 TUI 路由为 session，并已加载 llmw-wiki TUI 插件",
        )
    return report["current"]


def _interrupt_target(expected_root, name: str, row: byobu.WindowRow):
    session_id = _current_session_id(row)
    session = opencode.get_session(session_id)
    session_root = opencode.session_wiki_root(session)
    if session_root != expected_root:
        directory = textutil.sanitize_terminal_text(
            session.get("location", {}).get("directory", "")
        )
        raise SessionOutsideWiki(
            f"当前 session 目录为 {directory}，不属于 wiki '{name}'",
            hint="在 OpenCode 中切回目标 wiki 的 session，或使用 OpenCode 原生 interrupt",
        )
    return session_id, session


def interrupt(
    workspace_root,
    name: str,
    window_suffix: Optional[str] = None,
    yes: bool = False,
) -> int:
    expected_root = resolve_wiki_path(workspace_root, name).resolve()
    row = matching_windows(name, window_suffix)[0]
    session_id, session = _interrupt_target(expected_root, name, row)
    display_title = (
        textutil.sanitize_terminal_text(session.get("title") or "") or "(untitled)"
    )
    prompt = (
        f"将中断 wiki '{name}' 前端 '{row.window_name}' 的当前 session：\n"
        f"  title: {display_title}\n"
        f"  sessionID: {session_id}\n"
        "只中断当前执行，保留窗口和 session，确认？[y/N]: "
    )
    if not yes and not _confirm_action(prompt, "非 TTY 下 interrupt 需要 --yes 确认"):
        print("[llmw] 取消")
        return 0
    if not opencode.interrupt(session_id):
        print(
            f"[llmw] session '{session_id}' 当前没有正在执行的任务",
            file=sys.stdout,
        )
        return 0
    print(
        f"[llmw] ✓ 已中断 OpenCode session '{session_id}'；前端窗口保留",
        file=sys.stdout,
    )
    return 0
