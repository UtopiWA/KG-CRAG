"""对既有实体进行有界语义审核，不重写来源论断。"""

from __future__ import annotations

import json

from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.identity import identity_view, name_key, review_signature
from kg_crag.knowledge.models import PublishedClaim, stable_id, visible_name
from kg_crag.retrieval.context_windows import query_windows


async def review_entities(
    runner: GraphCampaign,
    facts: list[PublishedClaim],
    *,
    limit: int,
    apply: bool,
    entity_ids: set[str] | None = None,
) -> dict[str, object]:
    view = identity_view(runner.store, facts)
    with runner.store.connect() as db:
        previous = {
            row[0]: json.loads(row[1])
            for row in db.execute("SELECT entity,payload FROM entity_reviews")
        }
    entries = []
    for identifier, entity in sorted(view.entities.items()):
        if entity_ids is not None and identifier not in entity_ids:
            continue
        prior = previous.get(identifier, {})
        if (
            prior.get("recipe") == runner.recipe
            and prior.get("signature") == review_signature(entity, view.quotes[identifier])
            and prior.get("sources") == view.sources[identifier]
        ):
            continue
        contexts = []
        related = [f for f in facts if identifier in {f.subject_id, f.object_id}]
        for fact in related[:2]:
            window = runner.store.window(fact.window_id)
            if window:
                contexts.append(
                    window.title
                    + "\n"
                    + query_windows(window.text, entity.name, 420, anchor=entity.name)
                )
        entries.append(
            {
                "id": identifier,
                "entity": entity.model_dump(mode="json"),
                "signature": review_signature(entity, view.quotes[identifier]),
                "sources": view.sources[identifier],
                "quotes": [
                    query_windows(text, entity.name, 300)
                    for text in list(dict.fromkeys(view.quotes[identifier]))[:1]
                ],
                "context": list(dict.fromkeys(contexts)),
            }
        )
    manifest = {
        "kind": "entity-quality-v1",
        "entries": [(e["id"], e["signature"], e["sources"]) for e in entries],
        "recipe": runner.recipe,
    }
    campaign = stable_id("entity-quality", manifest)
    summary: dict[str, object] = {
        "campaign": campaign,
        "entities": len(entries),
        "batches": (len(entries) + 19) // 20,
    }
    if not apply:
        return summary
    runner.store.create_campaign(campaign, manifest, limit)
    runner.owner = campaign
    runner.store.lease("knowledge-build", campaign, runner.config.timeout_seconds * 3 + 30)
    excluded = shortened = reviewed = resource_merges = 0
    paused = ""
    try:
        for offset in range(0, len(entries), 20):
            batch = entries[offset : offset + 20]
            short = {f"e{i}": entry for i, entry in enumerate(batch)}
            payload = {
                "entities": [
                    {
                        "id": key,
                        "entity": entry["entity"],
                        "quotes": entry["quotes"],
                        "context": entry["context"],
                    }
                    for key, entry in short.items()
                ]
            }
            result = await runner.request(
                campaign, stable_id("entity-batch", offset, batch), "identity", "", payload
            )
            decisions = result.get("decisions", [])
            if not isinstance(decisions, list):
                raise ValueError("invalid entity quality response")
            counts: dict[str, int] = {}
            for decision in decisions:
                if isinstance(decision, dict):
                    key = str(decision.get("id", ""))
                    counts[key] = counts.get(key, 0) + 1
            accepted = []
            for decision in decisions:
                if not isinstance(decision, dict):
                    continue
                entry = short.get(str(decision.get("id", "")))
                label = decision.get("label")
                identifiable = decision.get("identifiable")
                if (
                    not entry
                    or counts[str(decision["id"])] != 1
                    or not isinstance(identifiable, bool)
                ):
                    continue
                entity = view.entities[str(entry["id"])]
                referent = decision.get("referent")
                if (
                    isinstance(referent, str)
                    and referent in {"concept", "unspecified"}
                    and entity.kind
                    in {
                        "Model",
                        "Method",
                        "Benchmark",
                        "Dataset",
                    }
                ):
                    identifiable = False
                text = " ".join(
                    [
                        entity.name,
                        *entity.aliases,
                        *view.quotes[str(entry["id"])],
                        *entry["context"],
                    ]
                )
                if identifiable and (
                    not isinstance(label, str)
                    or not 1 <= len(label) <= 300
                    or not visible_name(label, text)
                ):
                    label = entity.name
                accepted.append(
                    (
                        entry["id"],
                        json.dumps(
                            {
                                "signature": entry["signature"],
                                "sources": entry["sources"],
                                "identifiable": identifiable,
                                "referent": referent,
                                "label": label if identifiable else entity.name,
                                "basis": str(decision.get("reason", ""))[:500],
                                "campaign": campaign,
                                "recipe": runner.recipe,
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
                reviewed += 1
                excluded += not identifiable
                shortened += identifiable and label != entity.name
            with runner.store.connect() as db:
                db.executemany("INSERT OR REPLACE INTO entity_reviews VALUES(?,?)", accepted)
                db.execute("UPDATE graph_metadata SET value=value+1 WHERE key='revision'")
        resource_merges = await review_resource_aliases(runner, facts, campaign)
    except CampaignPaused as error:
        paused = str(error)
    finally:
        with runner.store.connect() as db:
            db.execute("DELETE FROM leases WHERE owner=?", (campaign,))
    return {
        **summary,
        "reviewed": reviewed,
        "excluded": excluded,
        "relabeled": shortened,
        "resource_merges": resource_merges,
        "state": "paused" if paused else "completed",
        "reason": paused,
        "usage": runner.store.status(campaign),
    }


async def review_resource_aliases(
    runner: GraphCampaign, facts: list[PublishedClaim], campaign: str
) -> int:
    """同名Dataset/Benchmark需要原文语义确认，不把角色差异直接认定为两个资源。"""
    view = identity_view(runner.store, facts)
    pairs = []
    for left, a in view.entities.items():
        if a.kind != "Dataset" or left in view.excluded:
            continue
        for right, b in view.entities.items():
            if (
                b.kind != "Benchmark"
                or right in view.excluded
                or name_key(a.name) != name_key(b.name)
                or view.canonical(left) == view.canonical(right)
            ):
                continue
            pairs.append(
                {
                    "source": left,
                    "target": right,
                    "left": a.model_dump(),
                    "right": b.model_dump(),
                    "source_quotes": view.quotes[left][:2],
                    "target_quotes": view.quotes[right][:2],
                }
            )
    runner.prompt_names["resolve"] = "research-graph-resolve-v2.txt"
    merged = 0
    for offset in range(0, len(pairs), 10):
        batch = pairs[offset : offset + 10]
        key = stable_id("resource-aliases-v1", batch)
        result = await runner.request(campaign, key, "resolve", "", {"pairs": batch})
        allowed = {(p["source"], p["target"]) for p in batch}
        for row in result.get("merges", []):
            if (
                isinstance(row, dict)
                and row.get("same") is True
                and (row.get("source"), row.get("target")) in allowed
            ):
                runner.store.merge_entities(
                    row["source"],
                    row["target"],
                    str(row.get("basis", "")),
                    campaign=campaign,
                    task=key,
                )
                merged += 1
    return merged
