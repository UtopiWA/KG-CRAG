from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from kg_crag.application.tables import (
    calculate_table,
    locate_pdf_quote,
    numeric_cell,
    read_page_tables,
)
from kg_crag.models.ingestion import BoundingBox, PageStructure


def table() -> PageStructure:
    return PageStructure(
        kind="table",
        bbox=BoundingBox(x0=0, y0=0, x1=100, y1=100),
        columns=["Model", "Accuracy"],
        rows=[["A", "90.5%"], ["B", "80%"]],
    )


def test_sort_and_difference_preserve_units() -> None:
    assert calculate_table(table(), operation="sort", column=1, first=0, second=1)["row_order"] == [
        0,
        1,
    ]
    result = calculate_table(table(), operation="difference", column=1, first=0, second=1)
    assert result["difference"] == "10.5"
    assert result["unit"] == "百分点"
    assert numeric_cell("1,234.5")[0] == Decimal("1234.5")


@pytest.mark.parametrize("value", ["N/A", "1,2", "90 ± 2", "", "Infinity"])
def test_uncertain_or_missing_numbers_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        numeric_cell(value)


def test_bad_columns_and_rows_are_rejected() -> None:
    with pytest.raises(ValueError):
        calculate_table(table(), operation="sort", column=5, first=0, second=1)
    with pytest.raises(ValueError):
        calculate_table(table(), operation="difference", column=1, first=80, second=1)


@pytest.mark.parametrize(
    "operation,expected",
    [("sum", "170.5"), ("mean", "85.25"), ("ratio", "1.13125"), ("relative_change", "13.12500")],
)
def test_automatic_numeric_operations(operation: str, expected: str) -> None:
    result = calculate_table(table(), operation=operation, column=1, first=0, second=1)
    assert Decimal(str(result["value"])) == Decimal(expected)
    assert numeric_cell("90.5 %*") == (Decimal("90.5"), "%")


def test_zero_denominator_and_incompatible_units_are_rejected() -> None:
    invalid = table().model_copy(update={"rows": [["A", "90%"], ["B", "0%"]]})
    with pytest.raises(ValueError):
        calculate_table(invalid, operation="ratio", column=1, first=0, second=1)
    invalid.rows[1][1] = "2ms"
    with pytest.raises(ValueError):
        calculate_table(invalid, operation="difference", column=1, first=0, second=1)


def test_ascending_sort_preserves_tied_source_row_order() -> None:
    tied = table().model_copy(update={"rows": [["A", "80%"], ["B", "80%"], ["C", "90%"]]})
    result = calculate_table(tied, operation="sort", column=1, first=0, second=1, descending=False)
    assert result["row_order"] == [0, 1, 2]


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
    difference = calculate_table(selected, operation="difference", column=1, first=1, second=2)
    assert difference["difference"] == "10"
    assert difference["unit"] == "百分点"
    ranked = calculate_table(
        selected, operation="sort", column=1, first=0, second=1, row_indices=[1, 2]
    )
    assert ranked["row_order"] == [1, 2]
    mean = calculate_table(
        selected, operation="mean", column=1, first=0, second=1, row_indices=[1, 2]
    )
    assert mean["value"] == "85"
    with pytest.raises(ValueError):
        calculate_table(selected, operation="mean", column=1, first=0, second=1, row_indices=[1, 1])
