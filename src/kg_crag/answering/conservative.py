"""不调用模型的确定性保守回答。"""

from __future__ import annotations

from kg_crag.models import CombinedBudgetSummary, GroundedAnswerCandidate


def build_conservative_candidate(
    *,
    supported: GroundedAnswerCandidate | None,
    missing_facet_ids: list[str],
    reason: str,
    failure_category: str | None = None,
    validation_codes: list[str] | None = None,
    internal_evidence_count: int = 0,
    external_evidence_count: int = 0,
    budget_summary: CombinedBudgetSummary | None = None,
) -> GroundedAnswerCandidate:
    """返回可验证结论和简短边界。保留旧调用参数以兼容既有调用者。"""

    del internal_evidence_count, external_evidence_count, budget_summary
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
    if reason == "answer_generation_failed":
        if failure_category == "provider_request":
            notice = "回答模型服务调用失败，请稍后重试。"
        elif failure_category in {"unknown_citation", "unknown_facet", "unsupported_facet_binding"}:
            notice = "回答引用未能支持所问要点，未发布未经验证的结论。"
        elif failure_category in {"invalid_json", "invalid_schema", "duplicate_identifier"}:
            notice = "回答生成失败，模型返回的格式未通过校验。请重试本轮问题。"
        elif failure_category in {"response_too_large", "too_many_claims"}:
            notice = "回答超出本轮输出限制，请缩小问题范围后重试。"
        else:
            notice = "回答生成失败，未能通过格式或引用校验。请重试本轮问题。"
    elif reason == "evidence_assessment_failed":
        notice = "来源评估未能完成，请稍后重试。"
    elif validation_codes:
        notice = (
            "已找到相关材料，但回答的来源对应关系未通过核查，暂时无法确认结论。"
            if "source_mismatch" in validation_codes
            else "已找到相关材料，但生成结论未通过最终核查，暂时无法确认结论。"
        )
    return GroundedAnswerCandidate(answer=notice, confidence=0.0)
