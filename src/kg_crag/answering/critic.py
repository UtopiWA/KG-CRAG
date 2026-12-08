"""受限语义 Critic 的 Prompt 构造和严格输出解析。"""

from __future__ import annotations

import json

from pydantic import Field, ValidationError

from kg_crag.answering.context import BoundEvidence
from kg_crag.answering.prompt import StructuredPrompt
from kg_crag.models import AnswerFinding, Evidence, GroundedAnswerCandidate
from kg_crag.models.domain import StrictModel
from kg_crag.providers import LLMProvider
from kg_crag.retrieval.context_windows import query_windows
from kg_crag.retrieval.selection import graph_quote, graph_relation, graph_set_context


def _source_context(
    candidate: GroundedAnswerCandidate,
    bindings: list[BoundEvidence],
    question: str,
    limit: int,
) -> str:
    """均分引用来源的正文额度，不能让前一来源挤掉后续引用。"""

    by_id = {binding.citation_id: binding for binding in bindings}
    selected: list[BoundEvidence] = []
    blocks: list[tuple[str, BoundEvidence]] = []
    for citation in candidate.citations:
        binding = by_id.get(citation.citation_id)
        if binding is None or binding.evidence.evidence_id != citation.evidence_id:
            raise ValueError("critic is missing a cited source binding")
        selected.append(binding)
    facets = {facet for claim in candidate.claims for facet in claim.facet_ids}
    selected_ids = {binding.citation_id for binding in selected}
    selected.extend(
        binding
        for binding in bindings
        if binding.citation_id not in selected_ids
        and facets.intersection(binding.facet_ids)
        and binding.evidence.metadata.get("graph_operation") in {"intersection", "union", "group"}
        and graph_relation(binding.evidence)
    )
    for binding in selected:
        item = binding.evidence
        title = json.dumps(str(item.metadata.get("title", ""))[:300], ensure_ascii=False)
        source = str(item.location.url) if item.external else item.paper_id or item.source_id
        header = (
            f"[{binding.citation_id}] title={title} source={source} page={item.location.page}\n"
        )
        relation = graph_relation(item)
        if relation:
            header += "graph_relation=" + json.dumps(relation, ensure_ascii=False) + "\n"
        blocks.append((header, binding))
    if not blocks:
        return ""
    summary = graph_set_context(
        [
            (b.citation_id, b.evidence.model_copy(update={"content": b.rendered_content}))
            for b in selected
        ]
    )
    free = limit - len(summary) - sum(len(header) for header, _ in blocks) - 2 * (len(blocks) - 1)
    per_source = free // len(blocks)
    if per_source < 120:
        raise ValueError("critic capacity cannot fit all cited sources")
    packed: list[str] = []
    visible: list[tuple[str, Evidence]] = []
    for header, binding in blocks:
        claims = "\n".join(
            claim.text for claim in candidate.claims if binding.citation_id in claim.citation_ids
        )
        content = query_windows(
            binding.rendered_content,
            question + "\n" + claims,
            per_source,
            anchor=graph_quote(binding.evidence),
        )
        if not content.strip():
            raise ValueError("critic cited source has no readable text")
        packed.append(header + content)
        visible.append(
            (binding.citation_id, binding.evidence.model_copy(update={"content": content}))
        )
    return graph_set_context(visible) + "\n\n".join(packed)


class _CriticPayload(StrictModel):
    findings: list[AnswerFinding] = Field(default_factory=list, max_length=100)


class SemanticCritic:
    def __init__(
        self,
        provider: LLMProvider,
        prompt: StructuredPrompt,
        *,
        max_prompt_chars: int,
        max_response_chars: int,
    ) -> None:
        self.provider = provider
        self.prompt = prompt
        self.max_prompt_chars = max_prompt_chars
        self.max_response_chars = max_response_chars

    async def evaluate(
        self,
        *,
        question: str,
        candidate: GroundedAnswerCandidate,
        evidence_context: str,
        facets: str,
        conflicts: str,
        evidence_bindings: list[BoundEvidence] | None = None,
    ) -> list[AnswerFinding]:
        values = {
            "question": question,
            "claims": json.dumps(
                [item.model_dump(mode="json") for item in candidate.claims],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "facets": facets,
            "conflicts": conflicts,
        }
        # 为完整指令与结论预留后，按每个结构化引用分配原文窗口。
        fixed = self.prompt.render(
            max_chars=self.max_prompt_chars,
            evidence_context="",
            **values,
        )
        remaining = self.max_prompt_chars - len(fixed)
        if evidence_bindings is not None:
            context = _source_context(candidate, evidence_bindings, question, remaining)
        elif len(evidence_context) <= remaining:
            context = evidence_context
        else:
            raise ValueError("critic capacity requires structured source bindings")
        rendered = self.prompt.render(
            max_chars=self.max_prompt_chars,
            evidence_context=context,
            **values,
        )
        raw = await self.provider.generate(rendered, temperature=0.0)
        if len(raw) > self.max_response_chars:
            raise ValueError("critic response exceeds the configured size limit")
        normalized = raw.strip()
        # 与回答生成保持相同的单层 JSON 围栏兼容；围栏外文本和多对象仍拒绝。
        if normalized.startswith("```") and normalized.endswith("```"):
            first_newline = normalized.find("\n")
            if first_newline > 0:
                language = normalized[3:first_newline].strip().casefold()
                if language in {"", "json"}:
                    normalized = normalized[first_newline + 1 : -3].strip()
        try:
            payload = _CriticPayload.model_validate(json.loads(normalized))
        except (json.JSONDecodeError, ValidationError) as error:
            raise ValueError("critic response is not valid structured output") from error
        claim_ids = {item.claim_id for item in candidate.claims}
        citation_ids = {item.citation_id for item in candidate.citations}
        if evidence_bindings is not None:
            citation_ids.update(binding.citation_id for binding in evidence_bindings)
        facet_ids = {value for item in candidate.claims for value in item.facet_ids}
        for finding in payload.findings:
            if set(finding.claim_ids) - claim_ids:
                raise ValueError("critic finding references an unknown claim")
            if set(finding.citation_ids) - citation_ids:
                raise ValueError("critic finding references an unknown citation")
            if set(finding.facet_ids) - facet_ids:
                raise ValueError("critic finding references an unknown facet")
        return payload.findings
