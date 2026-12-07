"""规则枚举不让模型做集合运算，事实质量与旧配方边界保持不变。"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_graph_construction import CONTRACT, ReviewedProvider, setup

from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.quality import PATTERNS, compile_contract, vocabulary
from kg_crag.providers.base import LLMGeneration


def choice() -> dict[str, Any]:
    return {
        "entities": [
            {"kind": kind, "description": "Source-defined scientific entity or research work"}
            for kind in ["Paper", "Method", "Model", "Component"]
        ],
        "relations": [
            {"relation": "USES_COMPONENT", "description": "Work explicitly uses a component"}
        ],
    }


def test_derived_roles_keep_model_choices_without_creating_entities_or_relations() -> None:
    raw = choice()
    compact = compile_contract(raw)
    raw["relations"][0].update(sources=["Method", "Model", "Paper"], targets=["Component"])
    narrow = compile_contract(raw)
    assert compact == narrow
    assert [e.model_dump() for e in compact.entities] == raw["entities"]
    relation = compact.relations[0]
    assert relation.sources == ["Paper", "Method", "Model", "Component"]
    assert relation.targets == ["Method", "Component"]
    assert relation.description == raw["relations"][0]["description"]
    assert len(compact.relations) == 1 and "sources" not in choice()["relations"][0]


def test_all_supported_relations_have_exact_static_roles() -> None:
    raw = choice()
    raw["entities"] = [
        {"kind": kind, "description": "Source-defined scientific entity or research work"}
        for kind in vocabulary()["entities"]
    ]
    raw["relations"] = [
        {"relation": relation, "description": "Source-grounded scientific relationship"}
        for relation in PATTERNS
    ]
    contract = compile_contract(raw)
    assert len(contract.relations) == len(PATTERNS)
    for relation in contract.relations:
        expected = PATTERNS[relation.relation]
        assert (set(relation.sources), set(relation.targets)) == expected


def test_dangling_relation_cannot_create_missing_entity_kind() -> None:
    raw = choice()
    raw["relations"].append(
        {"relation": "HAS_PROPERTY", "description": "Source-grounded property of the method"}
    )
    contract = compile_contract(raw)
    assert [r.relation for r in contract.relations] == ["USES_COMPONENT"]
    assert "Property" not in {e.kind for e in contract.entities}


@pytest.mark.parametrize(
    "change",
    [
        {"sources": ["Dataset"]},
        {"targets": ["Model"]},
        {"sources": []},
        {"relation": "INVENTED_RELATION"},
    ],
)
def test_illegal_roles_and_labels_are_not_repaired(change: dict[str, Any]) -> None:
    raw = choice()
    raw["relations"][0].update(change)
    with pytest.raises(ValueError):
        compile_contract(raw)


@pytest.mark.parametrize("case", ["no_paper", "duplicate_kind", "duplicate_relation", "empty"])
def test_incomplete_contract_still_fails(case: str) -> None:
    raw = choice()
    if case == "no_paper":
        raw["entities"] = raw["entities"][1:]
    elif case == "duplicate_kind":
        raw["entities"].append(raw["entities"][0])
    elif case == "duplicate_relation":
        raw["relations"].append(raw["relations"][0])
    else:
        raw["relations"] = [{"relation": "HAS_PROPERTY", "description": "Property of a work"}]
    with pytest.raises(ValueError):
        compile_contract(raw)


async def test_paid_narrow_role_response_recovers_without_new_call(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    store, raw = construction.runner.store, choice()
    raw["relations"][0].update(sources=["Method"], targets=["Component"])
    store.add_task(identifier, "schema-paid", "schema", "")
    call = store.reserve(identifier, "schema-paid", "schema", 2000)
    store.settle(call, 100, 50)
    store.finish_task(
        identifier, "schema-paid", result={"response": json.dumps(raw)}, error="missing roles"
    )
    result = await construction.runner.request(identifier, "schema-paid", "schema", "", {})
    assert "Component" in result["relations"][0]["sources"]
    assert provider.calls == 0 and store.status(identifier)["settled_tokens"] == 150
    construction.runner.prompt_names["schema"] = "research-graph-schema-v3.txt"
    with pytest.raises(ValueError, match="must cover"):
        construction.runner._parse_response("schema", json.dumps(raw))


async def test_five_paper_sample_with_compact_rules_reaches_review(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)

    class CompactProvider(ReviewedProvider):
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            if "Propose a compact" in prompt:
                self.calls += 1
                contract = json.loads(json.dumps(CONTRACT))
                for relation in contract["relations"]:
                    del relation["sources"], relation["targets"]
                return LLMGeneration(
                    content=json.dumps(contract), input_tokens=200, output_tokens=100
                )
            return await super().generate_with_usage(
                prompt, system_prompt=system_prompt, temperature=temperature
            )

    provider = CompactProvider()
    construction.runner.provider = provider
    construction.builder.config.sample_windows = 6
    base = papers[0]
    selected = [
        replace(
            base,
            paper_id=f"p{number}",
            paper=base.paper.model_copy(update={"paper_id": f"p{number}"}) if base.paper else None,
            chunks=tuple(
                c.model_copy(update={"paper_id": f"p{number}", "chunk_id": f"c{number}"})
                for c in base.chunks
            ),
        )
        for number in range(5)
    ]
    versions = {p.paper_id: p.processing_version for p in selected}
    identifier = construction.create(construction.plan(selected, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, selected, lambda: versions, sample=True)
    detail = construction.detail(identifier)
    assert detail["phase"] == "review" and detail["can_approve"]
    assert detail["sampling_summary"]["successful_papers"] == 5
    assert len(detail["samples"]) == 5 and provider.calls == 11
    assert construction.runner.store.status(identifier)["settled_tokens"] == 3300
    assert not construction.runner.store.claims(versions)
