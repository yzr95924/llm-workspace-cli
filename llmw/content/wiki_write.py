#!/usr/bin/env python3
"""wiki_write — 机械字节写操作（子命令 log / index / touch / new）。

准入：输出字节是输入的纯函数且 lint 可验证产物；**默认路径不是闸门**——agent 遇到
脚本不支持的形态退到 Edit/Write 不算违规。
退出码：0 = 成功（含 no-op）；2 = 运行错误 / 参数错误。命令示例见 `llmw wiki write --help`。
"""

import re
import sys
from datetime import datetime
from pathlib import Path

from llmw.content.external_anchor import SOURCE_NAME_RE
from llmw.content.ingest_diff import parse_frontmatter_simple
from llmw.content.log_format import LOG_LINE_RE, LOG_OPS, LOG_RETENTION_LIMIT
from llmw.content.page_types import (
    CONTENT_TYPES,
    TYPE_TO_DIR,
    TYPE_TO_SECTION,
    WIKI_SUBDIRS,
)
from llmw.fsutil import atomic_write

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?", re.DOTALL)
_INDEX_ENTRY_RE = re.compile(r"^\s*-\s*\[([^\]]+)\]\(([^)]+)\)(.*)$")
_SECTION_RE = re.compile(r"^##\s+(.+)$")
_SUBSECTION_RE = re.compile(r"^#{3,6}\s+")
_PLACEHOLDER_RE = re.compile(r"^_\s*（暂无内容）\s*_$")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _log_body_start(text):
    """跳过 frontmatter，返回正文起始偏移（与 lint check_log_format 同口径）"""
    if text.startswith("---"):
        m = _FRONTMATTER_RE.match(text)
        if m:
            return m.end()
    return 0


def _validate_raw_arg(wiki_root, raw):
    """log --raw 校验：wiki 根相对 + raw/ 前缀 + 无 | 换行/绝对路径/.. + 文件存在；返错误串或 None。"""
    if raw != raw.strip() or not raw:
        return f"log --raw 不能为空或带首尾空白：{raw!r}"
    if "|" in raw or "\n" in raw:
        return f"log --raw 不能含 | 或换行：{raw}"
    if raw.startswith("/") or "\\" in raw:
        return f"log --raw 必须是 wiki 根相对路径（POSIX）：{raw}"
    parts = Path(raw).parts
    if not parts or parts[0] != "raw" or ".." in parts:
        return f"log --raw 必须 raw/ 起头的 wiki 根相对路径：{raw}"
    if not (Path(wiki_root) / raw).is_file():
        return f"log --raw 指向的文件不存在：{raw}"
    return None


def _validate_raw_args(wiki_root, args):
    """log --raw 前导校验 + 归一化 → (规范路径列表, 错误串)；未传 --raw 返 ([], None)。

    归一化（as_posix）在写侧收口——与 ingest-diff 的 normalize_rel 同源可比，
    raw/./x.md、raw//x.md 等非规范输入落盘前即收敛为规范串。
    """
    raws = args.raw or []
    if not raws:
        return [], None
    if args.op != "ingest":
        return [], f"log --raw 仅用于 --op=ingest（当前 op={args.op}）"
    if args.bulk:
        return [], "log --raw 不能与 --bulk 同用（bulk 行不记路径）"
    if not args.title or len(raws) != len(args.title):
        return [], f"log --raw 需与 --title 数量相等按序配对（raw={len(raws)}, title={len(args.title or [])}）"
    norms = []
    for raw in raws:
        err = _validate_raw_arg(wiki_root, raw)
        if err:
            return [], err
        norms.append(Path(raw).as_posix())
    return norms, None


def _validate_log_title(title):
    """log 标题准入：非空 / 单行 / 不含 `|`（防标题伪造第三段 raw 路径）。"""
    if not title.strip():
        return "log 标题必须非空"
    if "\n" in title:
        return "log 标题必须单行"
    if "|" in title:
        return f"log 标题不能含 `|`（会伪造 raw 段）：{title}"
    return None


def cmd_log(wiki_root, args):
    log_path = Path(wiki_root) / "wiki" / "log.md"
    if not log_path.is_file():
        return "log-missing: wiki/log.md 不存在", 1
    raws, raw_err = _validate_raw_args(wiki_root, args)
    if raw_err:
        return raw_err, 1
    if args.bulk:
        if not args.topic or args.count is None:
            return "log --bulk 需 --topic 与 --count", 1
        topic_err = _validate_log_title(args.topic)
        if topic_err:
            return f"log --topic {topic_err}", 1
        lines = [f"## [{_now()}] {args.op} | Bulk: {args.topic} ({args.count} sources)"]
    else:
        if not args.title:
            return "log 需至少一个 --title（或 --bulk）", 1
        for t in args.title:
            err = _validate_log_title(t)
            if err:
                return err, 1
        lines = [
            f"## [{_now()}] {args.op} | {t.strip()}" + (f" | {raws[i]}" if raws else "")
            for i, t in enumerate(args.title)
        ]
    text = log_path.read_text(encoding="utf-8", errors="replace")
    if not text.endswith("\n"):
        text += "\n"
    for line in lines:
        if not LOG_LINE_RE.match(line):
            return f"生成的 log 行格式非法（不该发生）：{line}", 1
        text += line + "\n"
    body_start = _log_body_start(text)
    body = text[body_start:]
    body_lines = body.splitlines()
    entry_idx = [i for i, ln in enumerate(body_lines) if LOG_LINE_RE.match(ln)]
    if len(entry_idx) > LOG_RETENTION_LIMIT:
        # 截断必须保留 frontmatter 后的 preamble（空行 + 说明块）——旧实现会连说明块一起丢
        keep_from = entry_idx[-LOG_RETENTION_LIMIT]
        preamble = body_lines[: entry_idx[0]]
        body = "\n".join(preamble + body_lines[keep_from:]) + "\n"
        text = text[:body_start] + body
        print(
            f"log 条目数超过 {LOG_RETENTION_LIMIT}，已截断保最近 {LOG_RETENTION_LIMIT} 条"
            "（完整历史见 git log -p -- wiki/log.md）",
            file=sys.stderr,
        )
    atomic_write(log_path, text)
    print(f"已追加 {len(lines)} 条 log 条目到 wiki/log.md", file=sys.stderr)
    return None, 0


def _index_page_paths(wiki_root, page_arg):
    """index add/remove 的页面参数 → wiki/ 内容子目录下的 .md 页（路径准入闸门）。

    只接受 wiki/<content-subdir>/<file>.md 形态：首段必须是 wiki/，
    第二段必须是内容子目录（entities/concepts/sources/comparisons/syntheses）。
    """
    p = Path(page_arg)
    if not p.is_absolute():
        p = Path(wiki_root) / p
    try:
        rel = p.resolve().relative_to(Path(wiki_root).resolve()).as_posix()
    except ValueError:
        return None
    parts = rel.split("/")
    if len(parts) != 3 or parts[0] != "wiki" or parts[1] not in WIKI_SUBDIRS or parts[2] == "":
        return None
    if not rel.endswith(".md"):
        return None
    return rel


def _index_link_for(rel):
    """index.md（在 wiki/ 内）视角的链接：`wiki/sources/foo.md` → `sources/foo.md`"""
    parts = rel.split("/")
    return "/".join(parts[1:])


def _index_entry_link(line):
    """index 条目行 → 其 link；非条目行返 None。"""
    m = _INDEX_ENTRY_RE.match(line)
    return m.group(2).strip() if m else None


def _index_entry_title(line):
    m = _INDEX_ENTRY_RE.match(line.rstrip("\r\n"))
    return m.group(1).strip() if m else ""


def _section_for_entry(lines, entry_line):
    """entry_line 所在 `## ` 段名（首个段头之前返 None）；按内容匹配定位。"""
    current = None
    for ln in lines:
        m = _SECTION_RE.match(ln.strip())
        if m:
            current = m.group(1).strip()
        if ln == entry_line:
            return current
    return None


def _section_has_subsections(lines, section):
    in_section = False
    for ln in lines:
        m = _SECTION_RE.match(ln.strip())
        if m:
            in_section = m.group(1).strip() == section
            continue
        if in_section and _SUBSECTION_RE.match(ln.strip()):
            return True
    return False


def _split_section_body(section_lines):
    """段 body 拆成 (内容行, 段首有无空行, 段尾有无空行)；全空 body（remove 清空段后的残留）首行归段首、其余归段尾"""
    non_blank = [position for position, ln in enumerate(section_lines) if ln.strip()]
    if not non_blank:
        return [], bool(section_lines), len(section_lines) > 1
    first, last = non_blank[0], non_blank[-1]
    return section_lines[first : last + 1], first > 0, last < len(section_lines) - 1


def _insert_index_entry(lines, section, entry, title):
    """把 entry 按标题序插进 `## section` 段的内容行并返回新行列表；没有该段返 None"""
    in_section = False
    seen_target = False
    target_idx = None
    section_lines = []
    out = []
    for line in lines:
        m = _SECTION_RE.match(line.strip())
        if m:
            if in_section:
                in_section = False
            out.append(line)
            in_section = m.group(1).strip() == section
            if in_section:
                seen_target = True
                target_idx = len(out) - 1
            continue
        if in_section:
            section_lines.append(line)
        else:
            out.append(line)
    if not seen_target:
        return None

    content_lines, has_leading_blank, has_trailing_blank = _split_section_body(section_lines)
    entries = [_INDEX_ENTRY_RE.match(ln) for ln in content_lines if _INDEX_ENTRY_RE.match(ln)]
    if entries:
        insert_at = content_lines.index(entries[-1].string) + 1
        for i, m in enumerate(entries):
            if m.group(1).strip().lower() > title.lower():
                insert_at = content_lines.index(entries[i].string)
                break
        content_lines.insert(insert_at, entry + "\n")
    else:
        content_lines = [ln for ln in content_lines if not _PLACEHOLDER_RE.match(ln.strip())]
        if content_lines and not content_lines[-1].endswith("\n"):
            content_lines[-1] += "\n"
        content_lines.append(entry + "\n")
    section_lines = (["\n"] if has_leading_blank else []) + content_lines + (["\n"] if has_trailing_blank else [])
    return out[: target_idx + 1] + section_lines + out[target_idx + 1 :]


def _add_index_entry(wiki_root, index_path, text, rel, link):
    """index add：新增条目或按 frontmatter 刷新既有条目，已一致则跳过"""
    page_path = Path(wiki_root) / rel
    if not page_path.is_file():
        return f"index add 目标页不存在：{rel}", 1
    page_text = page_path.read_text(encoding="utf-8", errors="replace")
    fm = parse_frontmatter_simple(page_text)
    if str(fm.get("archived", "")).strip() == "true":
        return f"index add 目标页已归档（archived=true），不写入 index：{rel}", 1
    title = str(fm.get("title", "")).strip()
    if not title:
        return "index add 需要目标页 frontmatter 含非空 title", 1
    section = TYPE_TO_SECTION.get(str(fm.get("type", "")).strip())
    if section is None:
        return "index add 需要目标页 type 为内容页类型之一（当前: {}）".format(fm.get("type")), 1
    desc = str(fm.get("description", "")).strip()
    entry = "- [{}]({}){}".format(title, link, (" — " + desc) if desc else "")

    lines = text.splitlines(keepends=True)
    existing = [ln for ln in lines if _index_entry_link(ln) == link]
    if existing:
        if (
            len(existing) == 1
            and existing[0].rstrip("\r\n") == entry
            and _section_for_entry(lines, existing[0]) == section
        ):
            return f"index 已存在指向 {link} 的条目且与 frontmatter 一致，跳过", 0
        if (
            len(existing) == 1
            and _section_for_entry(lines, existing[0]) == section
            and _index_entry_title(existing[0]) == title
        ):
            old_line = existing[0]
            ending = old_line[len(old_line.rstrip("\r\n")) :]
            new_lines = [entry + ending if ln == old_line else ln for ln in lines]
            atomic_write(index_path, "".join(new_lines))
            print(
                f"已在 wiki/index.md `## {section}` 段原地刷新 {link} 条目",
                file=sys.stderr,
            )
            return None, 0
        lines = [ln for ln in lines if _index_entry_link(ln) != link]

    if _section_has_subsections(lines, section):
        action = "更新对应小节中的既有条目" if existing else "加入对应小节"
        return (
            f"wiki/index.md `## {section}` 段含子小节（###），`write index` 无法确定位置，"
            f"已拒绝写入；请手动{action}：{entry}",
            1,
        )

    new_lines = _insert_index_entry(lines, section, entry, title)
    if new_lines is None:
        return f"wiki/index.md 缺 `## {section}` 类别段（骨架见 page-templates.md#页面规格）", 1
    atomic_write(index_path, "".join(new_lines))
    if existing:
        print(
            f"已在 wiki/index.md `## {section}` 段按 frontmatter 刷新 {link} 条目",
            file=sys.stderr,
        )
    else:
        print(f"已在 wiki/index.md `## {section}` 段添加 {link} 条目", file=sys.stderr)
    return None, 0


def cmd_index(wiki_root, args):
    index_path = Path(wiki_root) / "wiki" / "index.md"
    if not index_path.is_file():
        return "index-missing: wiki/index.md 不存在", 1
    rel = _index_page_paths(wiki_root, args.page)
    if rel is None:
        return f"index 参数必须是 wiki/ 内的 .md 页：{args.page}", 1
    link = _index_link_for(rel)
    text = index_path.read_text(encoding="utf-8", errors="replace")

    if args.action == "remove":
        lines = text.splitlines(keepends=True)
        out = []
        removed = False
        for line in lines:
            if _index_entry_link(line) == link:
                removed = True
                continue
            out.append(line)
        if not removed:
            return f"index 中未找到指向 {link} 的条目", 1
        atomic_write(index_path, "".join(out))
        print(f"已从 wiki/index.md 移除 {link} 条目", file=sys.stderr)
        return None, 0

    return _add_index_entry(wiki_root, index_path, text, rel, link)


def _validate_content_page_path(wiki_root, page_arg):
    """touch 目标页路径准入：wiki/<content-subdir>/<file>.md；返错误串或 None。"""
    p = Path(page_arg)
    if not p.is_absolute():
        p = Path(wiki_root) / p
    try:
        rel = p.resolve().relative_to(Path(wiki_root).resolve()).as_posix()
    except ValueError:
        return f"touch 目标页须在 wiki 根内：{page_arg}"
    parts = rel.split("/")
    if len(parts) != 3 or parts[0] != "wiki" or parts[1] not in WIKI_SUBDIRS:
        return f"touch 目标页须为 wiki/<内容子目录>/<file>.md（当前: {rel}）"
    if not rel.endswith(".md"):
        return f"touch 目标页须为 .md 文件（当前: {rel}）"
    return None


def cmd_touch(wiki_root, args):
    path_err = _validate_content_page_path(wiki_root, args.page)
    if path_err:
        return path_err, 1
    page_path = Path(wiki_root) / args.page
    if not page_path.is_file():
        return f"touch 目标页不存在：{args.page}", 1
    text = page_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\n").strip() != "---":
        return f"touch 目标页无 frontmatter：{args.page}", 1
    # 找独占一行的闭合 `---`（frontmatter 定界符必须自成一行，否则前置块失效）。
    # 命中 `---` 开头但行内还有其它字符（如历史 bug 的 `---# 标题` 粘连）→ 拒写，
    # 提示先修文件——lint 会报 frontmatter-delimiter-glued。
    close_idx = None
    for i in range(1, len(lines)):
        if not lines[i].startswith("---"):
            continue
        if lines[i][3:].rstrip("\n").strip() != "":
            return (
                f"touch 目标页 frontmatter 闭合 `---` 与正文粘连"
                f"（`{lines[i].rstrip(chr(10))}`）：{args.page}——"
                f"先手动 Edit 补换行再 touch（lint 会报 frontmatter-delimiter-glued）",
                1,
            )
        close_idx = i
        break
    if close_idx is None:
        return f"touch 目标页无 frontmatter：{args.page}", 1
    now = _now()
    changed = []
    new_lines = []
    for line in lines[1:close_idx]:
        if re.match(r"^updated:\s*", line):
            new_lines.append(f"updated: {now}\n")
            changed.append(f"updated→{now}")
        else:
            new_lines.append(line)
    if not any(re.match(r"^updated:\s*", ln) for ln in new_lines):
        new_lines.append(f"updated: {now}\n")
        changed.append(f"补 updated={now}")
    atomic_write(page_path, "".join(lines[:1] + new_lines + lines[close_idx:]))
    print("touch {}：{}".format(args.page, "；".join(changed) if changed else "无改动"), file=sys.stderr)
    return None, 0


def _yaml_escape(value):
    """YAML 双引号标量转义：`\\` 与 `"`；换行 / `|` 直接拒绝（改由调用方校验）。"""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _validate_new_string(value, field_name):
    """new 命令的 title / description 准入：非空 / 单行 / 不含 `|`。"""
    if not value or not value.strip():
        return f"new --{field_name} 必须非空"
    if "\n" in value:
        return f"new --{field_name} 必须单行"
    if "|" in value:
        return f"new --{field_name} 不能含 `|`：{value}"
    return None


def _validate_tag(tag):
    """tag 准入：kebab-case（tags.md 契约）。"""
    import re as _re

    if not _re.match(r"^[a-z0-9][a-z0-9-]*$", tag):
        return f"tag '{tag}' 不合 kebab-case（^[a-z0-9][a-z0-9-]*$）"
    return None


def cmd_new(wiki_root, args):
    if args.type not in CONTENT_TYPES:
        return "new --type 必须是内容页类型之一（{}）".format(", ".join(sorted(CONTENT_TYPES))), 1
    if not SOURCE_NAME_RE.match(args.slug):
        return f"new --slug 必须是小写 kebab-case（^[a-z0-9][a-z0-9-]*$）：{args.slug}", 1
    title_err = _validate_new_string(args.title, "title")
    if title_err:
        return title_err, 1
    if args.description:
        desc_err = _validate_new_string(args.description, "description")
        if desc_err:
            return desc_err, 1
    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else []
    for tag in tags:
        tag_err = _validate_tag(tag)
        if tag_err:
            return f"new --tags {tag_err}", 1
    page_path = Path(wiki_root) / "wiki" / TYPE_TO_DIR[args.type] / (args.slug + ".md")
    if page_path.is_file():
        return f"new 目标页已存在（如需更新用 Edit）：{page_path}", 1
    if args.type == "source" and not args.sources:
        return (
            "new --type source 必须提供 --sources（缺失会被 lint 报 missing-sources；解释见 llmw wiki lint --explain=missing-sources）",
            1,
        )

    now = _now()
    fm_lines = ["---", f'title: "{_yaml_escape(args.title)}"']
    if args.description:
        fm_lines.append(f'description: "{_yaml_escape(args.description)}"')
    fm_lines.append(f"type: {args.type}")
    fm_lines.append("tags: [{}]".format(", ".join(tags)))
    fm_lines.append(f"created: {now}")
    fm_lines.append(f"updated: {now}")
    if args.sources:
        fm_lines.append("sources:")
        fm_lines.extend(f"  - {s}" for s in args.sources)
    fm_lines.append("---")
    body = f"\n\n# {args.title}\n"
    atomic_write(page_path, "\n".join(fm_lines) + body)
    print(f"已创建 {page_path}（正文待 agent 按 page-templates.md 填充）", file=sys.stderr)
    return None, 0


def build_subparsers(sub) -> None:
    """把 log / index / touch / new 挂到给定 subparsers action 上。

    write 子树的 flag SSOT 在此——llmw.cli.build_parser() 经本函数组合出完整
    命令树；无独立入口（入口唯一：`llmw wiki write <sub>`）。
    """
    p_log = sub.add_parser("log", help=f"追加 log.md 条目（自动截断保最近 {LOG_RETENTION_LIMIT} 条）")
    p_log.add_argument("--op", required=True, choices=LOG_OPS)
    p_log.add_argument("--title", action="append", help="条目标题（可重复）")
    p_log.add_argument(
        "--raw",
        action="append",
        help="raw/ 相对路径（仅 ingest；与 --title 按序配对，落第三段 ` | <path>`）",
    )
    p_log.add_argument("--bulk", action="store_true", help="批量摄取模式（Bulk: <topic> (<N> sources)）")
    p_log.add_argument("--topic", help="--bulk 用的主题概览")
    p_log.add_argument("--count", type=int, help="--bulk 用的 source 数")
    p_log.set_defaults(func=cmd_log)

    p_index = sub.add_parser(
        "index",
        help="增删 index.md 条目（派生自页 frontmatter；add 遇同名条目按 frontmatter 刷新）",
    )
    p_index.add_argument("action", choices=["add", "remove"])
    p_index.add_argument("page", help="wiki/ 内页面路径，如 wiki/sources/foo.md")
    p_index.set_defaults(func=cmd_index)

    p_touch = sub.add_parser("touch", help="编辑后更新 updated 时间戳")
    p_touch.add_argument("page", help="wiki/ 内页面路径，如 wiki/concepts/foo.md")
    p_touch.set_defaults(func=cmd_touch)

    p_new = sub.add_parser("new", help="新建内容页脚手架（frontmatter + H1）")
    p_new.add_argument("--type", required=True, help="内容页类型之一")
    p_new.add_argument("--slug", required=True, help="kebab-case 文件名")
    p_new.add_argument("--title", required=True)
    p_new.add_argument("--description", default="")
    p_new.add_argument("--tags", default="", help="逗号分隔 tag 列表")
    p_new.add_argument(
        "--sources",
        action="append",
        help="sources 路径（source 页填 raw/ 相对路径且必填；synthesis 页填 wiki/ 内容页相对路径；可重复）",
    )
    p_new.set_defaults(func=cmd_new)


def dispatch(wiki_root, args) -> int:
    """cli.py write dispatch 入口：按 args.func 分派到 cmd_*。"""
    err, code = args.func(wiki_root, args)
    if err:
        print(err, file=sys.stderr)
    return code
