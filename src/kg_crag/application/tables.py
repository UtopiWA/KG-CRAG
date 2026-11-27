"""有界的 PDF 表格浏览与带单位数值运算。"""

import re
from decimal import Decimal
from pathlib import Path

import pymupdf

from kg_crag.ingestion.pdf_layout import extract_page_structures
from kg_crag.models.ingestion import PageStructure


def numeric_cell(cell: str) -> tuple[Decimal, str]:
    value = cell.strip().replace("\u2212", "-")
    match = re.fullmatch(
        r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)(%)?",
        value,
    )
    if match is None:
        raise ValueError("所选单元格不是可计算的数值。")
    number = Decimal(match[1].replace(",", ""))
    if not number.is_finite() or abs(number.adjusted()) > 100:
        raise ValueError("数值超出计算范围。")
    return number, match[2] or ""


def calculate_table(
    table: PageStructure,
    *,
    operation: str,
    column: int,
    first: int,
    second: int,
) -> dict[str, object]:
    if table.kind != "table" or not 0 <= column < len(table.columns):
        raise ValueError("请选择有效的表格列。")
    if operation == "sort":
        values = [numeric_cell(row[column]) for row in table.rows]
        if len({unit for _, unit in values}) != 1:
            raise ValueError("同一列的单位不一致。")
        order = sorted(range(len(values)), key=lambda i: (-values[i][0], i))
        return {"row_order": order, "column": table.columns[column]}
    if operation != "difference" or not (
        0 <= first < len(table.rows) and 0 <= second < len(table.rows)
    ):
        raise ValueError("请选择有效的两行。")
    left, unit = numeric_cell(table.rows[first][column])
    right, other_unit = numeric_cell(table.rows[second][column])
    if unit != other_unit:
        raise ValueError("两行的单位不一致。")
    return {
        "difference": str(left - right),
        "unit": "百分点" if unit == "%" else unit,
        "column": table.columns[column],
        "first": first,
        "second": second,
    }


def read_page_tables(path: Path, page: int) -> list[PageStructure]:
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        if not 1 <= page <= min(500, document.page_count):
            raise ValueError("PDF 页码超出范围。")
        selected = document[page - 1]
        blocks = [
            (str(block[4]), (float(block[0]), float(block[1]), float(block[2]), float(block[3])))
            for block in selected.get_text("blocks")
            if len(block) > 6 and block[6] == 0
        ]
        structures, _ = extract_page_structures(selected, blocks)
        return [item for item in structures if item.kind == "table"]
