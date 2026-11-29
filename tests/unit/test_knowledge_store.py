"""图谱来源发布与活动账本的离线边界。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kg_crag.knowledge.models import (
    CandidateClaim,
    ClaimResponse,
    EntityMention,
    KnowledgeWindow,
    materialize,
    parse_claim_response,
    window_page,
)
from kg_crag.knowledge.store import KnowledgeStore


def source() -> tuple[KnowledgeWindow, ClaimResponse]:
    text = "Alpha uses GPT-4 on the Example dataset. The reported result applies to the test split."
    window = KnowledgeWindow(
        window_id="w",
        paper_id="paper",
        processing_version="v1",
        title="Alpha",
        section="Methods",
        chunk_ids=["c"],
        chunk_hashes=["h" * 64],
        pages=[1],
        text=text,
    )
    item = CandidateClaim(
        subject=EntityMention(name="Alpha", kind="Method"),
        object=EntityMention(name="GPT-4", kind="Model"),
        relation="USES_MODEL",
        quote="Alpha uses GPT-4 on the Example dataset.",
        qualifiers={"split": "test"},
        confidence=0.95,
    )
    return window, ClaimResponse(claims=[item])


def test_compact_response_expands_to_strict_source_claim() -> None:
    window, response = source()
    item = response.claims[0]
    payload = {
        "entities": [
            {"id": "a", **item.subject.model_dump()},
            {"id": "b", **item.object.model_dump()},
        ],
        "claims": [
            {
                "s": "a",
                "o": "b",
                "r": item.relation,
                "q": item.quote,
                "c": item.qualifiers,
                "p": item.confidence,
            }
        ],
    }
    assert parse_claim_response(payload) == response
    payload["entities"].extend(
        {"id": f"unused{i}", "name": "unused", "kind": "Method"} for i in range(50)
    )
    assert parse_claim_response(payload) == response
    payload["claims"].append({"s": "a", "o": "an undeclared entity", "r": "HAS_LIMITATION"})
    assert parse_claim_response(payload) == response
    assert materialize(
        window, parse_claim_response(payload), model="m", recipe="v", min_confidence=0.75
    )[0]


def test_published_facts_survive_model_change_and_filter_source_versions(tmp_path: Path) -> None:
    window, response = source()
    claims, rejected = materialize(
        window, response, model="extraction-model", recipe="v2", min_confidence=0.75
    )
    assert not rejected
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish(
        "paper", "v1", "Alpha", {"authors": [{"name": "A"}, {"name": "A"}]}, [window], claims
    )
    reopened = KnowledgeStore(store.path)
    assert reopened.claims({"paper": "v1"}) == claims
    assert not reopened.claims({"paper": "v2"})
    assert not reopened.claims({})
    assert reopened.window("w") == window


def test_invalid_support_and_atomic_failure_preserve_old_graph(tmp_path: Path) -> None:
    window, response = source()
    claims, _ = materialize(window, response, model="m", recipe="v2", min_confidence=0.75)
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [window], claims)
    invalid = response.claims[0].model_copy(update={"quote": "this quote was never in the source"})
    assert materialize(
        window, ClaimResponse(claims=[invalid]), model="m", recipe="v2", min_confidence=0.75
    ) == ([], 1)
    with pytest.raises(ValueError):
        store.publish(
            "paper",
            "v1",
            "Alpha",
            {},
            [window],
            [claims[0].model_copy(update={"chunk_ids": ["unrelated"]})],
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.publish("paper", "v1", "Alpha", {}, [window, window], claims)
    assert store.claims({"paper": "v1"}) == claims
    self_relation = response.claims[0].model_copy(update={"object": response.claims[0].subject})
    assert materialize(
        window, ClaimResponse(claims=[self_relation]), model="m", recipe="v2", min_confidence=0.75
    ) == ([], 1)
    invented = response.claims[0].model_copy(
        update={"subject": EntityMention(name="Alpha-RAG", kind="Method", aliases=["Alpha"])}
    )
    assert materialize(
        window, ClaimResponse(claims=[invented]), model="m", recipe="v2", min_confidence=0.75
    ) == ([], 1)
    prefix_only = window.model_copy(
        update={"title": "Alpha-RAG", "text": "Alpha-RAG uses GPT-4-Turbo on the Example dataset."}
    )
    prefix_claim = response.claims[0].model_copy(update={"quote": prefix_only.text})
    assert not materialize(
        prefix_only,
        ClaimResponse(claims=[prefix_claim]),
        model="m",
        recipe="v2",
        min_confidence=0.75,
    )[0]


def test_budget_is_reserved_atomically_and_unknown_usage_is_not_free(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.create_campaign("run", {"papers": ["paper"]}, 1000)

    def reserve() -> bool:
        try:
            store.reserve("run", "w", "extract", 600)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: reserve(), range(2))) == 1
    assert store.status("run")["accounted_tokens"] == 600
    reopened = KnowledgeStore(store.path)
    assert reopened.status("run")["remaining_tokens"] == 400
    with store.connect() as db:
        identifier = db.execute("SELECT id FROM calls").fetchone()[0]
    store.settle(identifier, None, None)
    assert store.status("run")["accounted_tokens"] == 600
    store.settle(identifier, 1, 1)
    assert store.status("run")["accounted_tokens"] == 600
    with pytest.raises(ValueError):
        store.create_campaign("run", {"papers": ["changed"]}, 1000)
    store.stop("run")
    with pytest.raises(ValueError):
        store.reserve("run", "next", "extract", 1)


def test_actual_usage_releases_unused_reservation_and_tasks_resume(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.create_campaign("run", {}, 1000)
    store.add_task("run", "w", "extract", "paper")
    call = store.reserve("run", "w", "extract", 900)
    store.settle(call, 100, 50)
    store.finish_task("run", "w", result={"claims": []})
    assert store.status("run")["accounted_tokens"] == 150
    assert store.task("run", "w")["status"] == "done"
    assert store.status("run")["tasks"] == {"done": 1}
    with pytest.raises(ValueError):
        store.create_campaign("too-large", {}, 2_000_001)


def test_revision_preserves_budget_producer_and_requires_idle_campaign(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    original = {"model": "m", "recipe": "old", "papers": [{"paper_id": "p", "windows": 26}]}
    revised = {"model": "m", "recipe": "new", "papers": [{"paper_id": "p", "windows": 18}]}
    store.create_campaign("run", original, 1000)
    store.add_task("run", "w", "extract", "p")
    call = store.reserve("run", "w", "extract", 500)
    store.settle(call, 100, 50)
    store.finish_task("run", "w", result={"claims": []})
    store.lease("run", "worker", 60)
    with pytest.raises(ValueError, match="running"):
        store.revise_campaign("run", revised, "pilot calibration")
    with pytest.raises(ValueError, match="already running"):
        store.lease("run", "other", 60)
    store.release("run", "worker")
    store.revise_campaign("run", revised, "pilot calibration")
    assert store.status("run")["accounted_tokens"] == 150
    assert store.producer("run", "w") == ("m", "old")
    store.record_producer("run", "w", "m", "new")
    assert store.producer("run", "w") == ("m", "old")
    store.create_campaign("run", revised, 1000)


def test_alias_merges_compress_existing_cycles_and_keep_direction_stable(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    with store.connect() as db:
        db.executemany("INSERT INTO merges VALUES(?,?,?)", [("a", "b", "old"), ("b", "a", "old")])
    store.merge_entities("b", "c", "same definition")
    store.merge_entities("c", "b", "same definition")
    with store.connect() as db:
        assert dict(db.execute("SELECT source,target FROM merges")) == {"b": "a", "c": "a"}


def test_support_page_tracks_the_chunk_containing_quote() -> None:
    window, _ = source()
    first = "First page."
    second = "The supporting result appears on another page."
    window = window.model_copy(
        update={
            "text": first + "\n\n" + second,
            "pages": [1, 2],
            "chunk_pages": [1, 2],
            "chunk_ends": [len(first), len(first + " " + second)],
        }
    )
    assert window_page(window, second) == 2


def test_null_author_identifiers_do_not_merge_different_people(tmp_path: Path) -> None:
    from kg_crag.models import Author

    assert Author(name="Alice", author_id="None").author_id is None
    window, response = source()
    claims, _ = materialize(window, response, model="m", recipe="r", min_confidence=0.75)
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish(
        "paper",
        "v1",
        "Alpha",
        {"authors": [{"name": "Alice", "author_id": "None"}, {"name": "Bob", "author_id": "None"}]},
        [window],
        claims,
    )
    with store.connect() as db:
        assert (
            db.execute(
                "SELECT COUNT(DISTINCT target) FROM metadata_edges WHERE relation='AUTHORED_BY'"
            ).fetchone()[0]
            == 2
        )
