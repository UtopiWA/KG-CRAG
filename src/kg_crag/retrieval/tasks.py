"""原子需求和候选公平合并，语义选择仍来自已校验模型计划。"""

from collections.abc import Sequence
from itertools import zip_longest
from typing import Literal

from kg_crag.correction.identity import stable_digest
from kg_crag.models import Evidence, EvidenceRequirement
from kg_crag.retrieval.planning import RetrievalTask


def task_requirements(
    question_id: str,
    tasks: Sequence[RetrievalTask],
    *,
    whole_question: str | None = None,
    operation: Literal["related", "group", "union", "intersection"] = "related",
) -> list[EvidenceRequirement]:
    requirements = [
        EvidenceRequirement.model_validate(
            {
                "facet_id": "facet-" + stable_digest([question_id, t.question])[:16],
                "question_id": question_id,
                "kind": "content",
                "description": t.question,
                "required": True,
                "source": "llm",
                "expected_evidence_types": ["chunk", "graph"],
                "condition": {"kind": "terms", "terms": list(dict.fromkeys(t.question_spans))},
            }
        )
        for t in tasks
    ]
    if requirements and whole_question and operation in {"union", "intersection"}:
        # 检索每一侧不等于要求穷尽每一侧；验收集合问题本身及其限定。
        terms = list(dict.fromkeys(span for t in tasks for span in t.question_spans))[:20]
        return [
            EvidenceRequirement.model_validate(
                {
                    **requirements[0].model_dump(),
                    "facet_id": "facet-" + stable_digest([question_id, whole_question])[:16],
                    "description": whole_question
                    if len(whole_question) <= 500
                    else "完整原问题的集合目标及全部限定条件，完整内容见 question 字段",
                    "kind": "multi_hop",
                    "condition": {"kind": "terms", "terms": terms, "min_term_matches": len(terms)},
                }
            )
        ]
    if whole_question and len(tasks) > 1 and all(t.question != whole_question for t in tasks):
        # 子需求覆盖不能替代共同性、比较条件或否定约束的整体判断。
        overall = requirements[0].model_copy(
            update={
                "facet_id": "facet-" + stable_digest([question_id, whole_question])[:16],
                "description": whole_question
                if len(whole_question) <= 500
                else "完整原问题的组合要求与全部限定条件，完整内容见 question 字段",
            }
        )
        requirements.append(overall)
    return requirements


def balanced_evidence(groups: Sequence[Sequence[Evidence]], limit: int) -> list[Evidence]:
    result: list[Evidence] = []
    seen: set[str] = set()
    for row in zip_longest(*groups):
        for item in row:
            if item is not None and item.evidence_id not in seen:
                seen.add(item.evidence_id)
                result.append(item)
                if len(result) >= limit:
                    return result
    return result
