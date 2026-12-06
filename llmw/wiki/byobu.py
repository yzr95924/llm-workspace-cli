"""byobu/tmux 薄封装 + 开窗编排（spawn / 复用 / 打标 / 枚举 / session 可见性）。

无自建账本——tmux 窗口表即注册表（打标 @llmw_*）。兼容 tmux ≥ 2.7。
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import time
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from llmw.errors import (
    ByobuCommandFailed,
    ByobuNotFound,
    InvalidWindowSuffix,
    WindowBackendMismatch,
)

_BYOBU_BIN = "byobu-tmux"
# 兜底 session 名；禁含 `-`、禁 `_` 开头——byobu-select-session 菜单按此隐藏，
# 违规名会被裸 byobu 挡在直达门外
BYOBU_SESSION = "llm_workspace"

# pane_dead 字面量：消费端统一引此，不裸比较 "1"
DEAD_FLAG = "1"

# tmux 布尔 option 取值（automatic-rename 等）：同上，不裸比较
OPTION_ON = "1"

# 窗口标签名：设置与撤除共用同一份，新增 tag 忘撤 = 标签残留
_WINDOW_META_TAGS = ("@llmw_wiki", "@llmw_started", "@llmw_backend", "@llmw_wiki_root")
_CLIENT_REPORT_TAG = "@llmw_opencode_client"
_WINDOW_TAGS = (*_WINDOW_META_TAGS, _CLIENT_REPORT_TAG)

# 最近一次失败命令的 stderr（单线程 CLI）——供异常消息带真实报错
_LAST_STDERR = ""

_SUFFIX_RE = re.compile(r"^[a-z0-9_-]{1,16}$")
_WINDOW_NAME_MAX = 40

# 只剥 OSC 标题序列，不动其它 ANSI（byobu wrapper 每次调用都前置标题序列，污染解析）
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

# 列序只在本类与 _LIST_FORMAT 维护
_LIST_FORMAT = (
    "#{session_name}\t#{window_id}\t#{window_name}\t#{window_activity}\t"
    "#{pane_dead}\t#{pane_dead_time}\t#{@llmw_wiki}\t#{@llmw_started}\t"
    "#{@llmw_backend}\t#{pane_current_command}\t#{@llmw_wiki_root}\t"
    "#{@llmw_opencode_client}"
)


class WindowRow(NamedTuple):
    """解析行；字段序 = _LIST_FORMAT 列序。"""

    session: str
    window_id: str
    window_name: str
    activity: str
    dead: str
    dead_time: str
    wiki: str
    started: str
    backend: str
    pcmd: str
    # 旧版 CLI 开的窗口无 @llmw_wiki_root → 空；status_orphan 对空值不自动清理
    wiki_root: str = ""
    opencode_client: str = ""


class SpawnSpec(NamedTuple):
    session: str
    window_name: str
    wiki: str
    cwd: str
    cmd_argv: List[str]
    env: Dict[str, str]
    backend: str
    ensure: bool = False


class WindowNameState(NamedTuple):
    """接管前的窗口名现场（release_window 据此还原）。"""

    name: str
    auto_rename: str


class CurrentWindow(NamedTuple):
    """当前 pane 所属窗口（原地接管定位用）。"""

    session: str
    window_id: str


def byobu_available() -> bool:
    return shutil.which(_BYOBU_BIN) is not None


def require_available(hint: Optional[str] = None) -> None:
    """byobu-tmux 不在 PATH → ByobuNotFound；hint 缺省为安装指引。"""
    if byobu_available():
        return
    raise ByobuNotFound(
        "byobu-tmux 不在 PATH",
        hint=hint or "安装 byobu（如 apt install byobu / brew install byobu）",
    )


def parse_client_report(raw: str) -> Optional[Dict[str, object]]:
    """解析 TUI 插件写在 @llmw_opencode_client 里的 JSON；空值 → None。"""
    if not raw:
        return None
    value = json.loads(raw)
    current = value["current"]
    opened = value["open"]
    if (
        not isinstance(current, str)
        or not isinstance(opened, list)
        or not all(isinstance(item, str) for item in opened)
    ):
        raise ValueError("invalid OpenCode client report")
    return {"current": current, "open": opened}


def _tmux_detail() -> str:
    """最近一次失败命令的 stderr 片段，供异常消息附带；无则空串。"""
    return f"（tmux: {_LAST_STDERR}）" if _LAST_STDERR else ""


def window_name_for(wiki: str, suffix: str) -> str:
    if not _SUFFIX_RE.match(suffix):
        raise InvalidWindowSuffix(
            f"window suffix '{suffix}' 非法",
            hint="suffix 须匹配 ^[a-z0-9_-]{1,16}$（如 main / ingest / index）",
        )
    name = f"{wiki}-{suffix}"
    if len(name) > _WINDOW_NAME_MAX:
        raise InvalidWindowSuffix(
            f"窗口名 '{name}' 过长 ({len(name)} > {_WINDOW_NAME_MAX})",
            hint="缩短 wiki 名或 suffix",
        )
    return name


def _run(args: List[str]) -> "subprocess.CompletedProcess[str]":
    """调 byobu-tmux；returncode 为准，stdout 统一剥 OSC（否则污染 -p / -F / list-* 解析）。"""
    global _LAST_STDERR
    p = subprocess.run(
        [_BYOBU_BIN] + args,
        capture_output=True,
        text=True,
        check=False,
    )
    p.stdout = _OSC_RE.sub("", p.stdout)
    if p.returncode != 0:
        _LAST_STDERR = _OSC_RE.sub("", p.stderr).strip()
    return p


def current_session() -> Optional[str]:
    if not os.environ.get("TMUX"):
        return None
    p = _run(["display-message", "-p", "#S"])
    return p.stdout.strip() if p.returncode == 0 else None


def has_session(name: str) -> bool:
    return _run(["has-session", "-t", name]).returncode == 0


def visible_sessions() -> List[str]:
    """裸 byobu 菜单可见的 session 名（隐藏 `_` 开头与含 `-`，口径与菜单对齐）。

    不对齐的话分组残影会把"唯一真实 session"场景顶成 ≥2。
    """
    p = _run(["list-sessions", "-F", "#{session_name}"])
    if p.returncode != 0:
        return []
    return [
        s for s in p.stdout.splitlines() if s and not s.startswith("_") and "-" not in s
    ]


def _window_id(p: "subprocess.CompletedProcess[str]") -> Optional[str]:
    if p.returncode != 0:
        return None
    return p.stdout.strip() or None


def _new_window_id(
    prefix: List[str], window_name: str, cwd: str, shell_cmd: str
) -> Optional[str]:
    return _window_id(
        _run(
            prefix
            + ["-P", "-F", "#{window_id}", "-n", window_name, "-c", cwd]
            + [shell_cmd]
        )
    )


def new_session(
    session: str, window_name: str, cwd: str, shell_cmd: str
) -> Optional[str]:
    """一步建成 session + 首窗口（避免留裸 shell 窗口）；失败 → None。"""
    return _new_window_id(
        ["new-session", "-d", "-s", session], window_name, cwd, shell_cmd
    )


def new_window(
    session: str, window_name: str, cwd: str, shell_cmd: str
) -> Optional[str]:
    """在指定 session 开窗口；失败 → None。

    必须 `-t <session>:` 带冒号：无冒号时数字 session 名会被窗口 index 匹配抢先报 in use。
    """
    return _new_window_id(
        ["new-window", "-t", f"{session}:"], window_name, cwd, shell_cmd
    )


def find_tagged_window(
    session: str, window_name: str, wiki: str, backend: str
) -> Optional[Tuple[str, bool, bool]]:
    """按窗口名 + @llmw_wiki + @llmw_backend 判复用；返回 (id, dead, backend_matches)。

    老窗口无 backend 标 = 不符（状态不明不猜）；处置由调用方做。
    """
    p = _run(
        [
            "list-windows",
            "-t",
            session,
            "-F",
            "#{window_id}\t#{window_name}\t#{@llmw_wiki}\t#{pane_dead}\t#{@llmw_backend}",
        ]
    )
    if p.returncode != 0:
        return None
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        wid, wname, tag, dead, tagged_backend = (
            parts[0],
            parts[1],
            parts[2],
            parts[3],
            parts[4],
        )
        if wname == window_name and tag == wiki:
            return wid, dead == DEAD_FLAG, tagged_backend == backend
    return None


def select_window(window_id: str) -> bool:
    return _run(["select-window", "-t", window_id]).returncode == 0


def current_window() -> Optional[CurrentWindow]:
    """当前 pane 所属的 session + 窗口 id；不在 tmux 内 / 查询失败 → None。

    必须用 TMUX_PANE 定位：无 target 的 display-message 解析 session 的当前窗口，
    窗口模式的 new-window 会把它抢走，导致接管到别的窗口。
    """
    pane = os.environ.get("TMUX_PANE")
    if not pane or not os.environ.get("TMUX"):
        return None
    p = _run(["display-message", "-p", "-t", pane, "#{session_name}\t#{window_id}"])
    if p.returncode != 0:
        return None
    parts = p.stdout.rstrip("\n").split("\t")
    if len(parts) < 2:
        return None
    return CurrentWindow(parts[0], parts[1])


def rename_window(window_id: str, new_name: str) -> bool:
    return _run(["rename-window", "-t", window_id, new_name]).returncode == 0


def _clear_client_report(window_id: str) -> None:
    args = ["set-option", "-w", "-u", "-t", window_id, _CLIENT_REPORT_TAG]
    if _run(args).returncode != 0:
        raise ByobuCommandFailed(
            f"清理 OpenCode 客户端报告失败 (window={window_id})",
            hint="旧 session 关联可能残留；可手动 byobu-tmux set-option -w -u -t "
            f"{window_id} {_CLIENT_REPORT_TAG} 后重试" + _tmux_detail(),
        )


def tag_window(window_id: str, wiki: str, backend: str, wiki_root: str) -> None:
    """新开 / 接管窗口打标；@llmw_started = 起算时刻（复用不刷新）。"""
    _clear_client_report(window_id)
    values = (wiki, str(int(time.time())), backend, wiki_root)
    for opt, val in zip(_WINDOW_META_TAGS, values):
        if _run(["set-option", "-w", "-t", window_id, opt, val]).returncode != 0:
            raise ByobuCommandFailed(
                f"窗口打标失败 (window={window_id}, wiki={wiki})",
                hint="打标失败 = 窗口对 status 不可见；可手动 kill-window 清理后重试"
                + _tmux_detail(),
            )


def adopt_window(
    window_id: str, window_name: str, wiki: str, backend: str, wiki_root: str
) -> Optional[WindowNameState]:
    """原地接管当前窗口：读窗口名现场 → rename + 打标；返回现场供 release_window 还原。

    读不到现场 → None（仍接管；退出时只撤标不改名）。
    """
    p = _run(
        [
            "display-message",
            "-p",
            "-t",
            window_id,
            "#{window_name}\t#{automatic-rename}",
        ]
    )
    name_state = None
    if p.returncode == 0:
        parts = p.stdout.rstrip("\n").split("\t")
        if len(parts) >= 2:
            name_state = WindowNameState(parts[0], parts[1])
    if not rename_window(window_id, window_name):
        raise ByobuCommandFailed(
            f"窗口改名失败 (window={window_id}, name={window_name})",
            hint="rename-window 失败——检查 tmux server 状态" + _tmux_detail(),
        )
    tag_window(window_id, wiki, backend, wiki_root)
    return name_state


def release_window(window_id: str, name_state: Optional[WindowNameState]) -> None:
    """原地退出还原：撤标 + 恢复窗口名（best-effort，窗口已消失时静默）。

    rename-window 会关掉 automatic-rename（实测 tmux 3.8）；原为 on → 只重开开关让 tmux
    按当前前台命令立即重算名字，原为 off（手动命名）→ rename 回原名。
    """
    for opt in _WINDOW_TAGS:
        _run(["set-option", "-w", "-u", "-t", window_id, opt])
    if name_state is None:
        return
    if name_state.auto_rename == OPTION_ON:
        _run(["set-option", "-w", "-t", window_id, "automatic-rename", "on"])
    else:
        rename_window(window_id, name_state.name)


def list_windows() -> List[WindowRow]:
    """全 server 窗口枚举（快照语义：session 中途消失则跳过）；按 window_id 去重。

    去重必要性：linked/grouped session 下同一窗口在多 session 可见，不去重会让 stop 误报多候选。
    """
    p = _run(["list-sessions", "-F", "#{session_name}"])
    if p.returncode != 0:
        return []
    rows: List[WindowRow] = []
    seen: Set[str] = set()
    for sname in p.stdout.splitlines():
        q = _run(["list-windows", "-t", sname, "-F", _LIST_FORMAT])
        if q.returncode != 0:
            continue  # session 恰在两次调用间消失 → 跳过（快照边界，可接受）
        for line in q.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < len(WindowRow._fields):
                continue
            row = WindowRow(*parts[: len(WindowRow._fields)])
            if row.window_id in seen:
                continue  # linked/grouped session 重复 → 只保留首个
            seen.add(row.window_id)
            rows.append(row)
    return rows


def kill_window(window_id: str) -> bool:
    return _run(["kill-window", "-t", window_id]).returncode == 0


def attach_session(session: str) -> bool:
    """TTY 下 attach（阻塞至 detach）；不走 _run 捕获（交互客户端，捕获会与 TUI 冲突）。"""
    return subprocess.run([_BYOBU_BIN, "attach-session", "-t", session]).returncode == 0


def reuse_or_collect(
    session: str, window_name: str, wiki: str, backend: str
) -> Tuple[Optional[str], bool]:
    """复用判定 + dead 收尸：返回 (可复用 window_id 或 None, 是否收掉了 dead 残留)。

    backend 不符 → WindowBackendMismatch（复用会吞掉"切换 agent"的意图）。
    """
    found = find_tagged_window(session, window_name, wiki, backend)
    if found is None:
        return None, False
    wid, dead, backend_ok = found
    if dead:
        # 收尸：dead pane 无活进程，无需确认；收尸后新开，保持
        # "1 个 <wiki>-<suffix> 至多 1 个窗口"不变量
        if (
            not kill_window(wid)
            and find_tagged_window(session, window_name, wiki, backend) is not None
        ):
            raise ByobuCommandFailed(
                f"清理 dead 窗口失败 (window={window_name}, id={wid})",
                hint="旧窗口仍在，拒绝新建同名窗口；可手动 byobu-tmux kill-window -t "
                f"{wid} 后重试" + _tmux_detail(),
            )
        return None, True
    if backend_ok:
        if select_window(wid):
            return wid, False
        if find_tagged_window(session, window_name, wiki, backend) is not None:
            raise ByobuCommandFailed(
                f"复用窗口失败 (window={window_name}, id={wid})",
                hint="旧窗口仍在，拒绝新建同名窗口；可手动 byobu-tmux select-window -t "
                f"{wid} 诊断" + _tmux_detail(),
            )
        return None, False
    # 拒绝：带标活窗但 backend 不符（或老窗口无 @llmw_backend 标）——
    # 复用会吞掉"切换 agent"的意图；不自动开同名第二窗口（唯一性不变量）
    raise WindowBackendMismatch(
        f"窗口 '{window_name}' 正在运行其他 backend 的 agent",
        hint="先 `llmw wiki --name=<wiki> close` 收掉旧前端，"
        "或用 `--window-suffix=SUFFIX` 另开一个并行前端",
    )


def format_env_prefix(env: Dict[str, str]) -> str:
    return " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())


def spawn_window(spec: SpawnSpec) -> Tuple[bool, str, bool]:
    """开前端窗口或复用带标同名窗口；返回 (created, window_id, collected)。

    collected=True = 新建前收掉了同名 dead 残留（供调用方打印）。
    """
    session = spec.session
    window_name = spec.window_name
    wiki = spec.wiki
    cwd = spec.cwd
    backend = spec.backend
    resolved = shutil.which(spec.cmd_argv[0]) or spec.cmd_argv[0]
    # env 用 `K=V cmd` 前缀注入（sh -c 原生语义，全版本兼容；tmux -e 要 3.2+）；
    # 调用方只传非敏感变量（LLM_WIKI_ROOT 路径）
    env_prefix = format_env_prefix(spec.env)
    shell_cmd = " ".join(shlex.quote(a) for a in [resolved] + list(spec.cmd_argv[1:]))
    if env_prefix:
        shell_cmd = f"{env_prefix} {shell_cmd}"

    if spec.ensure and not has_session(session):
        wid = new_session(session, window_name, cwd, shell_cmd)
        if wid is not None:
            tag_window(wid, wiki, backend, cwd)
            return True, wid, False
        # 并发下另一个 enter 抢先建了 session → 落入窗口级路径

    reuse_wid, collected = reuse_or_collect(session, window_name, wiki, backend)
    if reuse_wid is not None:
        return False, reuse_wid, collected

    wid = new_window(session, window_name, cwd, shell_cmd)
    if wid is None:
        # session 可能在 has_session 之后被 kill → 重试一次一步建
        wid = new_session(session, window_name, cwd, shell_cmd)
    if wid is None:
        raise ByobuCommandFailed(
            f"byobu 开窗失败 (session={session}, window={window_name})",
            hint="new-window 与 new-session 均失败——检查 tmux server 状态；"
            "可手动 `byobu-tmux has-session -t "
            f"{session}` 诊断" + _tmux_detail(),
        )
    tag_window(wid, wiki, backend, cwd)
    return True, wid, collected
