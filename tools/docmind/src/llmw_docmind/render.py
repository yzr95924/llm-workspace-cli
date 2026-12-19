"""render — 版面块 → Markdown 正文（含页锚点），图片下载到输出目录并改为本地文件名引用。"""

import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\((https?://[^)\s]+)\)")
IMAGE_EXT_RE = re.compile(r"\.(png|jpe?g|gif|webp|bmp)$", re.IGNORECASE)
IMAGE_TIMEOUT_SECONDS = 60
IMAGE_MODE_PLACEHOLDER = "placeholder"
IMAGE_MODE_KEEP = "keep"


def _image_name(seq: int, url: str) -> str:
    match = IMAGE_EXT_RE.search(urlsplit(url).path)
    extension = match.group(1).lower() if match else "png"
    return f"fig-{seq:03d}.{extension}"


def _download_image(url: str, destination: Path) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": "llmw-docmind"})
    try:
        with urllib.request.urlopen(request, timeout=IMAGE_TIMEOUT_SECONDS) as response:
            content = response.read()
        destination.write_bytes(content)
    except OSError:
        return False
    return True


def render(
    layouts: list[dict], out_dir: Path, *, image_mode: str = IMAGE_MODE_PLACEHOLDER
) -> tuple[str, dict]:
    """返回 (body, stats)。placeholder 不发图片请求；keep 下载落盘，失败留占位符。"""
    chunks: list[str] = []
    last_page = None
    image_seq = 0
    images_saved = 0
    images_failed = 0
    type_counts: dict[str, int] = {}

    def replace_image(match: re.Match) -> str:
        nonlocal image_seq, images_saved, images_failed
        if image_mode == IMAGE_MODE_PLACEHOLDER:
            return "<!-- image -->"
        image_seq += 1
        name = _image_name(image_seq, match.group(1))
        if _download_image(match.group(1), out_dir / name):
            images_saved += 1
            return f"![{name}]({name})"
        images_failed += 1
        return "<!-- image -->"

    for layout in layouts:
        page = layout.get("pageNum")
        if page is not None and page != last_page:
            if chunks and not chunks[-1].endswith("\n\n"):
                chunks[-1] += "\n" if chunks[-1].endswith("\n") else "\n\n"
            chunks.append(f"<!-- page {page + 1} -->\n\n")
            last_page = page
        layout_type = layout.get("type") or "unknown"
        type_counts[layout_type] = type_counts.get(layout_type, 0) + 1
        markdown = layout.get("markdownContent") or ""
        chunks.append(IMAGE_LINK_RE.sub(replace_image, markdown))

    body = "".join(chunks).rstrip() + "\n"
    stats = {
        "page_count": max(
            (layout.get("pageNum") or 0 for layout in layouts), default=-1
        )
        + 1,
        "formula_count": type_counts.get("formula", 0),
        "table_count": type_counts.get("table", 0),
        "figure_count": type_counts.get("figure", 0),
        "images_saved": images_saved,
        "images_failed": images_failed,
    }
    return body, stats
