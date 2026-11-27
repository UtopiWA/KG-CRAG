"""会话单任务、时间、查询来源和在线要点抽取的离线回归。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kg_crag.application.conversation_store import ConversationStore
from kg_crag.application.services import ApplicationServiceError
from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.config import FacetRulesConfig
from kg_crag.correction.requirements import LLMRequirementProvider, generate_requirements
from kg_crag.models import BudgetLedger, Evidence, EvidenceSourceType
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig
from kg_crag.settings import Settings


def test_single_running_turn_is_atomic_across_conversations(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path / "history.sqlite3", Settings(_env_file=None))
    owners = [store.create().conversation_id for _ in range(2)]

    def begin(owner: str) -> str | None:
        try:
            return store.begin(owner, "question")[0]
        except ApplicationServiceError as error:
            assert error.status_code == 409 and error.retryable
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        turns = list(workers.map(begin, owners))
    assert sum(turn is not None for turn in turns) == 1
    assert sum(item.running for item in store.list_conversations().items) == 1
    for owner in owners:
        for turn in store.detail(owner).turns:
            assert turn.started_at and turn.started_at.tzinfo
            store.finish(turn.turn_id, "cancelled")
    assert not any(item.running for item in store.list_conversations().items)
    assert store.begin(owners[1], "after cancellation")[0]


def test_expired_running_turn_does_not_block_another_conversation(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    store = ConversationStore(path, Settings(_env_file=None))
    first, second = store.create().conversation_id, store.create().conversation_id
    turn, _, _ = store.begin(first, "old request")
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE conversation_turns SET started_at = ? WHERE turn_id = ?",
            ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), turn),
        )
    store.begin(second, "new request")
    assert store.detail(first).turns[0].status == "cancelled"


def test_invalid_legacy_question_time_does_not_break_history(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    store = ConversationStore(path, Settings(_env_file=None))
    owner = store.create().conversation_id
    turn, _, _ = store.begin(owner, "old question")
    store.finish(turn, "cancelled")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE conversation_turns SET started_at = '' WHERE turn_id = ?", (turn,))
    assert store.detail(owner).turns[0].started_at is None


def candidate(spans: list[str]) -> str:
    return json.dumps(
        {
            "candidates": [
                {
                    "kind": "content",
                    "description": "CAMEL 协作\uff08角色扮演、任务分解\uff09",
                    "required": True,
                    "expected_evidence_types": ["chunk"],
                    "condition": {"kind": "terms", "terms": ["CAMEL", "collaboration"]},
                    "confidence": 0.9,
                    "question_spans": spans,
                }
            ]
        },
        ensure_ascii=False,
    )


async def test_online_facets_are_constructed_from_question_spans() -> None:
    question = "CAMEL 和 MetaGPT 如何组织多智能体协作\uff1f"
    provider = LLMRequirementProvider(
        MockLLMProvider(candidate(["CAMEL", "如何组织多智能体协作"])), revision="test"
    )
    response = await provider.propose(question, system_prompt="extract")
    assert response.batch.candidates[0].description == "CAMEL 如何组织多智能体协作"
    assert "角色扮演" not in response.batch.candidates[0].description


async def test_invented_question_spans_fall_back_to_neutral_original_question() -> None:
    question = "比较 CAMEL 与 MetaGPT 如何组织协作"
    provider = LLMRequirementProvider(MockLLMProvider(candidate(["SOP"])), revision="test")
    facets, _, source = await generate_requirements(
        "q", question, FacetRulesConfig(allow_llm=True, always_llm=True), provider=provider
    )
    assert source == "rule_fallback"
    assert [f.description for f in facets] == [question]


@pytest.mark.parametrize(
    "query",
    [
        "MetaGPT collaboration (SOP, role allocation)",
        "CAMEL 协作\uff08角色扮演、任务分解\uff09",
        "CAMEL performance GPT-4 99%",
    ],
)
async def test_ungrounded_query_details_use_original_question(query: str) -> None:
    question = "CAMEL 和 MetaGPT 如何组织多智能体协作\uff1f"
    llm = MockLLMProvider(json.dumps({"dense": query, "sparse": query, "web": query}))
    queries, _ = await QueryPlanner(llm, QueryPlanningConfig(), "neutral").plan(
        question, BudgetManager(BudgetLedger())
    )
    assert queries.dense == queries.sparse == queries.web == question


async def test_supplementary_query_can_use_terms_from_actual_evidence() -> None:
    raw = {"dense": "MetaGPT SOP collaboration", "sparse": "MetaGPT SOP", "web": "MetaGPT SOP"}
    llm = MockLLMProvider(json.dumps(raw))
    queries, _ = await QueryPlanner(llm, QueryPlanningConfig(), "neutral").plan(
        "How does MetaGPT collaborate?",
        BudgetManager(BudgetLedger()),
        evidence=[
            Evidence(
                evidence_id="e",
                source_id="c",
                source_type=EvidenceSourceType.CHUNK,
                content="MetaGPT encodes SOP to coordinate work.",
            )
        ],
        gap_reasons=["Need the coordination explanation"],
        previous=["MetaGPT collaboration"],
    )
    assert queries.sparse == "MetaGPT SOP"
    assert json.loads(llm.calls[0]["prompt"])["feedback"]["gap_reasons"]
