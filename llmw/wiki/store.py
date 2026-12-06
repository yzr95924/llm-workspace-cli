"""wiki_metadata.toml 读写 + schema 校验 + 模板填充"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from llmw.toml_io import toml_loads, toml_dump
from llmw.config import metadata_templates_dir
from llmw.errors import (
    InvalidTagValue,
    InvalidTopicValue,
    InvalidWikiName,
    SchemaVersionUnsupported,
    WikiMetadataCorrupt,
)
from llmw.fsutil import atomic_write, now_iso8601

SCHEMA_VERSION_SUPPORTED = 2
WIKI_METADATA_FILENAME = "wiki_metadata.toml"
# 首字符必须 [a-z0-9]（-/_ 开头与目录/路径语义冲突）
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


@dataclass
class WikiMetadata:
    schema_version: int
    name: str
    topic: str
    created_at: str
    updated_at: str
    display_name: str = ""
    description: str = ""
    tags: List[str] = field(default_factory=list)
    agents_md_sha256: str = ""

    def bump(self):
        """任何 set 后调用，更新 updated_at"""
        self.updated_at = now_iso8601()


def validate_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise InvalidWikiName(
            f"wiki 名 '{name}' 非法: 仅允许小写字母 / 数字 / '-' / '_'，长度 1-64",
        )


def validate_tag(tag: str) -> None:
    if not TAG_RE.match(tag):
        raise InvalidTagValue(
            f"tag '{tag}' 非法: 仅允许小写字母 / 数字 / '-' / '_'，长度 1-32",
        )


def validate_topic(topic: str) -> None:
    if '"' in topic or "\\" in topic or any(ord(ch) < 0x20 for ch in topic):
        raise InvalidTopicValue(
            "topic 不能含双引号 / 反斜杠 / 控制字符（会破坏 quoted TOML）",
            hint="更换 topic 或去掉这些字符后重试",
        )


def find_wiki_root(directory: Path) -> Optional[Path]:
    """从 directory 向上找最近的 wiki 根（含 wiki_metadata.toml 的目录）；找不到 → None。"""
    current = directory.resolve()
    for candidate in (current, *current.parents):
        if (candidate / WIKI_METADATA_FILENAME).is_file():
            return candidate
    return None


def load(wiki_dir: Path) -> WikiMetadata:
    """从 <wiki_dir>/wiki_metadata.toml 加载并校验"""
    toml_path = wiki_dir / WIKI_METADATA_FILENAME
    with open(toml_path, "rb") as f:
        raw = toml_loads(f.read().decode("utf-8"))

    sv = raw.get("schema_version")
    if sv != SCHEMA_VERSION_SUPPORTED:
        raise SchemaVersionUnsupported(
            f"wiki_metadata.toml schema_version={sv} 不被支持 (当前 CLI 仅支持 v{SCHEMA_VERSION_SUPPORTED})",
            hint="升级 CLI 或手动迁移",
        )
    # 必填缺失 → 类型化错误（不裸抛 KeyError 落 exit 3）；schema 校验只在 store 层
    missing = [k for k in ("name", "topic", "created_at", "updated_at") if k not in raw]
    if missing:
        raise WikiMetadataCorrupt(
            f"wiki_metadata.toml 缺必填字段: {', '.join(missing)}",
            hint="手动补字段，或重新 `llmw wiki --name=<name> add`（备份后）",
        )
    tags_raw = raw.get("tags", [])
    if not isinstance(tags_raw, list) or any(not isinstance(t, str) for t in tags_raw):
        raise WikiMetadataCorrupt(
            "wiki_metadata.toml tags 必须是字符串数组",
            hint="修正 tags 字段类型后重试",
        )
    for tag in tags_raw:
        if not TAG_RE.match(tag):
            raise WikiMetadataCorrupt(
                f"wiki_metadata.toml tag '{tag}' 非法: 仅允许小写字母 / 数字 / '-' / '_'，长度 1-32",
                hint="修正 tags 后重试",
            )
    return WikiMetadata(
        schema_version=sv,
        name=raw["name"],
        topic=raw["topic"],
        created_at=raw["created_at"],
        updated_at=raw["updated_at"],
        display_name=raw.get("display_name", ""),
        description=raw.get("description", ""),
        tags=list(tags_raw),
        agents_md_sha256=raw.get("agents_md_sha256", ""),
    )


def save(wiki_dir: Path, meta: WikiMetadata) -> None:
    """原子写回 wiki_metadata.toml"""
    toml_path = wiki_dir / WIKI_METADATA_FILENAME
    data = {
        "schema_version": meta.schema_version,
        "name": meta.name,
        "topic": meta.topic,
        "created_at": meta.created_at,
        "updated_at": meta.updated_at,
        "display_name": meta.display_name,
        "description": meta.description,
        "tags": meta.tags,
        "agents_md_sha256": meta.agents_md_sha256,
    }

    import io

    buf = io.StringIO()
    toml_dump(data, buf)
    atomic_write(toml_path, buf.getvalue())


def create_skeleton(wiki_dir: Path, name: str, topic: str) -> WikiMetadata:
    """add 时调用：从 templates/wiki_metadata.toml.template 拷出实例（topic 已由调用方校验）"""
    template_path = metadata_templates_dir() / "wiki_metadata.toml.template"
    template = template_path.read_text(encoding="utf-8")
    now = now_iso8601()
    # 占位符语法与 render.py 的骨架模板一致（{{KEY}}），双语法并存已统一
    text = (
        template.replace("{{NAME}}", name)
        .replace("{{TOPIC}}", topic)
        .replace("{{NOW_ISO8601}}", now)
    )

    toml_path = wiki_dir / WIKI_METADATA_FILENAME
    atomic_write(toml_path, text)

    return load(wiki_dir)
