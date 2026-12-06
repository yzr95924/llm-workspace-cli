#!/usr/bin/env python3
"""web_import — 当前 OpenCode session 的 WebFetch 参考快照受控写路径。

CLI 不请求网页；按 `--source` 或 `--tool-call-id` 查询当前 session 的已完成
webfetch 结果，校验抓取时 session 属于目标 wiki 后写入 `raw/web/<slug>.md`。
大结果读取 OpenCode managed storage 的全文；目标存在不覆盖，失败不落半成品。
退出码：0 = 成功；1 = 前置条件拒绝；2 = 读取 / 写入失败。
"""

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from llmw.errors import OpenCodeRequestFailed, WebImportFailed, WebImportRejected
from llmw.fsutil import atomic_write_bytes, now_iso8601
from llmw.wiki import opencode
from llmw.wiki.store import find_wiki_root

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SUPPORTED_FORMATS = {"markdown", "text"}
MAX_MATCH_HINT = 5


@dataclass(frozen=True)
class WebImportRequest:
    source: str | None
    tool_call_id: str | None
    session_id: str | None
    slug: str | None


@dataclass(frozen=True)
class CaptureProvenance:
    source_url: str
    capture_format: str
    captured_at: str
    session_id: str
    tool_call_id: str
    content_sha256: str


def _valid_source_url(url: str) -> bool:
    if not url or "\n" in url or "\r" in url:
        return False
    parsed = urlsplit(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _default_slug(url: str) -> str:
    parsed = urlsplit(url)
    segments = [unquote(segment) for segment in parsed.path.split("/") if segment]
    if segments:
        segments[-1] = Path(segments[-1]).stem
    candidate = "-".join([parsed.hostname or "", *segments[-2:]])
    return re.sub(r"[^a-z0-9]+", "-", candidate.lower()).strip("-")[:80].strip("-")


def _resolve_slug(url: str, explicit: str | None) -> str:
    if explicit is not None:
        return explicit
    slug = _default_slug(url)
    if not slug:
        raise WebImportRejected(
            "无法从 URL 推导 slug",
            hint="显式传 --slug=SLUG（kebab-case）",
        )
    if not SLUG_RE.match(slug):
        raise WebImportRejected(f"slug 必须匹配 ^[a-z0-9][a-z0-9-]*$（kebab-case）: {slug}")
    return slug


def _resolve_session_id(explicit: str | None) -> str:
    session_id = explicit or os.environ.get("OPENCODE_SESSION_ID")
    if not session_id:
        raise WebImportRejected(
            "import-web 需要 OpenCode session",
            hint="在 wiki agent session 内执行，或显式传 --session-id=SESSION_ID",
        )
    return session_id


def _check_session_wiki(session_id: str, wiki_root: Path) -> None:
    session = opencode.get_session(session_id)
    session_root = opencode.session_wiki_root(session)
    if session_root is None:
        raise WebImportRejected(
            f"session 不在任何 wiki 内: {session_id}",
            hint="请从目标 wiki 的 session 执行 import-web",
        )
    if session_root.resolve() != wiki_root.resolve():
        raise WebImportRejected(
            f"session wiki 与目标 wiki 不一致: {session_root} != {wiki_root}",
            hint="切到目标 wiki 的 session 后重试",
        )


def _wiki_root_for(directory: object) -> Path | None:
    if not isinstance(directory, str) or not directory:
        return None
    try:
        return find_wiki_root(Path(directory))
    except OSError:
        return None


def _iter_tool_parts(session_id: str, wiki_root: Path):
    cursor = None
    seen_cursors = set()
    current_wiki = wiki_root.resolve()
    while True:
        page = opencode.session_messages(session_id, cursor=cursor)
        for message in page["data"]:
            if message.get("type") == "location-switched":
                previous = message.get("previous")
                location = previous.get("location") if isinstance(previous, dict) else None
                directory = location.get("directory") if isinstance(location, dict) else None
                current_wiki = _wiki_root_for(directory)
                continue
            if message.get("type") != "assistant":
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, dict) and part.get("type") == "tool":
                    yield part, current_wiki
        cursor = (page.get("cursor") or {}).get("next")
        if not cursor:
            return
        if cursor in seen_cursors:
            raise OpenCodeRequestFailed(
                "session 消息分页游标重复",
                hint="检查 OpenCode 版本是否支持当前 V2 API",
            )
        seen_cursors.add(cursor)


def _completed_webfetch_url(part: dict) -> str | None:
    if part.get("name") != "webfetch":
        return None
    state = part.get("state")
    if not isinstance(state, dict) or state.get("status") != "completed":
        return None
    tool_input = state.get("input")
    url = tool_input.get("url") if isinstance(tool_input, dict) else None
    return url if isinstance(url, str) and _valid_source_url(url) else None


def _completed_at(part: dict) -> str | None:
    tool_time = part.get("time")
    completed = tool_time.get("completed") if isinstance(tool_time, dict) else None
    if not isinstance(completed, (int, float)):
        return None
    return datetime.fromtimestamp(completed / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _candidate_label(part: dict) -> str:
    state = part.get("state")
    metadata = state.get("metadata") if isinstance(state, dict) else None
    truncated = isinstance(metadata, dict) and metadata.get("truncated") is True
    return f"{part.get('id', '?')} @ {_completed_at(part) or '?'}{' (truncated)' if truncated else ''}"


def _find_webfetch(
    session_id: str,
    source_url: str | None,
    tool_call_id: str | None,
    wiki_root: Path,
) -> tuple[dict, str]:
    matches = []
    outside_wiki = 0
    requested_seen = False
    for part, location_wiki in _iter_tool_parts(session_id, wiki_root):
        if part.get("name") != "webfetch":
            continue
        if tool_call_id is not None:
            if part.get("id") != tool_call_id:
                continue
            requested_seen = True
        url = _completed_webfetch_url(part)
        if url is None:
            continue
        if source_url is not None and url != source_url:
            continue
        in_wiki = location_wiki is not None and location_wiki.resolve() == wiki_root.resolve()
        if not in_wiki:
            if tool_call_id is not None:
                raise WebImportRejected(
                    f"WebFetch 发生时 session 不在目标 wiki: {tool_call_id}",
                    hint="回到抓取时的 wiki 重新导入，或在该 wiki 重新 WebFetch",
                )
            outside_wiki += 1
            continue
        if tool_call_id is not None:
            return part, url
        matches.append((part, url))

    selector = f"tool_call_id={tool_call_id}" if tool_call_id else f"source={source_url}"
    if not matches:
        hint = "先在当前 session 用 WebFetch 获取该网页，再重试；格式须为 markdown 或 text"
        if tool_call_id is not None and requested_seen:
            hint = "对应 WebFetch 未完成或缺少有效 http(s) URL"
        elif outside_wiki:
            hint = "匹配调用发生在目标 wiki 之外；回到抓取时的 wiki 导入，或在该 wiki 重新 WebFetch"
        raise WebImportRejected(f"当前 session 未找到可导入的 WebFetch: {selector}", hint=hint)
    if len(matches) > 1:
        labels = "; ".join(_candidate_label(part) for part, _ in matches[:MAX_MATCH_HINT])
        more = f" 等 {len(matches)} 个" if len(matches) > MAX_MATCH_HINT else ""
        raise WebImportRejected(
            f"同一 URL 匹配到多个已完成 WebFetch，需精确选择: {source_url}",
            hint=f"用 --tool-call-id=ID 重试；候选: {labels}{more}",
        )
    return matches[0]


def _capture_format(part: dict) -> str:
    state = part.get("state") or {}
    tool_input = state.get("input") if isinstance(state, dict) else None
    capture_format = tool_input.get("format", "markdown") if isinstance(tool_input, dict) else "markdown"
    if capture_format not in SUPPORTED_FORMATS:
        raise WebImportRejected(
            f"WebFetch 结果格式不受支持: {capture_format!r}",
            hint="用 WebFetch format=markdown 或 format=text 重新获取后再导入",
        )
    return capture_format


def _truncated_payload(metadata: dict) -> bytes:
    output_path = metadata.get("outputPath")
    if not isinstance(output_path, str) or not output_path:
        raise WebImportFailed(
            "WebFetch 结果被截断但缺少 outputPath",
            hint="检查 OpenCode webfetch managed storage，不要导入预览片段",
        )
    path = Path(output_path).expanduser()
    if not path.is_file():
        raise WebImportFailed(
            f"WebFetch 全文不存在: {path}",
            hint="managed storage 可能已清理；在原 session 重新 WebFetch",
        )
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise WebImportFailed(f"WebFetch 全文读取失败: {path} ({exc})") from exc
    return payload


def _inline_payload(part: dict) -> bytes:
    state = part.get("state") or {}
    content = state.get("content") if isinstance(state, dict) else None
    if not isinstance(content, list):
        raise WebImportFailed("WebFetch 结果缺少 content 数组")
    texts = [
        item.get("text")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    if len(texts) != 1:
        raise WebImportFailed(
            f"WebFetch 文本结果数量异常: {len(texts)}",
            hint="检查 OpenCode webfetch 响应结构是否变化",
        )
    return texts[0].encode("utf-8")


def _capture_payload(part: dict) -> tuple[bytes, str]:
    state = part.get("state") or {}
    metadata = state.get("metadata") if isinstance(state, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    capture_format = _capture_format(part)
    payload = _truncated_payload(metadata) if metadata.get("truncated") is True else _inline_payload(part)
    if not payload.strip():
        raise WebImportFailed("WebFetch 结果为空，不写 raw")
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WebImportFailed("WebFetch 结果不是合法 UTF-8") from exc
    return payload, capture_format


def _captured_at(part: dict) -> str:
    captured_at = _completed_at(part)
    if captured_at is None:
        raise WebImportFailed(
            "WebFetch 结果缺少完成时间",
            hint="检查 OpenCode session 消息结构是否变化",
        )
    return captured_at


def _part_id(part: dict) -> str:
    tool_call_id = part.get("id")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        raise WebImportFailed(
            "WebFetch 结果缺少 tool call ID",
            hint="检查 OpenCode session 消息结构是否变化",
        )
    return tool_call_id


def _render_snapshot(payload: bytes, provenance: CaptureProvenance) -> bytes:
    fields = [
        "---",
        f"source_url: {json.dumps(provenance.source_url, ensure_ascii=False)}",
        f"capture_tool: {json.dumps('webfetch', ensure_ascii=False)}",
        f"capture_format: {json.dumps(provenance.capture_format, ensure_ascii=False)}",
        f"captured_at: {provenance.captured_at}",
        f"capture_session_id: {json.dumps(provenance.session_id, ensure_ascii=False)}",
        f"capture_tool_call_id: {json.dumps(provenance.tool_call_id, ensure_ascii=False)}",
        f"imported_at: {now_iso8601()}",
        f"content_sha256: {provenance.content_sha256}",
        "---",
        "",
        "",
    ]
    return "\n".join(fields).encode("utf-8") + payload


def _report(report: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"已导入网页参考快照 → {report['path']}", file=sys.stderr)


def run(wiki_root: Path, request: WebImportRequest, *, as_json: bool = False) -> int:
    """import-web 业务入口（flag SSOT 在 llmw.cli argparse 树）。"""
    if request.source is not None and not _valid_source_url(request.source):
        raise WebImportRejected(
            f"source 必须是 http(s) URL: {request.source}",
            hint="本地文件 / HTML 不在 import-web 范围；当前 session 先用 WebFetch 获取",
        )
    if request.slug is not None and not SLUG_RE.match(request.slug):
        raise WebImportRejected(f"slug 必须匹配 ^[a-z0-9][a-z0-9-]*$（kebab-case）: {request.slug}")

    session_id = _resolve_session_id(request.session_id)
    _check_session_wiki(session_id, wiki_root)
    part, source_url = _find_webfetch(session_id, request.source, request.tool_call_id, wiki_root)
    resolved_slug = _resolve_slug(source_url, request.slug)
    target = wiki_root / "raw" / "web" / f"{resolved_slug}.md"
    if target.exists():
        raise WebImportRejected(
            f"目标参考快照已存在（导入不覆盖）: {target}",
            hint="复用既有 raw，或为本条参考选择新的 --slug",
        )

    payload, capture_format = _capture_payload(part)
    provenance = CaptureProvenance(
        source_url=source_url,
        capture_format=capture_format,
        captured_at=_captured_at(part),
        session_id=session_id,
        tool_call_id=_part_id(part),
        content_sha256=hashlib.sha256(payload).hexdigest(),
    )
    atomic_write_bytes(target, _render_snapshot(payload, provenance))
    _report(
        {
            "path": target.relative_to(wiki_root).as_posix(),
            "source_url": provenance.source_url,
            "session_id": provenance.session_id,
            "tool_call_id": provenance.tool_call_id,
            "capture_format": provenance.capture_format,
            "content_sha256": provenance.content_sha256,
        },
        as_json=as_json,
    )
    return 0
