"""wiki enter — 启动 OpenCode 前端（backend 由 workspace_local.toml#enter_cli 选）。

backend 启动只传 wiki 目录；AGENTS.md（含 @import 展开）由 agent 原生加载。
session 的创建、切换和恢复由 OpenCode 管理；窗口与后缀只标识 tmux 前端。

TTY 下原地启动：接管当前 tmux 窗口（rename 为 <wiki>-<suffix> + @llmw_* 打标），agent 作为
子进程接管当前 pane，退出后撤标 + 恢复窗口名。llmw 必须是父进程而不是 exec——exec 之后没有
时机做还原。tmux 外原地启动无窗口可打标，status 不显示。

非 TTY（脚本 / agent 工具）或 --new-window → 开 tmux 窗口：窗口开在当前 session；tmux 外按可见
session 数选路（0/≥2 兜底 llm_workspace + attach）；fire-and-forget：建成返回 0（tmux 外
attach 失败除外）。窗口原语见 byobu.py。
"""

import os
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

from llmw.backends import (
    DEFAULT_BACKEND,
    KNOWN_BACKENDS,
    build_backend_argv,
    build_backend_env,
)
from llmw.errors import (
    AgentLaunchFailed,
    AgentNotFound,
    ByobuCommandFailed,
    ByobuNotFound,
    WikiDirMissing,
)
from llmw.wiki import byobu
from llmw.wiki.manager import resolve_wiki_path
from llmw.workspace import local_store


class _TargetSession(NamedTuple):
    session: str
    ensure: bool
    outside: bool  # llmw 进程不在 tmux 内（attach 决策）
    reuse_sole: bool  # tmux 外复用唯一可见 session（透明文案用）


class LaunchSpec(NamedTuple):
    """一次 enter 的启动上下文：两模式共用，避免同组参数跨函数重复传递。"""

    wiki_path: Path
    name: str
    window_name: str
    cmd: List[str]
    backend: str
    in_place: bool
    env: Dict[str, str]


def _select_target_session() -> _TargetSession:
    cur = byobu.current_session()
    if cur is not None:
        return _TargetSession(cur, False, False, False)
    visible = byobu.visible_sessions()
    if len(visible) == 1:
        # 恰一个可见 session：直接开入（不建第二个——第二个会把裸 byobu 直达变成菜单）
        return _TargetSession(visible[0], False, True, True)
    # 0 → 总得建一个；≥2 → 有歧义不猜（选哪个都是替用户做主）
    return _TargetSession(byobu.BYOBU_SESSION, True, True, False)


def _print_dry_run_context(
    workspace_root: Path, spec: LaunchSpec, explicit: bool, agents_md: Path
) -> None:
    # backend 既可能是默认也可能是显式配置——suffix 据 explicit 如实标注来源
    suffix = "(workspace_local.toml#enter_cli)" if explicit else "（默认）"
    print(f"[llmw] workspace: {workspace_root}", file=sys.stdout)
    print(f"[llmw] wiki:      {spec.name} ({spec.wiki_path})", file=sys.stdout)
    print(f"[llmw] backend:   {spec.backend} {suffix}", file=sys.stdout)
    print(
        "[llmw] (模型由 agent 内部自由切换；AGENTS.md 由 agent 原生加载)",
        file=sys.stdout,
    )
    if agents_md.is_file():
        print(
            f"[llmw] AGENTS.md: ✓ found ({agents_md.stat().st_size} bytes)",
            file=sys.stdout,
        )
    else:
        print("[llmw] AGENTS.md: ✗ missing", file=sys.stdout)


def _print_dry_run_head(spec: LaunchSpec) -> None:
    print("[llmw] cmd:", file=sys.stdout)
    print(f"  {' '.join(spec.cmd)}", file=sys.stdout)
    print(
        f"[llmw] env: {byobu.format_env_prefix(spec.env)}"
        "（命令前缀注入，兼容 tmux ≥2.7）",
        file=sys.stdout,
    )


def _print_dry_run_in_place(spec: LaunchSpec) -> None:
    print(
        "[llmw] spawn: 原地启动（llmw 作父进程，阻塞至 agent 退出，退出码来自 agent）",
        file=sys.stdout,
    )
    print(
        f"[llmw]   接管: 当前 tmux 窗口 rename 为 {spec.window_name} + 打标；"
        "tmux 外原地启动无窗口、不打标",
        file=sys.stdout,
    )
    print(
        "[llmw]   复用: 当前 session 有同名带标活窗（backend 相符）"
        " → select-window 跳转，不启动",
        file=sys.stdout,
    )
    print(
        "[llmw]   退出: 撤标 + 恢复窗口名（automatic-rename 原为 on 恢复自动，"
        "手动命名恢复原名）",
        file=sys.stdout,
    )


def _print_dry_run_window(spec: LaunchSpec) -> None:
    print(
        f"[llmw] window: {spec.window_name}（作用域 = 当前 tmux session；"
        "不在 tmux 内 → 恰一个可见 session 直接在其中开窗，"
        f"否则兜底 {byobu.BYOBU_SESSION} + attach）",
        file=sys.stdout,
    )
    print(
        "[llmw]   复用: 窗口名 + @llmw_wiki + @llmw_backend + 非 dead 四条件命中"
        " → select-window，不新建；backend 不符 → 拒绝（先 stop 或换 --window-suffix）",
        file=sys.stdout,
    )
    print("[llmw]   新建: 无带标同名窗口时将执行", file=sys.stdout)
    quoted = " ".join(shlex.quote(a) for a in spec.cmd)
    print(
        f"  byobu-tmux new-window -t <session> -P -F '#{{window_id}}' "
        f"-n {spec.window_name} -c {spec.wiki_path} "
        f"{byobu.format_env_prefix(spec.env)} {quoted}",
        file=sys.stdout,
    )
    print(
        "  byobu-tmux set-option -w -u -t @N @llmw_opencode_client",
        file=sys.stdout,
    )
    print(
        f"  byobu-tmux set-option -w -t @N @llmw_wiki {spec.name} "
        f"&& set-option -w -t @N @llmw_started $(date +%s) "
        f"&& set-option -w -t @N @llmw_backend {spec.backend} "
        f"&& set-option -w -t @N @llmw_wiki_root {spec.wiki_path}",
        file=sys.stdout,
    )


def _print_dry_run_plan(
    workspace_root: Path, spec: LaunchSpec, explicit: bool, agents_md: Path
) -> None:
    _print_dry_run_context(workspace_root, spec, explicit, agents_md)
    _print_dry_run_head(spec)
    if spec.in_place:
        _print_dry_run_in_place(spec)
    else:
        _print_dry_run_window(spec)
    print("[llmw] --dry-run: 未执行", file=sys.stdout)


def _report_reuse(window_name: str) -> None:
    print(
        f"[llmw] ✓ 复用已有前端窗口 '{window_name}'",
        file=sys.stdout,
    )


def _report_collected() -> None:
    print("[llmw]   （同名已退出残留窗口已清理）", file=sys.stdout)


def _report_spawn_result(
    target: _TargetSession,
    window_name: str,
    created: bool,
    collected: bool,
) -> None:
    if created:
        print(
            f"[llmw] ✓ 已在 tmux session '{target.session}' 新建窗口 '{window_name}'",
            file=sys.stdout,
        )
        if target.reuse_sole:
            print(
                "[llmw]   （tmux 外唯一可见 session，窗口直接开入其中，"
                f"不建 {byobu.BYOBU_SESSION}）",
                file=sys.stdout,
            )
        if collected:
            _report_collected()
    else:
        _report_reuse(window_name)


def _spawn(spec: LaunchSpec) -> int:
    """launch 收口：原地启动 / 开窗复用 + 打标。"""
    if spec.in_place:
        return _run_in_place(spec)

    target = _select_target_session()
    created, _, collected = byobu.spawn_window(
        byobu.SpawnSpec(
            session=target.session,
            window_name=spec.window_name,
            wiki=spec.name,
            cwd=str(spec.wiki_path),
            cmd_argv=spec.cmd,
            env=spec.env,
            backend=spec.backend,
            ensure=target.ensure,
        )
    )
    _report_spawn_result(target, spec.window_name, created, collected)
    if target.outside:
        # 非 TTY（脚本）只建不 attach，打印 hint
        if sys.stdout.isatty():
            if not byobu.attach_session(target.session):
                raise ByobuCommandFailed(
                    f"attach session '{target.session}' 失败（窗口已创建）",
                    hint=f"手动 `byobu attach -t {target.session}` 查看；"
                    "窗口状态可用 `llmw status` 检查",
                )
        else:
            print(
                f"[llmw] 查看窗口: byobu attach -t {target.session}",
                file=sys.stdout,
            )
    return 0


def _jump_to_existing(current: byobu.CurrentWindow, spec: LaunchSpec) -> bool:
    """同名带标活窗 → 跳转（True = 已跳转）；本窗口上的标签视为上次残留，不跳。"""
    found = byobu.find_tagged_window(
        current.session, spec.window_name, spec.name, spec.backend
    )
    if found is None or found[0] == current.window_id:
        # None = 无同名活窗；window_id 命中 = 本窗口的旧标签（agent 不可能正在本 pane 跑）
        return False
    reuse_wid, collected = byobu.reuse_or_collect(
        current.session, spec.window_name, spec.name, spec.backend
    )
    if reuse_wid is not None:
        _report_reuse(spec.window_name)
        return True
    if collected:
        _report_collected()
    return False


def _run_in_place(spec: LaunchSpec) -> int:
    """原地启动：接管当前窗口（tmux 内）→ 等 agent 退出 → 撤标 + 恢复窗口名。

    llmw 必须是父进程而不是 exec：exec 之后没有时机做还原。SIGINT 在接管前设为忽略
    （接管后任何 Ctrl-C 都会留下改过名 / 带标的窗口）；子进程经 preexec_fn 复位 SIG_DFL
    ——SIG_IGN 会跨 exec 继承，不复位 agent 就收不到 Ctrl-C。
    """
    current = byobu.current_window()
    if current is not None and _jump_to_existing(current, spec):
        return 0

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(spec.wiki_path)
    name_state = None
    if current is not None:
        name_state = byobu.adopt_window(
            current.window_id,
            spec.window_name,
            spec.name,
            spec.backend,
            str(spec.wiki_path),
        )

    env = {**os.environ, **spec.env}
    try:
        proc = subprocess.Popen(
            spec.cmd,
            env=env,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
    except OSError as e:
        if current is not None:
            byobu.release_window(current.window_id, name_state)
        raise AgentLaunchFailed(
            f"{spec.cmd[0]} 启动失败: {e}",
            hint="检查 agent CLI 可执行权限；可用 --dry-run 查看命令",
        ) from e
    try:
        rc = proc.wait()
    finally:
        if current is not None:
            byobu.release_window(current.window_id, name_state)
    # 被信号杀死按 shell 惯例折算 128+n
    return 128 - rc if rc < 0 else rc


def _warn_missing_context(name: str, agents_md: Path, meta_p: Path) -> None:
    if not agents_md.is_file():
        print(
            f"[llmw] warning: wiki '{name}' 缺少 AGENTS.md，session 启动后将没有 schema 上下文",
            file=sys.stderr,
        )
    if not meta_p.is_file():
        print(f"[llmw] warning: wiki '{name}' 缺少 wiki_metadata.toml", file=sys.stderr)


def _resolve_backend(workspace_root: Path) -> Tuple[str, bool]:
    """选 backend：非法值 warning + 回退默认（不静默吞用户意图）。

    返回 (backend, explicit)：explicit = 生效 backend 来自 workspace_local.toml
    显式配置（False = 走默认或非法值回退）。enter 文案据此区分"（默认）"与配置来源。
    """
    local = local_store.load(workspace_root)
    configured = local.enter_cli
    backend = configured or DEFAULT_BACKEND
    if backend not in KNOWN_BACKENDS:
        print(
            f"[llmw] warning: workspace_local.toml#enter_cli 值 '{backend}' 不在白名单，"
            f"已回退 {DEFAULT_BACKEND}（可选: {', '.join(sorted(KNOWN_BACKENDS))}）",
            file=sys.stderr,
        )
        backend = DEFAULT_BACKEND
    return backend, configured == backend


def _has_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _check_enter_env(agent_bin: str, dry_run: bool, need_byobu: bool = True) -> None:
    if dry_run:
        return
    if need_byobu and not byobu.byobu_available():
        raise ByobuNotFound(
            "byobu-tmux 不在 PATH",
            hint="安装 byobu（如 apt install byobu / brew install byobu），然后重试",
        )
    if shutil.which(agent_bin) is None:
        raise AgentNotFound(
            f"{agent_bin} 不在 PATH",
            hint="安装或加到 PATH 后重试；可用 --dry-run 看命令",
        )


def enter(
    workspace_root: Path,
    name: str,
    dry_run: bool = False,
    window_suffix: Optional[str] = None,
    new_window: bool = False,
) -> int:
    wiki_path = resolve_wiki_path(workspace_root, name)

    if not wiki_path.is_dir():
        raise WikiDirMissing(
            f"wiki 子目录不存在: {wiki_path}",
            hint="可能被外部 rm；可 `git checkout` 恢复或重新 add",
        )

    agents_md = wiki_path / "AGENTS.md"
    meta_p = wiki_path / "wiki_metadata.toml"
    _warn_missing_context(name, agents_md, meta_p)

    backend, explicit = _resolve_backend(workspace_root)
    in_place = not new_window and _has_tty()
    # 原地启动在 tmux 外不需要 byobu；tmux 内要改名 / 打标
    need_byobu = (not in_place) or bool(os.environ.get("TMUX"))
    _check_enter_env(backend, dry_run, need_byobu=need_byobu)  # backend 值即二进制名

    spec = LaunchSpec(
        wiki_path=wiki_path,
        name=name,
        window_name=_window_name(name, window_suffix),
        cmd=build_backend_argv(backend, wiki_path),
        backend=backend,
        in_place=in_place,
        env=build_backend_env(backend, wiki_path, os.environ),
    )
    if dry_run:
        _print_dry_run_plan(workspace_root, spec, explicit, agents_md)
        return 0
    return _spawn(spec)


def _window_name(wiki: str, window_suffix: Optional[str]) -> str:
    return byobu.window_name_for(wiki, window_suffix or "main")
