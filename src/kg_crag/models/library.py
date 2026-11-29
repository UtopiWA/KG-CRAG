"""PDF 文献库与构建任务的公共数据契约。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from kg_crag.models.domain import StrictModel

BuildStage = Literal[
    "queued",
    "parsing",
    "dense",
    "sparse",
    "validating",
    "activating",
    "ready",
    "failed",
    "interrupted",
    "cancelled",
]
IndexStatus = Literal["available", "missing", "unverified"]


class LibraryDocument(StrictModel):
    paper_id: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=300)
    source: Literal["corpus", "upload"]
    pdf_available: bool
    indexed: bool = False
    searchable: bool = False
    page_count: int | None = Field(default=None, ge=1)
    size_bytes: int | None = Field(default=None, ge=1)
    build_stage: BuildStage | None = None
    latest_build_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class LibraryDocuments(StrictModel):
    items: list[LibraryDocument] = Field(max_length=50)
    total: int = Field(ge=0)
    active_snapshot: str | None = None
    previous_snapshot: str | None = None
    build_enabled: bool
    index_status: IndexStatus = "missing"
    active_build: LibraryBuild | None = None
    build_queue: list[LibraryBuild] = Field(default_factory=list, max_length=200)


class LibraryBuildRequest(StrictModel):
    paper_id: str = Field(min_length=1, max_length=160)
    auto_activate: bool = True


class LibraryBuild(StrictModel):
    build_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    paper_id: str
    title: str | None = Field(default=None, max_length=300)
    operation: Literal["build", "delete", "delete_index"] = "build"
    progress_percent: float = Field(default=0, ge=0, le=100)
    stop_requested: bool = False
    stage: BuildStage
    created_at: datetime
    configuration_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    base_snapshot: str | None = None
    candidate_snapshot: str | None = None
    message: str | None = Field(default=None, max_length=300)
    retryable: bool = False
    auto_activate: bool = False


class LibraryActivation(StrictModel):
    active_snapshot: str
    previous_snapshot: str | None = None


LibraryDocuments.model_rebuild()
