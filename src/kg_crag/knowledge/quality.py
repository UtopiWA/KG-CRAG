"""科研语义Schema与通用结构边界，不按论文或泛词名单猜测事实。"""

from __future__ import annotations

from typing import get_args

from pydantic import Field, model_validator

from kg_crag.knowledge.models import Kind, PublishedClaim, Relation
from kg_crag.models.domain import StrictModel

PATTERNS: dict[str, tuple[set[str], set[str]]] = {
    "PROPOSES": ({"Paper"}, {"Method", "Model", "Dataset", "Benchmark", "Component", "Task"}),
    "USES_MODEL": ({"Paper", "Method", "Component", "Experiment", "Benchmark"}, {"Model"}),
    "USES_COMPONENT": (
        {"Paper", "Method", "Model", "Component", "Experiment", "Benchmark"},
        {"Method", "Component"},
    ),
    "EVALUATED_ON": ({"Paper", "Method", "Model", "Experiment"}, {"Dataset", "Benchmark", "Task"}),
    "ADDRESSES_TASK": ({"Paper", "Method", "Model", "Benchmark"}, {"Task"}),
    "REPORTS_RESULT": ({"Paper", "Method", "Model", "Experiment", "Benchmark"}, {"Result"}),
    "HAS_LIMITATION": (
        {"Paper", "Method", "Model", "Component", "Benchmark", "Dataset"},
        {"Limitation"},
    ),
    "HAS_PROPERTY": (
        {"Paper", "Method", "Model", "Component", "Benchmark", "Dataset", "Task"},
        {"Property"},
    ),
    "EXTENDS": ({"Paper", "Method", "Model"}, {"Paper", "Method", "Model"}),
    "COMPARES_WITH": ({"Paper", "Method", "Model", "Experiment"}, {"Paper", "Method", "Model"}),
    "CITES": ({"Paper"}, {"Paper"}),
}


class EntityDefinition(StrictModel):
    kind: Kind
    description: str = Field(min_length=8, max_length=400)


class RelationDefinition(StrictModel):
    relation: Relation
    description: str = Field(min_length=8, max_length=400)
    sources: list[Kind] = Field(min_length=1, max_length=13)
    targets: list[Kind] = Field(min_length=1, max_length=13)


class GraphContract(StrictModel):
    entities: list[EntityDefinition] = Field(min_length=1, max_length=13)
    relations: list[RelationDefinition] = Field(min_length=1, max_length=11)

    @model_validator(mode="after")
    def consistent_patterns(self) -> GraphContract:
        kinds = {e.kind for e in self.entities}
        if len(kinds) != len(self.entities) or len({r.relation for r in self.relations}) != len(
            self.relations
        ):
            raise ValueError("duplicate schema types")
        for relation in self.relations:
            sources, targets = PATTERNS[relation.relation]
            if not set(relation.sources) <= kinds & sources or not set(relation.targets) <= (
                kinds & targets
            ):
                raise ValueError("schema violates scientific relation roles")
        return self

    def accepts(self, claim: PublishedClaim) -> bool:
        candidate = claim.candidate
        return any(
            r.relation == candidate.relation
            and candidate.subject.kind in r.sources
            and candidate.object.kind in r.targets
            for r in self.relations
        )


def vocabulary() -> dict[str, object]:
    return {
        "entities": list(get_args(Kind)),
        "relations": {
            name: {"sources": sorted(source), "targets": sorted(target)}
            for name, (source, target) in PATTERNS.items()
        },
    }


def normalize_contract(payload: dict[str, object]) -> GraphContract:
    """仅收窄模型模式的悬空端点，不补造类型或修正非法语义角色。"""
    entities = payload.get("entities")
    relations = payload.get("relations")
    if not isinstance(entities, list) or not isinstance(relations, list):
        raise ValueError("schema lists required")
    definitions = [EntityDefinition.model_validate(e) for e in entities]
    declared = {e.kind for e in definitions}
    narrowed = []
    for item in relations:
        relation = RelationDefinition.model_validate(item)
        sources, targets = PATTERNS[relation.relation]
        if not set(relation.sources) <= sources or not set(relation.targets) <= targets:
            raise ValueError("schema violates scientific relation roles")
        left = [kind for kind in relation.sources if kind in declared]
        right = [kind for kind in relation.targets if kind in declared]
        if left and right:
            narrowed.append(relation.model_copy(update={"sources": left, "targets": right}))
    return GraphContract(entities=definitions, relations=narrowed)


def preflight_contract(payload: dict[str, object]) -> GraphContract:
    contract = normalize_contract(payload)
    kinds = {e.kind for e in contract.entities}
    if "Paper" not in kinds:
        raise ValueError("schema must retain Paper for source-work attribution")
    for relation in contract.relations:
        sources, targets = PATTERNS[relation.relation]
        if set(relation.sources) != sources & kinds or set(relation.targets) != targets & kinds:
            raise ValueError(
                f"{relation.relation} must cover sources={sorted(sources & kinds)}, "
                f"targets={sorted(targets & kinds)} among declared entity types"
            )
    return contract


class _RelationChoice(StrictModel):
    relation: Relation
    description: str = Field(min_length=8, max_length=400)
    sources: list[Kind] | None = Field(default=None, min_length=1, max_length=13)
    targets: list[Kind] | None = Field(default=None, min_length=1, max_length=13)


class _ContractChoice(StrictModel):
    entities: list[EntityDefinition] = Field(min_length=1, max_length=13)
    relations: list[_RelationChoice] = Field(min_length=1, max_length=11)


def compile_contract(payload: dict[str, object]) -> GraphContract:
    """v4只让模型选类型和定义，静态连接角色由既有词汇表确定。"""
    choice = _ContractChoice.model_validate(payload)
    kinds = [entity.kind for entity in choice.entities]
    if "Paper" not in kinds:
        raise ValueError("schema must retain Paper for source-work attribution")
    if len({r.relation for r in choice.relations}) != len(choice.relations):
        raise ValueError("duplicate schema types")
    relations = []
    for item in choice.relations:
        sources, targets = PATTERNS[item.relation]
        # 兼容模型额外枚举合法角色，但不能把非法角色纠正成合法关系。
        if (item.sources is not None and not set(item.sources) <= sources) or (
            item.targets is not None and not set(item.targets) <= targets
        ):
            raise ValueError("schema violates scientific relation roles")
        left = [kind for kind in kinds if kind in sources]
        right = [kind for kind in kinds if kind in targets]
        if left and right:
            relations.append(
                RelationDefinition(
                    relation=item.relation,
                    description=item.description,
                    sources=left,
                    targets=right,
                )
            )
    return GraphContract(entities=choice.entities, relations=relations)


def reviewed_claims(
    claims: list[PublishedClaim], result: dict[str, object]
) -> list[PublishedClaim]:
    decisions = result.get("decisions", [])
    required = ("supported", "identifiable", "types_correct", "direction_correct")
    groups: dict[str, list[dict[str, object]]] = {}
    if isinstance(decisions, list):
        for item in decisions:
            if isinstance(item, dict) and isinstance(item.get("claim_id"), str):
                groups.setdefault(item["claim_id"], []).append(item)
    accepted = {
        key
        for key, group in groups.items()
        if len(group) == 1 and all(group[0].get(k) is True for k in required)
    }
    return [c.model_copy(update={"verified": True}) for c in claims if c.claim_id in accepted]
