"""有界的 PDF 表格浏览与带单位数值运算。"""

import re
import unicodedata
from decimal import Decimal
from pathlib import Path
from threading import Lock

import pymupdf

from kg_crag.ingestion.pdf_layout import extract_page_structures
from kg_crag.models.ingestion import PageStructure

_PDF_TABLE_LOCK = Lock()


def locate_pdf_quote(path: Path, quote: str, first: int, last: int) -> dict[str, object]:
    def normalize(text: str) -> str:
        return re.sub(
            r"[\s\u00ad\-\u2010\u2011\u2013]", "", unicodedata.normalize("NFKC", text)
        ).casefold()

    needle = normalize(quote.rstrip("…"))[:160]
    if len(needle) < 8:
        return {"page": None, "regions": []}
    with _PDF_TABLE_LOCK, pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        for number in range(max(1, first), min(last, document.page_count) + 1):
            page = document[number - 1]
            rectangles = page.search_for(quote.rstrip("…")[:120])
            if rectangles or needle in normalize(page.get_text("text")):
                return {
                    "page": number,
                    "regions": [
                        {"x0": r.x0, "y0": r.y0, "x1": r.x1, "y1": r.y1} for r in rectangles[:32]
                    ],
                }
    return {"page": None, "regions": []}


def numeric_cell(cell: str) -> tuple[Decimal, str]:
    value = cell.strip().replace("\u2212", "-").rstrip("*†‡")
    match = re.fullmatch(
        r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([%a-zA-Z]+)?",
        value,
    )
    if match is None:
        raise ValueError("所选单元格不是可计算的数值。")
    try:
        number = Decimal(match[1].replace(",", ""))
    except ArithmeticError as error:
        raise ValueError("数值超出计算范围。") from error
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
    descending: bool = True,
    row_indices: list[int] | None = None,
) -> dict[str, object]:
    if table.kind != "table" or not 0 <= column < len(table.columns):
        raise ValueError("请选择有效的表格列。")

    def number(cell: str) -> tuple[Decimal, str]:
        value, unit = numeric_cell(cell)
        return value, unit or ("%" if "%" in table.columns[column] else "")

    indices = list(range(len(table.rows))) if row_indices is None else row_indices
    if (
        not indices
        or len(set(indices)) != len(indices)
        or any(not 0 <= index < len(table.rows) for index in indices)
    ):
        raise ValueError("计算范围必须是原表中不重复的有效行。")

    if operation == "sort":
        ranked_values = {index: number(table.rows[index][column]) for index in indices}
        if len({unit for _, unit in ranked_values.values()}) != 1:
            raise ValueError("同一列的单位不一致。")
        order = sorted(
            indices,
            key=lambda i: (-ranked_values[i][0] if descending else ranked_values[i][0], i),
        )
        return {"row_order": order, "column": table.columns[column]}
    if operation in {"sum", "mean"}:
        values = [number(table.rows[index][column]) for index in indices]
        if not values or len({unit for _, unit in values}) != 1:
            raise ValueError("数值或单位不一致。")
        value = sum((number for number, _ in values), Decimal(0))
        if operation == "mean":
            value /= len(values)
        return {
            "operation": operation,
            "value": str(value),
            "unit": values[0][1],
            "count": len(values),
            "column": table.columns[column],
            "row_indices": indices,
        }
    if operation not in {"difference", "ratio", "relative_change"} or not (
        0 <= first < len(table.rows) and 0 <= second < len(table.rows)
    ):
        raise ValueError("请选择有效的两行。")
    left, unit = number(table.rows[first][column])
    right, other_unit = number(table.rows[second][column])
    if unit != other_unit:
        raise ValueError("两行的单位不一致。")
    if operation in {"ratio", "relative_change"}:
        if not right or (operation == "relative_change" and right < 0):
            raise ValueError("基准值不支持该计算。")
        value = left / right if operation == "ratio" else (left - right) / right * 100
        return {
            "operation": operation,
            "value": str(value),
            "unit": "%" if operation == "relative_change" else "",
            "column": table.columns[column],
            "first": first,
            "second": second,
        }
    return {
        "difference": str(left - right),
        "unit": "百分点" if unit == "%" else unit,
        "column": table.columns[column],
        "first": first,
        "second": second,
    }


def read_page_tables(path: Path, page: int) -> list[PageStructure]:
    with _PDF_TABLE_LOCK, pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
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
