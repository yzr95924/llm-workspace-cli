"""llmw.content.upgrade — wiki 骨架升级引擎（`llmw wiki upgrade`）。

确定性执行：byte-owned 重渲染 + growth 段嫁接 + legacy 路径表 + 版本钉写回 + 自检。
幂等，任意中间态可重跑。终态 JSON（--json 恒可用，agent 判定依据）。
current_format = wiki AGENTS.md 版本钉（解析失败 = null，如实上报，不冒充包内常量）；
target = 包内常量。
退出码：0 = done / done_with_residue；1 = blocked_drift；2 = 输入错 / 自验失败（幂等可重跑）
/ wiki 版本领先 CLI（拒绝降级骨架）。
变量 SSOT = metadata toml + 版本常量（不从旧文件反提取）。
指纹：add / apply 后记 AGENTS.md sha256 到 metadata `agents_md_sha256`；
dry-run / blocked_drift 输出三态 `agents_md_pristine`（true/false/null）。
"""

import difflib
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

from llmw import WIKI_FORMAT_VERSION
from llmw.content import render as _render
from llmw.content import wiki_fixtures
from llmw.content._check_common import compare_semver as _compare_semver
from llmw.content._check_common import read_text as _read_text
from llmw.content.wiki_lint import parse_format_version as _parse_format_version
from llmw.errors import LegacyTableCorrupt, WikiDirMissing, WikiFormatMismatch
from llmw.fsutil import atomic_write, sha256_file
from llmw.toml_io import TOMLDecodeError
from llmw.wiki import store as wiki_store
from llmw.workspace.gitignore import (
    GITIGNORE_LINES,
    GITIGNORE_MARKER_END,
    GITIGNORE_MARKER_START,
)

FORMAT_STATUS_CURRENT = "current"
FORMAT_STATUS_OLDER = "older"
FORMAT_STATUS_NEWER = "newer"
FORMAT_STATUS_UNPARSED = "unparsed"
_FORMAT_STATUS_BY_COMPARISON = {
    "equal": FORMAT_STATUS_CURRENT,
    "older": FORMAT_STATUS_OLDER,
    "newer": FORMAT_STATUS_NEWER,
}


class FormatStatus(NamedTuple):
    current: Optional[str]
    target: str
    status: str


class UpgradeAction(NamedTuple):
    file: str
    action: str
    diff_lines: int


def check_format_status(wiki_root: Path) -> FormatStatus:
    current = _parse_format_version(wiki_root)
    if current is None:
        status = FORMAT_STATUS_UNPARSED
    else:
        cmp = _compare_semver(current, WIKI_FORMAT_VERSION)
        status = _FORMAT_STATUS_BY_COMPARISON.get(cmp, FORMAT_STATUS_UNPARSED)
    return FormatStatus(current=current, target=WIKI_FORMAT_VERSION, status=status)


def require_current_format(wiki_root: Path, *, action: str) -> None:
    if not wiki_root.is_dir():
        raise WikiDirMissing(
            f"wiki 目录不存在: {wiki_root}",
            hint="确认 --path / --name 指向已初始化的 wiki 根目录",
        )
    status = check_format_status(wiki_root)
    if status.status == FORMAT_STATUS_CURRENT:
        return
    if status.status == FORMAT_STATUS_OLDER:
        raise WikiFormatMismatch(
            f"wiki format {status.current} 落后 CLI {status.target}，{action} 被阻断",
            hint=f"先跑 `llmw wiki --path={wiki_root} upgrade` 查看 diff 并升级后重试；"
            "进入 OpenCode 时 TTY 下会提示一键安全升级",
        )
    if status.status == FORMAT_STATUS_NEWER:
        raise WikiFormatMismatch(
            f"wiki format {status.current} 领先 CLI {status.target}，{action} 被阻断",
            hint="更新 llmw 后重试（拒绝降级骨架）",
        )
    raise WikiFormatMismatch(
        f"无法解析 AGENTS.md 中的 Wiki Format 版本，{action} 被阻断",
        hint=f"检查 `{wiki_root}/AGENTS.md` 末尾当前配置表的 `Wiki Format 版本` 行，"
        f"或跑 `llmw wiki --path={wiki_root} upgrade` 重渲染骨架",
    )


def _load_meta(wiki_root: Path) -> Optional[Dict[str, str]]:
    """读 wiki_metadata.toml 必要字段；失败返 None。"""
    try:
        meta = wiki_store.load(wiki_root)
    except Exception:
        return None
    return {
        "name": getattr(meta, "name", "") or "",
        "topic": getattr(meta, "topic", "") or "",
        "created_at": getattr(meta, "created_at", "") or "",
        "agents_md_sha256": getattr(meta, "agents_md_sha256", "") or "",
    }


def _agents_md_pristine(wiki_root: Path, fingerprint: str) -> Optional[bool]:
    """True=文件与指纹逐字节一致；False=不符（含文件缺失）；None=无指纹。"""
    if not fingerprint:
        return None
    digest = sha256_file(wiki_root / "AGENTS.md")
    if digest is None:
        return False
    return digest == fingerprint


def _record_agents_md_fingerprint(wiki_root: Path) -> None:
    """指纹恒等于当前渲染稿（apply 后文件即渲染稿）；值未变不落盘，干净 wiki 的幂等 apply 保持零写盘。"""
    digest = sha256_file(wiki_root / "AGENTS.md")
    if not digest:
        return
    meta = wiki_store.load(wiki_root)
    if digest == meta.agents_md_sha256:
        return
    meta.agents_md_sha256 = digest
    meta.bump()
    wiki_store.save(wiki_root, meta)


def _split_growth(text: str):
    """标准 growth 文件解析：frontmatter + intro + 段列表（保留重复 H2 供检测）。

    返 (fm, intro, [(h2, body_lines), ...])：段用列表不用 dict——同名 H2 多次出现
    时全部保留，调用方可检测重复并阻断（旧实现 dict 覆盖会静默丢前段）。
    """
    fm = None  # type: Optional[str]
    intro = []  # type: List[str]
    sections = []  # type: List[Tuple[str, List[str]]]
    cur_h2 = None  # type: Optional[str]
    cur_body = []  # type: List[str]
    lines = text.splitlines(keepends=True)
    i = 0
    if lines and lines[0].rstrip() == "---":
        j = 1
        while j < len(lines) and lines[j].rstrip() != "---":
            j += 1
        if j < len(lines):
            fm = "".join(lines[: j + 1])
            i = j + 1
    while i < len(lines) and not lines[i].startswith("## "):
        intro.append(lines[i])
        i += 1
    while i < len(lines):
        m = re.match(r"^## (.+)$", lines[i].rstrip())
        if m:
            if cur_h2 is not None:
                sections.append((cur_h2, cur_body))
            cur_h2 = m.group(1).strip()
            cur_body = []
            i += 1
            while i < len(lines) and not lines[i].startswith("## "):
                cur_body.append(lines[i])
                i += 1
        else:
            i += 1
    if cur_h2 is not None:
        sections.append((cur_h2, cur_body))
    return fm, intro, sections


def _duplicate_h2_names(sections) -> List[str]:
    """重复 H2 段名（升级会丢前段——须阻断而非静默合并）。"""
    seen = {}  # type: Dict[str, int]
    for h2, _ in sections:
        seen[h2] = seen.get(h2, 0) + 1
    return sorted(h for h, c in seen.items() if c > 1)


def _render_growth_headers(*, old_text: str, fixture_text: str, rel_path: str) -> str:
    """growth 文件换头 + 按段嫁接：新 frontmatter / 说明块 / ## 段头 + 旧段条目。

    重复 H2 / 无法安全保留的旧独有段 → 返空串（caller 判 growth-graft-error，阻断不丢）。
    log.md / tags.md 走各自特例（append-only / 只换头部）。
    """
    # log.md 特例：append-only，所有 ## 条目保留
    if rel_path.endswith("log.md"):
        return _graft_log(old_text, fixture_text)

    # tags.md 特例：无 ## 段，白名单 bullet 全在注释行之后，只换头部说明块
    if rel_path.endswith("tags.md"):
        return _graft_tags(old_text, fixture_text)

    old_fm, old_intro, old_sections = _split_growth(old_text)
    new_fm, new_intro, new_sections = _split_growth(fixture_text)

    # 重复 H2 = 数据丢失路径（dict 化合并会丢前段）——阻断，交人工合并
    dup = _duplicate_h2_names(old_sections)
    if dup:
        return ""

    # 旧段名 → 段体（首份；无重复保证唯一）
    old_map = {h2: body for h2, body in old_sections}
    new_map = {h2: body for h2, body in new_sections}

    out = []
    if new_fm is not None:
        out.append(new_fm)
    out.extend(new_intro)
    for h2, _ in new_sections:
        out.append(f"## {h2}\n")
        old_body = old_map.get(h2)
        if old_body is not None and _has_growth(old_body):
            out.extend(old_body)
        else:
            new_body = new_map[h2]
            out.extend(new_body)
    return "".join(out)


def _graft_log(old_text: str, fixture_text: str) -> str:
    """log.md 专用：只换头，保留所有 ## 条目（append-only，不替换不去重）。"""

    def _split_head(text: str):
        """返 (head, body) 其中 head = frontmatter + 说明块（H1 + > 行 + 注释行），
        body = 第一个 ## 起的所有行。"""
        lines = text.splitlines(keepends=True)
        i = 0
        if lines and lines[0].rstrip() == "---":
            j = 1
            while j < len(lines) and lines[j].rstrip() != "---":
                j += 1
            if j < len(lines):
                i = j + 1
        # 说明块（H1 + 后续 > 行 / HTML 注释 / 空白，到第一个 ## 止）
        while i < len(lines) and not lines[i].startswith("## "):
            i += 1
        head = "".join(lines[:i])
        body = "".join(lines[i:])
        return head, body

    new_head, _ = _split_head(fixture_text)
    _, old_body = _split_head(old_text)
    return new_head + old_body


def _graft_tags(old_text: str, fixture_text: str) -> str:
    """tags.md 专用：只换头部，保留注释行之后的白名单 bullet；找不到锚点 → 空串（caller 判 blocked）。"""

    def _split_at_comment(text: str):
        lines = text.splitlines(keepends=True)
        for i, ln in enumerate(lines):
            s = ln.strip()
            if s.startswith("<!--") and s.endswith("-->"):
                return "".join(lines[: i + 1]), "".join(lines[i + 1 :])
        return None, None

    new_head, _ = _split_at_comment(fixture_text)
    _, old_body = _split_at_comment(old_text)
    if new_head is None or old_body is None:
        return ""
    return new_head + old_body


def _has_growth(lines: List[str]) -> bool:
    """段体行是否含真实 growth 内容（非空 / 非占位符；HTML 注释视为内容须保留）。"""
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^_\([^)]+\)_$", s):
            continue  # `_（暂无内容）_` 等占位符
        return True  # HTML 注释（<!-- agent: TODO ... -->）也算 growth——不能静默丢
    return False


def _dropped_h2_sections(old_text: str, fixture_text: str) -> List[str]:
    """旧文件有、fixture 没有且含真实内容的段名（占位段不记）——caller 记 residue。"""
    _, _, old_sections = _split_growth(old_text)
    _, _, new_sections = _split_growth(fixture_text)
    new_names = {h2 for h2, _ in new_sections}
    return [h2 for h2, body in old_sections if h2 not in new_names and _has_growth(body)]


GROWTH_FILES = {
    "wiki/index.md": "fixtures/index.md",
    "wiki/log.md": "fixtures/log.md",
    "wiki/tags.md": "fixtures/tags.md",
    "scripts/SCRIPTS.md": "fixtures/scripts.md",
}
GITIGNORE_REL = ".gitignore"


def _render_byte_owned(*, topic: str) -> Dict[str, str]:
    """byte-owned 文件渲染（AGENTS.md）。"""
    return {
        "AGENTS.md": _render.render_wiki_agents_md(
            topic=topic,
            format_version=WIKI_FORMAT_VERSION,
        ),
    }


def _render_fixture(fixture_name: str) -> str:
    """读包内 fixture 模板原始文本（不做 substitute，caller 按需）。"""
    from llmw.config import wiki_templates_dir

    return _render.read_template(wiki_templates_dir() / fixture_name)


def _apply_substitute(text: str, *, topic: str, setup_date: str) -> str:
    # 占位符替换失败（模板漂移）→ _substitute 直接抛 SetupFailed，不吞错回退
    # （否则带 {{TOPIC_NAME}} 的原始 fixture 会被写进用户 wiki）。
    return _render._substitute(text, {"TOPIC_NAME": topic, "SETUP_DATE": setup_date, **_render.wiki_constant_mapping()})


def _diff_text(old_text: str, new_text: str, rel_path: str) -> str:
    return "\n".join(
        difflib.unified_diff(
            old_text.splitlines(), new_text.splitlines(), lineterm="", n=0, fromfile=rel_path, tofile=rel_path
        )
    )


def plan_resync(wiki_root: Path, *, meta: Dict[str, str]) -> List[Dict[str, object]]:
    """计算 resync 计划（不写盘）。"""
    plan = []  # type: List[Dict[str, object]]
    topic = meta["topic"]
    setup_date = _render.setup_date(meta["created_at"])

    byte_rendered = _render_byte_owned(topic=topic)
    for rel, new_text in byte_rendered.items():
        old_text = _read_text(wiki_root / rel)
        action = "render"
        if old_text is None:
            action = "create"
            plan.append({"rel_path": rel, "action": action, "new": new_text})
        elif old_text != new_text:
            plan.append(
                {
                    "rel_path": rel,
                    "action": action,
                    "old": old_text,
                    "new": new_text,
                    "diff": _diff_text(old_text, new_text, rel),
                }
            )

    for rel, fixture_name in GROWTH_FILES.items():
        fixture_text = _render_fixture(fixture_name)
        fixture_text = _apply_substitute(fixture_text, topic=topic, setup_date=setup_date)
        old_text = _read_text(wiki_root / rel)
        if old_text is None:
            plan.append({"rel_path": rel, "action": "create", "new": fixture_text})
            continue
        new_text = _render_growth_headers(old_text=old_text, fixture_text=fixture_text, rel_path=rel)
        if not new_text:
            plan.append({"rel_path": rel, "action": "growth-graft-error", "error": "parsing failed"})
            continue
        # 标准段文件：旧自定义段（fixture 没有 + 含真实条目）将被丢弃 → 计入 residue，不静默
        dropped = (
            _dropped_h2_sections(old_text, fixture_text)
            if not (rel.endswith("log.md") or rel.endswith("tags.md"))
            else []
        )
        if old_text != new_text or dropped:
            item = {
                "rel_path": rel,
                "action": "growth-graft",
                "old": old_text,
                "new": new_text,
                "diff": _diff_text(old_text, new_text, rel) if old_text != new_text else None,
            }
            if dropped:
                item["dropped_sections"] = dropped
            plan.append(item)

    # .gitignore managed block 替换（仅替换 llmw managed 块，段外用户自定义规则不动）
    gi_path = wiki_root / GITIGNORE_REL
    old_gi = _read_text(gi_path)
    if old_gi is not None:
        new_block = GITIGNORE_MARKER_START + "\n" + "\n".join(GITIGNORE_LINES) + "\n" + GITIGNORE_MARKER_END
        pat = re.compile(
            re.escape(GITIGNORE_MARKER_START) + r".*?" + re.escape(GITIGNORE_MARKER_END),
            re.DOTALL,
        )
        m = pat.search(old_gi)
        if m and m.group(0) != new_block:
            new_gi = pat.sub(new_block, old_gi)
            plan.append(
                {
                    "rel_path": GITIGNORE_REL,
                    "action": "gitignore-block",
                    "old": old_gi,
                    "new": new_gi,
                    "diff": _diff_text(old_gi, new_gi, GITIGNORE_REL),
                }
            )

    return plan


def apply_resync(wiki_root: Path, plan: List[Dict[str, object]]) -> List[Dict[str, str]]:
    """按 plan 写盘；返 changed[] 列表（含 rel_path + action）。"""
    changed = []  # type: List[Dict[str, str]]
    for item in plan:
        rel = item["rel_path"]  # type: ignore
        action = item["action"]  # type: ignore
        new_text = item.get("new")
        if action in ("growth-graft-error",):
            continue  # 不写盘，留作残留
        if new_text is None:
            continue
        target = wiki_root / rel  # type: ignore
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, new_text)  # type: ignore
        changed.append({"file": str(rel), "action": str(action)})
    return changed


def _load_legacy_table() -> List[Dict[str, str]]:
    """读 llmw/content/legacy_paths.toml（若存在）；返 [[legacy]] 行列表。"""
    here = Path(__file__).parent
    toml_path = here / "legacy_paths.toml"
    if not toml_path.is_file():
        return []
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, TOMLDecodeError) as e:
        raise LegacyTableCorrupt(
            f"legacy_paths.toml 读取/解析失败: {e}",
            hint="修复或重装 llmw（包内文件损坏），不要静默跳过 legacy 迁移",
        ) from e
    legacy = data.get("legacy", [])
    if not isinstance(legacy, list) or any(not isinstance(entry, dict) for entry in legacy):
        raise LegacyTableCorrupt(
            f"{toml_path}: 'legacy' 必须是表数组",
            hint="修复或重装 llmw（包内文件损坏），不要静默跳过 legacy 迁移",
        )
    return legacy


def _pending_legacy_action(wiki_root: Path, entry: Dict[str, str]) -> Optional[str]:
    kind = entry.get("kind", "")
    old_rel = entry.get("old", "")
    new_rel = entry.get("new", "")
    if not old_rel:
        return None
    old_path = wiki_root / old_rel
    new_path = wiki_root / new_rel if new_rel else None
    if kind == "move" and new_path and old_path.exists() and not new_path.exists():
        return "move"
    if kind == "remove" and old_path.exists():
        return "remove"
    return None


def apply_legacy_paths(wiki_root: Path, legacy_table: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """执行 legacy_paths.toml 表内移动/删除；返 changed[]。"""
    changed = []  # type: List[Dict[str, str]]
    for entry in legacy_table:
        action = _pending_legacy_action(wiki_root, entry)
        if action is None:
            continue
        old_rel = entry.get("old", "")
        new_rel = entry.get("new", "")
        old_path = wiki_root / old_rel
        if action == "move":
            new_path = wiki_root / new_rel
            new_path.parent.mkdir(parents=True, exist_ok=True)
            old_path.rename(new_path)
            changed.append(
                {
                    "file": old_rel,
                    "action": "legacy-move-to-" + (new_rel or "?"),
                    "note": entry.get("note", ""),
                }
            )
        else:
            if old_path.is_dir():
                import shutil

                shutil.rmtree(old_path)
            else:
                old_path.unlink()
            changed.append({"file": old_rel, "action": "legacy-remove", "note": entry.get("note", "")})
    return changed


def self_verify(wiki_root: Path) -> Dict[str, object]:
    """内联重跑 fixtures checker → 返 {error, warn, pass, skip, failures: [...]}。"""
    report = wiki_fixtures.run_checks(wiki_root, WIKI_FORMAT_VERSION)
    summary = report["summary"]  # type: ignore
    # 只保留 failed 的 check（error / warn 级）供诊断；pass/skip 不列出节省噪声
    failures = [c for c in report["checks"] if c.get("passed") is False]  # type: ignore
    return {
        "scope": "fixtures",
        "error": summary.get("error", 0),  # type: ignore
        "warn": summary.get("warn", 0),  # type: ignore
        "pass": summary.get("pass", 0),  # type: ignore
        "skip": summary.get("skip", 0),  # type: ignore
        "failures": failures,
    }


def _collect_residue(plan: List[Dict[str, object]]) -> List[Dict[str, str]]:
    """residue 汇总（growth-graft-error / dropped_sections 可见化，不静默）。"""
    residue = []  # type: List[Dict[str, str]]
    for item in plan:
        if item.get("action") == "growth-graft-error":
            residue.append(
                {
                    "type": "content-page-transform",
                    "note": f"{item.get('rel_path')} growth-graft 解析失败，需人工对照 fixture 重渲染",
                }
            )
        elif item.get("dropped_sections"):
            names = " / ".join(f"## {s}" for s in item["dropped_sections"])  # type: ignore[arg-type]
            residue.append(
                {
                    "type": "dropped-section",
                    "note": f"{item.get('rel_path')} 旧段 {names} 不在新骨架（段名=骨架契约），已丢弃；如需保留请搬入固定段或 MEMORY/ 后重跑",
                }
            )
    return residue


def _apply_plan_and_verify(
    wiki_root: Path,
    plan: List[Dict[str, object]],
    legacy_table: List[Dict[str, str]],
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Dict[str, object]]:
    changed = apply_resync(wiki_root, plan)
    _record_agents_md_fingerprint(wiki_root)
    legacy_changed = apply_legacy_paths(wiki_root, legacy_table)
    changed.extend(legacy_changed)
    residue = _collect_residue(plan)
    verified = self_verify(wiki_root)
    return changed, residue, verified


def _legacy_pending_entries(wiki_root: Path, legacy_table: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return [entry for entry in legacy_table if _pending_legacy_action(wiki_root, entry) is not None]


class SafeUpgradeAssessment(NamedTuple):
    format: FormatStatus
    safe: bool
    reasons: Tuple[str, ...]
    actions: Tuple[UpgradeAction, ...]
    manual_notices: Tuple[str, ...]


SAFE_UPGRADE_STATUS_DONE = "done"
SAFE_UPGRADE_STATUS_VERIFY_FAILED = "verify_failed"
SAFE_UPGRADE_STATUS_BLOCKED = "blocked"


class SafeUpgradeResult(NamedTuple):
    status: str
    reasons: Tuple[str, ...]
    verified: Dict[str, object]
    manual_notices: Tuple[str, ...]


class _SafeUpgradePlan(NamedTuple):
    assessment: SafeUpgradeAssessment
    plan: List[Dict[str, object]]
    legacy_table: List[Dict[str, str]]


def _manual_migration_notices(wiki_root: Path) -> Tuple[str, ...]:
    if (wiki_root / "raw" / "discussions").exists():
        return ("检测到旧 raw/discussions/ 目录：需按 upgrade-workflow 手工迁移到根级 discussions/",)
    return ()


def _pristine_reasons(wiki_root: Path, meta: Dict[str, str]) -> List[str]:
    pristine = _agents_md_pristine(wiki_root, meta["agents_md_sha256"])
    if pristine is None:
        return ["AGENTS.md 无指纹，无法确认未被手改"]
    if pristine is False:
        return ["AGENTS.md 与指纹不符（手改过）"]
    return []


_SAFE_UPGRADE_ACTIONS = frozenset({"render", "growth-graft"})
_UNSAFE_UPGRADE_ACTION_REASONS = {
    "create": "骨架文件缺失需重建: {rel}",
    "growth-graft-error": "growth-graft 解析失败: {rel}",
    "gitignore-block": ".gitignore managed 块有差异: {rel}",
}


def _inspect_upgrade_plan(plan: List[Dict[str, object]]) -> Tuple[List[str], List[UpgradeAction]]:
    reasons = []  # type: List[str]
    actions = []  # type: List[UpgradeAction]
    for item in plan:
        rel = str(item.get("rel_path", ""))
        action = str(item.get("action", ""))
        actions.append(
            UpgradeAction(
                file=rel,
                action=action,
                diff_lines=str(item.get("diff") or "").count("\n"),
            )
        )
        if action in _UNSAFE_UPGRADE_ACTION_REASONS:
            reasons.append(_UNSAFE_UPGRADE_ACTION_REASONS[action].format(rel=rel))
        elif action not in _SAFE_UPGRADE_ACTIONS:
            reasons.append(f"未知骨架同步动作 {action}: {rel}")
        if item.get("dropped_sections"):
            names = " / ".join(f"## {s}" for s in item["dropped_sections"])  # type: ignore[arg-type]
            reasons.append(f"会丢弃自定义段 {rel}: {names}")
    return reasons, actions


def _legacy_assessment(wiki_root: Path) -> Tuple[List[Dict[str, str]], List[str]]:
    try:
        legacy_table = _load_legacy_table()
    except LegacyTableCorrupt as e:
        return [], [f"legacy_paths.toml 损坏: {e}"]
    reasons = []  # type: List[str]
    for pending in _legacy_pending_entries(wiki_root, legacy_table):
        target = pending.get("new") or "(remove)"
        reasons.append(f"有待执行 legacy 路径变更: {pending.get('old')} -> {target}")
    return legacy_table, reasons


def _assess_safe_upgrade_plan(wiki_root: Path) -> _SafeUpgradePlan:
    status = check_format_status(wiki_root)
    manual_notices = _manual_migration_notices(wiki_root)
    if status.status != FORMAT_STATUS_OLDER:
        assessment = SafeUpgradeAssessment(
            format=status,
            safe=False,
            reasons=(f"format 状态为 {status.status}，无需自动安全升级",),
            actions=(),
            manual_notices=manual_notices,
        )
        return _SafeUpgradePlan(assessment, [], [])
    meta = _load_meta(wiki_root)
    if meta is None:
        assessment = SafeUpgradeAssessment(
            format=status,
            safe=False,
            reasons=("wiki_metadata.toml 读取失败或字段缺失",),
            actions=(),
            manual_notices=manual_notices,
        )
        return _SafeUpgradePlan(assessment, [], [])
    reasons = _pristine_reasons(wiki_root, meta)
    plan = plan_resync(wiki_root, meta=meta)
    if not plan:
        reasons.append("无骨架差异可同步")
    plan_reasons, actions = _inspect_upgrade_plan(plan)
    reasons.extend(plan_reasons)
    legacy_table, legacy_reasons = _legacy_assessment(wiki_root)
    reasons.extend(legacy_reasons)
    assessment = SafeUpgradeAssessment(
        format=status,
        safe=not reasons,
        reasons=tuple(reasons),
        actions=tuple(actions),
        manual_notices=manual_notices,
    )
    return _SafeUpgradePlan(assessment, plan, legacy_table)


def assess_safe_upgrade(wiki_root: Path) -> SafeUpgradeAssessment:
    return _assess_safe_upgrade_plan(wiki_root).assessment


def _safe_upgrade_json_fields(wiki_root: Path) -> Dict[str, object]:
    assessment = assess_safe_upgrade(wiki_root)
    return {
        "safe_auto_upgrade": assessment.safe,
        "safe_upgrade_reasons": list(assessment.reasons),
        "manual_notices": list(assessment.manual_notices),
    }


def apply_safe_upgrade(wiki_root: Path) -> SafeUpgradeResult:
    upgrade_plan = _assess_safe_upgrade_plan(wiki_root)
    assessment = upgrade_plan.assessment
    if not assessment.safe:
        return SafeUpgradeResult(
            status=SAFE_UPGRADE_STATUS_BLOCKED,
            reasons=assessment.reasons,
            verified={},
            manual_notices=assessment.manual_notices,
        )
    _, _, verified = _apply_plan_and_verify(wiki_root, upgrade_plan.plan, upgrade_plan.legacy_table)
    status = SAFE_UPGRADE_STATUS_VERIFY_FAILED if verified.get("error", 0) > 0 else SAFE_UPGRADE_STATUS_DONE
    return SafeUpgradeResult(
        status=status,
        reasons=(),
        verified=verified,
        manual_notices=assessment.manual_notices,
    )


def run_upgrade(wiki_root: Path, *, dry_run: bool = True, yes: bool = False, as_json: bool = False) -> int:
    """升级单 wiki；返退出码 0/1/2。"""
    meta = _load_meta(wiki_root)
    if meta is None:
        result = {
            "status": "error",
            "error": "wiki_metadata.toml 读取失败或字段缺失",
            "hint": "<wiki>/wiki_metadata.toml 必须存在且含 name/topic/created_at",
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"[llmw] error: {result['error']}", file=sys.stderr)
            if result.get("hint"):
                print(f"[llmw] hint: {result['hint']}", file=sys.stderr)
        return 2

    # 当前版本 = wiki AGENTS.md 版本钉（如实上报；解析失败 = None，不冒充 CLI 常量）
    current_format = _parse_format_version(wiki_root)
    # 版本钉领先 CLI：本地骨架比包内模板新，重渲染 = 降级，一律拒绝且不写盘
    if current_format and _compare_semver(current_format, WIKI_FORMAT_VERSION) == "newer":
        result = {
            "status": "error",
            "current_format": current_format,
            "target_format": WIKI_FORMAT_VERSION,
            "error": f"wiki format {current_format} 领先 CLI {WIKI_FORMAT_VERSION}：拒绝降级骨架",
            "hint": "更新 llmw 后重试；wiki 未做任何改动",
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"[llmw] error: {result['error']}", file=sys.stderr)
            print(f"[llmw] hint: {result['hint']}", file=sys.stderr)
        return 2

    plan = plan_resync(wiki_root, meta=meta)

    pristine = _agents_md_pristine(wiki_root, meta["agents_md_sha256"])

    # preflight: 判断 blocked_drift（非 dry-run 未 --yes 时）
    # 注：所有 diff（含 growth-graft）与 dropped_sections 都须 --yes——growth 变更
    # 可能改 frontmatter / 合并段 / 丢注释，不能因"只换头"就跳过确认
    has_diff = any(
        item.get("diff") for item in plan if item.get("action") in ("render", "gitignore-block", "growth-graft")
    )
    has_drops = any(item.get("dropped_sections") for item in plan)
    if (has_diff or has_drops) and not dry_run and not yes:
        changed_out = []  # type: List[Dict[str, object]]
        for item in plan:
            if not (item.get("diff") or item.get("dropped_sections")):
                continue
            entry = {
                "file": str(item.get("rel_path", "")),
                "action": str(item.get("action", "")),
            }
            if item.get("dropped_sections"):
                entry["dropped_sections"] = item["dropped_sections"]
            changed_out.append(entry)
        result = {
            "status": "blocked_drift",
            "current_format": current_format,
            "target_format": WIKI_FORMAT_VERSION,
            "agents_md_pristine": pristine,
            **_safe_upgrade_json_fields(wiki_root),
            "planned": changed_out,
            "residue": [],
            "verified": {"error": 0, "warn": 0, "pass": 0, "skip": 0},
            "hint": "有 diff 或将丢弃自定义段，需 --yes 确认（要保留的内容先搬 MEMORY/ 或固定段，然后重跑）",
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("== upgrade blocked_drift == ", file=sys.stderr)
            for item in plan:
                if not (item.get("diff") or item.get("dropped_sections")):
                    continue
                print(f"\n--- {item.get('rel_path')} ---", file=sys.stderr)
                if item.get("diff"):
                    print(item["diff"], file=sys.stderr)
                dropped = item.get("dropped_sections") or []
                if dropped:
                    print("  将丢弃自定义段: " + " / ".join(f"## {s}" for s in dropped), file=sys.stderr)
            print(f"\n[llmw] hint: {result['hint']}", file=sys.stderr)
        return 1

    # dry-run: 输出 plan 不写盘（dropped_sections 前置可见——唯一数据丢失路径）
    if dry_run:
        plan_out = []  # type: List[Dict[str, object]]
        for item in plan:
            entry = {
                "file": str(item.get("rel_path", "")),
                "action": str(item.get("action", "")),
                "diff": item.get("diff") or None,
            }
            if item.get("dropped_sections"):
                entry["dropped_sections"] = item["dropped_sections"]
            plan_out.append(entry)
        result = {
            "status": "dry_run",
            "current_format": current_format,
            "target_format": WIKI_FORMAT_VERSION,
            "agents_md_pristine": pristine,
            **_safe_upgrade_json_fields(wiki_root),
            "plan": plan_out,
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("== upgrade dry-run ==")
            print(f"current_format={result['current_format']} target_format={result['target_format']}")
            for item in plan:
                action = item.get("action", "")
                rel = item.get("rel_path", "")
                diff_lines = (item.get("diff") or "").count("\n")
                line = f"  [{action}] {rel}" + (f"  ({diff_lines} diff lines)" if diff_lines else "")
                dropped = item.get("dropped_sections") or []
                if dropped:
                    line += "  ⚠ 丢弃自定义段: " + " / ".join(f"## {s}" for s in dropped)
                print(line)
        return 0

    try:
        legacy_table = _load_legacy_table()
    except LegacyTableCorrupt as e:
        result = {
            "status": "error",
            "current_format": current_format,
            "target_format": WIKI_FORMAT_VERSION,
            "error": str(e),
            "hint": e.hint,
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"[llmw] error: {result['error']}", file=sys.stderr)
            if result.get("hint"):
                print(f"[llmw] hint: {result['hint']}", file=sys.stderr)
        return e.exit_code

    changed, residue, verified = _apply_plan_and_verify(wiki_root, plan, legacy_table)
    if verified.get("error", 0) > 0:
        result = {
            "status": "verify_failed",
            "current_format": current_format,
            "target_format": WIKI_FORMAT_VERSION,
            "changed": changed,
            "residue": residue,
            "verified": verified,
            "error": "自验失败（骨架已写盘；修完坏项重跑，upgrade 幂等）",
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"[llmw] error: {result['error']}", file=sys.stderr)
            print(f"[llmw] verified: error={verified.get('error', 0)} warn={verified.get('warn', 0)}", file=sys.stderr)
            for f in verified.get("failures") or []:  # 定位行格式与 check-fixtures 人读输出一致
                sev = str(f.get("severity", "")).upper()
                print(f"[llmw]   ✗ [{sev}] {f.get('id', '')} ({f.get('file', '')})", file=sys.stderr)
            print("[llmw] hint: 坏项期望/实际详情跑 llmw wiki check-fixtures", file=sys.stderr)
        return 2

    status = "done" if not residue else "done_with_residue"
    result = {
        "status": status,
        "current_format": current_format,
        "target_format": WIKI_FORMAT_VERSION,
        "changed": changed,
        "residue": residue,
        "verified": verified,
    }
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"== upgrade {status} ==")
        print(f"current_format={current_format}")
        print(f"changed: {len(changed)} files")
        if residue:
            print(f"residue: {len(residue)} items")
            for r in residue:
                print(f"  - [{r.get('type')}] {r.get('note')}")
        print(
            f"verified (fixtures only): error={verified.get('error', 0)} "
            f"warn={verified.get('warn', 0)} pass={verified.get('pass', 0)}"
        )
    return 0
