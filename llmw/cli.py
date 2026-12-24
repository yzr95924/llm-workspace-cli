"""argparse 顶层 + 全局 flag + 子命令分派"""

import argparse
import os
import re
import sys
from pathlib import Path
from llmw import __version__
from llmw.errors import LlmwError, InternalError, SpaceFormNotAllowed, format_error


def _flag(args, name: str):
    """全局 flag 读取（default=SUPPRESS 的 parent 语义，见 _common_flags docstring）。"""
    return getattr(args, name, False)


# 参数风格：带值 flag 一律 `--flag=value`（值同 token 绑定），拒绝空格分隔；bool flag /
# 位置参数不受约束。新增 flag 直接 add_argument——判定走 action 类型，无需白名单。


# 带值判定走公开 API nargs（不依赖 argparse 私有类名——版本升级改名会让判定静默失效）：
# nargs != 0 → 消费值；nargs == 0 → bool flag；nargs == argparse.PARSER → 子 parser。
def _takes_value(action) -> bool:
    return action.nargs != 0


def _is_subparsers(action) -> bool:
    return action.nargs == argparse.PARSER


def _walk_parsers(parser):
    """深度优先遍历 parser 及其所有（嵌套）子 parser，跳过已访问（防 parents 共享成环）。"""
    seen = set()
    stack = [parser]
    while stack:
        p = stack.pop()
        pid = id(p)
        if pid in seen:
            continue
        seen.add(pid)
        yield p
        for action in p._actions:
            if _is_subparsers(action):
                stack.extend(action.choices.values())


def _collect_value_flags(parser):
    """收集 parser 树内带值 flag 的 -- 长选项名（bool flag 与短选项不纳入）。"""
    names = set()
    for p in _walk_parsers(parser):
        for action in p._actions:
            if action.option_strings and _takes_value(action):
                names.update(o for o in action.option_strings if o.startswith("--"))
    return names


def _enforce_equals_form(parser, argv):
    """parse 前预扫描 argv：裸 `--flag` 出现即抛 SpaceFormNotAllowed，并禁用前缀缩写堵绕过。

    bool / 未知 flag / 位置参数不受影响。
    """
    for p in _walk_parsers(parser):
        p.allow_abbrev = False
    value_flags = _collect_value_flags(parser)
    for tok in argv:
        if tok in value_flags:
            raise SpaceFormNotAllowed(tok)


def _equals_form_help_text(text, value_flags):
    """帮助输出后处理：`--flag META` → `--flag=META`（只动已知带值 flag 后随 metavar 处）。

    替换等长，列宽与 usage 换行不变；不命中即保持默认渲染——公开 API 的纯外观后处理，
    Python 改版最坏后果是回退默认样式，不影响运行时判定。
    """
    for name in value_flags:
        text = re.sub(re.escape(name) + r" (?=[A-Z{])", name + "=", text)
    return text


class _EqualsStyleArgumentParser(argparse.ArgumentParser):
    """帮助输出对齐运行时 = 风格（见 _enforce_equals_form）。

    add_subparsers 默认 parser_class=type(self)，子 parser 全树自动继承，无需逐级接线。
    """

    def format_help(self):
        return _equals_form_help_text(super().format_help(), _collect_value_flags(self))

    def format_usage(self):
        return _equals_form_help_text(
            super().format_usage(), _collect_value_flags(self)
        )


# wiki 内容层子命令：须在 workspace 解析前分派（--path 直传时不依赖 workspace）。
# main() 的提前分派判定与 _cmd_wiki_content 的处理器集合共用
# _WIKI_CONTENT_ACTIONS（定义见内容 handler 表）。


def _common_flags() -> argparse.ArgumentParser:
    """全局 flag 的共享 parent（挂主 + 各子 parser，前后位置都可用）。

    default=SUPPRESS 是关键：子 parser 未传时不写 namespace，不会 clobber 主 parser
    的值；读取处须 getattr。
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--workspace",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="workspace 根路径 (默认: $LLMW_WORKSPACE 或 ~/yzr-llm-wiki-workspace)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="全局: 输出 JSON 格式",
    )
    common.add_argument(
        "--debug",
        action="store_true",
        default=argparse.SUPPRESS,
        help="全局: 打印 traceback",
    )
    common.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        default=argparse.SUPPRESS,
        help="全局: 抑制 INFO",
    )
    return common


def _add_frontend_flags(parser, suffix_help: str) -> None:
    parser.add_argument(
        "--window-suffix",
        default=None,
        dest="window_suffix",
        metavar="SUFFIX",
        help=suffix_help,
    )
    parser.add_argument("--yes", "-y", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    common = _common_flags()
    parser = _EqualsStyleArgumentParser(
        prog="llmw",
        description="Wiki workspace CLI (manage wikis under one git repo)",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"llmw {__version__}")

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_init = sub.add_parser("init", help="初始化 workspace", parents=[common])
    p_init.add_argument("--path", metavar="PATH", default=None)

    p_config = sub.add_parser(
        "config",
        help="workspace 配置读写 (workspace.toml + workspace_local.toml)",
        parents=[common],
    )
    p_config.add_argument(
        "action", nargs="?", default=None, choices=[None, "get", "set", "unset"]
    )
    p_config.add_argument("key", nargs="?", default=None)
    p_config.add_argument("value", nargs="?", default=None)

    p_list = sub.add_parser("list", help="列出 wiki", parents=[common])
    p_list.add_argument(
        "--tag",
        action="append",
        default=[],
        metavar="TAG",
        help="仅列出含此 tag 的 wiki (可重复, AND 关系)",
    )

    p_status = sub.add_parser(
        "status",
        help="查看 tmux 前端及客户端当前关联的 OpenCode session",
        parents=[common],
    )
    p_status.add_argument(
        "--tmux",
        action="store_true",
        help="只输出前端计数 ●N，存在 dead 窗口时后缀 ✗M；供 byobu 状态条集成",
    )

    # --name 不 required（rename 走 --old/--new）；其余子命令在 dispatch 时校验 args.name
    p_wiki = sub.add_parser("wiki", help="wiki 子命令", parents=[common])
    p_wiki.add_argument("--name", metavar="NAME", help="目标 wiki 名")
    p_wiki.add_argument(
        "--path",
        metavar="DIR",
        help="目标 wiki 根目录（直传，绕过 workspace 解析；供内容子命令，与 --name 二选一）",
    )
    wiki_sub = p_wiki.add_subparsers(dest="wiki_action", metavar="ACTION")

    pw_add = wiki_sub.add_parser("add", help="新建 wiki", parents=[common])
    pw_add.add_argument("--topic", default=None)
    pw_add.add_argument("--display-name", default=None, dest="display_name")
    pw_add.add_argument("--description", default=None)
    pw_add.add_argument("--tag", action="append", default=[], dest="tags")
    pw_add.add_argument(
        "--git",
        action="store_true",
        default=False,
        help="vestigial: git 操作现已全部由用户手动 (CLI 不碰 git 不变量);"
        "flag 仅为向后兼容保留,无实际效果——落盘后打印的手动 hint 见输出",
    )

    pw_rm = wiki_sub.add_parser("remove", help="移除 wiki", parents=[common])
    pw_rm.add_argument(
        "--purge",
        action="store_true",
        help="同时删除 wiki 子目录(默认先备份到 .llmw-trash/)",
    )
    pw_rm.add_argument(
        "--no-backup",
        dest="backup",
        action="store_false",
        help="跳过 --purge 的备份步骤,直接 rmtree(CI / 脚本场景)",
    )
    pw_rm.add_argument("--yes", "-y", action="store_true")

    pw_rename = wiki_sub.add_parser(
        "rename",
        help="重命名 wiki (目录 + workspace 索引 + metadata + 骨架同步)",
        parents=[common],
    )
    pw_rename.add_argument("--old", required=True, metavar="OLD", help="当前 wiki 名")
    pw_rename.add_argument(
        "--new", required=True, metavar="NEW", help="新 wiki 名 (须符合 NAME_RE)"
    )
    pw_rename.add_argument("--yes", "-y", action="store_true")

    wiki_sub.add_parser("show", help="查看 wiki 详情", parents=[common])

    pw_cfg = wiki_sub.add_parser(
        "config", help="读写 wiki_metadata.toml", parents=[common]
    )
    pw_cfg.add_argument(
        "cfg_action", nargs="?", default=None, choices=[None, "get", "set", "unset"]
    )
    pw_cfg.add_argument("cfg_key", nargs="?", default=None)
    pw_cfg.add_argument("cfg_value", nargs="?", default=None)

    pw_enter = wiki_sub.add_parser(
        "enter",
        help="启动 OpenCode 前端（session 由 OpenCode 管理）；"
        "TTY 下原地接管当前窗口（改名 <wiki>-<suffix> + 打标，退出还原），"
        "非 TTY / --new-window 开成当前 tmux session 的窗口"
        "（tmux 外 → 恰一个可见 session 直接开入其中，否则兜底 llm_workspace + attach）",
        parents=[common],
    )
    pw_enter.add_argument("--dry-run", action="store_true", dest="dry_run")
    pw_enter.add_argument(
        "--new-window",
        action="store_true",
        dest="new_window",
        help="开成 tmux 窗口（默认：TTY 下原地接管当前窗口）",
    )
    pw_enter.add_argument(
        "--window-suffix",
        default=None,
        dest="window_suffix",
        metavar="SUFFIX",
        help="并行前端后缀：拼接为 <wiki>-<suffix>（缺省 main）；"
        "同名带标活窗复用跳转，不存在则启动",
    )

    pw_close = wiki_sub.add_parser(
        "close",
        help="关闭 wiki 的 tmux 前端（kill-window）；不调用 OpenCode interrupt/delete",
        parents=[common],
    )
    _add_frontend_flags(
        pw_close, "只匹配 <wiki>-<suffix> 窗口（缺省 = 所有该 wiki 的带标窗口）"
    )

    pw_interrupt = wiki_sub.add_parser(
        "interrupt",
        help="中断客户端当前聚焦 OpenCode session 的执行；保留窗口和 session",
        parents=[common],
    )
    _add_frontend_flags(pw_interrupt, "只匹配 <wiki>-<suffix> 窗口；多个候选时必须消歧")

    pw_stop = wiki_sub.add_parser(
        "stop",
        help="close 的兼容别名：只关闭 tmux 前端，不中断 OpenCode session",
        parents=[common],
    )
    _add_frontend_flags(
        pw_stop, "只匹配 <wiki>-<suffix> 窗口（缺省 = 所有该 wiki 的带标窗口）"
    )

    # ---- 内容层子命令（命令表面 SSOT = 本 argparse 树；write / external 子树
    # 的 flag SSOT 在各自 build_subparsers）----
    pw_lint = wiki_sub.add_parser(
        "lint",
        help="deterministic 健康检查（含 format 版本 / legacy 现场探测）",
        parents=[common],
    )
    pw_lint.add_argument(
        "--severity",
        choices=["error", "warn", "info", "all"],
        default="all",
        help="过滤输出严重性（默认 all）",
    )
    pw_lint.add_argument(
        "--no-git", action="store_true", help="跳过 raw/ 的 git status 检查"
    )
    pw_lint.add_argument(
        "--check-version",
        action="store_true",
        help="扫描 format 版本 + legacy 现场（互斥模式；默认 dry-run）",
    )
    pw_lint.add_argument(
        "--apply",
        action="store_true",
        help="与 --check-version 联用：把 upgrade plan 以 JSON 输出到 stdout",
    )
    pw_lint.add_argument(
        "--explain",
        metavar="NAME",
        help="解释 finding（含义 / 严重性 / 修法）；NAME 为 finding 名或 all（自包含，不跑检查）",
    )

    pw_cf = wiki_sub.add_parser(
        "check-fixtures",
        help="wiki fixtures 一致性检查（升级专用探测；dry-run）",
        parents=[common],
    )
    pw_cf.add_argument(
        "--target-format",
        default=None,
        help="目标 wiki format 版本（缺省读 llmw.WIKI_FORMAT_VERSION 包内常量）",
    )
    pw_cf.add_argument(
        "--list-rules",
        action="store_true",
        help="内省：输出规则清单（不扫描文件）；与 --json 联用具机器可读输出",
    )

    pw_upgrade = wiki_sub.add_parser(
        "upgrade",
        help="升级 wiki 骨架（重渲染 + legacy 路径 + 自检；默认 dry-run）",
        parents=[common],
    )
    pw_upgrade.add_argument(
        "--apply",
        action="store_true",
        help="显式写盘（覆盖 dry-run 默认）；diff 非空时还需 --yes",
    )
    pw_upgrade.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="确认覆盖 drift diff（自定义内容先搬 MEMORY/）",
    )

    pw_id = wiki_sub.add_parser(
        "ingest-diff",
        help="扫 raw/ 找需 LLM 关注的文件（untracked / stale-raw / log-only）",
        parents=[common],
    )
    pw_id.add_argument(
        "--relative", action="store_true", help="输出相对 wiki 根而非 raw/"
    )
    pw_id.add_argument(
        "--check-stale",
        action="store_true",
        help="额外检查已摄取文件：raw mtime 晚于 source 页 updated → 标记 stale-raw",
    )

    pw_pdf = wiki_sub.add_parser(
        "import-pdf",
        help="PDF 转 Markdown 导入 raw/（默认 docmind；--converter=docling 走本地 docling；原 PDF 不入 wiki）",
        parents=[common],
    )
    pw_pdf.add_argument(
        "--source",
        required=True,
        metavar="PATH_OR_URL",
        help="PDF 本地路径或 http(s) URL",
    )
    pw_pdf.add_argument(
        "--slug",
        default=None,
        help="raw Markdown 文件名（缺省从 source 文件名推导；kebab-case）",
    )
    pw_pdf.add_argument(
        "--converter",
        choices=["docmind", "docling"],
        default="docmind",
        help="转换器（默认 docmind；docling 为本地兜底，丢弃公式与图片）",
    )
    pw_pdf.add_argument(
        "--images",
        choices=["placeholder", "keep"],
        default="placeholder",
        help="图片处理（默认 placeholder 仅留 `<!-- image -->`；keep 搬到 raw/assets/）",
    )
    pw_pdf.add_argument(
        "--converter-arg",
        action="append",
        default=[],
        dest="converter_args",
        metavar="TOKEN",
        help="原样透传给转换器命令的额外参数（可重复），如 docmind 的 --converter-arg=--vlm",
    )

    pw_web = wiki_sub.add_parser(
        "import-web",
        help="把当前 OpenCode session 的 WebFetch 结果导入 raw/web/（不重新请求网页）",
        parents=[common],
    )
    web_selector = pw_web.add_mutually_exclusive_group(required=True)
    web_selector.add_argument(
        "--source",
        metavar="URL",
        help="按 WebFetch URL 选择；多个匹配需改用 --tool-call-id",
    )
    web_selector.add_argument(
        "--tool-call-id",
        metavar="ID",
        help="按 WebFetch tool call ID 精确选择",
    )
    pw_web.add_argument(
        "--session-id",
        default=None,
        metavar="ID",
        help="OpenCode session ID（缺省读 $OPENCODE_SESSION_ID）",
    )
    pw_web.add_argument(
        "--slug",
        default=None,
        help="raw 文件名（缺省从 source URL 推导；kebab-case）",
    )

    pw_write = wiki_sub.add_parser(
        "write",
        help="机械字节写操作（log / index / touch / new）",
        parents=[common],
    )
    from llmw.content.wiki_write import build_subparsers as _write_subs

    write_sub = pw_write.add_subparsers(
        dest="write_cmd", metavar="ACTION", required=True
    )
    _write_subs(write_sub)

    # external：raw/external/ anchor + symlink 注册表变换（CLI 写路径）
    pw_ext = wiki_sub.add_parser(
        "external",
        help="raw/external/ anchor + symlink（add / remove / list / rebuild）",
        parents=[common],
    )
    from llmw.content.external_anchor import build_subparsers as _ext_subs

    ext_sub = pw_ext.add_subparsers(
        dest="external_cmd", metavar="ACTION", required=True
    )
    _ext_subs(ext_sub)

    return parser


def _cmd_status(args) -> int:
    """status 分派（先于 workspace 解析）：默认路径失败 → 孤儿清理；显式路径失败仍硬报错。"""
    from llmw.config import DEFAULT_WORKSPACE, resolve_workspace_root
    from llmw.errors import WorkspaceNotFound
    from llmw.wiki.orphan import status_orphan
    from llmw.wiki.status import status as wiki_status

    try:
        resolve_workspace_root(
            _flag(args, "workspace")
        )  # 存在性检查：失败才进孤儿清理分支
    except WorkspaceNotFound as e:
        explicit = _flag(args, "workspace") or os.environ.get("LLMW_WORKSPACE")
        if explicit:
            if not Path(explicit).expanduser().exists():
                e.hint = (e.hint or "") + (
                    "；若 workspace 已删除，不带 --workspace 运行 `llmw status`"
                    " 可交互清理 tmux 残留 session"
                )
            raise
        return status_orphan(
            DEFAULT_WORKSPACE.resolve(),
            e,
            as_json=_flag(args, "json"),
            tmux_line=args.tmux,
        )
    return wiki_status(
        as_json=_flag(args, "json"),
        tmux_line=args.tmux,
    )


def _resolve_content_root(args) -> Path:
    """内容层 wiki root 解析：--path 直传 / --name 经 workspace / $LLM_WIKI_ROOT 兜底。"""
    from llmw.errors import MissingRequiredFlag, WikiNotFound
    from llmw.workspace import store as ws_store

    path = getattr(args, "path", None)
    name = getattr(args, "name", None)
    if path:
        return Path(path).expanduser().resolve()
    if name:
        from llmw.config import resolve_workspace_root

        ws_root = resolve_workspace_root(_flag(args, "workspace"))
        ws = ws_store.load(ws_root)
        entry = ws.wikis.get(name)
        if entry is None:
            raise WikiNotFound(
                f"wiki '{name}' 不在 workspace 中",
                hint="`llmw wiki --name=NAME add` 注册，或直接用 --path=DIR 指向 wiki 根目录",
            )
        return (ws_root / entry.path).resolve()
    env_root = os.environ.get("LLM_WIKI_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    raise MissingRequiredFlag(
        "内容子命令需要 --path=DIR 或 --name=NAME",
        hint="--name 经 workspace 解析；--path 直传任意 wiki 根目录（未注册 wiki / 测试场景）；"
        "或设 $LLM_WIKI_ROOT 环境变量",
    )


def _run_wiki_lint(root: Path, args) -> int:
    from llmw.content import wiki_lint

    return wiki_lint.run(
        root,
        severity=args.severity,
        no_git=args.no_git,
        check_version=args.check_version,
        apply=args.apply,
        json_mode=_flag(args, "json"),
    )


def _run_wiki_check_fixtures(root: Path, args) -> int:
    from llmw.content import wiki_fixtures

    return wiki_fixtures.run(
        root,
        as_json=_flag(args, "json"),
        target_format=args.target_format,
    )


def _run_wiki_ingest_diff(root: Path, args) -> int:
    from llmw.content import ingest_diff

    return ingest_diff.run(
        root,
        as_json=_flag(args, "json"),
        relative=args.relative,
        check_stale=args.check_stale,
    )


def _run_wiki_import_pdf(root: Path, args) -> int:
    from llmw.content import pdf_import

    return pdf_import.run(
        root,
        pdf_import.PdfImportRequest(
            source=args.source,
            slug=args.slug,
            converter=args.converter,
            images=args.images,
            converter_args=tuple(args.converter_args or ()),
        ),
        as_json=_flag(args, "json"),
    )


def _run_wiki_import_web(root: Path, args) -> int:
    from llmw.content import web_import

    return web_import.run(
        root,
        web_import.WebImportRequest(
            source=args.source,
            tool_call_id=args.tool_call_id,
            session_id=args.session_id,
            slug=args.slug,
        ),
        as_json=_flag(args, "json"),
    )


def _run_wiki_upgrade(root: Path, args) -> int:
    from llmw.content import upgrade

    dry_run = not _flag(args, "apply")  # --apply 显式写盘，默认 dry-run
    return upgrade.run_upgrade(
        root,
        dry_run=dry_run,
        yes=_flag(args, "yes"),
        as_json=_flag(args, "json"),
    )


def _run_wiki_write(root: Path, args) -> int:
    from llmw.content import wiki_write

    return wiki_write.dispatch(root, args)


def _run_wiki_external(root: Path, args) -> int:
    from llmw.content import external_anchor

    return external_anchor.dispatch(root, args)


def _cmd_wiki_content(args) -> int:
    """wiki 内容层子命令分派（先于 workspace 解析——--path 直传不依赖 workspace）。"""
    # --list-rules / --explain 自包含：不扫描文件，不需要 root
    if args.wiki_action == "check-fixtures" and _flag(args, "list_rules"):
        from llmw.content import wiki_fixtures

        return wiki_fixtures.list_rules(as_json=_flag(args, "json"))

    if args.wiki_action == "lint" and args.explain is not None:
        from llmw.content import findings

        return findings.explain(args.explain, as_json=_flag(args, "json"))

    root = _resolve_content_root(args)
    if args.wiki_action in _FORMAT_GATED_CONTENT_ACTIONS:
        from llmw.content import upgrade

        upgrade.require_current_format(root, action=f"wiki {args.wiki_action}")
    handler = _WIKI_CONTENT_HANDLERS.get(args.wiki_action)
    if handler is None:
        # 不可达（main 的提前分派以 _WIKI_CONTENT_ACTIONS 为准）；防名单漂移后
        # 静默落到 `return None`（exit 0）——失败要响
        raise InternalError(f"未处理的内容子命令: {args.wiki_action}")
    return handler(root, args)


# 内容 action SSOT：handler 键同时供 main 提前分派与 _cmd_wiki_content 使用。
_WIKI_CONTENT_HANDLERS = {
    "lint": _run_wiki_lint,
    "check-fixtures": _run_wiki_check_fixtures,
    "ingest-diff": _run_wiki_ingest_diff,
    "import-pdf": _run_wiki_import_pdf,
    "import-web": _run_wiki_import_web,
    "upgrade": _run_wiki_upgrade,
    "write": _run_wiki_write,
    "external": _run_wiki_external,
}
_WIKI_CONTENT_ACTIONS = frozenset(_WIKI_CONTENT_HANDLERS)
# 操作型内容命令：execute 前要求 wiki format 与当前 CLI 一致（lint / check-fixtures /
# upgrade / external 豁免，防升级与排障链路死锁）。
_FORMAT_GATED_CONTENT_ACTIONS = frozenset(
    {"ingest-diff", "import-pdf", "import-web", "write"}
)


def _cmd_config(ws_root: Path, args) -> int:
    from llmw.workspace.manager import (
        config_get,
        config_interactive,
        config_set,
        config_unset,
    )

    if args.action is None:
        config_interactive(ws_root)
        return 0
    if args.action == "get":
        config_get(ws_root, args.key)
    elif args.action == "set":
        config_set(ws_root, args.key, args.value)
    elif args.action == "unset":
        config_unset(ws_root, args.key)
    return 0


def _cmd_list(ws_root: Path, args) -> int:
    from llmw.workspace.manager import list_wikis

    return list_wikis(
        ws_root,
        as_json=_flag(args, "json"),
        tag_filter=args.tag or None,
    )


def _cmd_wiki_config(ws_root: Path, args) -> None:
    from llmw.wiki.manager import (
        wiki_config_get,
        wiki_config_interactive,
        wiki_config_set,
        wiki_config_unset,
    )

    if args.cfg_action is None:
        wiki_config_interactive(ws_root, args.name)
    elif args.cfg_action == "get":
        wiki_config_get(ws_root, args.name, args.cfg_key)
    elif args.cfg_action == "set":
        wiki_config_set(ws_root, args.name, args.cfg_key, args.cfg_value)
    elif args.cfg_action == "unset":
        wiki_config_unset(ws_root, args.name, args.cfg_key)


def _cmd_wiki(ws_root: Path, args) -> int:
    """wiki 子命令分派：rename 走 --old/--new，其余必须有 --name。"""
    from llmw.errors import MissingRequiredFlag
    from llmw.wiki.manager import (
        add as wiki_add,
        remove as wiki_rm,
        rename as wiki_rename,
        show as wiki_show,
    )

    wa = args.wiki_action
    if wa != "rename" and not getattr(args, "name", None):
        raise MissingRequiredFlag(
            "wiki 子命令需要 --name=NAME",
            hint="rename 走 --old=OLD --new=NEW",
        )
    if wa == "add":
        wiki_add(
            ws_root,
            args.name,
            topic=args.topic,
            display_name=args.display_name,
            description=args.description,
            tags=args.tags or None,
        )
    elif wa == "remove":
        wiki_rm(
            ws_root,
            args.name,
            purge=args.purge,
            yes=args.yes,
            no_backup=args.backup is False,
        )
    elif wa == "rename":
        wiki_rename(
            ws_root,
            old=args.old,
            new=args.new,
            as_json=_flag(args, "json"),
            quiet=_flag(args, "quiet"),
            yes=args.yes,
        )
    elif wa == "show":
        wiki_show(ws_root, args.name, as_json=_flag(args, "json"))
    elif wa == "config":
        _cmd_wiki_config(ws_root, args)
    elif wa == "enter":
        from llmw.wiki.enter import enter as wiki_enter

        return wiki_enter(
            ws_root,
            args.name,
            dry_run=args.dry_run,
            window_suffix=args.window_suffix,
            new_window=args.new_window,
        )
    elif wa in ("close", "stop"):
        from llmw.wiki.frontend import close as wiki_close

        return wiki_close(
            args.name,
            window_suffix=args.window_suffix,
            yes=args.yes,
        )
    elif wa == "interrupt":
        from llmw.wiki.frontend import interrupt as wiki_interrupt

        return wiki_interrupt(
            ws_root,
            args.name,
            window_suffix=args.window_suffix,
            yes=args.yes,
        )
    else:
        print(
            "[llmw] wiki 子命令需要 ACTION "
            "(add/remove/rename/show/config/enter/close/interrupt)",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv=None) -> int:
    argv = list(argv) if argv is not None else sys.argv[1:]
    parser = build_parser()
    args = None
    try:
        _enforce_equals_form(parser, argv)
        args = parser.parse_args(argv)
        if args.command == "init":
            from llmw.config import DEFAULT_WORKSPACE
            from llmw.workspace.manager import init as ws_init

            target = Path(args.path).expanduser() if args.path else DEFAULT_WORKSPACE
            ws_init(target)
            return 0

        if args.command == "status":
            return _cmd_status(args)

        # wiki 内容层子命令：--path 直传时不依赖 workspace，须在 workspace 解析前分派
        if args.command == "wiki" and args.wiki_action in _WIKI_CONTENT_ACTIONS:
            return _cmd_wiki_content(args)

        # 下列命令需要先解析 workspace_root
        from llmw.config import resolve_workspace_root

        ws_root = resolve_workspace_root(_flag(args, "workspace"))

        if args.command == "config":
            return _cmd_config(ws_root, args)
        if args.command == "list":
            return _cmd_list(ws_root, args)
        if args.command == "wiki":
            return _cmd_wiki(ws_root, args)
        # 参数树里每个顶层命令都应在上方有分支；走到这里说明新增命令没接分派
        raise InternalError(f"未处理的命令: {args.command}")

    except LlmwError as e:
        print(format_error(e, debug=getattr(args, "debug", False)), file=sys.stderr)
        return e.exit_code
    except Exception as e:
        if getattr(args, "debug", False):
            raise
        print(format_error(InternalError(str(e)), debug=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
