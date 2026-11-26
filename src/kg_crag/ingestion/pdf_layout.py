# mypy: disable-error-code="no-untyped-call"
"""从数字 PDF 读取可靠的网格、图注和页内坐标。"""

import re
from collections.abc import Iterable

import pymupdf

from kg_crag.models.ingestion import BoundingBox, PageStructure

Box = tuple[float, float, float, float]
CAPTION = re.compile(
    r"^(table|fig(?:ure)?\.?|图|表)\s*[A-Z]?\d+(?:[.\-]\d+)*\s*(?:[:.\uff1a\-]\s*|\s+)", re.I
)
_MAX_ITEMS = 12
_MAX_ROWS = 80
_MAX_COLUMNS = 20
_MAX_CELL_CHARS = 250


def _bbox(values: Iterable[float]) -> BoundingBox:
    x0, y0, x1, y1 = (round(max(0.0, value), 3) for value in values)
    return BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1)


def coordinates(box: BoundingBox) -> Box:
    return box.x0, box.y0, box.x1, box.y1


def _cell(value: str | None) -> str:
    return " ".join((value or "").split())[:_MAX_CELL_CHARS]


def _nearest_region(
    description: BoundingBox, regions: list[BoundingBox], *, prefer_above: bool
) -> int | None:
    scored: list[tuple[float, int]] = []
    for index, box in enumerate(regions):
        width = min(description.x1, box.x1) - max(description.x0, box.x0)
        if width < 0.5 * min(description.x1 - description.x0, box.x1 - box.x0):
            continue
        above = box.y1 <= description.y0 + 2
        below = box.y0 >= description.y1 - 2
        if not above and not below:
            continue
        gap = max(0.0, description.y0 - box.y1 if above else box.y0 - description.y1)
        if gap <= 70:
            scored.append((gap + (0 if above == prefer_above else 18), index))
    scored.sort()
    if not scored or (len(scored) > 1 and scored[1][0] - scored[0][0] < 8):
        return None
    return scored[0][1]


def _tables(page: pymupdf.Page) -> list[PageStructure]:
    items: list[PageStructure] = []
    try:
        finder = page.find_tables(strategy="lines_strict")
        for table in finder.tables[:_MAX_ITEMS]:
            if not 2 <= table.col_count <= _MAX_COLUMNS or not 2 <= table.row_count <= _MAX_ROWS:
                continue
            rows = [[_cell(cell) for cell in row] for row in table.extract()]
            if not rows or any(len(row) != table.col_count for row in rows):
                continue
            names = [_cell(name) for name in (table.header.names or [])]
            if len(names) != table.col_count:
                names = [""] * table.col_count
            if not table.header.external and names == rows[0] and any(names):
                rows = rows[1:]
            rows = [row for row in rows if any(row)]
            if not rows or not any(sum(bool(cell) for cell in row) >= 2 for row in rows):
                continue
            if sum(len(cell) for row in rows for cell in row) > 12_000:
                continue
            names = [name or f"Column {i}" for i, name in enumerate(names, start=1)]
            items.append(
                PageStructure(
                    kind="table",
                    bbox=_bbox(table.bbox),
                    columns=names,
                    rows=rows,
                )
            )
    except (AttributeError, ValueError, RuntimeError, TypeError):
        # 不可靠的位置检测回退到原始文本层。
        return []
    return items


def extract_page_structures(
    page: pymupdf.Page,
    text_blocks: list[tuple[str, Box]],
) -> tuple[list[PageStructure], int]:
    images = page.get_image_info()
    image_boxes = [_bbox(item["bbox"]) for item in images[: _MAX_ITEMS * 2]]
    structures = _tables(page)
    table_boxes = [item.bbox for item in structures if item.bbox is not None]
    used_images: set[int] = set()
    for text, box in text_blocks:
        match = CAPTION.match(text)
        if match is None:
            continue
        caption = " ".join(text.split())[:800]
        caption_box = _bbox(box)
        label = match[1].casefold()
        if label in {"table", "表"}:
            index = _nearest_region(caption_box, table_boxes, prefer_above=False)
            if index is not None and structures[index].caption is None:
                structures[index] = structures[index].model_copy(
                    update={"caption": caption, "caption_bbox": caption_box}
                )
            continue
        if len(structures) >= _MAX_ITEMS:
            continue
        index = _nearest_region(caption_box, image_boxes, prefer_above=True)
        image_box = None
        if index is not None and index not in used_images:
            image_box = image_boxes[index]
            used_images.add(index)
        structures.append(
            PageStructure(
                kind="figure",
                bbox=image_box,
                caption=caption,
                caption_bbox=caption_box,
            )
        )
    reliable = [
        item
        for item in structures
        if item.kind == "figure" or item.caption or _credible_unlabelled_table(item)
    ]
    return reliable, len(images)


def table_text(item: PageStructure) -> str:
    lines = [item.caption or "Table"]
    for index, row in enumerate(item.rows, start=1):
        cells = [f"{name}: {value}" for name, value in zip(item.columns, row, strict=True) if value]
        lines.append(f"Row {index}: " + "; ".join(cells))
    return "\n".join(lines)


def _credible_unlabelled_table(item: PageStructure) -> bool:
    # 图表的网格也可能被识别成少量单元格。没有表注时要求更完整的原生表头和正文。
    if len(item.rows) < 2:
        return False
    populated_headers = sum(not name.startswith("Column ") for name in item.columns)
    if populated_headers * 5 < len(item.columns) * 4:
        return False
    populated = sum(bool(cell) for row in item.rows for cell in row)
    return populated * 4 >= len(item.rows) * len(item.columns) * 3
