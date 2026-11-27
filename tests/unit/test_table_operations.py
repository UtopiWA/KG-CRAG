from decimal import Decimal

import pytest

from kg_crag.application.tables import calculate_table, numeric_cell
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
