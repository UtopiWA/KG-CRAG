"""预审拒收原因、代表性与预算恢复，用确定性模型隔离真实费用。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from tests.unit.test_graph_construction import setup
from tests.unit.test_knowledge_store import source

from kg_crag.knowledge.builds import BuildConfig
from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.models import ClaimResponse, materialize, normalized, window_page
from kg_crag.knowledge.preflight import representative_windows, sampling_summary
from kg_crag.knowledge.quality import preflight_contract
from kg_crag.knowledge.source_matching import source_span
from kg_crag.knowledge.windows import select_windows
from kg_crag.providers.base import LLMGeneration


@pytest.mark.parametrize(
    "quote",
    [
        "GPT-4 obtains 92% accuracy.",
        "GPT - 4 obtains 92 % accuracy .",
        "\uff27\uff30\uff34\uff0d\uff14 obtains \uff19\uff12\uff05 accuracy.",
    ],
)
def test_format_alignment_preserves_actual_continuous_source(quote: str) -> None:
    text = "Before. GPT - 4 obtains 92 % accuracy . After."
    span = source_span(text, quote)
    assert span and text[span[0] : span[1]] == "GPT - 4 obtains 92 % accuracy ."


@pytest.mark.parametrize(
    "quote",
    [
        "GPT-4 obtains 29% accuracy.",
        "GPT-4 does not obtain 92% accuracy.",
        "GPT-4 obtains accuracy.",
        "GPT-4obtains 92% accuracy.",
    ],
)
def test_format_alignment_never_repairs_changed_claims(quote: str) -> None:
    assert source_span("GPT - 4 obtains 92 % accuracy .", quote) is None


def test_unicode_alignment_keeps_original_character_spans() -> None:
    actual = "The cafe\u0301 uses the \ufb01rst model\u2019s output."
    span = source_span(actual, "The café uses the first model's output.")
    assert span == (0, len(actual))


def test_canonical_quote_still_obeys_public_length_contract() -> None:
    window, response = source()
    claim = response.claims[0].model_copy(
        update={
            "subject": response.claims[0].subject.model_copy(update={"name": "A"}),
            "object": response.claims[0].object.model_copy(update={"name": "B"}),
            "quote": "A   uses   B.",
        }
    )
    counts = {}
    accepted, rejected = materialize(
        window.model_copy(update={"text": "A uses B."}),
        ClaimResponse(claims=[claim]),
        model="m",
        recipe="v",
        min_confidence=0.75,
        diagnostics=counts,
    )
    assert not accepted and rejected == 1 and counts["quote_rejected"] == 1


def test_canonical_source_quote_id_and_page_are_stable() -> None:
    window, response = source()
    first = "First page."
    actual = "Alpha uses GPT - 4 on the Example dataset ."
    window = window.model_copy(
        update={
            "text": first + "\n\n" + actual,
            "pages": [1, 2],
            "chunk_pages": [1, 2],
            "chunk_ends": [len(first), len(normalized(first + " " + actual))],
        }
    )
    before = response.claims[0].quote
    result, rejected = materialize(window, response, model="m", recipe="v", min_confidence=0.75)
    assert not rejected and result[0].candidate.quote == actual
    assert response.claims[0].quote == before
    canonical = ClaimResponse(claims=[response.claims[0].model_copy(update={"quote": actual})])
    assert materialize(window, canonical, model="m", recipe="v", min_confidence=0.75)[0] == result
    assert window_page(window, before) == 2


def test_frontmatter_and_title_starting_with_a_do_not_corrupt_scope(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    base = papers[0]
    title = "A Framework for General Research Agents"
    front = base.chunks[0].model_copy(
        update={
            "chunk_id": "front",
            "ordinal": 0,
            "section": title,
            "text": title
            + " Alice Smith1 Bob Jones2 University One University Two Institute Three " * 4,
        }
    )
    body = base.chunks[0].model_copy(
        update={"chunk_id": "body", "ordinal": 1, "section": "2 Methods"}
    )
    paper = replace(
        base, paper=base.paper.model_copy(update={"title": title}), chunks=(front, body)
    )
    assert select_windows(paper, construction.runner.config, 1)[0].chunk_ids == ["body"]
    with pytest.raises(ValueError, match="no usable text"):
        construction.plan([replace(paper, chunks=(front,))], ConstructionOptions())
    # 题目本身含A，正文沿用题目作节名时仍能进入计划。
    titled_body = body.model_copy(update={"section": title})
    assert (
        construction.plan([replace(paper, chunks=(titled_body,))], ConstructionOptions())["windows"]
        == 1
    )
    bad = replace(paper, paper_id="empty", chunks=(front.model_copy(update={"paper_id": "empty"}),))
    with pytest.raises(ValueError, match="no usable text"):
        construction.plan([base, bad], ConstructionOptions())


def test_schema_retains_paper_and_all_supported_declared_roles() -> None:
    schema = {
        "entities": [
            {"kind": kind, "description": "A source-defined scientific entity"}
            for kind in ["Paper", "Method", "Benchmark", "Task"]
        ],
        "relations": [
            {
                "relation": "ADDRESSES_TASK",
                "description": "Addresses a source-defined task",
                "sources": ["Paper", "Method", "Benchmark"],
                "targets": ["Task"],
            }
        ],
    }
    assert preflight_contract(schema)
    bad = json.loads(json.dumps(schema))
    bad["relations"][0]["sources"] = ["Method"]
    with pytest.raises(ValueError, match="must cover"):
        preflight_contract(bad)
    bad = json.loads(json.dumps(schema))
    bad["entities"] = bad["entities"][1:]
    with pytest.raises(ValueError, match="Paper"):
        preflight_contract(bad)


def test_windows_never_join_across_filtered_original_chunk_gaps(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    base = papers[0]
    first = base.chunks[0].model_copy(update={"ordinal": 0})
    last = first.model_copy(
        update={
            "chunk_id": "last",
            "ordinal": 2,
            "text": "A distinct experimental setting measures accuracy and latency "
            "on heldout samples. " * 4,
        }
    )
    selected = select_windows(replace(base, chunks=(first, last)), construction.runner.config, 2)
    assert len(selected) == 2 and all(len(w.chunk_ids) == 1 for w in selected)


def test_long_chunk_tail_is_preserved_without_replacing_chunk_ids(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    base = papers[0]
    text = (
        "Alpha uses Beta to retrieve documents and evaluate results under distinct settings. " * 30
    )
    chunk = base.chunks[0].model_copy(update={"text": text})
    config = construction.runner.config.model_copy(update={"window_chars": 500})
    selected = select_windows(replace(base, chunks=(chunk,)), config, 100)
    assert len(selected) > 2 and "".join(w.text for w in selected) == text
    assert len({w.window_id for w in selected}) == len(selected)
    assert all(
        w.chunk_ids == [chunk.chunk_id] and w.chunk_hashes == [chunk.content_hash] for w in selected
    )
    assert all(len(w.text) <= 500 for w in selected)
    assert select_windows(replace(base, chunks=(chunk,)), config, 100) == selected


def test_preflight_does_not_drop_similar_sources_with_different_values(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    base = papers[0]
    text = (
        "The evaluation measures accuracy of 85 percent under a controlled experimental setting. "
        * 5
    )
    first = base.chunks[0].model_copy(update={"ordinal": 0, "text": text, "section": "Results"})
    second = first.model_copy(
        update={"ordinal": 1, "chunk_id": "changed-result", "text": text.replace("85", "92")}
    )
    config = construction.runner.config.model_copy(update={"window_chars": 500})
    selected = select_windows(replace(base, chunks=(first, second)), config, 100, exact_dedup=True)
    assert any("85" in w.text for w in selected) and any("92" in w.text for w in selected)


def test_representatives_and_success_gate_do_not_count_duplicate_windows_as_papers() -> None:
    window, _ = source()
    windows = {
        str(i): [
            window.model_copy(update={"paper_id": str(i), "window_id": str(i), "title": title})
        ]
        for i, title in enumerate(
            [
                "Retrieval Augmented Generation",
                "Retrieval Augmented Language Models",
                "A Benchmark for Tool Agents",
            ]
        )
    }
    chosen = representative_windows(windows, BuildConfig(sample_windows=2))
    assert [w.paper_id for w in chosen] == ["0", "2"]
    assert representative_windows(windows, BuildConfig(sample_windows=2)) == chosen
    summary = sampling_summary(
        [
            {"paper_id": "0", "claims": [{}]},
            {"paper_id": "0", "claims": [{}]},
            {"paper_id": "2", "claims": []},
        ],
        chosen,
        3,
        BuildConfig(),
    )
    assert not summary["can_approve"] and summary["required_successful_papers"] == 2
    assert sampling_summary([{"paper_id": "0", "claims": [{}]}], chosen[:1], 1, BuildConfig())[
        "can_approve"
    ]


def two_windows(papers: list) -> list:
    base = papers[0]
    extra = base.chunks[0].model_copy(
        update={
            "chunk_id": "second",
            "section": "Experiments",
            "ordinal": 1,
            "text": "Alpha uses Beta to retrieve scientific documents. "
            "The evaluation measures accuracy and latency across heldout datasets "
            "with distinct settings. " * 8,
        }
    )
    return [replace(base, chunks=(*base.chunks, extra))]


async def test_empty_primary_falls_back_and_keeps_stage_diagnostics(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    papers = two_windows(papers)

    class EmptyPrimary:
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            response = await provider.generate_with_usage(prompt, temperature=temperature)
            payload = json.loads(prompt.split("SOURCE JSON:\n")[1])
            if "Extract source-grounded" in prompt and payload["section"] == "Methods":
                return replace(response, content='{"claims":[]}')
            return response

    construction.runner.provider = EmptyPrimary()
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["phase"] == "review" and detail["can_approve"]
    assert detail["samples"][0]["reason"] == "no_candidates"
    assert detail["samples"][1]["diagnostics"]["accepted"] == 1
    assert detail["sampling_summary"]["attempted_windows"] == 2 and provider.calls == 4
    assert not construction.runner.store.claims({"p": "v"})


async def test_unusable_model_window_does_not_cache_failure_or_erase_diagnostics(
    tmp_path: Path,
) -> None:
    construction, papers, provider = setup(tmp_path)
    papers = two_windows(papers)

    class Malformed:
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            response = await provider.generate_with_usage(prompt, temperature=temperature)
            return (
                replace(response, content="not JSON")
                if "Extract source-grounded" in prompt
                else response
            )

    construction.runner.provider = Malformed()
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["phase"] == "review" and not detail["can_approve"]
    assert [s["reason"] for s in detail["samples"]] == ["processing_failed"] * 2
    assert provider.calls == 5 and detail["budget"]["accounted_tokens"] == 1500
    with construction.runner.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM graph_units").fetchone()[0] == 0


async def test_stop_during_empty_primary_does_not_start_fallback_until_resume(
    tmp_path: Path,
) -> None:
    construction, papers, provider = setup(tmp_path)
    papers = two_windows(papers)

    class EmptyPrimary:
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            result = await provider.generate_with_usage(prompt, temperature=temperature)
            payload = json.loads(prompt.split("SOURCE JSON:\n")[1])
            return (
                replace(result, content='{"claims":[]}')
                if payload.get("section") == "Methods"
                else result
            )

    construction.runner.provider = EmptyPrimary()
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    provider.on_call = (
        lambda: construction.runner.store.stop(identifier) if provider.calls == 2 else None
    )
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert construction.detail(identifier)["phase"] == "paused" and provider.calls == 2
    assert len(construction.detail(identifier)["samples"]) == 1
    provider.on_call = None
    construction.runner.store.stop(identifier, False)
    construction.prepare_sample(identifier, None)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert construction.detail(identifier)["can_approve"] and provider.calls == 4


def test_sampling_config_changes_plan_but_not_semantic_recipe(tmp_path: Path) -> None:
    from kg_crag.knowledge.construction import GraphConstruction

    construction, papers, _ = setup(tmp_path)
    plan = construction.plan(papers, ConstructionOptions())
    identifier = construction.create(plan)
    recipe = construction.recipe
    construction.builder.config = construction.builder.config.model_copy(
        update={"sample_min_success_ratio": 0.8}
    )
    newer = GraphConstruction(construction.builder)
    assert newer.recipe == recipe
    assert newer.plan(papers, ConstructionOptions())["preview_id"] != plan["preview_id"]
    with pytest.raises(ValueError, match="configuration changed"):
        newer._windows(identifier, papers, lambda: {"p": "v"})


def test_full_corpus_context_and_estimation_are_bounded_and_stateless(tmp_path: Path) -> None:
    from kg_crag.knowledge.construction_plan import estimate_cost

    construction, papers, provider = setup(tmp_path)
    window, _ = source()
    pools = {
        str(i): [window.model_copy(update={"paper_id": str(i), "title": f"Research topic {i}"})]
        for i in range(8)
    }
    payload = construction._schema_payload(pools)
    assert len(payload["corpus"]) == 8 and len(payload["windows"]) == 2
    assert all(
        len(p["text"]) <= construction.builder.config.schema_paper_chars for p in payload["corpus"]
    )
    first = construction.plan(papers, ConstructionOptions())
    construction.runner.request_context = {
        "feedback": "old feedback",
        "contract": {"old": "schema"},
    }
    assert construction.plan(papers, ConstructionOptions())["preview_id"] == first["preview_id"]
    small = estimate_cost(pools, ConstructionOptions(), construction.runner.config, 1000, 100)
    large = estimate_cost(pools, ConstructionOptions(), construction.runner.config, 1000, 100000)
    assert large["high"] > small["high"] and large["low"] > small["low"]
    assert provider.calls == 0
