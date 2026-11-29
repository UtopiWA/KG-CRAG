"""冻结研究语料的有界本地获取与来源准备。"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from kg_crag.ingestion.arxiv import (
    ArxivHttpClient,
    ArxivPaper,
    DownloadResult,
    atomic_write,
    build_metadata,
    write_json,
)
from kg_crag.ingestion.raw import RawPaperInput, validate_raw_record


def corpus_records(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_bytes())
    records = data["papers"]
    if len(records) != 50 or len({r["paper_id"] for r in records}) != 50:
        raise ValueError("research corpus must contain fifty distinct papers")
    counts = {
        k: sum(r["category"] == k for r in records)
        for k in ["rag", "agent", "evaluation", "survey"]
    }
    if counts != {"rag": 20, "agent": 15, "evaluation": 10, "survey": 5}:
        raise ValueError("corpus topic allocation mismatch")
    return list(records)


def discover_corpus(
    workspace: Path, records: list[dict[str, Any]]
) -> tuple[list[RawPaperInput], list[str]]:
    wanted = {r["paper_id"] for r in records}
    found = {}
    for path in (workspace / "data/raw/metadata").glob("*.json"):
        data = json.loads(path.read_bytes())
        if data.get("paper_id") in wanted:
            raw = validate_raw_record(
                path, workspace / "data/raw/papers", max_pdf_bytes=50 * 1024 * 1024
            )
            found[raw.paper_id] = raw
    return [found[r["paper_id"]] for r in records if r["paper_id"] in found], [
        r["paper_id"] for r in records if r["paper_id"] not in found
    ]


def acquire_missing(
    workspace: Path,
    records: list[dict[str, Any]],
    *,
    dry_run: bool = True,
    prefer_abstract: bool = False,
) -> dict[str, Any]:
    raw, missing = discover_corpus(workspace, records)
    if dry_run:
        return {"dry_run": True, "verified": len(raw), "missing": missing, "download_limit": 6}
    if len(missing) > 6:
        raise ValueError("more than six additional downloads requires a revised corpus plan")
    client = ArxivHttpClient(
        timeout=30,
        retries=2,
        delay=3,
        user_agent="KG-CRAG research graph corpus (bounded academic download)",
    )
    if missing:
        try:
            if prefer_abstract:
                raise RuntimeError("use official abstract metadata")
            papers = client.query(
                {"id_list": ",".join(p[6:] for p in missing), "max_results": len(missing)}
            )
        except RuntimeError:
            # API 限流时不循环轰炸接口；使用官方摘要页的 citation 元数据。
            papers = []
        found = {p.versionless_id: p for p in papers}
        for identifier in missing:
            paper = found.get(identifier[6:])
            if paper is None:
                time.sleep(3)
                paper = metadata_from_abstract(client, identifier[6:])
            pdf = workspace / "data/raw/papers" / f"{paper.filename_stem}.pdf"
            metadata = workspace / "data/raw/metadata" / f"{paper.filename_stem}.json"
            if pdf.exists() or metadata.exists():
                raise ValueError("refusing to overwrite raw input")
            try:
                result = client.download_pdf(paper, pdf)
            except RuntimeError:
                result = download_with_curl(paper, pdf)
            write_json(
                metadata, build_metadata(paper, result, pdf.relative_to(workspace / "data/raw"))
            )
            validate_raw_record(
                metadata, workspace / "data/raw/papers", max_pdf_bytes=50 * 1024 * 1024
            )
    prepared, left = discover_corpus(workspace, records)
    return {"dry_run": False, "verified": len(prepared), "missing": left}


class _CitationMetadata(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "meta" and str(values.get("name") or "").startswith("citation_"):
            self.values.setdefault(str(values["name"]), []).append(str(values.get("content", "")))


def metadata_from_abstract(client: ArxivHttpClient, identifier: str) -> ArxivPaper:
    data, _ = client.fetch_bytes("https://arxiv.org/abs/" + identifier, max_bytes=2 * 1024 * 1024)
    parser = _CitationMetadata()
    parser.feed(data.decode("utf-8"))
    values = parser.values
    if not values.get("citation_title") or not values.get("citation_author"):
        raise ValueError("official abstract metadata incomplete")
    return ArxivPaper(
        arxiv_id=identifier,
        title=values["citation_title"][0],
        abstract="",
        published=values.get("citation_date", [""])[0],
        updated="",
        authors=values["citation_author"],
        categories=[],
        primary_category=None,
        doi=values.get("citation_doi", [""])[0] or None,
        journal_reference=None,
        source_url="https://arxiv.org/abs/" + identifier,
        pdf_url=values.get("citation_pdf_url", ["https://arxiv.org/pdf/" + identifier])[0],
        license_url=None,
    )


def download_with_curl(paper: ArxivPaper, target: Path) -> DownloadResult:
    executable = shutil.which("curl.exe") or shutil.which("curl")
    if executable is None or not paper.pdf_url.startswith(
        ("https://arxiv.org/", "https://export.arxiv.org/")
    ):
        raise ValueError("official PDF download unavailable")
    temporary = target.with_suffix(".download")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(  # noqa: S603 — 可信 curl 和固定 HTTPS 参数
            [
                executable,
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-redirs",
                "2",
                "--connect-timeout",
                "15",
                "--max-time",
                "90",
                "--max-filesize",
                "52428800",
                "--output",
                str(temporary),
                paper.pdf_url,
            ],
            check=True,
            timeout=100,
            capture_output=True,
        )
        data = temporary.read_bytes()
        if not data.startswith(b"%PDF-") or len(data) > 50 * 1024 * 1024:
            raise ValueError("invalid PDF response")
        atomic_write(target, data)
        return DownloadResult(hashlib.sha256(data).hexdigest(), len(data), "application/pdf")
    finally:
        temporary.unlink(missing_ok=True)
