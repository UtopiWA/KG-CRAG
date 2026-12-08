"""科研图页面接口不泄露内部存储，来源移除立即失效。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from tests.integration.test_pdf_library_workflow import _library
from tests.unit.test_knowledge_store import source

from kg_crag.api.app import create_app
from kg_crag.knowledge.application import KnowledgeApplication
from kg_crag.knowledge.models import EntityMention, materialize


def test_graph_overview_relations_and_same_origin_control(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    service = KnowledgeApplication(library)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {"paper": "v1"})
    window, response = source()
    claims, _ = materialize(window, response, model="m", recipe="v", min_confidence=0.75)
    store = service.store()
    store.publish("paper", "v1", "Alpha", {"authors": [{"name": "A. Author"}]}, [window], claims)
    store.create_campaign(
        "test", {"model": "m", "recipe": "v", "papers": [{"paper_id": "paper", "windows": 1}]}, 1000
    )
    store.create_campaign("quality", {"kind": "entity-quality-v1", "entries": []}, 1000)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        overview = client.get("/v1/knowledge/overview").json()
        assert overview["covered_papers"] == 1 and overview["claims"] == 1
        assert [c["campaign_id"] for c in overview["campaigns"]] == ["test"]
        assert "sqlite" not in str(overview) and str(tmp_path) not in str(overview)
        rows = client.get("/v1/knowledge/relations", params={"q": "Alpha"}).json()["relations"]
        assert rows[0]["quote"] == response.claims[0].quote
        assert rows[0]["url"].startswith("/#pdf?paper_id=paper")
        assert client.get("/v1/knowledge/relations", params={"limit": 51}).status_code == 422
        assert (
            client.post(
                "/v1/knowledge/campaigns/test/stop", headers={"Origin": "https://external.invalid"}
            ).status_code
            == 403
        )
        assert not store.status("test")["stop_requested"]
        assert client.post("/v1/knowledge/campaigns/test/stop").status_code == 200
        assert store.status("test")["stop_requested"]
        assert client.post("/v1/knowledge/campaigns/test/resume").status_code == 503
        assert client.post("/v1/knowledge/campaigns/missing/stop").status_code == 404
        monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {})
        assert client.get("/v1/knowledge/relations").json()["relations"] == []
        assert client.get("/v1/knowledge/overview").json()["covered_papers"] == 0


def test_legacy_measurement_nodes_are_excluded_from_counts_lists_and_neighborhoods(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    service = KnowledgeApplication(library)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {"paper": "v1"})
    window, response = source()
    sentence = "Alpha achieves 85.5% accuracy on the Example dataset."
    window = window.model_copy(update={"text": window.text + " " + sentence})
    good, _ = materialize(window, response, model="m", recipe="old", min_confidence=0.75)
    store = service.store()
    store.publish("paper", "v1", "Alpha", {}, [window], good)
    legacy = good[0].model_copy(
        update={
            "claim_id": "old-number",
            "object_id": "score",
            "verified": True,
            "candidate": response.claims[0].model_copy(
                update={
                    "relation": "REPORTS_RESULT",
                    "object": EntityMention(name="85.5%", kind="Result"),
                    "quote": sentence,
                }
            ),
        }
    )
    with store.connect() as db:
        db.execute(
            "INSERT INTO claims VALUES(?,?,?,?,?,?,?)",
            (
                legacy.claim_id,
                legacy.paper_id,
                legacy.processing_version,
                legacy.window_id,
                legacy.subject_id,
                legacy.object_id,
                legacy.model_dump_json(),
            ),
        )
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        assert client.get("/v1/knowledge/overview").json()["claims"] == 1
        assert client.get("/v1/knowledge/relations").json()["total"] == 1
        assert client.get("/v1/knowledge/relations", params={"q": "85.5%"}).json()["total"] == 0
        neighborhood = client.get("/v1/knowledge/neighborhood")
        assert neighborhood.status_code == 200
        graph = neighborhood.json()
        assert {node["name"] for node in graph["nodes"]} == {"Alpha", "GPT-4"}
        assert "85.5%" not in str(graph)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 2


@pytest.mark.parametrize("fail", [False, True])
async def test_research_corpus_replacement_invalidates_only_after_publication(
    tmp_path: Path, monkeypatch: MonkeyPatch, fail: bool
) -> None:
    from kg_crag.application.library import ActiveIndex
    from kg_crag.application.library_index import LibrarySnapshot

    library = _library(tmp_path, live_enabled=True)
    base = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="papers",
        sparse_root="data/workbench/sparse",
        sparse_version="b" * 64,
        versions={"old": "v1"},
    )
    candidate = base.model_copy(update={"snapshot_id": "c" * 64, "versions": {"new": "v2"}})
    monkeypatch.setattr(library.indexer, "baseline", lambda: base)

    async def build(*args: object) -> LibrarySnapshot:
        return candidate

    async def publish(active: ActiveIndex, *, persist: bool = False) -> None:
        assert active.previous == base and active.current == candidate
        if fail:
            raise ValueError("candidate rejected")

    monkeypatch.setattr(library.indexer, "replace_corpus", build)
    monkeypatch.setattr(library, "_load_active", publish)
    if fail:
        with pytest.raises(ValueError):
            await library.replace_research_corpus([], lambda _: None)
        assert not library._index_removed()
    else:
        await library.replace_research_corpus([], lambda _: None)
        assert library._index_removed() == {"old"}
