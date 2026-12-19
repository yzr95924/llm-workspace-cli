"""llmw-docmind CLI — 转换器进程契约：llmw-docmind <pdf> --out-dir=DIR [--vlm] [--download-images]。

产物：DIR/body.md、DIR/meta.json、DIR/fig-NNN.png（图片下载成功时）。
退出码：0 成功；1 输入或环境错误；2 解析失败。
"""

import argparse
import importlib.metadata
import json
import sys
from pathlib import Path

from llmw_docmind import __version__, docmind, render

EXIT_OK = 0
EXIT_INPUT = 1
EXIT_FAILED = 2
BODY_NAME = "body.md"
META_NAME = "meta.json"


def _sdk_version() -> str:
    try:
        return importlib.metadata.version(docmind.SDK_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _version_line() -> str:
    return f"llmw-docmind {__version__} (sdk {_sdk_version()})"


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="llmw-docmind",
        description="阿里云文档解析（docmind）→ Markdown，llmw 转换器进程契约实现",
    )
    parser.add_argument("pdf", help="本地 PDF 路径")
    parser.add_argument(
        "--out-dir",
        required=True,
        dest="out_dir",
        help="输出目录（写 body.md / meta.json / 图片）",
    )
    parser.add_argument(
        "--vlm", action="store_true", help="使用增强链路（VLM，更慢更贵）"
    )
    parser.add_argument(
        "--download-images",
        action="store_true",
        help="下载图片到输出目录（默认仅写占位符，不请求图片 URL）",
    )
    parser.add_argument("--version", action="version", version=_version_line())
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = _parse_args(argv)
    pdf_path = Path(args.pdf)
    if not pdf_path.is_file():
        print(f"输入错误: PDF 不存在: {pdf_path}", file=sys.stderr)
        return EXIT_INPUT
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    chain = docmind.CHAIN_VLM if args.vlm else docmind.CHAIN_BASIC
    try:
        result = docmind.parse(pdf_path, chain=chain)
    except docmind.InputError as exc:
        print(f"输入/环境错误: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except docmind.ConversionError as exc:
        print(f"解析失败: {exc}", file=sys.stderr)
        return EXIT_FAILED

    image_mode = (
        render.IMAGE_MODE_KEEP
        if args.download_images
        else render.IMAGE_MODE_PLACEHOLDER
    )
    body, stats = render.render(result.layouts, out_dir, image_mode=image_mode)
    if not body.strip():
        print("解析失败: 输出为空", file=sys.stderr)
        return EXIT_FAILED
    (out_dir / BODY_NAME).write_text(body, encoding="utf-8")
    meta = {
        "version": _version_line(),
        "stats": stats,
        "frontmatter": {
            "converter_chain": chain,
            "biz_id": result.biz_id,
            "page_count": stats["page_count"],
        },
    }
    (out_dir / META_NAME).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"解析完成: {len(result.layouts)} 个版面块, {stats['images_saved']} 张图片",
        file=sys.stderr,
        flush=True,
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
