"""将真实工具输入投影为用户可读的初检及补查阶段，不猜测旧记录。"""

from collections.abc import Mapping, Sequence

from pydantic import ValidationError

from kg_crag.models import CorrectionRunResult, GroundedAnswerResult
from kg_crag.models.application import RetrievalQuerySummary, RetrievalStepSummary
from kg_crag.models.foundation import ScalarValue
from kg_crag.retrieval.diagnostics import execution_queries, restore_query


def _queries(records: Sequence[Mapping[str, ScalarValue]]) -> list[RetrievalQuerySummary]:
    queries = []
    for record in records:
        try:
            queries.append(RetrievalQuerySummary.model_validate(record))
        except ValidationError:
            continue
    return queries


def project_retrieval_steps(
    result: GroundedAnswerResult,
    correction: CorrectionRunResult | None,
) -> list[RetrievalStepSummary]:
    steps = []
    events = correction.state.trace if correction else result.trace
    records = [
        {key: event.details.get(key) for key in ("channel", "status", "result_count", "truncated")}
        | {"query": restore_query(event.details)}
        for event in events
        if event.event == "retrieval_query_executed"
        and event.details.get("retrieval_phase") == "initial"
    ]
    if records:
        steps.append(
            RetrievalStepSummary(
                sequence=0,
                phase="initial",
                action="initial",
                status="succeeded",
                queries=_queries(records),
            )
        )
    history = result.internal_actions or (correction.state.action_history if correction else [])
    for action in history:
        skipped = bool(action.diagnostics.get("duplicate_query_skipped"))
        entity_missing = action.diagnostics.get("entity_resolution") == "no_unique_known_entity"
        steps.append(
            RetrievalStepSummary(
                sequence=len(steps),
                phase="supplemental",
                action=action.request.action.value,
                status="skipped" if skipped or entity_missing else action.status.value,
                queries=_queries(execution_queries(action.diagnostics)),
                target_facet_ids=action.request.target_facet_ids,
                reason="duplicate_query_skipped"
                if skipped
                else "graph_entity_missing"
                if entity_missing
                else "retrieval_failed"
                if action.status.value == "failed"
                else "no_results"
                if action.status.value == "empty"
                else None,
            )
        )
    # 当前有界工作流只允许一次补救，Web 发生在内部纠错之后，不会随后再补内部。
    planned: dict[str, ScalarValue] = {}
    for event in result.trace:
        if event.event == "web_query_planned":
            planned = event.details
        elif event.event in {"web_completed", "web_failed"}:
            matched = event.details.get("matched_facets")
            failed = event.event == "web_failed"
            status = "failed" if failed else "succeeded" if matched else "empty"
            count = event.details.get("trusted_results")
            targets = [
                planned[f"target_facet_{index}"]
                for index in range(20)
                if f"target_facet_{index}" in planned
            ]
            steps.append(
                RetrievalStepSummary(
                    sequence=len(steps),
                    phase="supplemental",
                    action="web_search",
                    status=status,
                    queries=[
                        RetrievalQuerySummary(
                            channel="web",
                            query=restore_query(planned),
                            status=status,
                            result_count=count if isinstance(count, int) else None,
                        )
                    ],
                    target_facet_ids=[value for value in targets if isinstance(value, str)],
                    reason="web_evidence_assessment_failed"
                    if event.details.get("failure_category") == "evidence_assessment_failed"
                    else "web_search_failed"
                    if failed
                    else "web_supported"
                    if matched
                    else "web_no_support",
                )
            )
            planned = {}
    return steps[:21]
