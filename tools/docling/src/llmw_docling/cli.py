"""llmw-docling CLI — 转换器进程契约：llmw-docling <pdf> --out-dir=DIR。

调用外部 `docling convert` 产出 DIR/body.md。
退出码：0 成功；1 输入或环境错误；2 解析失败。
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from llmw_docling import __version__

DOCLING_COMMAND = "docling"
BODY_NAME = "body.md"
EXIT_OK = 0
EXIT_INPUT = 1
EXIT_FAILED = 2
VERSION_TIMEOUT_SECONDS = 30
VERSION_LINE_MAX = 200


def _docling_version() -> str:
    try:
        proc = subprocess.run(
            [DOCLING_COMMAND, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            timeout=VERSION_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if proc.returncode != 0:
        return "unknown"
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return lines[0][:VERSION_LINE_MAX] if lines else "unknown"


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="llmw-docling",
        description="本地 docling 转换器包装（llmw 转换器进程契约）",
    )
    parser.add_argument("pdf", help="本地 PDF 路径")
    parser.add_argument(
        "--out-dir", required=True, dest="out_dir", help="输出目录（写 body.md）"
    )
    parser.add_argument("--version", action="store_true", help="打印版本并退出")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    if "--version" in raw_args:
        print(f"llmw-docling {__version__} ({_docling_version()})")
        return EXIT_OK
    args = _parse_args(raw_args)
    pdf_path = Path(args.pdf)
    if not pdf_path.is_file():
        print(f"输入错误: PDF 不存在: {pdf_path}", file=sys.stderr)
        return EXIT_INPUT
    docling = shutil.which(DOCLING_COMMAND)
    if docling is None:
        print("输入/环境错误: 未找到 docling 命令", file=sys.stderr)
        return EXIT_INPUT

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    body_path = out_dir / BODY_NAME
    proc = subprocess.run(
        [
            docling,
            "convert",
            str(pdf_path),
            "--from=pdf",
            "--to=md",
            "--image-export-mode=placeholder",
            "--fail-on=partial",
            f"--output-file={body_path}",
        ]
    )
    if proc.returncode != 0:
        print(f"解析失败: docling 退出码 {proc.returncode}", file=sys.stderr)
        return EXIT_FAILED
    if not body_path.is_file():
        print(f"解析失败: docling 未产出 {BODY_NAME}", file=sys.stderr)
        return EXIT_FAILED
    if not body_path.read_text(encoding="utf-8").strip():
        print("解析失败: 输出为空", file=sys.stderr)
        return EXIT_FAILED
    print(f"转换完成: {pdf_path.name}", file=sys.stderr, flush=True)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
