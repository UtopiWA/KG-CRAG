"""预审与批准HTTP边界，模型调用使用离线Provider。"""

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from tests.integration.test_pdf_library_workflow import _library
from tests.unit.test_graph_construction import setup

from kg_crag.api.app import create_app
from kg_crag.knowledge.application import KnowledgeApplication
from kg_crag.knowledge.construction_plan import ConstructionOptions


def test_construction_options_sort_by_title_then_id(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    construction, papers, _ = setup(tmp_path / "sources")
    library = _library(tmp_path)
    base = papers[0]
    assert base.paper
    sources = [
        replace(
            base,
            paper_id=identifier,
            paper=base.paper.model_copy(update={"paper_id": identifier, "title": title}),
        )
        for identifier, title in [("a", "Zulu"), ("c", "alpha"), ("b", "Alpha")]
    ]
    monkeypatch.setattr(KnowledgeApplication, "sources", lambda _, versions=None: sources)
    monkeypatch.setattr(KnowledgeApplication, "store", lambda _: construction.runner.store)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        result = client.get("/v1/knowledge/construction/options")
        assert result.status_code == 200
        assert [p["paper_id"] for p in result.json()["papers"]] == ["b", "c", "a"]
    assert [p.paper_id for p in sources] == ["a", "c", "b"]


def test_estimate_sample_feedback_approval_and_source_gate(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    construction, papers, provider = setup(tmp_path / "sources")
    library = _library(tmp_path)
    active = {"p": "v"}
    monkeypatch.setattr(KnowledgeApplication, "builder", lambda _: construction.builder)
    monkeypatch.setattr(KnowledgeApplication, "sources", lambda _, versions=None: papers)
    monkeypatch.setattr(KnowledgeApplication, "store", lambda _: construction.runner.store)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: active)
    monkeypatch.setattr(KnowledgeApplication, "_model_ready", lambda _: None)
    app = create_app(settings=library.settings, service=library.application, library=library)
    root = "/v1/knowledge/construction"
    with TestClient(app) as client:
        assert client.get(root + "/options").json()["papers"] == [
            {"paper_id": "p", "title": "Alpha", "in_graph": False}
        ]
        assert client.post(root + "/estimate", json={"paper_ids": ["missing"]}).status_code == 422
        assert (
            client.post(
                root + "/estimate", json={}, headers={"Origin": "https://bad.invalid"}
            ).status_code
            == 403
        )
        plan = client.post(root + "/estimate", json={"paper_ids": ["p"]}).json()
        assert provider.calls == 0
        assert (
            client.post(
                root, json={"options": {"paper_ids": ["p"]}, "preview_id": "old"}
            ).status_code
            == 422
        )
        created = client.post(
            root, json={"options": {"paper_ids": ["p"]}, "preview_id": plan["preview_id"]}
        )
        assert created.status_code == 201
        endpoint = root + "/" + created.json()["id"]
        assert client.post(endpoint + "/approve", json={"revision": 1}).status_code == 422
        assert client.post(endpoint + "/sample", json={"feedback": ""}).status_code == 202
        for _ in range(50):
            detail = client.get(endpoint).json()
            if not detail["budget"]["running"]:
                break
        assert detail["phase"] == "review" and detail["revision"] == 1
        assert detail["estimate"] == plan["estimate"]
        assert provider.calls == 3 and client.get("/v1/knowledge/relations").json()["total"] == 0
        assert client.get(root + "/options").json()["papers"][0]["in_graph"] is False
        charged = detail["budget"]["accounted_tokens"]
        assert (
            client.post(
                endpoint + "/sample", json={"feedback": "Prefer explicit method roles"}
            ).status_code
            == 202
        )
        for _ in range(50):
            detail = client.get(endpoint).json()
            if not detail["budget"]["running"]:
                break
        assert detail["revision"] == 2 and detail["budget"]["accounted_tokens"] > charged
        assert detail["estimate"] == plan["estimate"]
        assert client.post(endpoint + "/approve", json={"revision": 1}).status_code == 422
        active.clear()
        assert client.post(endpoint + "/approve", json={"revision": 2}).status_code == 422
        active["p"] = "v"
        draft = construction.get(created.json()["id"])
        summary = draft["sampling_summary"]
        draft["sampling_summary"] = {**summary, "can_approve": False}
        construction.save(created.json()["id"], draft)
        assert client.post(endpoint + "/approve", json={"revision": 2}).status_code == 422
        draft["sampling_summary"] = summary
        construction.save(created.json()["id"], draft)
        calls = provider.calls
        assert client.post(endpoint + "/approve", json={"revision": 2}).status_code == 202
        for _ in range(50):
            detail = client.get(endpoint).json()
            if not detail["budget"]["running"]:
                break
        assert detail["phase"] == "completed" and provider.calls == calls
        assert detail["estimate"] == plan["estimate"]
        assert client.get("/v1/knowledge/relations").json()["total"] == 1
        assert client.get(root + "/options").json()["papers"][0]["in_graph"] is True
        assert (
            client.post(
                endpoint + "/sample", json={"feedback": "change approved rules"}
            ).status_code
            == 422
        )


def test_clear_graph_checks_origin_and_busy_state(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    construction, papers, provider = setup(tmp_path / "sources")
    library = _library(tmp_path)
    monkeypatch.setattr(KnowledgeApplication, "store", lambda _: construction.runner.store)
    app = create_app(settings=library.settings, service=library.application, library=library)
    store = construction.runner.store
    identifier = construction.create(
        construction.plan(
            papers,
            ConstructionOptions(),
        )
    )
    with TestClient(app) as client:
        assert (
            client.delete(
                "/v1/knowledge/graph", headers={"Origin": "https://bad.invalid"}
            ).status_code
            == 403
        )
        store.lease("knowledge-build", identifier, 60)
        assert client.delete("/v1/knowledge/graph").status_code == 409
        assert store.reset_time() == 0
        store.release("knowledge-build", identifier)
        response = client.delete("/v1/knowledge/graph")
        assert response.status_code == 200 and response.json()["cleared"]
        assert store.reset_time() > 0
        assert store.status(identifier)["accounted_tokens"] == 0 and provider.calls == 0
