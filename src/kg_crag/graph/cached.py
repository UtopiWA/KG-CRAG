"""按当前来源校验抽取缓存，组合可供实时查询的版本化图。"""

import hashlib
from pathlib import Path

from kg_crag.graph.config import GraphConfig
from kg_crag.graph.extraction import (
    ExtractionCache,
    extraction_cache_key,
    select_representative_chunks,
    validate_and_materialize,
)
from kg_crag.graph.metadata import MetadataGraphPlan, plan_metadata_graph
from kg_crag.graph.normalization import normalize_entities
from kg_crag.graph.schema import fact_id
from kg_crag.indexing.processed import ProcessedPaper


def load_cached_graph(
    papers: list[ProcessedPaper],
    config: GraphConfig,
    *,
    workspace_root: Path,
    model: str,
) -> MetadataGraphPlan:
    base = plan_metadata_graph(papers, config, model=model)
    cache = ExtractionCache(workspace_root / config.paths.cache_root)
    bundles = []
    for paper, bundle in zip(papers, base.bundles, strict=True):
        entities = {e.entity_id: e for e in bundle.entities}
        facts = {f.fact_id: f for f in bundle.facts}
        for chunk in select_representative_chunks(paper.chunks, config):
            cached = cache.load(extraction_cache_key(chunk, base.identity, config, model=model))
            if cached is None:
                continue
            response, extracted_at = cached
            try:
                nodes, relations = validate_and_materialize(
                    response,
                    chunk=chunk,
                    identity=base.identity,
                    created_at=extracted_at,
                )
            except ValueError:
                continue
            for entity in nodes:
                entities.setdefault(entity.entity_id, entity)
            facts.update({f.fact_id: f for f in relations})
        bundles.append(
            bundle.model_copy(
                update={
                    "entities": sorted(entities.values(), key=lambda e: e.entity_id),
                    "facts": sorted(facts.values(), key=lambda f: f.fact_id),
                }
            )
        )
    # 只有可跨论文复用的命名资源自动合并，方法与结果保留论文归属。
    all_entities = {e.entity_id: e for b in bundles for e in b.entities}
    resources = [
        e
        for e in all_entities.values()
        if e.node_type.value in {"Model", "Dataset", "Task", "Metric"}
    ]
    confidences: dict[str, float] = {}
    for bundle in bundles:
        for fact in bundle.facts:
            for entity_id in (fact.source_entity_id, fact.target_entity_id):
                confidences[entity_id] = min(
                    confidences.get(entity_id, 1.0),
                    fact.provenance.confidence,
                )
    mapping, _ = normalize_entities(
        resources,
        auto_merge_min_confidence=config.normalization.auto_merge_min_confidence,
        review_threshold=config.normalization.review_similarity_threshold,
        confidences=confidences,
    )
    merged = []
    for bundle in bundles:
        rewritten_facts = []
        for original in bundle.facts:
            source = mapping.get(original.source_entity_id, original.source_entity_id)
            target = mapping.get(original.target_entity_id, original.target_entity_id)
            rewritten_facts.append(
                original.model_copy(
                    update={
                        "source_entity_id": source,
                        "target_entity_id": target,
                        "fact_id": fact_id(
                            original.graph_schema_version,
                            original.relation,
                            source,
                            target,
                            original.provenance,
                        ),
                    }
                )
            )
        ids = {mapping.get(e.entity_id, e.entity_id) for e in bundle.entities}
        merged.append(
            bundle.model_copy(
                update={
                    "entities": [all_entities[i] for i in sorted(ids)],
                    "facts": sorted(rewritten_facts, key=lambda f: f.fact_id),
                }
            )
        )
    bundles = merged
    digest = hashlib.sha256(
        (
            base.identity.graph_version
            + "|".join(f.fact_id for bundle in bundles for f in bundle.facts)
        ).encode()
    ).hexdigest()
    identity = base.identity.model_copy(update={"graph_version": digest})
    return MetadataGraphPlan(
        identity, tuple(b.model_copy(update={"identity": identity}) for b in bundles)
    )
