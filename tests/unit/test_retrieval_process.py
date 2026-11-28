"""核对真正调用的渠道、长查询与旧记录边界。"""

from pathlib import Path

from kg_crag.correction.executor import CompoundTool, HybridTool
from kg_crag.models import ActionEstimate, ActionRequest, CorrectionAction
from kg_crag.retrieval import HybridRetrievalService, MockRetriever, load_hybrid_retrieval_config
from kg_crag.retrieval.diagnostics import (
    execution_queries,
    query_record,
    restore_query,
    split_query_details,
)
from kg_crag.workflow.trace import safe_trace_details


def _request(action: CorrectionAction) -> ActionRequest:
    return ActionRequest(
        action_id="action-" + "a" * 16,
        action=action,
        target_facet_ids=["facet-one"],
        query="original question",
        dense_query="semantic expression",
        sparse_query="keyword expression",
        top_k=2,
        max_candidates=5,
    )


async def test_compound_tool_records_only_actual_channel_and_subqueries() -> None:
    retriever = MockRetriever([])
    request = _request(CorrectionAction.DECOMPOSE).model_copy(
        update={"subqueries": ["first question", "second question"]}
    )
    result = await CompoundTool(retriever).execute(request, ActionEstimate(retrieval_rounds=1))
    records = execution_queries(result.diagnostics)
    assert [record["query"] for record in records] == [call.query for call in retriever.calls]
    assert [record["channel"] for record in records] == ["dense", "dense"]

    request = _request(CorrectionAction.ADJUST)
    adjusted = await CompoundTool(retriever, channel="sparse").execute(
        request, ActionEstimate(retrieval_rounds=1)
    )
    assert (
        execution_queries(adjusted.diagnostics)[0]["query"]
        == retriever.calls[-1].query
        == "keyword expression"
    )
    assert execution_queries(adjusted.diagnostics)[0]["channel"] == "sparse"


async def test_hybrid_records_inputs_sent_to_both_retrievers() -> None:
    config = load_hybrid_retrieval_config(Path("configs/retrieval.yaml"))
    config.reranker.enabled = False
    dense, sparse = MockRetriever([]), MockRetriever([])
    service = HybridRetrievalService(
        dense,
        sparse,
        config,
        collection_version="dense-v1",
        sparse_index_version="sparse-v1",
        corpus_snapshot_hash="a" * 64,
    )
    result = await HybridTool(service).execute(
        _request(CorrectionAction.HYBRID), ActionEstimate(retrieval_rounds=1)
    )
    records = execution_queries(result.diagnostics)
    assert records[0]["query"] == dense.calls[0].query
    assert records[1]["query"] == sparse.calls[0].query
    assert [record["status"] for record in records] == ["empty", "empty"]


def test_long_query_round_trips_scalar_trace_without_changing_text() -> None:
    query = "查询条件 " * 170 + " tail constraint"
    record = query_record("dense", query, "empty", 0)
    details = split_query_details(record)
    safe_trace_details(details)
    assert all(len(value) <= 300 for value in details.values() if isinstance(value, str))
    assert restore_query(details) == query
    assert not record["truncated"]
    too_long = query_record("graph", "x" * 2500, "empty")
    assert too_long["truncated"]
    assert len(restore_query(split_query_details(too_long)) or "") == 2000
    assert not execution_queries({"executed_queries": "invalid"})
