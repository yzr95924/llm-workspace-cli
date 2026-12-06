"""wiki 注册表查找：名字 → 路径，以及“已注册”检查的唯一实现。"""

from pathlib import Path

from llmw.errors import WikiNotFound
from llmw.workspace import store as ws_store


def require_registered(ws, name: str) -> ws_store.WikiEntry:
    """ws 里没有该 wiki → WikiNotFound（各命令共用这一处检查）。"""
    if name not in ws.wikis:
        raise WikiNotFound(
            f"wiki '{name}' 不在当前 workspace 中",
            hint="运行 `llmw list` 查看已注册 wiki",
        )
    return ws.wikis[name]


def resolve_wiki_path(workspace_root: Path, name: str) -> Path:
    """查注册表 → wiki 绝对路径；未注册 → WikiNotFound。"""
    ws = ws_store.load(workspace_root)
    return workspace_root / require_registered(ws, name).path
