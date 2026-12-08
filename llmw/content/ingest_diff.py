#!/usr/bin/env python3
"""ingest_diff — 找出 raw/ 里需要 LLM 关注的文件（`llmw wiki ingest-diff`）。

"已摄取"判定 = source 页 frontmatter.sources ∪ log.md ingest 记录（新条目 raw 路径
精确命中 / 老条目标题 slug 归一化兜底）。

stdout 保持纯路径（--json / --relative 可换格式）；计数总结走 stderr。退出码 0/1/2。
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Set, Tuple

# log 行格式正则 + created/updated 时间解析 SSOT 来自 log_format 模块
from llmw.content.log_format import LOG_INGEST_RE, parse_date_or_datetime, parse_datetime

# 简易 YAML frontmatter 解析（不依赖 pyyaml，避免 setup 阶段的依赖膨胀）
# 支持最常见的 key: value 形式（含数组、字符串）
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
FRONTMATTER_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")
_DOUBLE_QUOTE_ESCAPE_RE = re.compile(r"\\([\"\\])")


def _unquote_scalar(val: str) -> str:
    """带引号的标量取值：双引号还原 `\\` 与 `\"`，单引号还原 `''`；其余形态只剥首尾引号。"""
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        inner = val[1:-1]
        return inner.replace("''", "'") if val[0] == "'" else _DOUBLE_QUOTE_ESCAPE_RE.sub(r"\1", inner)
    return val.strip("\"'")


def parse_frontmatter_simple(text: str) -> Dict:
    """轻量 YAML frontmatter 解析；只处理 skill 实际写出的格式

    空值语义：`key:`（无值）先挂起——下一行若是 "  - item" 列表项则按 list 解析，
    否则落定为空字符串；`key: []` 是立即的空 list（后续跟随的列表项不再吸收）。
    """
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}
    block = m.group(1)
    result = {}  # type: Dict[str, object]
    pending_key = None  # type: Optional[str]  # `key:` 空值——等下一行确认 list 还是空标量
    current_list_key = None  # type: Optional[str]
    current_list_items = []  # type: List[str]

    def _flush_list():
        nonlocal current_list_key, current_list_items
        if current_list_key is not None:
            result[current_list_key] = current_list_items
            current_list_key = None
            current_list_items = []

    for raw_line in block.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        # 列表项（仅当上一行是 `key:` 空值 或已在列表内）
        list_match = re.match(r"^\s+-\s+(.+?)\s*$", line)
        if list_match and (pending_key is not None or current_list_key is not None):
            if pending_key is not None:
                current_list_key = pending_key
                pending_key = None
            current_list_items.append(list_match.group(1).strip())
            continue
        # 新 key 前收尾：挂起的空值按空字符串落定；上个 list 提交
        if pending_key is not None:
            result[pending_key] = ""
            pending_key = None
        _flush_list()
        kv_match = FRONTMATTER_KV_RE.match(line)
        if not kv_match:
            continue
        key = kv_match.group(1)
        val = kv_match.group(2).strip()
        if val == "":
            pending_key = key
        elif val == "[]":
            result[key] = []
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            if not inner:
                result[key] = []
            else:
                items = [x.strip().strip("\"'") for x in inner.split(",")]
                result[key] = items
        else:
            result[key] = _unquote_scalar(val)
    if pending_key is not None:
        result[pending_key] = ""
    _flush_list()
    return result


INGEST_GLOBS = ("*.md", "*.markdown", "*.txt")

REASON_UNTRACKED = "untracked"
REASON_STALE_RAW = "stale-raw"
REASON_LOG_ONLY_NO_SOURCE_PAGE = "log-only-no-source-page"
REASONS = (REASON_UNTRACKED, REASON_STALE_RAW, REASON_LOG_ONLY_NO_SOURCE_PAGE)


def collect_raw_files(raw_root: Path) -> List[Path]:
    """递归收集 raw/ 下可摄取的文本素材（排除 assets/ 与旧 raw/discussions/ 子树等）。

    assets/ 是图片 / 附件终态（不该被当 untracked 信号）；raw/discussions/ 是旧布局的
    协作草稿层，列出来会诱导 LLM 把自己写的草稿当 raw 真相 ingest（provenance 后门）——
    根级 discussions/ 不在 raw/ 扫描域，旧路径保留排除防未迁移实例误 ingest。
    """
    if not raw_root.is_dir():
        return []
    files = []  # type: List[Path]
    seen = set()  # type: Set[str]
    # assets/ + 旧 raw/discussions/ 子树整体跳过（rglob 会先遍历到，命中后按祖先过滤）
    skip_dirs = {raw_root / "assets", raw_root / "discussions"}
    for pattern in INGEST_GLOBS:
        for p in raw_root.rglob(pattern):
            if not p.is_file():
                continue
            if any(parent in skip_dirs for parent in p.parents):
                continue
            name = p.name
            if name.startswith("."):
                continue
            if name == "Thumbs.db":
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            files.append(p)
    return files


def normalize_rel(path: Path, base: Path) -> str:
    """把绝对路径转成相对 base 的 POSIX 风格字符串"""
    rel = path.relative_to(base)
    return rel.as_posix()


def _slugify(s: str) -> str:
    """标题 / 文件名 → kebab-case slug（对齐 `write new --slug` 约定）；无可归一字符 → ""。

    log 标题是 source 页 title、raw 比对对象是文件名 stem，两者只在命名对齐时同源——
    slug 归一化把 "Attention Is All You Need" 与 stem `attention-is-all-you-need` 对上。
    """
    return re.sub(r"[^a-z0-9]+", "-", s.strip().lower()).strip("-")


def collect_ingested_from_log(log_path: Path) -> Tuple[Set[str], Set[str]]:
    """从 log.md 提取 ingest 记录 → (标题集合, raw 相对路径集合)。

    新条目（write log --raw）带 raw 路径 → 精确命中；老条目只有 title → 调用方
    slug 归一化兜底（提示性；"已摄取"判定主要靠 source 页 frontmatter）。
    """
    titles = set()  # type: Set[str]
    raw_paths = set()  # type: Set[str]
    if not log_path.is_file():
        return titles, raw_paths
    for line in log_path.read_text(encoding="utf-8").splitlines():
        m = LOG_INGEST_RE.match(line)
        if m:
            titles.add(m.group("title").strip())
            if m.group("raw"):
                raw_paths.add(m.group("raw").strip())
    return titles, raw_paths


def _normalize_raw_path(raw: str) -> str:
    """raw 路径词法归一化（去 `.` / 双斜杠 / `..` 拒绝）；返归一化 POSIX 路径或原串。"""
    if not raw or raw.startswith("/"):
        return raw
    parts = [x for x in Path(raw).parts if x != "."]
    if ".." in parts:
        return raw  # 保留原串让上游报错
    return "/".join(parts) if parts else raw


def collect_ingested_sources_map(wiki_root: Path) -> Dict[str, List[Path]]:
    """frontmatter.sources → raw 相对路径（POSIX，词法归一化后）到引用页列表的映射。"""
    mapping = {}  # type: Dict[str, List[Path]]
    sources_dir = wiki_root / "wiki" / "sources"
    if not sources_dir.is_dir():
        return mapping
    for p in sources_dir.glob("*.md"):
        text = p.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter_simple(text)
        srcs = fm.get("sources", [])
        if isinstance(srcs, list):
            for s in srcs:
                if isinstance(s, str):
                    mapping.setdefault(_normalize_raw_path(s.strip()), []).append(p)
    return mapping


def raw_newer_than_source(raw_path: Path, source_page: Path) -> bool:
    """raw mtime 是否晚于未归档 source 页 updated。

    updated 带 HH:MM[:SS] → 按时刻比较（同日不同时刻可分先后）；
    只有日期 → 跨日报 stale、同日保守不报（分不出先后）。
    """
    text = source_page.read_text(encoding="utf-8", errors="replace")
    fm = parse_frontmatter_simple(text)
    if str(fm.get("archived", "")).strip() == "true":
        return False
    updated = fm.get("updated")
    try:
        raw_time = datetime.fromtimestamp(raw_path.stat().st_mtime)
    except OSError:
        return False
    upd_dt = parse_datetime(updated)
    if upd_dt is not None:
        return raw_time > upd_dt
    upd_date = parse_date_or_datetime(updated)
    if upd_date is None:
        return False
    return raw_time.date() > upd_date


def run(wiki_root: Path, *, as_json: bool = False, relative: bool = False, check_stale: bool = False) -> int:
    """ingest-diff 业务入口（cli.py dispatch 直调；flag SSOT 在 llmw.cli argparse 树）。"""
    raw_root = wiki_root / "raw"
    if not raw_root.is_dir():
        print(f"ERROR: {raw_root} 不存在（wiki 还没 setup？）", file=sys.stderr)
        return 2

    raw_files = collect_raw_files(raw_root)
    src_map = collect_ingested_sources_map(wiki_root)
    ingested_paths = set(src_map.keys())
    dir_sources = [k for k in ingested_paths if (wiki_root / k).is_dir()]
    log_titles, log_raw_paths = collect_ingested_from_log(wiki_root / "wiki" / "log.md")
    log_title_slugs = {_slugify(t) for t in log_titles} - {""}

    pending = []  # list of (Path, reason) tuples
    for p in raw_files:
        rel_to_root = normalize_rel(p, wiki_root)
        if rel_to_root in ingested_paths:
            if check_stale:
                for sp in src_map[rel_to_root]:
                    if raw_newer_than_source(p, sp):
                        pending.append((p, REASON_STALE_RAW))
                        break
            continue
        if any(rel_to_root.startswith(d + "/") for d in dir_sources):
            # 目录源（external 整仓语料）按 source 页整体覆盖，不按单文件报 stale——
            # 摘要是否过期由用户判断（见 skill external 流程）
            continue
        stem = p.stem
        # 新条目 raw 路径精确命中；老条目（无路径）走标题 slug 归一化兜底（启发式）
        if rel_to_root in log_raw_paths or _slugify(stem) in log_title_slugs:
            pending.append((p, REASON_LOG_ONLY_NO_SOURCE_PAGE))
            continue
        pending.append((p, REASON_UNTRACKED))

    if as_json:
        out = []
        for p, reason in pending:
            rel = normalize_rel(p, wiki_root) if relative else normalize_rel(p, raw_root)
            stat = p.stat()
            out.append(
                {
                    "path": rel,
                    "abs_path": str(p),
                    "size_bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                    "reason": reason,
                }
            )
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        if not pending:
            print("All raw files are ingested. ✓")
        else:
            for p, _ in pending:
                if relative:
                    print(normalize_rel(p, wiki_root))
                else:
                    print(normalize_rel(p, raw_root))

    if pending:
        counts = {}  # type: Dict[str, int]
        for _, reason in pending:
            counts[reason] = counts.get(reason, 0) + 1
        parts = [f"{c} {r}" for r, c in counts.items()]
        print("Summary: {}".format(", ".join(parts)), file=sys.stderr)
        if counts.get(REASON_STALE_RAW):
            print(
                f"（{REASON_STALE_RAW} = raw 被用户更新过、需重新摄取；对应 source 页已存在，ingest 时走 Edit 而非 Write）",
                file=sys.stderr,
            )

    log_only = [pr for pr in pending if pr[1] == REASON_LOG_ONLY_NO_SOURCE_PAGE]
    if log_only and not as_json:
        print(file=sys.stderr)
        print(
            f"WARN: {len(log_only)} 个文件在 log.md 中有 ingest 记录但对应的 source 页缺失，建议重建：", file=sys.stderr
        )
        for p, _ in log_only:
            print(f"  {p}", file=sys.stderr)

    return 1 if pending else 0
