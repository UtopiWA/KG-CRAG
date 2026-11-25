"""不调用模型的确定性保守回答。"""

from __future__ import annotations

from kg_crag.models import CombinedBudgetSummary, GroundedAnswerCandidate


def build_conservative_candidate(
    *,
    supported: GroundedAnswerCandidate | None,
    missing_facet_ids: list[str],
    reason: str,
    internal_evidence_count: int = 0,
    external_evidence_count: int = 0,
    budget_summary: CombinedBudgetSummary | None = None,
) -> GroundedAnswerCandidate:
    """返回可验证结论和简短边界。保留旧调用参数以兼容既有调用者。"""

    del reason, internal_evidence_count, external_evidence_count, budget_summary
    if supported is not None and supported.claims:
        answer = f"{supported.answer}\n以上为本轮可确认的部分结论。"
        return GroundedAnswerCandidate(
            answer=answer if len(answer) <= 12_000 else supported.answer,
            claims=list(supported.claims),
            citations=list(supported.citations),
            confidence=min(supported.confidence, 0.5),
        )
    notice = (
        "现有证据不足，暂时无法确认结论。" if missing_facet_ids else "本轮暂未得到可验证的结论。"
    )
    return GroundedAnswerCandidate(answer=notice, confidence=0.0)
