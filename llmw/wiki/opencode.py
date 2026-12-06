"""OpenCode server API thin wrapper via `opencode api` (service discovery + auth by CLI)."""

import json
import subprocess
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlencode

from llmw.errors import AgentNotFound, OpenCodeRequestFailed, OpenCodeSessionNotFound
from llmw.wiki.store import find_wiki_root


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


def session_messages(session_id: str, cursor: Optional[str] = None) -> dict:
    """当前 session 消息页；cursor 为 API 返回的 `cursor.next`。"""
    endpoint = f"/api/session/{session_id}/message"
    path = f"{endpoint}?{urlencode({'cursor': cursor})}" if cursor else endpoint
    response = _api("get", path)
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, list):
        raise OpenCodeRequestFailed(
            f"{endpoint} 响应缺少 data 数组",
            hint="检查 OpenCode 版本是否支持当前 V2 API",
        )
    return response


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
