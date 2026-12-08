"""预览或有界审核当前科研图的实体；默认不调用模型。"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from kg_crag.application.library import ActiveIndex
from kg_crag.knowledge.campaign import GraphCampaign
from kg_crag.knowledge.identity_review import review_entities
from kg_crag.knowledge.models import KnowledgeConfig, stable_id
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.providers.base import LLMGeneration, UsageAwareLLMProvider
from kg_crag.providers.openai_compatible import OpenAICompatibleLLMProvider
from kg_crag.settings import Settings


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--paper-id", action="append", default=[], help="仅审核指定论文涉及的实体，可重复"
    )
    parser.add_argument(
        "--token-limit",
        type=int,
        default=140000,
        metavar="1000..200000",
    )
    args = parser.parse_args()
    if not 1000 <= args.token_limit <= 200000:
        parser.error("--token-limit must be between 1000 and 200000")
    settings = Settings()
    workspace = Path.cwd()
    config = KnowledgeConfig(max_output_tokens=4000)
    store = KnowledgeStore(workspace / config.database)
    active = ActiveIndex.model_validate_json(
        (workspace / settings.library_data_root / "active.json").read_bytes()
    )
    if not args.apply:

        class PreviewProvider:
            async def generate_with_usage(
                self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.0
            ) -> LLMGeneration:
                raise RuntimeError("preview cannot call a model")

        provider: UsageAwareLLMProvider = PreviewProvider()
    else:
        provider = OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            max_output_tokens=config.max_output_tokens,
            structured_output=True,
            purpose="graph_identity",
        )
    runner = GraphCampaign(store, config, provider, workspace=workspace, model=settings.llm_model)
    runner.recipe = stable_id(
        "entity-specificity-v4",
        (workspace / config.prompt_root / "research-graph-identity-v4.txt").read_text(
            encoding="utf-8"
        ),
        settings.llm_model,
    )
    runner.prompt_names["identity"] = "research-graph-identity-v4.txt"
    facts = store.claims(active.current.versions, limit=20000)
    entities = (
        {
            key
            for fact in facts
            if fact.paper_id in args.paper_id
            for key in (fact.subject_id, fact.object_id)
        }
        if args.paper_id
        else None
    )
    result = await review_entities(
        runner,
        facts,
        limit=args.token_limit,
        apply=args.apply,
        entity_ids=entities,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
