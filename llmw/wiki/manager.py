"""wiki 级业务: add / remove / rename / show / config / close / interrupt"""

import errno
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from llmw import WIKI_FORMAT_VERSION
from llmw.toml_io import TOMLDecodeError
from llmw.content import skeleton_sync
from llmw.content.render import setup_date as render_setup_date
from llmw.errors import (
    BackupFailed,
    ByobuCommandFailed,
    ByobuNotFound,
    ConfirmationRequired,
    InvalidConfigKey,
    InvalidWikiName,
    MissingRequiredFlag,
    MultipleMatchingWindows,
    NoMatchingWindow,
    PurgeRequiresConfirmation,
    RenameRequiresConfirmation,
    SchemaVersionUnsupported,
    SessionNotReported,
    SessionOutsideWiki,
    WikiDirMissing,
    WikiExists,
    WikiMetadataCorrupt,
    WikiNotFound,
    WikiSessionActive,
)
from llmw.fsutil import atomic_write, now_iso8601, sha256_file
from llmw.wiki import byobu, init_wiki, opencode
from llmw.wiki import store as wiki_store
from llmw.wiki.confirm import prompt_yes_no
from llmw.workspace import store as ws_store
from llmw.workspace.gitignore import ensure_workspace_gitignore


def resolve_wiki_path(workspace_root: Path, name: str) -> Path:
    """查注册表 → wiki 绝对路径；未注册 → WikiNotFound（各命令共用唯一实现）。"""
    ws = ws_store.load(workspace_root)
    if name not in ws.wikis:
        raise WikiNotFound(
            f"wiki '{name}' 不在当前 workspace 中",
            hint="运行 `llmw list` 查看已注册 wiki",
        )
    return workspace_root / ws.wikis[name].path


def _print_git_hint(wiki_dir: Path) -> None:
    """git 红线：CLI 不碰 git——落盘后打印手动 hint（.gitkeep 已由 init_wiki 放好）。"""
    print(f"[llmw] wiki 已落盘为纯目录树: {wiki_dir}", file=sys.stdout)
    print("[llmw] 若需 git 版本控制,请手动执行:", file=sys.stdout)
    print(f"[llmw]   cd {wiki_dir}", file=sys.stdout)
    print(
        "[llmw]   git init && git symbolic-ref HEAD refs/heads/main",
        file=sys.stdout,
    )
    print(
        '[llmw]   git add . && git commit -m "Initial wiki scaffold"',
        file=sys.stdout,
    )
    print(
        "[llmw] .gitkeep 占位文件已放入空目录;后续 raw/ 真实文件由你 `git add` 后纳入跟踪。",
        file=sys.stdout,
    )


def _tags_submenu(cur_tags: List[str]) -> List[str]:
    """tags 交互子菜单（a 添加 / r 移除 / s 替换 / d 完成）；add 与 config 交互共用。"""
    while True:
        print(f"  tags [当前: {cur_tags}]: <a 添加 / r 移除 / s 替换 / d 完成>")
        try:
            op = input("    操作: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if op == "a":
            t = input("    新 tag: ").strip()
            if t:
                wiki_store.validate_tag(t)
                if t not in cur_tags:
                    cur_tags.append(t)
        elif op == "r":
            if not cur_tags:
                print("    (空)")
                continue
            for i, t in enumerate(cur_tags):
                print(f"      {i + 1}. {t}")
            try:
                idx = int(input("    移除编号: ").strip()) - 1
                if 0 <= idx < len(cur_tags):
                    cur_tags.pop(idx)
            except (ValueError, EOFError, KeyboardInterrupt):
                pass
        elif op == "s":
            t = input("    全部 tags (逗号分隔): ").strip()
            new_tags = [x.strip() for x in t.split(",") if x.strip()]
            for x in new_tags:
                wiki_store.validate_tag(x)
            cur_tags = new_tags
        elif op == "d":
            break
    return cur_tags


def _interactive_fill_metadata(wiki_dir, meta):
    """交互填充 display_name / description / tags。"""

    def ask(label, cur):
        suffix = " [当前: <未设置>]" if not cur else f" [当前: {cur!r}]"
        try:
            v = input(f"  {label}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise
        return v

    v = ask("display_name", meta.display_name)
    if v:
        meta.display_name = v
    v = ask("description", meta.description)
    if v:
        meta.description = v
    meta.tags = _tags_submenu(list(meta.tags))

    meta.bump()
    wiki_store.save(wiki_dir, meta)
    print("[llmw] metadata 已写入 wiki_metadata.toml", file=sys.stdout)


def add(
    workspace_root: Path,
    name: str,
    topic: Optional[str] = None,
    display_name: Optional[str] = None,
    description: Optional[str] = None,
    tags: Optional[List[str]] = None,
) -> Path:
    wiki_store.validate_name(name)
    if tags:
        for tag in tags:
            wiki_store.validate_tag(tag)

    ws = ws_store.load(workspace_root)
    if name in ws.wikis:
        raise WikiExists(f"wiki '{name}' 已存在")

    wiki_dir = workspace_root / name

    init_wiki.check_not_initialized(wiki_dir)

    if not sys.stdin.isatty():
        missing = []
        if display_name is None:
            missing.append("--display-name")
        if description is None:
            missing.append("--description")
        if not tags:
            missing.append("--tag")
        if missing:
            raise MissingRequiredFlag(
                f"非 TTY 下 add 缺 metadata flag: {', '.join(missing)}",
                hint="补齐 flag 重试，或在 TTY 下用交互模式",
            )

    if topic is None:
        topic = name
    wiki_store.validate_topic(topic)

    # 空目录可已存在；覆盖场景已由 check_not_initialized 阻断
    wiki_dir.mkdir(parents=False, exist_ok=True)

    # 先落 metadata（UTC created_at），SETUP_DATE 由其派生（派生口径收口 render.setup_date，
    # 与 checker 读同字段）
    meta = wiki_store.create_skeleton(wiki_dir, name, topic)
    setup_date = render_setup_date(meta.created_at)

    init_wiki.render_and_write(
        wiki_dir,
        topic,
        setup_date,
        format_version=WIKI_FORMAT_VERSION,
    )
    meta.agents_md_sha256 = sha256_file(wiki_dir / "AGENTS.md") or ""

    if sys.stdin.isatty():
        try:
            _interactive_fill_metadata(wiki_dir, meta)
        except (EOFError, KeyboardInterrupt):
            print("\n[llmw] 跳过剩余 metadata", file=sys.stderr)
        meta = wiki_store.load(wiki_dir)
    else:
        if display_name is not None:
            meta.display_name = display_name
        if description is not None:
            meta.description = description
        if tags:
            meta.tags = tags
        meta.bump()
        wiki_store.save(wiki_dir, meta)

    ws.wikis[name] = ws_store.WikiEntry(
        path=name,
        created_at=now_iso8601(),
    )
    ws_store.save(workspace_root, ws)

    print(f"[llmw] wiki 已创建: {name} ({wiki_dir})", file=sys.stdout)
    # git 红线：统一打印手动 hint（--git 为 vestigial flag）
    _print_git_hint(wiki_dir)
    return wiki_dir


def _purge_with_backup(
    workspace_root: Path,
    wiki_path: Path,
    name: str,
    no_backup: bool,
) -> None:
    """purge 物理删除：默认备份到 .llmw-trash/（失败阻断不删）；--no-backup 直接 rmtree。

    Raises: BackupFailed（备份任一失败）。
    """
    # 先确保 .gitignore 含 .llmw-trash/ 排除（失败只 warning，不阻断备份）
    try:
        ensure_workspace_gitignore(workspace_root)
    except OSError as e:
        print(
            f"[llmw] warning: workspace .gitignore 更新失败: {e}——"
            f"建议手动确保含 `.llmw-trash/` 排除行",
            file=sys.stderr,
        )

    if no_backup:
        shutil.rmtree(wiki_path)
        print(f"[llmw] --no-backup: 直接删除 {wiki_path}", file=sys.stdout)
        return

    # 备份名带时间戳（冒号不能进路径，剥掉）
    ts = now_iso8601().replace(":", "")
    trash_root = workspace_root / ".llmw-trash"
    backup_path = trash_root / f"{name}-{ts}"

    try:
        trash_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BackupFailed(
            f"无法创建备份目录 {trash_root}: {e}",
            hint="检查 workspace 目录权限",
        )

    if backup_path.exists():
        # 同一秒内两次 purge 才可能撞上;极少但要给清晰错误
        raise BackupFailed(
            f"备份目标已存在: {backup_path}",
            hint="同一秒内连续 purge 两次? 重试",
        )

    try:
        # 同一 FS 下 POSIX rename 原子（wiki_path 与 backup_path 同在 workspace）
        wiki_path.rename(backup_path)
    except OSError as e:
        raise BackupFailed(
            f"备份移动失败: {wiki_path} → {backup_path}: {e}",
            hint="检查磁盘空间 + 权限; --no-backup 跳过备份直接删",
        )

    print(f"[llmw] 备份: {backup_path}", file=sys.stdout)


def remove(
    workspace_root: Path,
    name: str,
    purge: bool = False,
    yes: bool = False,
    no_backup: bool = False,
) -> None:
    ws = ws_store.load(workspace_root)
    if name not in ws.wikis:
        raise WikiNotFound(f"wiki '{name}' 不在当前 workspace 中")

    wiki_path = resolve_wiki_path(workspace_root, name)

    if purge and not yes:
        if not sys.stdin.isatty():
            raise PurgeRequiresConfirmation(
                "非 TTY 下 --purge 需要 --yes 确认",
                hint="加 --yes 或在 TTY 下手动确认",
            )
        try:
            ans = (
                input(f"将删除 {wiki_path} 子目录及所有内容，确认？[y/N]: ")
                .strip()
                .lower()
            )
        except (EOFError, KeyboardInterrupt):
            print()
            ans = "n"
        if ans not in ("y", "yes"):
            print("[llmw] 取消")
            return

    if purge and wiki_path.is_dir():
        _purge_with_backup(workspace_root, wiki_path, name, no_backup=no_backup)

    del ws.wikis[name]
    ws_store.save(workspace_root, ws)

    suffix = " 并删除子目录" if purge else ""
    print(f"[llmw] wiki '{name}' 已取消注册{suffix}", file=sys.stdout)


def _matching_windows(name: str, window_suffix: Optional[str]) -> List[byobu.WindowRow]:
    if not byobu.byobu_available():
        raise ByobuNotFound(
            "byobu-tmux 不在 PATH",
            hint="安装 byobu（如 apt install byobu / brew install byobu）",
        )
    window_name = byobu.window_name_for(name, window_suffix) if window_suffix else None
    candidates = [
        r
        for r in byobu.list_windows()
        if r.wiki == name and (window_name is None or r.window_name == window_name)
    ]
    if not candidates:
        raise NoMatchingWindow(
            f"wiki '{name}' 没有匹配的前端窗口",
            hint="运行 `llmw status` 查看所有前端",
        )
    if len(candidates) > 1:
        listing = "\n".join(
            f"  {r.window_name}  (tmux session {r.session}, {r.window_id})"
            for r in candidates
        )
        raise MultipleMatchingWindows(
            f"wiki '{name}' 有 {len(candidates)} 个匹配的前端窗口：\n{listing}",
            hint="加 --window-suffix=SUFFIX 指定目标窗口（如 --window-suffix=ingest）",
        )
    return candidates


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
    row = _matching_windows(name, window_suffix)[0]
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
        report = opencode.parse_client_report(row.opencode_client)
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


def _interrupt_target(expected_root: Path, name: str, row: byobu.WindowRow):
    session_id = _current_session_id(row)
    session = opencode.get_session(session_id)
    session_root = opencode.session_wiki_root(session)
    if session_root != expected_root:
        directory = opencode.sanitize_terminal_text(
            session.get("location", {}).get("directory", "")
        )
        raise SessionOutsideWiki(
            f"当前 session 目录为 {directory}，不属于 wiki '{name}'",
            hint="在 OpenCode 中切回目标 wiki 的 session，或使用 OpenCode 原生 interrupt",
        )
    return session_id, session


def interrupt(
    workspace_root: Path,
    name: str,
    window_suffix: Optional[str] = None,
    yes: bool = False,
) -> int:
    expected_root = resolve_wiki_path(workspace_root, name).resolve()
    row = _matching_windows(name, window_suffix)[0]
    session_id, session = _interrupt_target(expected_root, name, row)
    display_title = (
        opencode.sanitize_terminal_text(session.get("title") or "") or "(untitled)"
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


def _rollback_rename(
    meta: "wiki_store.WikiMetadata",
    old: str,
    old_topic: str,
    old_sha256: str,
    plan: skeleton_sync.SkeletonSyncPlan,
    wiki_dir: Path,
) -> None:
    """rename 回滚全量：骨架文件写回改前字节 + metadata（name/topic/指纹）恢复。

    各步 best-effort，失败打 warning 交人工检查；空计划（topic 自定义）backups 为空即 no-op。
    """
    for rel, text in plan.backups.items():
        try:
            atomic_write(wiki_dir / rel, text)
        except OSError as rollback_err:
            print(
                f"[llmw] warning: 回滚 {rel} 失败: {rollback_err}; 请手动检查",
                file=sys.stderr,
            )
    meta.name = old
    meta.topic = old_topic
    meta.agents_md_sha256 = old_sha256
    try:
        wiki_store.save(wiki_dir, meta)
    except OSError as rollback_err:
        print(
            f"[llmw] warning: 回滚 metadata 失败: {rollback_err}; "
            f"{wiki_dir}/wiki_metadata.toml 可能停留在改名后的 name，请手动检查",
            file=sys.stderr,
        )


def _ensure_no_active_windows(old: str) -> None:
    """rename 预检硬阻断：tmux 窗口带 @llmw_wiki 标，rename 后标签失联（close/status
    定位不到），且窗内 agent 持旧 cwd 会往 registry 不再认识的路径持续写入。"""
    if not byobu.byobu_available():
        return
    active = [r for r in byobu.list_windows() if r.wiki == old]
    if not active:
        return
    listing = "\n".join(
        f"  {r.window_name}  (session {r.session}, {r.window_id})" for r in active
    )
    raise WikiSessionActive(
        f"wiki '{old}' 有 {len(active)} 个前端窗口（含已退出残留）:\n{listing}",
        hint=f"先运行 `llmw wiki --name={old} close`（多窗口用 --window-suffix 消歧）再 rename",
    )


def _plan_skeleton_sync(
    old_path: Path, old: str, new: str, meta: "wiki_store.WikiMetadata", yes: bool
) -> skeleton_sync.SkeletonSyncPlan:
    """topic 默认值 == old 时生成骨架同步计划（纯内存读）；手改偏差未 --yes 则在写盘前抛。"""
    if meta.topic != old:
        return skeleton_sync.empty_plan()
    plan = skeleton_sync.plan_skeleton_sync(old_path, old, new, meta)
    if plan.drift and not yes:
        raise RenameRequiresConfirmation(
            "AGENTS.md 与 CLI 渲染稿存在偏差（手改过或无指纹可比）, rename 覆盖重渲染需 --yes 确认",
            hint="定制纪律先搬 MEMORY/, 或加 --yes 确认覆盖后重跑（已 commit 的手改可从 git 找回）",
        )
    return plan


def _report_rename(
    out: Dict,
    writes: Dict[str, str],
    warnings: List[str],
    *,
    as_json: bool,
    quiet: bool,
) -> None:
    """rename 结果输出：warning 恒发 stderr（含 json/quiet，缺文件/未同步行须可见）。"""
    for warning in warnings:
        print(f"[llmw] warning: {warning}", file=sys.stderr)
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    main_line = f"[llmw] wiki 已重命名: {out['old']} → {out['new']}"
    if quiet:
        # 安静模式: 只保留主信息行, 抑制 path / topic / created_at 详情
        print(main_line, file=sys.stdout)
        return
    print(main_line, file=sys.stdout)
    print(f"[llmw]   path: {out['path']}", file=sys.stdout)
    if out["topic_changed"]:
        print(
            f"[llmw]   topic: {out['topic_old']} → {out['topic_new']} (随 name 同步)",
            file=sys.stdout,
        )
    print(f"[llmw]   created_at 保留: {out['created_at']}", file=sys.stdout)
    if writes:
        print(f"[llmw]   骨架同步: {' / '.join(writes)}", file=sys.stdout)


def rename(
    workspace_root: Path,
    old: str,
    new: str,
    as_json: bool = False,
    quiet: bool = False,
    yes: bool = False,
) -> None:
    """rename wiki ``old`` → ``new``：预检（注册表 / 磁盘 / 活跃窗口 / AGENTS.md 手改）+ 4 阶段事务
    （metadata → 骨架落盘 → 目录 → workspace.toml）+ 廉价回滚。

    子目录走 POSIX rename（O(1)，raw/ 零拷贝）；topic 默认值 == old 时，CLI 拥有的骨架字节
    （AGENTS.md 全量重渲染 + index/log 头部 topic 行）随 rename 一并对齐。
    失败策略：每步失败都回滚到 rename 前一致状态。
    Raises: InvalidWikiName / WikiNotFound / WikiExists / WikiDirMissing / WikiSessionActive /
    RenameRequiresConfirmation / SchemaVersionUnsupported / OSError。
    """
    wiki_store.validate_name(new)
    if old == new:
        raise InvalidWikiName(
            f"--old 与 --new 均为 '{old}', 无变更",
            hint="提供不同的 new 名",
        )

    ws = ws_store.load(workspace_root)
    if old not in ws.wikis:
        raise WikiNotFound(
            f"wiki '{old}' 不在当前 workspace 中",
            hint="运行 `llmw list` 查看已注册 wiki",
        )
    if new in ws.wikis:
        raise WikiExists(f"wiki '{new}' 已存在")

    old_path = resolve_wiki_path(workspace_root, old)
    new_path = workspace_root / new
    if new_path.exists():
        # 防 registry 与 fs 不一致 (残留空目录 / 手工 mkdir)
        raise WikiExists(
            f"目标路径已存在: {new_path}",
            hint="清理后重试, 或选别的 new 名",
        )
    if not old_path.is_dir() or not (old_path / "wiki_metadata.toml").is_file():
        # registry 有登记但磁盘目录不完整 (被手动移走 / 删除 / 残缺)
        raise WikiDirMissing(
            f"wiki 目录或 wiki_metadata.toml 缺失: {old_path}",
            hint=f"registry 仍登记 '{old}', 但磁盘目录不完整; 检查是否被手动移走",
        )

    _ensure_no_active_windows(old)

    # created_at 跨 rename 保留,维持时间锚点
    created_at = ws.wikis[old].created_at

    # topic_changed 与 plan 同源判定一次: 空 plan 的 writes/backups 为空, 落盘与回滚天然跳过
    meta = wiki_store.load(old_path)  # SchemaVersionUnsupported / TOMLDecodeError 透传
    old_topic = meta.topic
    old_sha256 = meta.agents_md_sha256
    topic_changed = old_topic == old
    plan = _plan_skeleton_sync(old_path, old, new, meta, yes)

    # wiki_store.save 走 atomic_write (tmp + rename), 失败不留半成品 → old_path 完全不动。
    # 目录名此刻仍为 old, 与 metadata.name=new 短暂不一致, Phase 3 原子 rename 后即对齐。
    meta.name = new
    if topic_changed:
        meta.topic = new
        if plan.agents_new_digest:
            meta.agents_md_sha256 = plan.agents_new_digest
    meta.bump()
    wiki_store.save(old_path, meta)

    # 此刻目录名仍为 old, 写入落在 old_path; Phase 3 目录 rename 一并带走。
    try:
        for rel, text in plan.writes.items():
            atomic_write(old_path / rel, text)
    except OSError:
        _rollback_rename(meta, old, old_topic, old_sha256, plan, old_path)
        raise

    # POSIX rename 同 FS 下只改目录项, 不动 inode 数据 / symlink → raw/ 下大量文件零拷贝。
    # 跨 FS 抛 EXDEV (workspace 目录应同 FS; NFS 不安全, 见 AGENTS.md)。
    try:
        old_path.rename(new_path)
    except OSError as e:
        # 回滚 Phase 2 + 1: 骨架 + metadata（含指纹）恢复成 rename 前
        _rollback_rename(meta, old, old_topic, old_sha256, plan, old_path)
        if e.errno == errno.EXDEV:
            print(
                "[llmw] hint: old/new 不在同一文件系统 (EXDEV); workspace 目录应位于"
                "同一 FS, NFS 挂载不安全 (见 AGENTS.md)",
                file=sys.stderr,
            )
        raise

    try:
        ws.wikis[new] = ws_store.WikiEntry(path=new, created_at=created_at)
        del ws.wikis[old]
        ws_store.save(workspace_root, ws)
    except (OSError, TOMLDecodeError):
        # 回滚 Phase 3 + 2 + 1: fs rename 回来 + 骨架 + metadata 恢复
        try:
            new_path.rename(old_path)
            _rollback_rename(meta, old, old_topic, old_sha256, plan, old_path)
        except OSError as rollback_err:
            print(
                f"[llmw] warning: 回滚失败: {rollback_err}; fs/registry 可能不一致, "
                f"手动检查 {new_path} 与 workspace.toml",
                file=sys.stderr,
            )
        raise

    _report_rename(
        {
            "old": old,
            "new": new,
            "path": str(new_path),
            "topic_changed": topic_changed,
            "topic_old": old_topic if topic_changed else None,
            "topic_new": new if topic_changed else None,
            "created_at": created_at,
        },
        plan.writes,
        plan.warnings,
        as_json=as_json,
        quiet=quiet,
    )


def _show_collect(workspace_root: Path, name: str) -> Dict:
    wiki_path = resolve_wiki_path(workspace_root, name)
    meta = None
    metadata_exists = (wiki_path / "wiki_metadata.toml").is_file()
    if metadata_exists:
        try:
            meta = wiki_store.load(wiki_path)
        except (
            OSError,
            TOMLDecodeError,
            SchemaVersionUnsupported,
            WikiMetadataCorrupt,
        ) as e:
            print(
                f"[llmw] warning: 无法读取 wiki_metadata.toml: {type(e).__name__}: {e}",
                file=sys.stderr,
            )
            meta = None

    agents_md_p = wiki_path / "AGENTS.md"
    raw_p = wiki_path / "raw"
    wiki_sub_p = wiki_path / "wiki"
    agents_md_exists = agents_md_p.is_file()
    raw_count = sum(1 for _ in raw_p.rglob("*") if _.is_file()) if raw_p.is_dir() else 0
    wiki_count = (
        sum(1 for _ in wiki_sub_p.rglob("*.md") if _.is_file())
        if wiki_sub_p.is_dir()
        else 0
    )
    # last_activity 派生自 log.md mtime（不吃 skill 配合；缺失 → None）
    last_activity = None
    log_md_p = wiki_sub_p / "log.md"
    if log_md_p.is_file():
        last_activity = datetime.fromtimestamp(
            log_md_p.stat().st_mtime, tz=timezone.utc
        ).isoformat()

    return {
        "name": name,
        "path": str(wiki_path),
        "meta": meta,
        "metadata_exists": metadata_exists,
        "agents_md_exists": agents_md_exists,
        "raw_p": raw_p,
        "wiki_sub_p": wiki_sub_p,
        "raw_count": raw_count,
        "wiki_count": wiki_count,
        "last_activity": last_activity,
    }


def show(workspace_root: Path, name: str, as_json: bool = False) -> None:
    d = _show_collect(workspace_root, name)
    meta = d["meta"]
    wiki_path = d["path"]
    last_activity = d["last_activity"]

    if as_json:
        out = {
            "name": d["name"],
            "path": wiki_path,
            "topic": meta.topic if meta else None,
            "display_name": meta.display_name if meta else None,
            "description": meta.description if meta else None,
            "tags": list(meta.tags) if meta else [],
            "schema_version": meta.schema_version if meta else None,
            "created_at": meta.created_at if meta else None,
            "last_activity": last_activity,
            "existence": {
                "agents_md": d["agents_md_exists"],
                "wiki_metadata_toml": d["metadata_exists"],
                "raw_dir": d["raw_p"].is_dir(),
                "wiki_dir": d["wiki_sub_p"].is_dir(),
            },
            "counts": {
                "raw_files": d["raw_count"],
                "wiki_pages": d["wiki_count"],
            },
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    created_line = meta.created_at if meta else "-"
    metadata_state = (
        "✓ found" if meta else ("✗ unreadable" if d["metadata_exists"] else "✗ missing")
    )
    rows = [
        ("NAME", d["name"]),
        ("PATH", wiki_path),
        ("TOPIC", meta.topic if meta else "-"),
        ("DISPLAY_NAME", meta.display_name if meta else "-"),
        ("DESCRIPTION", meta.description if meta else "-"),
        ("TAGS", ",".join(meta.tags) if meta and meta.tags else "-"),
        ("CREATED_AT", created_line),
        ("LAST_ACTIVITY", last_activity or "-"),
        ("AGENTS_MD", "✓ found" if d["agents_md_exists"] else "✗ missing"),
        ("WIKI_METADATA", metadata_state),
        (
            "RAW_DIR",
            f"{'✓ found' if d['raw_p'].is_dir() else '✗ missing'} ({d['raw_count']} files)",
        ),
        (
            "WIKI_DIR",
            f"{'✓ found' if d['wiki_sub_p'].is_dir() else '✗ missing'} ({d['wiki_count']} pages)",
        ),
    ]
    label_w = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{label.ljust(label_w)}  {value}")


# wiki config KEY 白名单（name / topic / schema_version / created_at / updated_at 等只读字段不进）
WIKI_CONFIG_KEYS = ("display_name", "description", "tags")


def wiki_config_get(workspace_root: Path, name: str, key: Optional[str]) -> None:
    wiki_dir = resolve_wiki_path(workspace_root, name)
    meta = wiki_store.load(wiki_dir)
    if key is None:
        print(f"# wiki: {name} ({wiki_dir}/wiki_metadata.toml)")
        for k in WIKI_CONFIG_KEYS:
            v = getattr(meta, k)
            print(f"{k} = {v!r}")
        return
    if key not in WIKI_CONFIG_KEYS:
        raise InvalidConfigKey(
            f"KEY '{key}' 不在 wiki 白名单",
            hint=f"可用 KEY: {', '.join(WIKI_CONFIG_KEYS)}",
        )
    val = getattr(meta, key)
    if val is None or val == "" or val == []:
        print("<unset>")
    else:
        print(val if not isinstance(val, list) else ",".join(val))


def wiki_config_set(workspace_root: Path, name: str, key: str, value: str) -> None:
    if key not in WIKI_CONFIG_KEYS:
        raise InvalidConfigKey(f"KEY '{key}' 不在 wiki 白名单")
    if not value:
        # 空值语义与 unset 冲突（set 的 "" 若落盘为 None 会写出非法 TOML）——拒绝并指路
        raise InvalidConfigKey(
            f"KEY '{key}' 的 set 值不能为空",
            hint=f"清空该字段请用 `llmw wiki --name={name} config unset {key}`",
        )
    wiki_dir = resolve_wiki_path(workspace_root, name)
    meta = wiki_store.load(wiki_dir)
    if key == "tags":
        new_tags = [t.strip() for t in value.split(",") if t.strip()]
        for t in new_tags:
            wiki_store.validate_tag(t)
        meta.tags = new_tags
    else:
        setattr(meta, key, value)
    meta.bump()
    wiki_store.save(wiki_dir, meta)
    print(f"✓ {key} 已更新", file=sys.stdout)


def wiki_config_unset(workspace_root: Path, name: str, key: str) -> None:
    if key not in WIKI_CONFIG_KEYS:
        raise InvalidConfigKey(f"KEY '{key}' 不在 wiki 白名单")
    wiki_dir = resolve_wiki_path(workspace_root, name)
    meta = wiki_store.load(wiki_dir)
    if key == "tags":
        meta.tags = []
    elif key in ("display_name", "description"):
        setattr(meta, key, "")
    meta.bump()
    wiki_store.save(wiki_dir, meta)
    print(f"✓ {key} unset", file=sys.stdout)


def wiki_config_interactive(workspace_root: Path, name: str) -> None:
    """wiki config 无参数: 默认就是交互模式（不要求 TTY）"""
    wiki_dir = resolve_wiki_path(workspace_root, name)
    meta = wiki_store.load(wiki_dir)
    keys = list(WIKI_CONFIG_KEYS)
    while True:
        print(f'\nwiki "{name}" 配置项 ({wiki_dir}/wiki_metadata.toml):')
        for i, key in enumerate(keys, 1):
            v = getattr(meta, key)
            cur = repr(v) if v else "<unset>"
            print(f"  {i}. {key}    当前: {cur}")
        try:
            choice = input(f"\n选择要编辑的项 [1-{len(keys)}, q 退出]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice.lower() in ("q", ""):
            return
        try:
            idx = int(choice) - 1
        except ValueError:
            print("[llmw] 输入无效，重试")
            continue
        if not 0 <= idx < len(keys):
            print("[llmw] 输入无效，重试")
            continue
        key = keys[idx]

        if key == "tags":
            # 子菜单与 add 交互共用（_tags_submenu），一处实现两处行为
            meta.tags = _tags_submenu(list(meta.tags))
        else:
            # display_name / description: 自由文本, 无校验
            try:
                new_v = input("输入新值（回车跳过 / '-' 清空）: ").strip()
            except (EOFError, KeyboardInterrupt):
                return
            if new_v == "":
                pass
            elif new_v == "-":
                setattr(meta, key, "")
            else:
                setattr(meta, key, new_v)
        meta.bump()
        wiki_store.save(wiki_dir, meta)
        try:
            again = input("继续编辑？[Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if again in ("n", "no"):
            return
