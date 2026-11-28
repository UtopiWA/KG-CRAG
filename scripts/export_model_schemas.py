"""确定性导出公共 Pydantic 模型的 JSON Schema 快照。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pydantic import BaseModel

from kg_crag.models import (
    ApplicationErrorResponse,
    Chunk,
    CorrectionRunResult,
    CorrectionState,
    CorrectiveEvaluationQuestionSet,
    CorrectiveEvaluationReport,
    DenseEvaluationReport,
    DenseRAGResult,
    DocumentSummary,
    ErrorDetail,
    EvaluationDatasetManifest,
    EvaluationEvidenceCatalog,
    EvaluationFailureReport,
    EvaluationQuestionSourceCatalog,
    EvaluationRunManifest,
    EvaluationTraceEvent,
    Evidence,
    GraphBundle,
    GraphEvaluationQuestionSet,
    GraphPathHit,
    GraphQueryRequest,
    GroundedAnswerResult,
    GroundedEvaluationQuestionSet,
    GroundedEvaluationReport,
    HealthResponse,
    HybridEvaluationReport,
    HybridQueryResult,
    HybridRetrievalResult,
    IndexRunManifest,
    IngestionRunManifest,
    IngestionRunRequest,
    IngestionRunResponse,
    LibraryActivation,
    LibraryBuild,
    LibraryBuildRequest,
    LibraryDocument,
    LibraryDocuments,
    Paper,
    ParsedDocument,
    PilotManifest,
    PilotQuestionSet,
    QualityReport,
    QueryRequest,
    QueryResponse,
    ReadinessResponse,
    RetrievalEvaluation,
    RouteDecision,
    SparseIndexRunManifest,
    StrategyObservationSet,
    TraceEvent,
    TraceSummary,
    UnifiedEvaluationReport,
    UnifiedQuestionSet,
)
from kg_crag.models.conversation import (
    ConversationDetail,
    ConversationList,
    ConversationRenameRequest,
    ConversationSummary,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "docs" / "schemas"

SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "application_error_response": ApplicationErrorResponse,
    "chunk": Chunk,
    "conversation_detail": ConversationDetail,
    "conversation_list": ConversationList,
    "conversation_rename_request": ConversationRenameRequest,
    "conversation_summary": ConversationSummary,
    "correction_run_result": CorrectionRunResult,
    "correction_state": CorrectionState,
    "corrective_evaluation_question_set": CorrectiveEvaluationQuestionSet,
    "corrective_evaluation_report": CorrectiveEvaluationReport,
    "dense_evaluation_report": DenseEvaluationReport,
    "dense_rag_result": DenseRAGResult,
    "document_summary": DocumentSummary,
    "error_detail": ErrorDetail,
    "evaluation_dataset_manifest": EvaluationDatasetManifest,
    "evaluation_evidence_catalog": EvaluationEvidenceCatalog,
    "evaluation_question_source_catalog": EvaluationQuestionSourceCatalog,
    "evaluation_failure_report": EvaluationFailureReport,
    "evaluation_run_manifest": EvaluationRunManifest,
    "evaluation_trace_event_v2": EvaluationTraceEvent,
    "evidence": Evidence,
    "graph_bundle": GraphBundle,
    "graph_evaluation_question_set": GraphEvaluationQuestionSet,
    "graph_path_hit": GraphPathHit,
    "graph_query_request": GraphQueryRequest,
    "grounded_answer_result": GroundedAnswerResult,
    "grounded_evaluation_question_set": GroundedEvaluationQuestionSet,
    "grounded_evaluation_report": GroundedEvaluationReport,
    "health_response": HealthResponse,
    "hybrid_evaluation_report": HybridEvaluationReport,
    "hybrid_query_result": HybridQueryResult,
    "hybrid_retrieval_result": HybridRetrievalResult,
    "ingestion_run_manifest": IngestionRunManifest,
    "ingestion_run_request": IngestionRunRequest,
    "ingestion_run_response": IngestionRunResponse,
    "index_run_manifest": IndexRunManifest,
    "library_activation": LibraryActivation,
    "library_build": LibraryBuild,
    "library_build_request": LibraryBuildRequest,
    "library_document": LibraryDocument,
    "library_documents": LibraryDocuments,
    "paper": Paper,
    "parsed_document": ParsedDocument,
    "pilot_manifest": PilotManifest,
    "pilot_question_set": PilotQuestionSet,
    "quality_report": QualityReport,
    "query_request": QueryRequest,
    "query_response": QueryResponse,
    "readiness_response": ReadinessResponse,
    "retrieval_evaluation": RetrievalEvaluation,
    "route_decision": RouteDecision,
    "sparse_index_run_manifest": SparseIndexRunManifest,
    "trace_event": TraceEvent,
    "trace_summary": TraceSummary,
    "strategy_observation_set": StrategyObservationSet,
    "unified_evaluation_report": UnifiedEvaluationReport,
    "unified_question_set": UnifiedQuestionSet,
}


def render_schema(model: type[BaseModel]) -> bytes:
    """以排序键、固定缩进和末尾换行生成稳定 UTF-8 字节。"""

    payload = json.dumps(
        model.model_json_schema(),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    return f"{payload}\n".encode()


def export_schemas(output_dir: Path, *, check: bool) -> int:
    """写入全部快照，或只检查磁盘内容是否与当前模型一致。"""

    mismatches: list[Path] = []
    for name, model in SCHEMA_MODELS.items():
        destination = output_dir / f"{name}.schema.json"
        expected = render_schema(model)
        if check:
            if not destination.is_file() or destination.read_bytes() != expected:
                mismatches.append(destination)
            continue
        if destination.is_file() and destination.read_bytes() == expected:
            continue
        output_dir.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(expected)

    if mismatches:
        for destination in mismatches:
            print(f"schema snapshot mismatch: {destination}")
        return 1
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="schema 快照目录 (默认: docs/schemas)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="只检查快照是否最新，不写文件",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return export_schemas(args.output_dir, check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
