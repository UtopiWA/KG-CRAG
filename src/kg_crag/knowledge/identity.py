"""在稳定原始实体之上共享身份投影，保留名称和来源以便核查。"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable

from kg_crag.knowledge.models import EntityMention, PublishedClaim, normalized, stable_id

IDENTITY_VERSION = "research-identities-v1"


def name_key(name: str) -> str:
    return re.sub(r"\s+", "", normalized(name))


def compatible(left: EntityMention, right: EntityMention) -> bool:
    if (
        left.external_id
        and right.external_id
        and normalized(left.external_id) != normalized(right.external_id)
    ):
        return False
    if left.kind != right.kind:
        # 数据集和评测基准可描述同一资源；跨角色只采纳经审核的映射，不自动按名合并。
        return {left.kind, right.kind} == {"Dataset", "Benchmark"} and name_key(
            left.name
        ) == name_key(right.name)
    if left.kind == "Model":
        # 同族不同版本/参数规模不是同一模型；别名不能抹掉数字规格。
        def numbers(value: str) -> list[str]:
            return re.findall(r"\d+(?:\.\d+)?[bmk]?", normalized(value))

        a, b = numbers(left.name), numbers(right.name)
        if a != b:
            return False

        def model_form(name: str) -> str:
            return re.sub(r"[\s-]+", "", normalized(name))

        if model_form(left.name) != model_form(right.name) and not (
            model_form(left.name) in {model_form(alias) for alias in right.aliases}
            or model_form(right.name) in {model_form(alias) for alias in left.aliases}
        ):
            return False
    return True


def review_signature(entity: EntityMention, quotes: Iterable[str]) -> str:
    payload = {
        **entity.model_dump(exclude={"referent"} if entity.referent is None else set()),
        "aliases": sorted(entity.aliases),
    }
    return stable_id("entity-review", payload, sorted(set(quotes)))


class IdentityView:
    def __init__(
        self,
        facts: list[PublishedClaim],
        merges: dict[str, str],
        papers: list[tuple[str, str]],
        reviews: dict[str, dict[str, object]] | None = None,
    ) -> None:
        entities: dict[str, EntityMention] = {}
        quotes: dict[str, list[str]] = defaultdict(list)
        sources: dict[str, set[str]] = defaultdict(set)
        owners: dict[str, set[str]] = defaultdict(set)
        for fact in facts:
            for identifier, entity in (
                (fact.subject_id, fact.candidate.subject),
                (fact.object_id, fact.candidate.object),
            ):
                existing = entities.get(identifier)
                if existing:
                    entity = existing.model_copy(
                        update={
                            "aliases": list(dict.fromkeys([*existing.aliases, *entity.aliases]))
                        }
                    )
                entities[identifier] = entity
                owners[identifier].add(fact.paper_id)
                quotes[identifier].append(fact.candidate.quote)
                sources[identifier].add(
                    stable_id(
                        "review-source",
                        fact.paper_id,
                        fact.processing_version,
                        fact.window_id,
                        fact.chunk_ids,
                    )
                )
        self.entities = entities
        self.quotes = quotes
        self.sources = {key: sorted(value) for key, value in sources.items()}
        self.merges: dict[str, str] = {}
        self.excluded: set[str] = set()
        self.labels: dict[str, str] = {}
        self._mentions: dict[str, EntityMention] = {}
        # 决定必须同时匹配定义和全部活动来源，不能把旧审核套到新上下文。
        for identifier, review in (reviews or {}).items():
            reviewed_entity = entities.get(identifier)
            if (
                not reviewed_entity
                or review.get("sources") != self.sources[identifier]
                or review.get("signature") != review_signature(reviewed_entity, quotes[identifier])
            ):
                continue
            if review.get("identifiable") is False:
                self.excluded.add(identifier)
            elif isinstance(review.get("label"), str):
                self.labels[identifier] = str(review["label"])

        def join(left: str, right: str, *, reviewed: bool = False) -> None:
            if left in self.excluded or right in self.excluded:
                return
            left, right = self.canonical(left), self.canonical(right)
            if left == right or left not in entities or right not in entities:
                return
            if (
                not reviewed
                and entities[left].kind
                in {"Method", "Component", "Experiment", "Result", "Limitation", "Property"}
                and not owners[left] & owners[right]
                and not (
                    entities[left].external_id
                    and entities[left].external_id == entities[right].external_id
                )
            ):
                return
            if compatible(entities[left], entities[right]):
                root, alias = min(left, right), max(left, right)
                self.merges[alias] = root
                owners[root].update(owners[alias])

        for left, right in sorted(merges.items()):
            join(left, right, reviewed=True)
        by_name: dict[tuple[str, str], list[str]] = defaultdict(list)
        for identifier, entity in entities.items():
            if identifier in self.excluded:
                continue
            for name in [entity.name, *entity.aliases]:
                by_name[(entity.kind, name_key(name))].append(identifier)
        for group in by_name.values():
            for identifier in group[1:]:
                join(group[0], identifier)
        # 只有唯一元数据标题支持的同类型Paper简称才能连接，方法身份保持独立。
        for identifier, entity in entities.items():
            if entity.kind != "Paper":
                continue
            matches = [
                title
                for _, title in papers
                if name_key(entity.name) in {name_key(title), name_key(title.split(":", 1)[0])}
                or entity.external_id in {paper_id for paper_id, t in papers if t == title}
            ]
            if len(matches) == 1:
                for other in by_name.get(("Paper", name_key(matches[0])), []):
                    join(identifier, other)
        self.members: dict[str, list[str]] = defaultdict(list)
        for identifier in entities:
            self.members[self.canonical(identifier)].append(identifier)
        self.facts = []
        # 仅改变视图中的名称与身份，不改写持久论断和原始ID。
        for fact in facts:
            if {fact.subject_id, fact.object_id} & self.excluded:
                continue
            left, right = self.canonical(fact.subject_id), self.canonical(fact.object_id)
            if left == right:
                continue
            candidate = fact.candidate.model_copy(
                update={
                    "subject": self.mention(fact.subject_id),
                    "object": self.mention(fact.object_id),
                }
            )
            self.facts.append(fact.model_copy(update={"candidate": candidate}))

    def canonical(self, key: str) -> str:
        while key in self.merges:
            key = self.merges[key]
        return key

    def mention(self, key: str) -> EntityMention:
        canonical = self.canonical(key)
        if canonical in self._mentions:
            return self._mentions[canonical].model_copy(update={"kind": self.entities[key].kind})
        entity = self.entities[canonical]
        aliases = list(
            dict.fromkeys(
                name
                for identifier in self.members[canonical]
                for name in [self.entities[identifier].name, *self.entities[identifier].aliases]
            )
        )
        label = self.labels.get(canonical, entity.name)
        result = entity.model_copy(
            update={"name": label, "aliases": [n for n in aliases if n != label][:12]}
        )
        self._mentions[canonical] = result
        return result.model_copy(update={"kind": self.entities[key].kind})


def identity_view(store: object, facts: list[PublishedClaim]) -> IdentityView:
    from kg_crag.knowledge.store import KnowledgeStore

    if not isinstance(store, KnowledgeStore):
        raise TypeError("knowledge store required")
    with store.connect() as db:
        merges = dict(db.execute("SELECT source,target FROM merges"))
        papers = [(row[0], row[1]) for row in db.execute("SELECT id,title FROM papers")]
        reviews = {
            row[0]: json.loads(row[1])
            for row in db.execute("SELECT entity,payload FROM entity_reviews")
        }
    return IdentityView(facts, merges, papers, reviews)
