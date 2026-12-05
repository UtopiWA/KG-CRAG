"""用户图谱HTTP契约使用临时来源与离线模型。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from tests.integration.test_pdf_library_workflow import _library
from tests.unit.test_knowledge_campaign import prepare
from tests.unit.test_knowledge_store import source

from kg_crag.api.app import create_app
from kg_crag.knowledge.application import KnowledgeApplication
from kg_crag.knowledge.builds import BuildConfig, BuildRequest, UserGraphBuilder
from kg_crag.knowledge.models import materialize


def test_relation_pagination_and_neighborhood_share_filters(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    service = KnowledgeApplication(library)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {"paper": "v1"})
    window, response = source()
    response = response.model_copy(
        update={
            "claims": [
                response.claims[0].model_copy(update={"qualifiers": {"trial": str(i)}})
                for i in range(23)
            ]
        }
    )
    claims, _ = materialize(window, response, model="m", recipe="v", min_confidence=0.75)
    service.store().publish("paper", "v1", "Alpha", {}, [window], claims)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        first = client.get("/v1/knowledge/relations?limit=10").json()
        last = client.get("/v1/knowledge/relations?limit=10&offset=20").json()
        assert first["total"] == last["total"] == 23
        assert len(first["relations"]) == 10 and len(last["relations"]) == 3
        assert not {r["claim_id"] for r in first["relations"]} & {
            r["claim_id"] for r in last["relations"]
        }
        assert client.get("/v1/knowledge/relations?relation=HAS_LIMITATION").json()["total"] == 0
        graph = client.get("/v1/knowledge/neighborhood?q=Alpha").json()
        revision = client.get("/v1/knowledge/overview").json()["revision"]
        assert len(graph["nodes"]) == 2 and len(graph["relations"]) == 23
        node = graph["nodes"][0]["id"]
        assert client.get("/v1/knowledge/neighborhood", params={"node_id": node}).json()[
            "relations"
        ]
        assert client.get("/v1/knowledge/neighborhood?node_id=missing").json()["nodes"] == []
        monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {})
        assert client.get("/v1/knowledge/neighborhood").json()["nodes"] == []
        assert client.get("/v1/knowledge/overview").json()["revision"] != revision


@pytest.mark.parametrize("configured", [False, True])
def test_preview_create_reports_and_no_work_need_no_network(
    tmp_path: Path, monkeypatch: MonkeyPatch, configured: bool
) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path / "sources")
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    library = _library(tmp_path)
    monkeypatch.setattr(KnowledgeApplication, "builder", lambda _: builder)
    monkeypatch.setattr(KnowledgeApplication, "sources", lambda _, versions=None: papers)
    monkeypatch.setattr(KnowledgeApplication, "store", lambda _: runner.store)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {"p": "v"})
    if configured:
        monkeypatch.setattr(KnowledgeApplication, "_model_ready", lambda _: None)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        request = {"depth": "standard", "budget_tokens": 500000}
        assert (
            client.post(
                "/v1/knowledge/builds/preview",
                json=request,
                headers={"Origin": "https://external.invalid"},
            ).status_code
            == 403
        )
        plan = client.post("/v1/knowledge/builds/preview", json=request)
        assert plan.status_code == 200 and plan.json()["new_windows"] == 1 and provider.calls == 0
        assert "manifest" not in plan.json() and str(tmp_path) not in str(plan.json())
        assert (
            client.post("/v1/knowledge/builds", json={**request, "preview_id": "old"}).status_code
            == 409
        )
        response = client.post(
            "/v1/knowledge/builds", json={**request, "preview_id": plan.json()["preview_id"]}
        )
        if not configured:
            assert response.status_code == 503 and provider.calls == 0
            return
        assert response.status_code == 202
        identifier = response.json()["id"]
        for _ in range(30):
            detail = client.get("/v1/knowledge/builds/" + identifier).json()
            if detail["state"] == "completed":
                break
        assert detail["state"] == "completed" and provider.calls == 1
        assert client.get("/v1/knowledge/builds").json()["total"] == 1
        assert client.get("/v1/knowledge/builds/missing").status_code == 404
        assert client.get("/v1/knowledge/overview").status_code == 200
        plan = client.post("/v1/knowledge/builds/preview", json=request).json()
        result = client.post(
            "/v1/knowledge/builds", json={**request, "preview_id": plan["preview_id"]}
        )
        assert result.json()["no_work"] and provider.calls == 1
        endpoint = "/v1/knowledge/builds/" + identifier
        assert (
            client.delete(endpoint, headers={"Origin": "https://external.invalid"}).status_code
            == 403
        )
        runner.store.lease("knowledge-build", identifier, 60)
        assert client.delete(endpoint).status_code == 409
        assert client.get(endpoint).status_code == 200
        runner.store.release("knowledge-build", identifier)
        claims = runner.store.claims({"p": "v"})
        assert client.delete(endpoint).status_code == 204
        assert client.get(endpoint).status_code == 404
        assert client.delete(endpoint).status_code == 404
        assert client.post(endpoint + "/resume").status_code == 404
        assert client.get("/v1/knowledge/builds").json()["total"] == 0
        assert client.get("/v1/knowledge/builds?offset=10010").status_code == 200
        assert runner.store.claims({"p": "v"}) == claims
        assert builder.plan(papers, BuildRequest())["new_windows"] == 0
        assert provider.calls == 1


def test_resume_cannot_recreate_a_concurrently_deleted_report(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path / "sources")
    builder = UserGraphBuilder(runner, BuildConfig())
    identifier = builder.create(builder.plan(papers, BuildRequest()))
    library = _library(tmp_path)
    monkeypatch.setattr(KnowledgeApplication, "builder", lambda _: builder)
    monkeypatch.setattr(KnowledgeApplication, "sources", lambda _, versions=None: papers)
    monkeypatch.setattr(KnowledgeApplication, "store", lambda _: runner.store)
    monkeypatch.setattr(KnowledgeApplication, "versions", lambda _: {"p": "v"})
    monkeypatch.setattr(KnowledgeApplication, "_model_ready", lambda _: None)
    original = runner.store.lease

    def delete_then_lease(campaign: str, owner: str, seconds: float) -> None:
        builder.repo.delete(identifier)
        original(campaign, owner, seconds)

    monkeypatch.setattr(runner.store, "lease", delete_then_lease)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        assert client.post(f"/v1/knowledge/builds/{identifier}/resume").status_code == 404
        assert client.get("/v1/knowledge/builds").json()["total"] == 0
        with runner.store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0
    assert provider.calls == 0
