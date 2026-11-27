from pathlib import Path

import pymupdf

from kg_crag.application.tables import locate_pdf_quote, read_page_tables


def test_native_quote_location_finds_correct_page(tmp_path: Path) -> None:
    path = tmp_path / "quote.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((50, 75), "Different introduction text")
        document.new_page().insert_text((50, 75), "GAIA provides a challenging benchmark.")
        document.save(path)
    found = locate_pdf_quote(path, "GAIA provides a challenging benchmark.", 1, 2)
    assert found["page"] == 2
    assert found["regions"]
    assert locate_pdf_quote(path, "Missing quotation entirely", 1, 2)["page"] is None


def test_captioned_borderless_numeric_table(tmp_path: Path) -> None:
    path = tmp_path / "borderless.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 75), "Table 1: Model accuracy")
        for y, row in zip(
            (110, 140, 170, 200),
            (("Model", "Accuracy"), ("Alpha", "90%"), ("Beta", "80%"), ("Gamma", "70%")),
            strict=True,
        ):
            page.insert_text((50, y), row[0])
            page.insert_text((240, y), row[1])
        document.save(path)
    tables = read_page_tables(path, 1)
    assert tables and tables[0].columns == ["Model", "Accuracy"]
    assert tables[0].rows[0] == ["Alpha", "90%"]


def test_multilevel_headers_below_caption_and_selected_rows(tmp_path: Path) -> None:
    path = tmp_path / "multilevel.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        for x, y, text in (
            (50, 90, "Metric"),
            (280, 90, "Score in %"),
            (50, 105, "Model"),
            (235, 105, "Level 1"),
            (335, 105, "Level 2"),
            (50, 125, "Number of questions"),
            (250, 125, "146"),
            (350, 125, "245"),
            (50, 145, "Alpha"),
            (250, 145, "90"),
            (350, 145, "80"),
            (50, 165, "Beta"),
            (250, 165, "80"),
            (350, 165, "70"),
            (50, 190, "Table 2: Baseline results"),
        ):
            page.insert_text((x, y), text)
        document.save(path)
    parsed = read_page_tables(path, 1)
    assert len(parsed) == 1
    selected = parsed[0]
    assert selected.caption == "Table 2: Baseline results"
    assert selected.columns[1] == "Score in % / Level 1"
    assert selected.rows[1] == ["Alpha", "90", "80"]
    assert selected.rows[2] == ["Beta", "80", "70"]


def test_long_quote_is_fully_located_and_shared_prefix_is_not_a_match(tmp_path: Path) -> None:
    path = tmp_path / "long.pdf"
    prefix = "Shared introduction " * 12
    quote = prefix + "the actual supported conclusion appears only on the second page."
    with pymupdf.open() as doc:
        for text in [prefix + "a different unrelated ending.", quote]:
            page = doc.new_page()
            page.insert_textbox(pymupdf.Rect(50, 50, 500, 700), text)
        doc.save(path)
    found = locate_pdf_quote(path, quote, 1, 2)
    assert found["page"] == 2
    assert len(found["regions"]) > 30
    assert locate_pdf_quote(path, quote + " fabricated suffix", 1, 2)["page"] is None


def test_quote_spanning_pages_uses_verified_continuous_source(tmp_path: Path) -> None:
    path = tmp_path / "cross.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 75), "The first part belongs to")
        doc.new_page().insert_text((50, 75), "the same source across pages.")
        doc.save(path)
    found = locate_pdf_quote(path, "The first part belongs to the same source across pages.", 1, 2)
    assert found["page"] == 1 and found["regions"]
