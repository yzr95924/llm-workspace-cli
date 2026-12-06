"""workspace 缺失时的降级 status：展示残留前端，并可交互清理缺失 workspace 下的窗口。"""

import sys
from pathlib import Path
from typing import Dict, List, Tuple

from llmw.errors import LlmwError
from llmw.wiki import byobu
from llmw.wiki.confirm import prompt_yes_no
from llmw.wiki.status import (
    build_view,
    load_frontends,
    print_view,
    render_tmux_line,
    view_exit_code,
)

_ORPHAN_CLEAN_HINT = (
    "[llmw] hint: TTY 下运行 `llmw status` 可交互清理缺失 workspace 下的残留窗口，"
    "或手动 `byobu-tmux kill-window -t @N`"
)


def _is_under(path_str: str, root: Path) -> bool:
    try:
        Path(path_str).relative_to(root)
    except ValueError:
        return False
    return True


def _orphan_scope(frontends: List[Dict], ws_path: Path) -> Tuple[List[Dict], int]:
    """返回 (缺失 workspace 下的窗口, 范围外的窗口数)。"""
    in_scope = [
        frontend
        for frontend in frontends
        if frontend.get("wiki_root") and _is_under(frontend["wiki_root"], ws_path)
    ]
    return in_scope, len(frontends) - len(in_scope)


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
    running_scope = sum(1 for frontend in in_scope if not frontend["dead"])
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
    for frontend in in_scope:
        if byobu.kill_window(frontend["window_id"]):
            killed += 1
        else:
            print(
                f"[llmw] warning: kill-window 失败 "
                f"({frontend['window_id']} {frontend['window']})",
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
    frontends = load_frontends()
    if not frontends:
        raise err

    running = sum(1 for frontend in frontends if not frontend["dead"])
    dead = len(frontends) - running
    print(
        f"[llmw] warning: workspace 未找到: {ws_path}；"
        f"tmux 中发现 {len(frontends)} 个残留前端（{running} 打开 / {dead} 已退出）",
        file=sys.stderr,
    )

    in_scope, skipped = _orphan_scope(frontends, ws_path)

    if tmux_line:
        render_tmux_line(frontends)
        print(_ORPHAN_CLEAN_HINT, file=sys.stderr)
        return 0

    view = build_view(frontends)
    exit_code = view_exit_code(view)
    print_view(view, as_json)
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
