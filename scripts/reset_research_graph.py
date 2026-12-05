"""离线清空科研图与抽取检查点，保留PDF、文本索引和历史用量；默认只预览。"""

from __future__ import annotations

import argparse
import json
import socket
from datetime import UTC, datetime

from kg_crag.application.services import PROJECT_ROOT
from kg_crag.ingestion.arxiv import atomic_write
from kg_crag.knowledge.models import load_knowledge_config
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    config = load_knowledge_config(PROJECT_ROOT / "configs/knowledge.yaml")
    store = KnowledgeStore(PROJECT_ROOT / config.database)
    with store.connect() as db:
        report: dict[str, object] = {
            "claims": db.execute("SELECT COUNT(*) FROM claims").fetchone()[0],
            "papers": db.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
            "calls_retained": db.execute("SELECT COUNT(*) FROM calls").fetchone()[0],
        }
    if args.apply:
        settings = Settings()
        for port in {settings.api_port, 7860}:
            with socket.socket() as probe:
                probe.settimeout(1)
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    raise ValueError("请先停止工作台，再清空图谱。")
        report["removed"] = store.reset_graph()
        audit = {"created": datetime.now(UTC).isoformat(), **report}
        atomic_write(
            PROJECT_ROOT / "data/workbench/graph-reset.json",
            json.dumps(audit, ensure_ascii=False, indent=2).encode(),
        )
        with store.connect() as db:
            db.execute("VACUUM")
    print(json.dumps({"applied": args.apply, **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
