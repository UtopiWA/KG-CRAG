"""离线核对冻结语料中的图事实；--repair 才原子剔除无效事实并归一别名映射。"""

from __future__ import annotations

import argparse
import json

from kg_crag.application.services import PROJECT_ROOT
from kg_crag.knowledge.audit import audit_graph
from kg_crag.knowledge.corpus import corpus_records
from kg_crag.knowledge.models import load_knowledge_config
from kg_crag.knowledge.preparation import processed_sources
from kg_crag.knowledge.store import KnowledgeStore

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    config = load_knowledge_config(PROJECT_ROOT / "configs/knowledge.yaml")
    papers = processed_sources(
        PROJECT_ROOT, corpus_records(PROJECT_ROOT / "configs/research-corpus.json")
    )
    print(
        json.dumps(
            audit_graph(
                KnowledgeStore(PROJECT_ROOT / config.database), papers, config, repair=args.repair
            ),
            ensure_ascii=True,
            indent=2,
        )
    )
