"""只回收有归属清单、且已不再被保护的工作台索引。"""

from __future__ import annotations

import asyncio
import re
import shutil
import stat
from contextlib import suppress
from pathlib import Path

from pydantic import Field
from qdrant_client import AsyncQdrantClient

from kg_crag.application.library_index import LibrarySnapshot
from kg_crag.models.domain import StrictModel


class CleanupReport(StrictModel):
    deferred: bool = False
    candidates: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def safe_child(root: Path, path: Path) -> Path:
    """同时检查词法路径和真实路径，拒绝 Windows 联接及所有软链接。"""
    root = root.absolute()
    path = path.absolute()
    if path == root or not path.is_relative_to(root):
        raise ValueError("cleanup path escapes owned root")
    for component in (*root.parents, root, *path.relative_to(root).parents, path):
        # relative parents 需要相对于 root 解析，不能意外检查进程工作目录。
        candidate = component if component.is_absolute() else root / component
        if candidate.exists() or candidate.is_symlink():
            info = candidate.lstat()
            if candidate.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
            ):
                raise ValueError("cleanup path contains a link")
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ValueError("cleanup path escapes owned root")
    return resolved


async def _remove_sparse(path: Path) -> None:
    # 原生文件删除无法在线程中途取消；退出前等待它结束，不能提前释放发布锁。
    task = asyncio.create_task(asyncio.to_thread(shutil.rmtree, path))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(OSError):
            await task
        raise


async def collect_snapshots(
    workspace: Path,
    root: Path,
    protected: list[LibrarySnapshot],
    *,
    client: AsyncQdrantClient,
    apply: bool = False,
    limit: int = 4,
    priority_ids: set[str] | None = None,
) -> CleanupReport:
    report = CleanupReport()
    manifests = root / "snapshots"
    protected_ids = {item.snapshot_id for item in protected}
    protected_prefixes = {item.dense_prefix for item in protected}
    protected_sparse = {
        (workspace / item.sparse_root / item.sparse_version).resolve() for item in protected
    }
    owned_sparse = root / "sparse"
    # 名称必须同时符合固定格式和已登记快照，绝不按 lib_ 通配清理整个服务。
    collections = [item.name for item in (await client.get_collections()).collections]
    for manifest in sorted(
        manifests.glob("*.json"),
        key=lambda path: (path.stem not in (priority_ids or set()), path.name),
    ):
        if len(report.candidates) >= limit:
            break
        try:
            safe_child(manifests, manifest)
            snapshot = LibrarySnapshot.model_validate_json(manifest.read_bytes())
            if manifest.stem != snapshot.snapshot_id:
                raise ValueError("snapshot filename does not match its identity")
            if not snapshot.managed or snapshot.snapshot_id in protected_ids:
                continue
            if snapshot.dense_prefix != f"lib_{snapshot.snapshot_id[:32]}":
                raise ValueError("snapshot collection is not owned by the workbench")
            if snapshot.dense_prefix in protected_prefixes:
                continue
            sparse = safe_child(
                owned_sparse, workspace / snapshot.sparse_root / snapshot.sparse_version
            )
            if sparse in protected_sparse:
                continue
            pattern = re.compile(re.escape(snapshot.dense_prefix) + r"_[a-f0-9]{16}")
            names = [name for name in collections if pattern.fullmatch(name)]
            report.candidates.append(snapshot.snapshot_id)
            if apply:
                for name in names:
                    if not await client.delete_collection(name):
                        raise RuntimeError("collection deletion was not acknowledged")
                # 先删 Dense；任一步失败都保留归属清单，下轮可以幂等重试。
                if sparse.exists():
                    await _remove_sparse(sparse)
                manifest.unlink()
                report.removed.append(snapshot.snapshot_id)
        except (OSError, ValueError):
            report.errors.append(f"{manifest.stem}: unsafe or unavailable artifact")
        except Exception:
            report.errors.append(f"{manifest.stem}: index cleanup failed; retry later")
    return report
