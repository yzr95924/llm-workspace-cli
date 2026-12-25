#!/usr/bin/env python3
"""pdf_import — PDF → Markdown 的 raw/ 受控写路径（`llmw wiki import-pdf`）。

转换器是外部命令（`docmind` → llmw-docmind，`docling` → llmw-docling），按进程契约调用：
`<cmd> <pdf> --out-dir=DIR [透传 args]`，产物为 DIR/body.md 与可选 DIR/meta.json，
图片以纯文件名引用并放在 DIR 下。llmw 负责 slug / 去重 / 校验 / 图片搬运或占位符 /
统一 frontmatter / 原子写，转换器只写临时目录。同一 PDF（sha256）已导入过则拒绝，
转换失败不落半成品。退出码：0 = 成功；1 = 用户输入错误；2 = 下载 / 转换 / 写入失败。
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

from llmw.errors import PdfDependencyMissing, PdfImportFailed, PdfImportRejected
from llmw.fsutil import atomic_write, sha256_file

CONVERTER_DOCMIND = "docmind"
CONVERTER_DOCLING = "docling"
CONVERTER_COMMANDS = {
    CONVERTER_DOCMIND: "llmw-docmind",
    CONVERTER_DOCLING: "llmw-docling",
}
INSTALL_HINT = "./scripts/install_pdf_converters.sh"
BODY_NAME = "body.md"
META_NAME = "meta.json"
PDF_MAGIC = b"%PDF-"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
SAFE_SCALAR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
FRONTMATTER_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
FIXED_FRONTMATTER_KEYS = frozenset(
    {
        "original_format",
        "source_url",
        "source_path",
        "imported_at",
        "original_sha256",
        "converter",
        "converter_version",
    }
)
FRONTMATTER_SCAN_BYTES = 4096
VERSION_TIMEOUT_SECONDS = 30
VERSION_LINE_MAX = 200


@dataclass(frozen=True)
class PdfImportRequest:
    source: str
    slug: str | None = None
    converter: str = CONVERTER_DOCMIND
    images: str = "placeholder"
    converter_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ArticleTarget:
    wiki_root: Path
    article_path: Path
    slug: str
    provenance_source: str
    is_url: bool
    original_sha256: str


@dataclass(frozen=True)
class _ConversionResult:
    body: str
    version: str
    stats: dict
    extra: dict


@dataclass(frozen=True)
class _ImageTransfer:
    body: str
    kept: int
    placeholder: int
    created_files: tuple[Path, ...]
    created_dirs: tuple[Path, ...]


def _is_url(source: str) -> bool:
    return urlsplit(source).scheme in {"http", "https"}


def _default_slug(source: str) -> str:
    path = urlsplit(source).path if _is_url(source) else source
    name = Path(unquote(path)).name
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _download_pdf(url: str, destination: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "llmw"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response, destination.open("wb") as fp:
            shutil.copyfileobj(response, fp)
    except (urllib.error.URLError, OSError) as e:
        raise PdfImportFailed(
            f"PDF 下载失败: {url} ({e})",
            hint="检查 URL 与网络；也可先手动下载，再用本地路径导入",
        ) from e


def _validate_pdf(path: Path) -> None:
    try:
        with path.open("rb") as fp:
            header = fp.read(5)
    except OSError as e:
        raise PdfImportFailed(f"PDF 读取失败: {path} ({e})") from e
    if header != PDF_MAGIC:
        raise PdfImportFailed(
            f"文件不是 PDF（magic header 缺失）: {path}",
            hint="PDF 导入只接收 PDF；其他格式先转换或另行处理",
        )


def _source_pdf(source: str, tmp: Path) -> Path | None:
    if _is_url(source):
        pdf_path = tmp / "source.pdf"
        _download_pdf(source, pdf_path)
        return pdf_path
    pdf_path = Path(source).expanduser()
    if not pdf_path.is_file():
        print(f"本地 PDF 不存在: {pdf_path}", file=sys.stderr)
        return None
    return pdf_path


def _report_result(report: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"已导入 PDF → {report['path']}", file=sys.stderr)


def _slug_error(slug: str) -> str | None:
    if not slug:
        return "无法从 source 推导 slug，请显式传 --slug=SLUG"
    if not SLUG_RE.match(slug):
        return f"slug 必须匹配 ^[a-z0-9][a-z0-9-]*$（kebab-case）: {slug}"
    return None


def _article_path(wiki_root: Path, slug: str) -> Path | None:
    path = wiki_root / "raw" / "articles" / f"{slug}.md"
    if path.exists():
        print(
            f"目标 Markdown 已存在（导入不覆盖）: {path}；复用既有 raw，或为本次导入选择新的 --slug",
            file=sys.stderr,
        )
        return None
    return path


def _find_existing_sha(wiki_root: Path, original_sha256: str) -> Path | None:
    articles = wiki_root / "raw" / "articles"
    if not articles.is_dir():
        return None
    needle = f"original_sha256: {original_sha256}"
    for path in sorted(articles.glob("*.md")):
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fp:
                head = fp.read(FRONTMATTER_SCAN_BYTES)
        except OSError:
            continue
        if needle in head:
            return path
    return None


def _run_converter(
    converter: str,
    pdf_path: Path,
    work_dir: Path,
    converter_args: tuple[str, ...],
    image_mode: str,
) -> str:
    command = CONVERTER_COMMANDS[converter]
    executable = shutil.which(command)
    if executable is None:
        raise PdfDependencyMissing(
            f"PDF 转换器命令不在 PATH: {command}",
            hint=f"一次性安装: {INSTALL_HINT} {converter}",
        )
    command_args = [executable, str(pdf_path), f"--out-dir={work_dir}", *converter_args]
    if converter == CONVERTER_DOCMIND and image_mode == "keep":
        command_args.append("--download-images")
    proc = subprocess.run(command_args)
    if proc.returncode == 0:
        return executable
    if proc.returncode == 1:
        raise PdfImportRejected(f"转换器 {command} 拒绝输入或环境不满足（exit 1）")
    raise PdfImportFailed(
        f"转换器 {command} 失败（exit {proc.returncode}）",
        hint="检查上方转换器输出",
    )


def _read_body(work_dir: Path) -> str:
    body_path = work_dir / BODY_NAME
    if not body_path.is_file():
        raise PdfImportFailed(
            f"转换器未产出 {BODY_NAME}",
            hint="转换器契约: <cmd> <pdf> --out-dir=DIR 需在 DIR 写 body.md",
        )
    try:
        body = body_path.read_text(encoding="utf-8")
    except OSError as e:
        raise PdfImportFailed(f"读取转换器输出失败: {e}") from e
    if not body.strip():
        raise PdfImportFailed("转换器输出为空", hint="空正文不落 raw")
    return body


def _read_meta(work_dir: Path) -> dict:
    meta_path = work_dir / META_NAME
    if not meta_path.is_file():
        return {}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PdfImportFailed(f"转换器 {META_NAME} 无法解析: {e}") from e
    if not isinstance(meta, dict):
        raise PdfImportFailed(f"转换器 {META_NAME} 顶层必须是对象")
    return meta


def _converter_version(executable: str, meta: dict) -> str:
    version = meta.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    try:
        proc = subprocess.run(
            [executable, "--version"],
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


def _read_conversion(executable: str, work_dir: Path) -> _ConversionResult:
    body = _read_body(work_dir)
    meta = _read_meta(work_dir)
    stats = meta.get("stats") if isinstance(meta.get("stats"), dict) else {}
    extra = _sanitize_extra(meta.get("frontmatter"))
    version = _converter_version(executable, meta)
    return _ConversionResult(body=body, version=version, stats=stats, extra=extra)


def _sanitize_extra(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    extra = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not FRONTMATTER_KEY_RE.match(key):
            continue
        if key in FIXED_FRONTMATTER_KEYS:
            continue
        if isinstance(value, (str, int, float, bool)):
            extra[key] = value
    return extra


def _frontmatter_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if SAFE_SCALAR_RE.match(text):
        return text
    return json.dumps(text, ensure_ascii=False)


def _render_markdown(target: _ArticleTarget, conversion: _ConversionResult, converter: str, imported_at: str) -> str:
    source_key = "source_url" if target.is_url else "source_path"
    lines = [
        "---",
        "original_format: pdf",
        f"{source_key}: {json.dumps(target.provenance_source, ensure_ascii=False)}",
        f"imported_at: {imported_at}",
        f"original_sha256: {target.original_sha256}",
        f"converter: {converter}",
        f"converter_version: {_frontmatter_value(conversion.version)}",
    ]
    for key, value in conversion.extra.items():
        lines.append(f"{key}: {_frontmatter_value(value)}")
    lines.append("---")
    content = "\n".join(lines) + "\n\n" + conversion.body
    return content if content.endswith("\n") else content + "\n"


def _is_local_image_ref(ref: str) -> bool:
    return bool(ref) and ref not in {".", ".."} and "/" not in ref and "\\" not in ref and ":" not in ref


def _remove_created_paths(files: tuple[Path, ...], dirs: tuple[Path, ...]) -> None:
    for path in reversed(files):
        path.unlink(missing_ok=True)
    for directory in reversed(dirs):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def _handle_images(body: str, work_dir: Path, assets_dir: Path, slug: str, mode: str) -> _ImageTransfer:
    kept = 0
    placeholder = 0
    created: dict[str, Path] = {}
    created_dirs: list[Path] = []
    assets_parent = assets_dir.parent

    def ensure_assets_dirs() -> None:
        if not assets_parent.exists():
            assets_parent.mkdir(parents=True, exist_ok=True)
            created_dirs.append(assets_parent)
        if not assets_dir.exists():
            assets_dir.mkdir()
            created_dirs.append(assets_dir)

    def replace(match: re.Match) -> str:
        nonlocal kept, placeholder
        ref = match.group(1)
        if mode == "keep" and _is_local_image_ref(ref):
            if ref in created:
                kept += 1
                return f"![{ref}](../assets/{slug}/{ref})"
            source = work_dir / ref
            destination = assets_dir / ref
            if source.is_file() and not destination.exists():
                opened = False
                try:
                    ensure_assets_dirs()
                    with source.open("rb") as src, destination.open("xb") as dst:
                        opened = True
                        shutil.copyfileobj(src, dst)
                except OSError:
                    if opened:
                        destination.unlink(missing_ok=True)
                else:
                    created[ref] = destination
                    kept += 1
                    return f"![{ref}](../assets/{slug}/{ref})"
        placeholder += 1
        return "<!-- image -->"

    try:
        rendered = IMAGE_LINK_RE.sub(replace, body)
    except OSError:
        _remove_created_paths(tuple(created.values()), tuple(created_dirs))
        raise
    if not created:
        _remove_created_paths((), tuple(created_dirs))
        created_dirs.clear()
    return _ImageTransfer(
        body=rendered,
        kept=kept,
        placeholder=placeholder,
        created_files=tuple(created.values()),
        created_dirs=tuple(created_dirs),
    )


def _write_article(target: _ArticleTarget, pdf_path: Path, work_dir: Path, request: PdfImportRequest) -> dict:
    executable = _run_converter(request.converter, pdf_path, work_dir, request.converter_args, request.images)
    conversion = _read_conversion(executable, work_dir)
    assets_dir = target.wiki_root / "raw" / "assets" / target.slug
    try:
        transfer = _handle_images(conversion.body, work_dir, assets_dir, target.slug, request.images)
    except OSError as e:
        raise PdfImportFailed(f"图片写入 raw 失败: {e}") from e
    conversion = replace(conversion, body=transfer.body)
    try:
        atomic_write(
            target.article_path,
            _render_markdown(target, conversion, request.converter, date.today().isoformat()),
        )
    except OSError as e:
        _remove_created_paths(transfer.created_files, transfer.created_dirs)
        raise PdfImportFailed(f"写入 raw 失败: {e}") from e
    except Exception:
        _remove_created_paths(transfer.created_files, transfer.created_dirs)
        raise
    return {
        "path": target.article_path.relative_to(target.wiki_root).as_posix(),
        "source_url": request.source if target.is_url else None,
        "original_sha256": target.original_sha256,
        "converter": request.converter,
        "converter_version": conversion.version,
        "images_kept": transfer.kept,
        "images_placeholder": transfer.placeholder,
        "stats": conversion.stats,
        "frontmatter": conversion.extra,
    }


def run(wiki_root: Path, request: PdfImportRequest, *, as_json: bool = False) -> int:
    """import-pdf 业务入口（cli.py dispatch 直调；flag SSOT 在 llmw.cli argparse 树）。"""
    resolved_slug = request.slug or _default_slug(request.source)
    error = _slug_error(resolved_slug)
    if error:
        print(error, file=sys.stderr)
        return 1

    article_path = _article_path(wiki_root, resolved_slug)
    if article_path is None:
        return 1

    is_url = _is_url(request.source)
    with tempfile.TemporaryDirectory(prefix="llmw-import-pdf-") as tmp:
        work_dir = Path(tmp)
        pdf_path = _source_pdf(request.source, work_dir)
        if pdf_path is None:
            return 1
        _validate_pdf(pdf_path)
        original_sha256 = sha256_file(pdf_path)
        if original_sha256 is None:
            raise PdfImportFailed(f"无法计算 PDF SHA-256: {pdf_path}")
        existing = _find_existing_sha(wiki_root, original_sha256)
        if existing is not None:
            rel = existing.relative_to(wiki_root).as_posix()
            print(f"同一 PDF 已导入: {rel}（导入不覆盖）", file=sys.stderr)
            return 1

        provenance_source = request.source if is_url else str(Path(request.source).expanduser().absolute())
        target = _ArticleTarget(
            wiki_root=wiki_root,
            article_path=article_path,
            slug=resolved_slug,
            provenance_source=provenance_source,
            is_url=is_url,
            original_sha256=original_sha256,
        )
        report = _write_article(target, pdf_path, work_dir, request)

    _report_result(report, as_json=as_json)
    return 0
