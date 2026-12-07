"""短暂文件占用的有界恢复与独占暂存文件，不改变原子发布语义。"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


def _permission_retry(operation: Callable[[], T], attempts: int, delay: float) -> T:
    if not 1 <= attempts <= 5 or not 0 <= delay <= 0.5:
        raise ValueError("file retry policy is outside bounds")
    for attempt in range(attempts):
        try:
            return operation()
        except PermissionError:
            if attempt + 1 == attempts:
                raise
            time.sleep(delay * (attempt + 1))
    raise AssertionError("unreachable")


def read_bytes(path: Path, *, attempts: int = 3, retry_delay_seconds: float = 0.05) -> bytes:
    return _permission_retry(path.read_bytes, attempts, retry_delay_seconds)


def atomic_write_bytes(
    path: Path, data: bytes, *, attempts: int = 3, retry_delay_seconds: float = 0.05
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _permission_retry(lambda: temporary.write_bytes(data), attempts, retry_delay_seconds)
        if (
            read_bytes(temporary, attempts=attempts, retry_delay_seconds=retry_delay_seconds)
            != data
        ):
            raise OSError("atomic output staging verification failed")
        _permission_retry(lambda: os.replace(temporary, path), attempts, retry_delay_seconds)
    finally:
        _permission_retry(lambda: temporary.unlink(missing_ok=True), attempts, retry_delay_seconds)
