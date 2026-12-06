"""数量不是结果身份，原始数值和带数字的科学标识仍可保留。"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_knowledge_store import source

from kg_crag.knowledge.builds import BuildRepository
from kg_crag.knowledge.models import (
    ClaimResponse,
    EntityMention,
    Kind,
    entity_has_identity,
    materialize,
)
from kg_crag.knowledge.store import KnowledgeStore


@pytest.mark.parametrize(
    "name",
    [
        "85.5%",
        "85 . 9 %",
        "33 . 4",
        "10 ms",
        "4 GiB",
        "85%\u201390%",
        "3/5",
        "\u22120.1",
        "1.2e-3",
        "2.5\u00d710^3 tokens",
        "2",
        "0.5 ± 0.1",
        "87.7% and 85.9%",
        "(85.5%)",
        "[0.1,0.2]",
        "85.5%.",
    ],
)
def test_quantity_alone_cannot_identify_a_statement(name: str) -> None:
    for kind in ("Result", "Property", "Limitation"):
        assert not entity_has_identity(EntityMention(name=name, kind=kind))


@pytest.mark.parametrize(
    "kind,name",
    [
        ("Model", "GPT-4"),
        ("Dataset", "MATH-500"),
        ("Method", "R1"),
        ("Metric", "Pass@1"),
        ("Task", "24"),
        ("Model", "Qwen2.5-3B"),
        ("Result", "85.5% accuracy"),
        ("Result", "accuracy of 85.5% on Example"),
        ("Property", "uses 10 ms per query"),
        ("Limitation", "fails on long contexts"),
    ],
)
def test_contextual_results_and_numeric_identifiers_remain_valid(kind: Kind, name: str) -> None:
    assert entity_has_identity(EntityMention(name=name, kind=kind))


@pytest.mark.parametrize("kind", ["Model", "Metric", "Dataset"])
def test_measurements_cannot_be_rescued_by_misclassifying_their_type(kind: Kind) -> None:
    assert not entity_has_identity(EntityMention(name="85.5%", kind=kind))
    assert not entity_has_identity(EntityMention(name="10 ms", kind=kind))
    assert not entity_has_identity(EntityMention(name="---", kind=kind))


def test_measurement_guard_applies_to_materialization_cache_and_publication(tmp_path: Path) -> None:
    window, response = source()
    original = response.claims[0]
    sentence = "Alpha achieves 85.5% accuracy on the Example dataset."
    window = window.model_copy(update={"text": window.text + " " + sentence})
    valid = original.model_copy(
        update={
            "relation": "REPORTS_RESULT",
            "object": EntityMention(name="85.5% accuracy", kind="Result"),
            "quote": sentence,
            "qualifiers": {"value": "85.5", "metric": "accuracy", "dataset": "Example"},
        }
    )
    invalid = valid.model_copy(update={"object": EntityMention(name="85.5%", kind="Result")})
    assert materialize(
        window, ClaimResponse(claims=[invalid]), model="m", recipe="new", min_confidence=0.75
    ) == ([], 1)
    claims, _ = materialize(
        window, ClaimResponse(claims=[valid]), model="m", recipe="new", min_confidence=0.75
    )
    assert claims[0].candidate.qualifiers["value"] == "85.5"
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [window], claims)
    legacy = claims[0].model_copy(
        update={"claim_id": "old-score", "object_id": "score", "candidate": invalid}
    )
    with pytest.raises(ValueError, match="measurement"):
        store.publish("paper", "v1", "Alpha", {}, [window], [legacy])
    assert store.claims({"paper": "v1"}) == claims
    repo = BuildRepository(store)
    repo.cache(window, "old", [legacy], ["REPORTS_RESULT"])
    assert repo.unit(window, "old") is None
    # 模拟旧版已经通过复核并落库的结果，读取不重写审计或原始付费结果。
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
    assert store.claims({"paper": "v1"}) == claims
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 2


def test_republication_replaces_prior_windows_and_recipe_without_appending(tmp_path: Path) -> None:
    window, response = source()
    old, _ = materialize(window, response, model="m", recipe="old", min_confidence=0.75)
    next_window = window.model_copy(update={"window_id": "next", "chunk_ids": ["next-chunk"]})
    new, _ = materialize(next_window, response, model="m", recipe="new", min_confidence=0.75)
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [window], old)
    store.publish("paper", "v1", "Alpha", {}, [next_window], new)
    store.publish("paper", "v1", "Alpha", {}, [next_window], new)
    assert store.claims({"paper": "v1"}) == new and store.window("w") is None
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM windows").fetchone()[0] == 1
