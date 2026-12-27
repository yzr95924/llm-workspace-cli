#!/usr/bin/env python3
"""wiki_lint — deterministic 健康检查（`llmw wiki lint`）。

finding 含义 / severity / 修法走 `--explain`（注册表 = llmw.content.findings）；
半定性检查由 agent 现场做。退出码：0 = 无 finding / 报告完成；1 = 有 finding；2 = 运行错误。
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set

from llmw.content._check_common import (
    SEMVER_RE,
)
from llmw.content._check_common import (
    compare_semver as _compare_semver,
)

# kebab-case 正则与 external 子目录 / anchor 文件名常量 SSOT 在 external_anchor（lint 仅消费）
from llmw.content.external_anchor import (
    ANCHOR_FILENAME,
    EXTERNAL_SUBDIR,
    SOURCE_NAME_RE,
)
from llmw.content.external_anchor import load as load_anchor
from llmw.content.findings import severity_of as _severity_of
from llmw.content.ingest_diff import FRONTMATTER_KV_RE, FRONTMATTER_RE, parse_frontmatter_simple
from llmw.content.log_format import (
    LOG_LINE_RE,
    LOG_RETENTION_LIMIT,
    parse_date_or_datetime,
)
from llmw.content.page_types import (
    REQUIRED_FRONTMATTER_FIELDS,
    TYPE_TO_DIR,
    TYPE_TO_SECTION,
    VALID_TYPES,
    WIKI_SUBDIRS,
)

DISCUSSIONS_DIR = "discussions"  # 根级用户 + LLM 协作草稿层；不可作 source 真相源
MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")
WIKILINK_RE = re.compile(r"\[\[[^\]\n]+\]\]")
EXTERNAL_URL_RE = re.compile(r"^(https?:|mailto:|//)")

# 剔 code 区再扫链接（渲染器不 linkify code 区，裸扫会误报）；等长空白替换保偏移稳定
_CODE_FENCE_RE = re.compile(r"^(?P<fence>```|~~~)[^\n]*\n.*?^(?P=fence)[^\n]*$", re.M | re.S)
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")


def strip_code_regions(text: str) -> str:
    """剔 fenced code block 与行内 code span（等长空白替换），返回处理后的文本。"""
    text = _CODE_FENCE_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    return _CODE_SPAN_RE.sub(lambda m: " " * len(m.group(0)), text)


_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _is_absolute_path(p: str) -> bool:
    """平台无关的绝对路径判定（Unix / Windows 盘符 / UNC 三种形式）。

    不走 pathlib.PurePath.is_absolute()——它按调用平台分叉，POSIX 主机判不了 Windows 路径。
    先剥成对引号：frontmatter list 元素保留引号（`'/etc/passwd'`），不剥会漏判。
    """
    if not p:
        return False
    stripped = p.strip()
    if len(stripped) >= 2 and stripped[0] in ("'", '"') and stripped[-1] == stripped[0]:
        stripped = stripped[1:-1]
    if not stripped:
        return False
    if stripped.startswith("/"):
        return True
    if stripped.startswith("\\\\"):
        return True
    if _WIN_DRIVE_RE.match(stripped):
        return True
    return False


# SSOT = llmw/__init__ 常量；SKILL.md frontmatter 由 CI gate 比对
from llmw import WIKI_FORMAT_VERSION  # noqa: E402

CURRENT_WIKI_FORMAT = WIKI_FORMAT_VERSION

SEV_RANK = {"error": 0, "warn": 1, "info": 2}


def is_external_url(url: str) -> bool:
    return bool(EXTERNAL_URL_RE.match(url.strip()))


# find_md_files 桶键全集：内容子目录 + index/log 伪桶
PAGE_BUCKETS = WIKI_SUBDIRS + ("index", "log")


def _is_archived_page(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return str(parse_frontmatter_simple(text).get("archived", "")).strip() == "true"


def find_md_files(wiki_root: Path) -> Dict[str, List[Path]]:
    """收集未归档 wiki/**/*.md，按子目录分桶。

    桶键推导自 page_types.WIKI_SUBDIRS（新增内容类型不 KeyError）。
    """
    out = {sub: [] for sub in PAGE_BUCKETS}  # type: Dict[str, List[Path]]
    wiki_dir = wiki_root / "wiki"
    if not wiki_dir.is_dir():
        return out
    for sub in WIKI_SUBDIRS:
        d = wiki_dir / sub
        if d.is_dir():
            for p in sorted(d.glob("*.md")):
                if not _is_archived_page(p):
                    out[sub].append(p)
    out["index"].append(wiki_dir / "index.md")
    out["log"].append(wiki_dir / "log.md")
    return out


def is_git_repo(path: Path) -> bool:
    """path 是否在 git 仓内（`.git/` 存在即可，不依赖 git CLI）。

    裸目录树 wiki 默认支持——无 git 时没有"未提交改动"概念，不可变性检查据此跳过。
    """
    if not path.is_dir():
        return False
    cur = path.resolve()
    while True:
        if (cur / ".git").exists():
            return True
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def git_dirty_state(wiki_root: Path) -> Optional[bool]:
    """wiki 目录工作区是否有未提交改动：True / False；无法判定（非 git 仓 / git CLI 缺失 / git 命令失败）→ None。"""
    if not wiki_root.is_dir() or not is_git_repo(wiki_root):
        return None
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "."],
            cwd=str(wiki_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return bool(result.stdout.strip())


def check_raw_immutable(wiki_root: Path, use_git: bool) -> List[str]:
    """raw/ 的 tracked 文件是否有未提交改动（非 git 仓 / raw 未跟踪 → 跳过）

    untracked 新文件（import-pdf / import-web 产物、用户新投入素材）不报——
    它们归 ingest-diff 的 untracked 信号，agent 受 git 红线约束不能代为 commit，
    若在此报 error 会卡死导入后的 lint 验收

    返回 (findings, skipped_reason)；skipped_reason 非空 = 跳过原因，由调用方展示。
    """
    if not use_git:
        return ([], "")
    raw_dir = wiki_root / "raw"
    if not raw_dir.is_dir():
        return ([], "")
    if not is_git_repo(wiki_root):
        return ([], "raw-immutable-skipped: 未启用 git（无 .git/），跳过 raw/ 不可变性检查")
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "-uno", "raw/"],
            cwd=str(wiki_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
    except FileNotFoundError:
        return ([], "raw-immutable-skipped: 未找到 git CLI，跳过 raw/ 不可变性检查")
    if result.returncode != 0:
        return ([], "raw-immutable-skipped: raw/ 未纳入 git 跟踪，跳过 raw/ 不可变性检查")
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    if not lines:
        return ([], "")
    findings = [f"raw-modified: raw/ 有 {len(lines)} 处未提交改动：{lines[0]}{' ...' if len(lines) > 1 else ''}"]
    return (findings, "")


def check_external_symlinks(wiki_root: Path) -> List[str]:
    """raw/external/ 与 anchor 的双向健康检查（扁平布局 + TOML anchor）。

    finding 名与 severity 见 llmw.content.findings；目录不存在时返回空。
    """
    findings = []  # type: List[str]
    external_dir = wiki_root / "raw" / EXTERNAL_SUBDIR
    if not external_dir.is_dir():
        return findings

    try:
        top_entries = list(external_dir.iterdir())
    except OSError:
        return findings

    symlink_names = set()  # type: Set[str]
    for entry in top_entries:
        if entry.name.startswith("."):
            continue
        if entry.name in symlink_names:
            continue
        # 先判 is_symlink：symlink-to-dir 的 is_dir() 也为 True，但 target 是目录合法
        if entry.is_symlink():
            if not SOURCE_NAME_RE.match(entry.name):
                rel = entry.relative_to(wiki_root).as_posix()
                findings.append(
                    f"external-source-name-invalid: {rel} symlink 名 '{entry.name}' 不符合 "
                    f"^[a-z0-9][a-z0-9-]*$（kebab-case 短名）"
                )
            symlink_names.add(entry.name)
            continue
        if entry.is_dir():
            rel = entry.relative_to(wiki_root).as_posix()
            findings.append(
                f"external-source-name-invalid: {rel}/ 是子目录，但 raw/external/ 为扁平布局——"
                f"symlink + anchor 应直接 in external/，不要开 <source-name>/ 子目录"
            )
            continue
        rel = entry.relative_to(wiki_root).as_posix()
        findings.append(
            f"external-source-name-invalid: {rel} 是普通文件，但 raw/external/ 顶层只允许 "
            f"symlink + '{ANCHOR_FILENAME}'（扁平布局）"
        )

    anchor_path = external_dir / ANCHOR_FILENAME
    entries = None  # type: Optional[List[Dict[str, str]]]
    if not anchor_path.is_file():
        if symlink_names:
            findings.append(
                f"external-anchor-missing: raw/external/ 下有 symlink "
                f"{sorted(symlink_names)} 但缺 '{ANCHOR_FILENAME}'（必填）"
            )
        return findings
    entries = load_anchor(anchor_path)
    if entries is None:
        findings.append(f"external-anchor-corrupt: raw/external/{ANCHOR_FILENAME} 解析失败或 0 个有效 entry")
        return findings

    entry_by_symlink = {e["symlink"]: e for e in entries if "symlink" in e}

    # 双向校验 (1)：每个 symlink 必须有 entry
    for sl_name in sorted(symlink_names):
        if sl_name not in entry_by_symlink:
            rel = (external_dir / sl_name).relative_to(wiki_root).as_posix()
            findings.append(f"external-anchor-orphan: {rel} 是 symlink 但 anchor 无对应 [[entry]]（必填关联）")
            continue
        anchor = entry_by_symlink[sl_name]
        rel = (external_dir / sl_name).relative_to(wiki_root).as_posix()
        target_path = Path(anchor["target"]).expanduser()
        if not target_path.exists():
            findings.append(
                f"external-target-dead: {rel} 的 anchor target='{anchor['target']}' "
                f"已不存在（captured_at={anchor.get('captured_at', '?')}）；"
                f"用户需重新锚定或删除 symlink"
            )
            continue
        # target 与 symlink 解析不一致 = drift。比较前双方都要 resolve()：仅
        # expanduser 不够——home 目录本身可能是 symlink（/home/x → 挂载点），
        # 会与 sl_path.resolve() 不等而误报
        sl_path = external_dir / sl_name
        try:
            current_target = str(sl_path.resolve())
        except OSError:
            current_target = ""
        try:
            expanded_anchor_target = str(Path(anchor["target"]).expanduser().resolve())
        except OSError:
            expanded_anchor_target = ""
        if current_target and expanded_anchor_target != current_target:
            findings.append(
                f"external-target-drift: {rel} 当前 symlink 解析为 "
                f"'{current_target}'，但 anchor 记录 '{anchor['target']}'"
                f"（展开后 '{expanded_anchor_target}'）；"
                f"anchor 需更新"
            )

    # 双向校验 (2)：每个 entry 必须有 symlink
    for entry in entries:
        sl_name = entry.get("symlink", "")
        if sl_name not in symlink_names:
            target = entry.get("target", "?")
            findings.append(
                f"external-symlink-missing: anchor [[entry]] symlink='{sl_name}' target='{target}' "
                f"但 raw/external/{sl_name} symlink 不存在（必填关联）"
            )

    return findings


def _lexical_parts(s: str) -> Optional[List[str]]:
    """路径字符串 → 词法段列表（去 `.`；含 `..` / 绝对路径返 None）。"""
    if not s or s.startswith("/"):
        return None
    p = Path(s)
    if p.is_absolute() or ".." in p.parts:
        return None
    parts = [x for x in p.parts if x != "."]
    return parts if parts else None


def _check_source_element(wiki_root: Path, rel: str, s) -> Optional[str]:
    """source 页单个 sources 元素 → finding 或 None（每元素至多一条，不重复报）。"""
    if not isinstance(s, str):
        return None
    # 必须相对路径——绝对路径（Unix / Windows 盘符 / UNC）破坏跨机器可移植性
    if _is_absolute_path(s):
        return (
            f"sources-absolute-path: {rel} sources 含绝对路径 '{s}'；"
            f"必须用相对 wiki 根的路径（如 raw/articles/... 或 "
            f"raw/external/<source-name>/...）（解释见 "
            f"llmw wiki lint --explain=sources-absolute-path）"
        )
    # 词法归一化（不 resolve symlink）：防 raw/../discussions/、raw/./discussions/ 等绕行
    parts = _lexical_parts(s)
    if parts is None:
        return f"sources-out-of-root: {rel} sources='{s}' 含 `..` 或绝对路径，不在 wiki 根下"
    lexical = "/".join(parts)

    # discussions/ 禁止作 source——协作草稿层不是"用户掌控的真相源"，
    # 放开口子 = provenance 后门（LLM 自产内容被当 raw 真相 ingest 回 wiki）；
    # 旧 raw/discussions/ 一并拦截，防未手动迁移的实例走旧路径绕过
    if (
        lexical == DISCUSSIONS_DIR
        or lexical.startswith(DISCUSSIONS_DIR + "/")
        or lexical.startswith("raw/" + DISCUSSIONS_DIR + "/")
    ):
        return (
            f"source-in-discussions: {rel} sources='{s}' 指向 "
            f"{DISCUSSIONS_DIR}/（含旧路径 raw/{DISCUSSIONS_DIR}/）——discussions/ "
            f"是协作草稿层，不可作 source 真相源；先 mv 到 raw/articles "
            f"等正式子树再 ingest"
        )
    # source 页必须指向 raw/ 子树（AGENTS 边界表 + page-templates 契约）
    if not lexical.startswith("raw/"):
        return (
            f"sources-not-raw: {rel} sources='{s}' 不在 raw/ 下——source 页只能引用 raw/ 现存文件或 raw/external/ 路径"
        )

    # raw/external/<symlink>/...：symlink resolve 后在 wiki 根外是合法（不判 out-of-root）
    if lexical.startswith("raw/external/"):
        lp = [x for x in parts if x not in ("raw", "external")]
        if not lp:
            return f"sources-malformed: {rel} sources='{s}' raw/external/ 路径需 <symlink>/<path-under-target>"
        sl_name = lp[0]
        if not SOURCE_NAME_RE.match(sl_name):
            return (
                f"sources-malformed: {rel} sources='{s}' external symlink 名 '{sl_name}' "
                f"不合 kebab-case（^[a-z0-9][a-z0-9-]*$）"
            )
        anchor = wiki_root / "raw" / EXTERNAL_SUBDIR / ANCHOR_FILENAME
        if not anchor.is_file():
            return (
                f"sources-external-anchor-missing: {rel} sources='{s}' "
                f"但 {anchor.relative_to(wiki_root).as_posix()} 不存在"
            )
        sl_path = wiki_root / "raw" / EXTERNAL_SUBDIR / sl_name
        if not sl_path.is_symlink() and not sl_path.exists():
            return f"sources-external-symlink-missing: {rel} sources='{s}' symlink {sl_name} 不存在"
        # 跟随 symlink 后可访问——文件或目录皆可（external repo 本身是 git 仓即目录）
        if not (wiki_root / s).exists():
            return f"sources-missing: {rel} sources='{s}' 路径不可访问"
        return None

    # 普通 raw/ 路径：resolve 后须在 wiki 根内（防 raw/../../outside）
    sp = (wiki_root / lexical).resolve()
    try:
        sp.relative_to(wiki_root.resolve())
    except ValueError:
        return f"sources-out-of-root: {rel} sources='{s}'不在 wiki 根下"
    if not sp.is_file():
        return f"sources-missing: {rel} sources='{s}'但文件不存在"
    return None


def _check_synthesis_source_element(wiki_root: Path, rel: str, s) -> Optional[str]:
    """synthesis 页单个 sources 元素 → finding 或 None；须指向 wiki 内容页。"""
    if not isinstance(s, str):
        return None
    if _is_absolute_path(s):
        return f"sources-absolute-path: {rel} sources 含绝对路径 '{s}'"
    parts = _lexical_parts(s)
    if parts is None:
        return f"sources-out-of-root: {rel} sources='{s}' 含 `..` 或绝对路径"
    lexical = "/".join(parts)
    if (
        lexical.startswith("raw/")
        or lexical.startswith(DISCUSSIONS_DIR + "/")
        or lexical.startswith("raw/" + DISCUSSIONS_DIR + "/")
    ):
        return (
            f"sources-not-wiki-page: {rel} sources='{s}' 指向 raw/ 或 discussions/——"
            f"synthesis 页只能引用 wiki/ 内内容页，不直接引 raw 或讨论稿"
        )
    target = wiki_root / "wiki" / lexical
    if not target.is_file():
        return f"sources-missing: {rel} sources='{s}' 按内容根 wiki/ 解析不存在"
    return None


def _check_sources_field(wiki_root: Path, rel: str, t: str, srcs) -> List[str]:
    """source / synthesis 页的 sources 字段校验（必填非空；逐元素查现存）。"""
    if not isinstance(srcs, list) or not srcs:
        return [f"missing-sources: {rel} type={t} 缺 'sources' 字段或为空"]
    findings = []  # type: List[str]
    check = _check_source_element if t == "source" else _check_synthesis_source_element
    for s in srcs:
        finding = check(wiki_root, rel, s)
        if finding:
            findings.append(finding)
    return findings


def check_frontmatter(wiki_root: Path) -> List[str]:
    """frontmatter 完整性 + 类型专属必填字段 + sources 校验

    校验口径（canonical = finding 注册表 llmw.content.findings）：
    - wiki 内容页：必填 frontmatter 字段 + type↔目录一致性 + 日期格式
    - type 专属必填：source/synthesis 的 sources；comparison 的 compared；synthesis 的 threads
    """
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    # wiki 内容页：完整必填校验
    for sub in WIKI_SUBDIRS:
        for p in pages[sub]:
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm = parse_frontmatter_simple(text)
            rel = p.relative_to(wiki_root).as_posix()
            for field in REQUIRED_FRONTMATTER_FIELDS:
                if field not in fm:
                    findings.append(f"missing-frontmatter: {rel} 缺 '{field}' 字段")
            t = fm.get("type")
            if t is not None and t not in VALID_TYPES:
                findings.append(f"invalid-type: {rel} type='{t}' 非法；应为 {sorted(VALID_TYPES)} 之一")
            # type 与所在子目录须一致（page_types SSOT）
            if t in VALID_TYPES and sub != TYPE_TO_DIR[t]:
                findings.append(f"type-dir-mismatch: {rel} type={t} 但位于 wiki/{sub}/——应放 wiki/{TYPE_TO_DIR[t]}/")
            # tags 若取则必须是 list（否则 tag taxonomy 静默跳过该页解析）
            if "tags" in fm and not isinstance(fm["tags"], list):
                findings.append(f"invalid-tags: {rel} tags 应为 list，当前类型不符")
            for field in ("created", "updated"):
                val = fm.get(field)
                if isinstance(val, str) and val.strip() and parse_date_or_datetime(val) is None:
                    findings.append(f"invalid-date: {rel} {field}='{val}' 不是有效 YYYY-MM-DD 或 YYYY-MM-DD HH:MM[:SS]")
            if t in ("source", "synthesis"):
                findings.extend(_check_sources_field(wiki_root, rel, t, fm.get("sources", [])))
            if t == "comparison":
                compared = fm.get("compared", [])
                if not isinstance(compared, list) or not compared:
                    findings.append(f"missing-compared: {rel} type=comparison 缺 'compared' 字段或为空")
            if t == "synthesis":
                threads = fm.get("threads", [])
                if not isinstance(threads, list) or not threads:
                    findings.append(f"missing-threads: {rel} type=synthesis 缺 'threads' 字段或为空")
    return findings


def check_frontmatter_structure(wiki_root: Path) -> List[str]:
    """frontmatter 定界符结构：闭合 `---` 须独占一行（粘连 → error），与正文间须空行（缺 → warn）。

    宽松 frontmatter 正则对粘连形态照样"剥得掉"，别的检查全绿但页面不渲染——本检查兜底。
    """
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    candidates = []  # type: List[Path]
    for sub in PAGE_BUCKETS:
        candidates.extend(pages[sub])
    for p in candidates:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if not text.startswith("---"):
            continue
        rel = p.relative_to(wiki_root).as_posix()
        strict = re.match(r"^---\n.*?\n---[ \t]*(?=\n|$)", text, re.DOTALL)
        if strict is None:
            findings.append(
                f"frontmatter-delimiter-glued: {rel} frontmatter 闭合 `---` 与正文粘连"
                "（如 `---# 标题`）——前置块定界符失效，整页不渲染；手动 Edit 补换行修复"
            )
            continue
        rest = text[strict.end() :]
        if len(rest) > 1 and not rest[1:].startswith("\n"):
            findings.append(
                f"frontmatter-no-blank-line: {rel} 闭合 `---` 与正文之间缺空行"
                "（frontmatter 后应空一行再接正文，见 page-templates.md）"
            )
    return findings


def _scan_quoted_scalar(value: str, quote: str) -> str:
    """引号标量扫描：返回问题描述，合法返回空串。

    双引号内 `\\` 只允许后接 `\\` 或 `\"`（`write new` 会生成的全部形态）——其余转义要么被标准
    解析器拒绝，要么悄悄变成换行 / 制表符而 CLI 原样保留；单引号内 `''` 是转义。
    """
    i = 1
    while i < len(value):
        char = value[i]
        if quote == '"' and char == "\\":
            next_char = value[i + 1 : i + 2]
            if next_char not in ("\\", '"'):
                return f"含不支持的转义 `\\{next_char}`"
            i += 2
            continue
        if char == quote:
            if quote == "'" and value[i + 1 : i + 2] == "'":
                i += 2
                continue
            if value[i + 1 :].strip():
                return "的引号提前闭合，其后还有内容"
            return ""
        i += 1
    return "的引号未闭合"


def _scan_frontmatter_value(val: str) -> str:
    """单行 `key: value` 的值能否被标准 YAML 正确读取：返回问题描述，合法返回空串。"""
    if not val:
        return ""
    if val[0] in "\"'":
        return _scan_quoted_scalar(val, val[0])
    if val[0] in "[{":
        return "" if val[-1] in "]}" else "的 `[…]` / `{…}` 未闭合或其后有多余内容"
    if ": " in val:
        return "是裸值但含 `: `"
    if val.startswith("#") or " #" in val:
        return "是裸值但以 `#` 开头或含 ` #`（其后会被当成注释）"
    return ""


def check_frontmatter_values(wiki_root: Path) -> List[str]:
    """frontmatter 字段值的 YAML 合法性：引号配对 / 转义 / 裸值结构 / 列表闭合。

    parse_frontmatter_simple 只按行取值不校验语法，手改出坏值时其余检查照样全绿，
    页面在标准渲染器上却不渲染或读出不同的值——与 check_frontmatter_structure 同为兜底。
    """
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    candidates = []  # type: List[Path]
    for sub in PAGE_BUCKETS:
        candidates.extend(pages[sub])
    for p in candidates:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        block = FRONTMATTER_RE.match(text)
        if block is None:
            continue
        rel = p.relative_to(wiki_root).as_posix()
        for raw in block.group(1).split("\n"):
            kv_match = FRONTMATTER_KV_RE.match(raw.rstrip())
            if kv_match is None:
                continue
            problem = _scan_frontmatter_value(kv_match.group(2))
            if problem:
                findings.append(
                    f"frontmatter-invalid-value: {rel} `{kv_match.group(1)}` 值{problem}"
                    f"（当前: `{kv_match.group(2)[:60]}`）"
                )
    return findings


def resolve_link(base: Path, link: str) -> Optional[Path]:
    """Markdown 链接 → 绝对路径；外部 URL / 锚点 / query 返回 None。"""
    link = link.strip()
    link = link.split("#", 1)[0]
    link = link.split("?", 1)[0]
    if not link:
        return None
    if is_external_url(link):
        return None
    target = (base.parent / link).resolve()
    return target


def check_link_integrity(wiki_root: Path) -> List[str]:
    """正文 Markdown 链接完整性（仅 wiki/ 范围；raw/ 下的图不查）。"""
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    all_pages = []
    for sub in PAGE_BUCKETS:
        all_pages.extend(pages[sub])
    for p in all_pages:
        if not p.is_file():
            continue
        rel = p.relative_to(wiki_root).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        body = strip_code_regions(text)
        for wm in WIKILINK_RE.finditer(body):
            findings.append(
                f"wikilink-used: {rel} 正文用了 wikilink `{wm.group(0)}`——改为相对路径链接 `[X](../<dir>/x.md)`"
            )
        for m in MD_LINK_RE.finditer(body):
            url = m.group(2)
            target = resolve_link(p, url)
            if target is None:
                continue
            try:
                target.relative_to(wiki_root.resolve() / "wiki")
            except ValueError:
                continue
            if not target.is_file():
                findings.append(
                    f"broken-link: {rel} 引用 '{url}' 解析为 {target.relative_to(wiki_root).as_posix()}，但文件不存在"
                )
    return findings


def check_index_coverage(wiki_root: Path) -> List[str]:
    """index.md 覆盖：未归档内容页必须被列出。"""
    findings = []  # type: List[str]
    index_path = wiki_root / "wiki" / "index.md"
    if not index_path.is_file():
        return ["index-missing: wiki/index.md 不存在"]
    index_text = index_path.read_text(encoding="utf-8", errors="replace")
    indexed = set()  # type: Set[str]
    for m in MD_LINK_RE.finditer(strip_code_regions(index_text)):
        url = m.group(2)
        target = resolve_link(index_path, url)
        if target is None:
            continue
        try:
            rel = target.relative_to(wiki_root).as_posix()
        except ValueError:
            continue
        indexed.add(rel)
    pages = find_md_files(wiki_root)
    for sub in WIKI_SUBDIRS:
        for p in pages[sub]:
            if not p.is_file():
                continue
            rel = p.relative_to(wiki_root).as_posix()
            if rel not in indexed:
                findings.append(f"orphan-page: {rel} 未在 wiki/index.md 中列出")
    return findings


def check_index_section_placement(wiki_root: Path) -> List[str]:
    """index.md 条目须落在页 type 对应的 `##` 类别段内（覆盖检查看不到位置错乱）。

    目标页缺失 / type 非法 → 跳过（由 broken-link / invalid-type 报，不重复）。
    """
    findings = []  # type: List[str]
    index_path = wiki_root / "wiki" / "index.md"
    if not index_path.is_file():
        return []  # index-missing 由 check_index_coverage 报
    index_text = index_path.read_text(encoding="utf-8", errors="replace")
    current_section = None  # type: Optional[str]  # None = 尚未进入任何 `##` 段
    for ln in index_text.splitlines():
        hm = re.match(r"^##\s+(.+?)\s*$", ln.strip())
        if hm:
            current_section = hm.group(1)
            continue
        em = _INDEX_ENTRY_RE.match(ln.strip())
        if not em:
            continue
        link = em.group(1).strip()
        target = resolve_link(index_path, link)
        if target is None:
            continue
        try:
            target.relative_to(wiki_root)
        except ValueError:
            continue
        if not target.is_file():
            continue
        fm = parse_frontmatter_simple(target.read_text(encoding="utf-8", errors="replace"))
        t = str(fm.get("type", "")).strip()
        expected = TYPE_TO_SECTION.get(t)
        if expected is None:
            continue
        if current_section != expected:
            rel = target.relative_to(wiki_root).as_posix()
            findings.append(
                f"index-entry-wrong-section: {rel} 条目落在 `## {current_section or '(无段)'}`"
                f"，应按 type={t} 归入 `## {expected}`（index 纪律：按类别分组 + 字母序）"
            )
    return findings


def check_log_format(wiki_root: Path) -> List[str]:
    findings = []  # type: List[str]
    log_path = wiki_root / "wiki" / "log.md"
    if not log_path.is_file():
        return ["log-missing: wiki/log.md 不存在"]
    text = log_path.read_text(encoding="utf-8", errors="replace")
    body = _strip_frontmatter_body(text)
    for i, line in enumerate(body.splitlines(), start=1):
        if not line.strip():
            continue
        if line.startswith("## "):
            if not LOG_LINE_RE.match(line):
                findings.append(
                    f"log-format: wiki/log.md 第 {i} 行格式不合规：'{line[:60]}{'...' if len(line) > 60 else ''}'"
                )
    return findings


def check_log_truncation(wiki_root: Path) -> List[str]:
    """log.md 条目数超滚动窗口上限即建议截断（完整历史靠 git）；只报告，截断由 agent 做。

    log-missing 由 check_log_format 报，这里跳过。
    """
    findings = []  # type: List[str]
    log_path = wiki_root / "wiki" / "log.md"
    if not log_path.is_file():
        return findings
    text = log_path.read_text(encoding="utf-8", errors="replace")
    body = _strip_frontmatter_body(text)
    entry_count = sum(1 for line in body.splitlines() if LOG_LINE_RE.match(line))
    if entry_count > LOG_RETENTION_LIMIT:
        findings.append(
            f"log-truncation-recommended: wiki/log.md 含 {entry_count} 条目，超过 {LOG_RETENTION_LIMIT} "
            f"滚动窗口上限；建议截断保最近 {LOG_RETENTION_LIMIT} 条"
            f"（完整历史查 git log -p -- wiki/log.md）"
        )
    return findings


# fixture 头部示例的"裸 bullet 才入解析"有两层偶然防护：行首 > 或反引号起头。本解析器
# 只跳空行 / <!-- / fence，不认 blockquote；行首裸 bullet 会被 strip 反引号后入白名单，无检查兜底。
TAXONOMY_BULLET_RE = re.compile(r"^[-*]\s+(.+)$")
TAG_KV_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

TAG_FILE_PRIMARY = "wiki/tags.md"


def _parse_tag_bullets(text: str) -> Set[str]:
    """裸 bullet 文本 → kebab-case tag 集合。

    支持 `- category：tag1 / tag2`（中英文分隔符）与 `- tag`；跳过注释 / fence / 空行。
    fence 状态跟踪：开 fence 后所有行（含 fence 内 bullet）不入白名单，关 fence 才恢复。
    """
    tags = set()  # type: Set[str]
    in_fence = False  # type: bool
    in_comment = False  # type: bool
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        # fence 开关（``` 或 ~~~）
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        # HTML 注释块（多行：<!-- ... --> 跨行时中间行全跳）
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if stripped.startswith("<!--"):
            if "-->" not in stripped:
                in_comment = True
            continue
        m = TAXONOMY_BULLET_RE.match(stripped)
        if not m:
            continue
        content = m.group(1).strip()
        sep_match = re.match(r"^([^：:]+)[：:]\s*(.+)$", content)
        if sep_match:
            tag_part = sep_match.group(2)
        else:
            tag_part = content
        for t in re.split(r"[/，,]", tag_part):
            t = t.strip().strip("`").strip("*").strip()
            if t and TAG_KV_RE.match(t):
                tags.add(t)
    return tags


def parse_tag_taxonomy(wiki_root: Path) -> Set[str]:
    """读 wiki/tags.md 白名单；文件不存在 / 解析出 0 个 → 空集合（调用方静默跳过）。"""
    primary = wiki_root / TAG_FILE_PRIMARY
    if primary.is_file():
        text = primary.read_text(encoding="utf-8", errors="replace")
        return _parse_tag_bullets(text)
    return set()


def check_tag_taxonomy(wiki_root: Path) -> List[str]:
    """内容页 frontmatter.tags 是否都在白名单内；空白名单跳过。"""
    findings = []  # type: List[str]
    allowed = parse_tag_taxonomy(wiki_root)
    if not allowed:
        return findings
    pages = find_md_files(wiki_root)
    target_pages = []  # type: List[Path]
    for sub in WIKI_SUBDIRS:
        target_pages.extend(pages[sub])
    for p in target_pages:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter_simple(text)
        tags = fm.get("tags", [])
        if not isinstance(tags, list):
            continue
        rel = p.relative_to(wiki_root).as_posix()
        for t in tags:
            if not isinstance(t, str):
                continue
            t = t.strip().strip("\"'")
            if not t:
                continue
            if t not in allowed:
                findings.append(f"tag-not-in-taxonomy: {rel} tags 含 '{t}' 不在 wiki/tags.md 白名单")
    return findings


def check_filename_kebab(wiki_root: Path) -> List[str]:
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    for sub in PAGE_BUCKETS:
        for p in pages[sub]:
            stem = p.stem
            if not SOURCE_NAME_RE.match(stem):
                rel = p.relative_to(wiki_root).as_posix()
                findings.append(
                    f"filename-not-kebab: {rel} 文件名 '{p.name}' 应使用 kebab-case（小写字母 + 数字 + 短横线）"
                )
    return findings


def check_duplicate_titles(wiki_root: Path) -> List[str]:
    findings = []  # type: List[str]
    title_to_files = {}  # type: Dict[str, List[str]]
    pages = find_md_files(wiki_root)
    for sub in WIKI_SUBDIRS:
        for p in pages[sub]:
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm = parse_frontmatter_simple(text)
            title = fm.get("title")
            if not isinstance(title, str):
                continue
            rel = p.relative_to(wiki_root).as_posix()
            title_to_files.setdefault(title, []).append(rel)
    for title, files in title_to_files.items():
        if len(files) > 1:
            findings.append(f"duplicate-title: '{title}' 出现在 {len(files)} 个页面：{', '.join(files)}")
    return findings


# 正文非空行阈值（其他 prose 引此常量）
PAGE_SIZE_THRESHOLD = 300


def _strip_frontmatter_body(text):
    """去 frontmatter，返回正文（体量统计不计 frontmatter）。"""
    body_start = 0
    if text.startswith("---"):
        m = re.match(r"^---\n.*?\n---\n?", text, re.DOTALL)
        if m:
            body_start = m.end()
    return text[body_start:]


def check_page_size(wiki_root, threshold=PAGE_SIZE_THRESHOLD):
    """正文非空行数超阈值的内容页。"""
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    for sub in WIKI_SUBDIRS:
        for p in pages[sub]:
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            body = _strip_frontmatter_body(text)
            n = sum(1 for ln in body.splitlines() if ln.strip())
            if n > threshold:
                rel = p.relative_to(wiki_root).as_posix()
                findings.append(
                    f"oversized-page: {rel} 正文 {n} 行（非空），超过 {threshold} 阈值——"
                    f"建议拆成子主题页 + cross-link（page-templates.md#生命周期与归档）"
                )
    return findings


def check_quality_signals(wiki_root):
    """认知质量信号：contested / contradictions

    字段全部可选（省略 = 不评）；只拎作者已写的信号，finding 含义见 --explain
    """
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    target_pages = []  # type: List[Path]
    for sub in WIKI_SUBDIRS:
        target_pages.extend(pages[sub])
    # contradictions 对端映射：page_rel -> 已解析对端集合（对称性检查用）
    contra_out = {}  # type: Dict[str, Set[str]]
    for p in target_pages:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter_simple(text)
        rel = p.relative_to(wiki_root).as_posix()

        if str(fm.get("contested", "")).strip().strip("\"'").lower() == "true":
            findings.append(f"contested-page: {rel} contested=true — 含未解决矛盾主张，需裁定后移除该标记")

        contras = fm.get("contradictions", [])
        if isinstance(contras, list) and contras:
            resolved = set()  # type: Set[str]
            for c in contras:
                if not isinstance(c, str):
                    continue
                target = resolve_link(p, c)
                if target is None:
                    continue
                try:
                    target_rel = target.relative_to(wiki_root.resolve()).as_posix()
                except ValueError:
                    continue
                if target.is_file():
                    resolved.add(target_rel)
                else:
                    findings.append(
                        f"contradiction-target-missing: {rel} contradictions 含 '{c}'，但该页不存在（{target_rel}）"
                    )
            if resolved:
                contra_out[rel] = resolved

    for src, targets in contra_out.items():
        for tgt in targets:
            back = contra_out.get(tgt)
            if back is None or src not in back:
                findings.append(
                    f"contradiction-asymmetric: {src} 把 {tgt} 标为矛盾对端，"
                    f"但 {tgt} 的 contradictions 未反向标注 {src}（要求双向标注）"
                )

    return findings


# index.md 条目：`- [title](path)` + 可选 description
_INDEX_ENTRY_RE = re.compile(
    r"^\s*-\s*\[[^\]]+\]\(([^)]+)\)(.*)$",
    re.MULTILINE,
)


def _iter_index_targets(wiki_root: Path, index_path: Path, index_text: str):
    """遍历 index 条目并解析 wiki 根内目标；yield (match, target)。"""
    wiki_root_resolved = wiki_root.resolve()
    for m in _INDEX_ENTRY_RE.finditer(index_text):
        target = resolve_link(index_path, m.group(1).strip())
        if target is None:
            continue
        try:
            target.relative_to(wiki_root_resolved)
        except ValueError:
            continue
        yield m, target


def check_related_links(wiki_root: Path) -> List[str]:
    """frontmatter `related` / `compared` 路径引用（文件不存在 → warn）。

    基准陷阱：字段相对内容根 `wiki/`（解析须补 `wiki/` 段），与 `sources` 的外层 `raw/` 基准不同。
    为什么是 warn：机器消费字段，不让元数据小毛病阻断批量 ingest（正文 broken-link 才是 error）。
    """
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    target_pages = []  # type: List[Path]
    for sub in WIKI_SUBDIRS:
        target_pages.extend(pages[sub])
    for p in target_pages:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter_simple(text)
        rel = p.relative_to(wiki_root).as_posix()
        # related / compared 同语义合扫；contradictions 走文件相对，不在本检查
        for field_name in ("related", "compared"):
            items = fm.get(field_name, [])
            if not isinstance(items, list) or not items:
                continue
            for idx, item in enumerate(items):
                if not isinstance(item, str):
                    continue
                if is_external_url(item):
                    continue
                # 路径准入：须为内容根相对（不含 .. / 绝对路径 / raw/ / discussions/ 前缀）
                lp = _lexical_parts(item)
                if lp is None:
                    findings.append(
                        f"related-broken-link: {rel} {field_name}[{idx}]='{item}' "
                        f"含 `..` 或绝对路径，不在内容根 wiki/ 下"
                    )
                    continue
                lexical = "/".join(lp)
                if lexical.startswith("raw/") or lexical.startswith(DISCUSSIONS_DIR + "/"):
                    findings.append(
                        f"related-broken-link: {rel} {field_name}[{idx}]='{item}' "
                        f"指向 raw/ 或 discussions/——应引用 wiki/ 内内容页"
                    )
                    continue
                # 补 wiki/ 段（内容根相对，非最外层根相对）；不 .resolve()——
                # is_file() 判定已够，跟随不存在路径反而吞错
                target = wiki_root / "wiki" / lexical
                if not target.is_file():
                    findings.append(
                        f"related-broken-link: {rel} {field_name}[{idx}]='{item}' "
                        f"按内容根 wiki/ 相对解析为 wiki/{item}，但文件不存在"
                    )
    return findings


def _iter_content_root_links(wiki_root: Path, fm: dict):
    """yield (字段名, wiki/ 内路径)，取内容根相对字段 related / compared / synthesis sources。"""
    fields = ["related", "compared"]
    if str(fm.get("type", "")).strip() == "synthesis":
        fields.append("sources")
    for field_name in fields:
        items = fm.get(field_name, [])
        items = items if isinstance(items, list) else []
        for item in items:
            if not isinstance(item, str) or is_external_url(item):
                continue
            parts = _lexical_parts(item)
            if parts is not None:
                yield field_name, wiki_root / "wiki" / "/".join(parts)


def _page_link_targets(page: Path, wiki_root: Path, text: str) -> Set[Path]:
    """一页内指向其他页的目标路径集合（正文链接 + frontmatter 关联字段，不含自链）。"""
    targets = set()  # type: Set[Path]
    body = strip_code_regions(_strip_frontmatter_body(text))
    for m in MD_LINK_RE.finditer(body):
        target = resolve_link(page, m.group(2))
        if target is not None:
            targets.add(target)
    fm = parse_frontmatter_simple(text)
    contras = fm.get("contradictions", [])
    contras = contras if isinstance(contras, list) else []
    for item in contras:
        if not isinstance(item, str) or is_external_url(item):
            continue
        target = resolve_link(page, item)
        if target is not None:
            targets.add(target)
    for _, target in _iter_content_root_links(wiki_root, fm):
        targets.add(target.resolve())
    targets.discard(page.resolve())
    return targets


def check_unreferenced_pages(wiki_root: Path) -> List[str]:
    """entity / concept 页在未归档内容页中 0 入链提示（index / log 与自链不计）。"""
    pages = find_md_files(wiki_root)
    incoming = set()  # type: Set[Path]
    for sub in WIKI_SUBDIRS:
        for page in pages[sub]:
            if page.is_file():
                text = page.read_text(encoding="utf-8", errors="replace")
                incoming.update(_page_link_targets(page, wiki_root, text))
    findings = []  # type: List[str]
    for sub in (TYPE_TO_DIR["entity"], TYPE_TO_DIR["concept"]):
        for page in pages[sub]:
            if page.is_file() and page.resolve() not in incoming:
                rel = page.relative_to(wiki_root).as_posix()
                findings.append(
                    f"unreferenced-page: {rel} 未被其他未归档内容页引用（index / log 与自链不计）——"
                    f"核对补交叉引用或归档退役"
                )
    return findings


def check_archived_in_index(wiki_root: Path) -> List[str]:
    """归档页不得留在 wiki/index.md（query 检索时不应返回退役结论）。"""
    findings = []
    index_path = wiki_root / "wiki" / "index.md"
    if not index_path.is_file():
        return findings
    index_text = index_path.read_text(encoding="utf-8", errors="replace")
    for _, target in _iter_index_targets(wiki_root, index_path, strip_code_regions(index_text)):
        if not target.is_file():
            continue
        fm = parse_frontmatter_simple(target.read_text(encoding="utf-8", errors="replace"))
        if str(fm.get("archived", "")).strip() == "true":
            rel = target.relative_to(wiki_root).as_posix()
            findings.append(
                f"archived-in-index: {rel} archived=true 但仍在 wiki/index.md——"
                f"归档页须退 index（`llmw wiki write index remove <page>`）"
            )
    return findings


def check_archived_page_references(wiki_root: Path) -> List[str]:
    """未归档页 frontmatter 是否引用归档页（related / compared / synthesis sources）。"""
    findings = []  # type: List[str]
    pages = find_md_files(wiki_root)
    for sub in WIKI_SUBDIRS:
        for p in pages[sub]:
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm = parse_frontmatter_simple(text)
            rel = p.relative_to(wiki_root).as_posix()
            for field_name, target in _iter_content_root_links(wiki_root, fm):
                if target.is_file() and _is_archived_page(target):
                    target_rel = target.relative_to(wiki_root).as_posix()
                    findings.append(
                        f"archived-page-referenced: {rel} `{field_name}` 引用归档页 {target_rel}——"
                        f"改指向替代页或移除引用"
                    )
    return findings


def check_index_entry_drift(wiki_root: Path) -> List[str]:
    """index.md 条目与被链页 frontmatter 的 title/description 漂移。"""
    findings = []
    index_path = wiki_root / "wiki" / "index.md"
    if not index_path.is_file():
        return findings
    index_text = index_path.read_text(encoding="utf-8", errors="replace")
    for m, target in _iter_index_targets(wiki_root, index_path, strip_code_regions(index_text)):
        rest = m.group(2)
        if not target.is_file():
            continue
        target_text = target.read_text(encoding="utf-8", errors="replace")
        target_fm = parse_frontmatter_simple(target_text)
        expected_title = str(target_fm.get("title", "")).strip()
        expected_desc = str(target_fm.get("description", "")).strip()
        title_match = re.match(r"\s*-\s*\[([^\]]+)\]", m.group(0))
        actual_title = title_match.group(1).strip() if title_match else ""
        desc_part = rest.strip()
        if desc_part.startswith("— ") or desc_part.startswith("—"):
            actual_desc = desc_part.lstrip("—").strip()
        else:
            actual_desc = ""
        if expected_title and actual_title != expected_title:
            rel = target.relative_to(wiki_root).as_posix()
            findings.append(
                f"index-entry-drift: wiki/index.md 条目 title='{actual_title}' "
                f"但 {rel} frontmatter title='{expected_title}'——"
                f"用 `llmw wiki write index add` 刷新"
            )
        elif actual_desc != expected_desc:
            rel = target.relative_to(wiki_root).as_posix()
            findings.append(
                f"index-entry-drift: wiki/index.md 条目 description='{actual_desc[:50]}' "
                f"但 {rel} frontmatter description='{expected_desc[:50]}'——"
                f"用 `llmw wiki write index add` 刷新"
            )
    return findings


def check_index_duplicates(wiki_root: Path) -> List[str]:
    """index.md 同一链接出现多条（含等价路径归一化后比对）。"""
    findings = []
    index_path = wiki_root / "wiki" / "index.md"
    if not index_path.is_file():
        return findings
    index_text = index_path.read_text(encoding="utf-8", errors="replace")
    wiki_root_resolved = wiki_root.resolve()
    link_count = {}  # type: Dict[str, int]
    for _, target in _iter_index_targets(wiki_root, index_path, strip_code_regions(index_text)):
        rel = target.relative_to(wiki_root_resolved).as_posix()
        link_count[rel] = link_count.get(rel, 0) + 1
    for rel, count in sorted(link_count.items()):
        if count > 1:
            findings.append(
                f"index-duplicate-entry: wiki/index.md 有 {count} 条指向 {rel}——"
                f"保留信息最完整的一条（`llmw wiki write index add` 可刷新去重）"
            )
    return findings


def severity_of(finding: str) -> str:
    """从 finding 文本取严重性——注册表 SSOT 见 llmw.content.findings。"""
    return _severity_of(finding)


# 当前配置表格式版本行（容忍用户编辑变体，如多余空格 / 备注尾部；semver 单独抓取）
FORMAT_ROW_RE = re.compile(r"^\s*\|\s*Wiki Format 版本\s*\|\s*([^|]+?)\s*\|")


def parse_format_version(wiki_root: Path) -> Optional[str]:
    """抽 AGENTS.md 当前配置表的 `Wiki Format 版本`；解析失败 / 缺文件 → None。

    只认表行不扫全文（防误抓正文版本号）；表被编辑坏 → None，让上游提示人工填回而不是猜。
    """
    md_file = wiki_root / "AGENTS.md"
    if not md_file.is_file():
        return None
    try:
        text = md_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        m = FORMAT_ROW_RE.match(line)
        if not m:
            continue
        cell = m.group(1).strip()
        semver = SEMVER_RE.search(cell)
        if semver:
            return semver.group(0)
        return None
    return None


def check_format_version(wiki_root: Path) -> List[str]:
    """常规 lint 里报 wiki 版本新旧（只产 warn）"""
    findings = []  # type: List[str]
    current = parse_format_version(wiki_root)
    if current is None:
        findings.append(
            "wiki-format-version-unparsed: AGENTS.md 末尾当前配置表的 `Wiki Format 版本` 行无法解析"
            "（缺 AGENTS.md 或表格格式破坏）——"
            "跑 `llmw wiki upgrade` 查看重渲染 diff"
        )
        return findings
    cmp = _compare_semver(current, CURRENT_WIKI_FORMAT)
    if cmp == "older":
        findings.append(
            f"wiki-format-version-stale: AGENTS.md 末尾当前配置表 format {current} 落后 llmw 支持版本 {CURRENT_WIKI_FORMAT}——"
            "跑 `llmw wiki upgrade` 走升级流程"
        )
    elif cmp == "newer":
        findings.append(
            f"wiki-format-version-ahead: AGENTS.md 末尾当前配置表 format {current} 领先 llmw 支持版本 {CURRENT_WIKI_FORMAT}——"
            "更新 llmw 安装对齐"
        )
    # equal / unknown → 无 finding
    return findings


def run(
    wiki_root: Path,
    *,
    severity: str = "all",
    no_git: bool = False,
    json_mode: bool = False,
) -> int:
    """lint 业务入口（flag SSOT 在 llmw.cli argparse 树）。

    no_git=True 完全不检测 git；否则按 `.git/` 自动决定（裸目录树 wiki 默认支持）。
    json_mode=True 输出 findings / notes / summary 到 stdout。
    """
    if not (wiki_root / "wiki").is_dir():
        print(f"ERROR: {wiki_root}/wiki 不存在（wiki 还没 setup？）", file=sys.stderr)
        return 2

    effective_use_git = not no_git

    all_findings = []  # type: List[str]
    info_notes = []  # type: List[str]  # 说明性输出，不受 --severity 过滤
    all_findings.extend(check_format_version(wiki_root))
    raw_findings, raw_skip = check_raw_immutable(wiki_root, effective_use_git)
    all_findings.extend(raw_findings)
    if raw_skip:
        info_notes.append(raw_skip)
    all_findings.extend(check_frontmatter(wiki_root))
    all_findings.extend(check_frontmatter_structure(wiki_root))
    all_findings.extend(check_frontmatter_values(wiki_root))
    all_findings.extend(check_link_integrity(wiki_root))
    all_findings.extend(check_index_coverage(wiki_root))
    all_findings.extend(check_index_section_placement(wiki_root))
    all_findings.extend(check_log_format(wiki_root))
    all_findings.extend(check_log_truncation(wiki_root))
    all_findings.extend(check_filename_kebab(wiki_root))
    all_findings.extend(check_duplicate_titles(wiki_root))
    all_findings.extend(check_tag_taxonomy(wiki_root))
    all_findings.extend(check_external_symlinks(wiki_root))
    all_findings.extend(check_page_size(wiki_root))
    all_findings.extend(check_quality_signals(wiki_root))
    all_findings.extend(check_related_links(wiki_root))
    all_findings.extend(check_unreferenced_pages(wiki_root))

    # 归档页仍在 index 检查（find_md_files 排除了归档页，index 条目仍在）
    all_findings.extend(check_archived_in_index(wiki_root))

    # 未归档页 frontmatter 引用归档页检查（归档页不在 find_md_files 未归档页集合内）
    all_findings.extend(check_archived_page_references(wiki_root))

    # index title/description 漂移检查
    all_findings.extend(check_index_entry_drift(wiki_root))

    # index 重复条目检查
    all_findings.extend(check_index_duplicates(wiki_root))

    if severity != "all":
        threshold = SEV_RANK[severity]
        all_findings = [f for f in all_findings if SEV_RANK[severity_of(f)] <= threshold]

    by_sev = {"error": [], "warn": [], "info": []}  # type: Dict[str, List[str]]
    for f in all_findings:
        by_sev[severity_of(f)].append(f)

    if json_mode:
        payload = {
            "findings": [
                {
                    "name": f.split(":", 1)[0].strip(),
                    "severity": sev,
                    "text": f,
                }
                for sev in ("error", "warn", "info")
                for f in by_sev[sev]
            ],
            "notes": info_notes,
            "summary": {
                "error": len(by_sev["error"]),
                "warn": len(by_sev["warn"]),
                "info": len(by_sev["info"]),
                "total": len(all_findings),
            },
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if not all_findings else 1

    if info_notes:
        print("\n[NOTES]")
        for n in info_notes:
            print(f"  {n}")

    if not all_findings:
        print("No issues found. ✓")
        return 0

    for sev in ("error", "warn", "info"):
        if by_sev[sev]:
            print(f"\n[{sev.upper()}] ({len(by_sev[sev])})")
            for f in by_sev[sev]:
                print(f"  {f}")

    print()
    print(f"Total: {len(all_findings)} finding(s)")
    return 1
