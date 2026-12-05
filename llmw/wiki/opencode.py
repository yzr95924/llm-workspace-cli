"""OpenCode server API thin wrapper via `opencode api` (service discovery + auth by CLI)."""

import json
import re
from pathlib import Path
import subprocess
from typing import Dict, Optional
import unicodedata

from llmw.errors import AgentNotFound, OpenCodeRequestFailed, OpenCodeSessionNotFound
from llmw.wiki.store import WIKI_METADATA_FILENAME

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)


def sanitize_terminal_text(text: str) -> str:
    without_ansi = _ANSI_ESCAPE_RE.sub("", text)
    without_controls = "".join(
        " " if unicodedata.category(char) == "Cc" else char for char in without_ansi
    )
    return " ".join(without_controls.split())


def parse_client_report(raw: str) -> Optional[Dict[str, object]]:
    if not raw:
        return None
    value = json.loads(raw)
    current = value["current"]
    opened = value["open"]
    if (
        not isinstance(current, str)
        or not isinstance(opened, list)
        or not all(isinstance(item, str) for item in opened)
    ):
        raise ValueError("invalid OpenCode client report")
    return {"current": current, "open": opened}


def _api(method: str, path: str, body=None):
    args = ["opencode", "api", method, path]
    if body is not None:
        args += ["--data", json.dumps(body)]
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as e:
        raise AgentNotFound(
            f"opencode 不在 PATH: {e}",
            hint="安装或加到 PATH 后重试",
        ) from e
    except OSError as e:
        raise OpenCodeRequestFailed(
            f"无法执行 opencode: {e}",
            hint="检查 opencode 可执行权限和系统资源",
        ) from e
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        if "SessionNotFound" in detail:
            raise OpenCodeSessionNotFound(
                detail,
                hint="session 可能已被删除；在 OpenCode /sessions 中确认",
            )
        raise OpenCodeRequestFailed(
            detail or f"opencode api exited {result.returncode}",
            hint="运行 `opencode service status` 和 `opencode api get /api/info` 诊断",
        )
    if not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise OpenCodeRequestFailed(
            f"opencode api 返回非 JSON: {result.stdout[:200]}",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        ) from e


def _response_data(response, endpoint: str) -> dict:
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict):
        raise OpenCodeRequestFailed(
            f"{endpoint} 响应缺少 data 对象",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        )
    return data


def active_sessions() -> Dict[str, dict]:
    return _response_data(_api("get", "/api/session/active"), "/api/session/active")


def get_session(session_id: str) -> dict:
    response = _api("get", f"/api/session/{session_id}")
    return _response_data(response, f"/api/session/{session_id}")


def interrupt(session_id: str) -> bool:
    response = _api("post", f"/api/session/{session_id}/interrupt")
    if not isinstance(response, dict) or not isinstance(
        response.get("interrupted"), bool
    ):
        raise OpenCodeRequestFailed(
            f"/api/session/{session_id}/interrupt 响应缺少 interrupted 布尔值",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        )
    return response["interrupted"]


def find_wiki_root(directory: Path) -> Optional[Path]:
    current = directory.resolve()
    for candidate in (current, *current.parents):
        if (candidate / WIKI_METADATA_FILENAME).is_file():
            return candidate
    return None


def session_wiki_root(session: dict) -> Optional[Path]:
    try:
        directory = session["location"]["directory"]
    except (KeyError, TypeError) as e:
        raise OpenCodeRequestFailed(
            "session 响应缺少 location.directory",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        ) from e
    if not isinstance(directory, str) or not directory:
        raise OpenCodeRequestFailed(
            "session 响应缺少 location.directory",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        )
    return find_wiki_root(Path(directory))
