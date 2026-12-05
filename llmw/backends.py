"""backend 单一真源：agent CLI 名集合 + 启动 argv 模板 + 专属环境注入（新增 agent 只改本文件）。"""

import json
from pathlib import Path
from typing import Dict, Mapping, Optional

from llmw.errors import InvalidAgentConfig


# backend → agent 启动 argv 模板；{wiki} 由调用方替换为 wiki 根路径
BACKEND_ARGV = {
    "opencode": ("opencode", "{wiki}"),
}
KNOWN_BACKENDS = frozenset(BACKEND_ARGV)


def build_backend_argv(backend: str, wiki_path: Path):
    """backend 启动命令（backend 须已在 BACKEND_ARGV 注册）。"""
    return [part.format(wiki=str(wiki_path)) for part in BACKEND_ARGV[backend]]


_OPENCODE_CLI_ENV = "OPENCODE_CLI_CONFIG_CONTENT"
_OPENCODE_CLI_OVERRIDES = {
    "tabs": {"scope": "cwd"},
    "session": {"new_location": "launch"},
}


def _merge_opencode_cli_config(raw: Optional[str]) -> str:
    try:
        config = json.loads(raw) if raw else {}
    except json.JSONDecodeError as e:
        raise InvalidAgentConfig(
            f"{_OPENCODE_CLI_ENV} 不是合法 JSON",
            hint="修正该环境变量后重试；llmw 会合并 tabs/session 设置",
        ) from e
    if not isinstance(config, dict):
        raise InvalidAgentConfig(
            f"{_OPENCODE_CLI_ENV} 必须是 JSON 对象",
            hint="修正该环境变量后重试",
        )
    for key, values in _OPENCODE_CLI_OVERRIDES.items():
        section = config.setdefault(key, {})
        if not isinstance(section, dict):
            raise InvalidAgentConfig(
                f"{_OPENCODE_CLI_ENV} 的 {key} 必须是对象",
                hint="修正该环境变量后重试",
            )
        section.update(values)
    return json.dumps(config, ensure_ascii=False, separators=(",", ":"))


def build_backend_env(
    backend: str, wiki_path: Path, environ: Mapping[str, str]
) -> Dict[str, str]:
    """backend 启动环境：通用 LLM_WIKI_ROOT + backend 专属注入（无专属配置则只含通用项）。"""
    env = {"LLM_WIKI_ROOT": str(wiki_path)}
    if backend == "opencode":
        env[_OPENCODE_CLI_ENV] = _merge_opencode_cli_config(
            environ.get(_OPENCODE_CLI_ENV)
        )
    return env


# 默认 backend 唯一真源（落盘判定 / config 文案 / enter 回退均引此）
DEFAULT_BACKEND = "opencode"
