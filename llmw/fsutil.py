"""文件系统原子写 + 辅助"""

import hashlib
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def now_iso8601() -> str:
    """UTC ISO8601 时间，秒精度，Z 后缀"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _atomic_temp(path: Path, mode: str, **open_kwargs):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + f".tmp.{os.getpid()}")
    try:
        with open(tmp_path, mode, **open_kwargs) as f:
            yield f
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """原子写字节：tmp + fsync + os.replace（POSIX 原子）；失败清理 tmp。"""
    with _atomic_temp(path, "wb") as f:
        f.write(content)


def atomic_write(path: Path, content: str) -> None:
    """原子写：tmp + fsync + os.replace（POSIX 原子）；失败清理 tmp。"""
    with _atomic_temp(path, "w", encoding="utf-8") as f:
        f.write(content)


def sha256_file(path: Path) -> Optional[str]:
    """文件字节 sha256 hexdigest；不存在 / 不可读 → None。"""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
