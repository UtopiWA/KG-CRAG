from types import SimpleNamespace

from kg_crag.correction.actions import action_catalog, build_action_request
from kg_crag.correction.config import CorrectiveWorkflowConfig
from kg_crag.correction.executor import GraphTool
from kg_crag.correction.requirements import analyze_question
from kg_crag.models import CorrectionAction, GraphQueryRequest


class CaptureGraph:
    def __init__(self) -> None:
        self.calls: list[GraphQueryRequest] = []

    async def retrieve(self, request: GraphQueryRequest) -> SimpleNamespace:
        self.calls.append(request)
        return SimpleNamespace(evidence=[], database_calls=1, rejected_paths=0)


async def test_question_resolves_known_name_and_ambiguous_prefix_is_skipped() -> None:
    graph = CaptureGraph()
    tool = GraphTool(
        graph,
        graph_version="a" * 64,  # type: ignore[arg-type]
        entity_names=["GAIA: a benchmark", "AgentBench"],
    )
    config = CorrectiveWorkflowConfig()
    question = "How does GAIA relate to AgentBench?"
    request = build_action_request(
        CorrectionAction.GRAPH,
        question,
        analyze_question("q", question).facets,
        config.actions,
    )
    await tool.execute(request, action_catalog(config.actions)[CorrectionAction.GRAPH].worst_case)
    assert graph.calls[0].entity_names == ["AgentBench", "GAIA: a benchmark"]
    ambiguous = GraphTool(
        graph,
        graph_version="a" * 64,  # type: ignore[arg-type]
        entity_names=["GAIA: first", "GAIA: second"],
    )
    await ambiguous.execute(
        request, action_catalog(config.actions)[CorrectionAction.GRAPH].worst_case
    )
    assert len(graph.calls) == 1
