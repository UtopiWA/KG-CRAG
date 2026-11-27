# mypy: disable-error-code="no-untyped-call"
"""从数字 PDF 读取可靠的网格、图注和页内坐标。"""

import re
from collections import Counter
from collections.abc import Iterable
from itertools import pairwise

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
_NUMERIC_CELL = re.compile(
    r"^(?:[+-]?\d[\d,.]*(?:\s*±\s*[\d.]+)?%?[*\u2020\u2021]*|N\.?A\.?|[-\u2013\u2014])$",
    re.I,
)
Word = tuple[float, float, float, float, str]
Cell = tuple[str, Box]


def _aligned_table(page: pymupdf.Page, clip: Box) -> PageStructure | None:
    """按重复数字列中心恢复无边框表格，避免文本策略把跨列表头切碎。"""
    words: list[Word] = [tuple(word[:5]) for word in page.get_text("words", clip=clip)]
    if len(words) > 5000:
        return None
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda item: (item[1], item[0])):
        line = next((line for line in reversed(lines[-3:]) if abs(line[0][1] - word[1]) < 3), None)
        if line is None:
            lines.append([word])
        else:
            line.append(word)
    rows: list[list[Cell]] = []
    for line in lines:
        groups: list[list[Word]] = []
        for word in sorted(line, key=lambda item: item[0]):
            if not groups or word[0] - groups[-1][-1][2] > 8:
                groups.append([word])
            else:
                groups[-1].append(word)
        rows.append(
            [
                (
                    " ".join(word[4] for word in group),
                    (
                        group[0][0],
                        min(word[1] for word in group),
                        group[-1][2],
                        max(word[3] for word in group),
                    ),
                )
                for group in groups
            ]
        )
    numeric = [
        row for row in rows if len(row) >= 2 and all(_NUMERIC_CELL.fullmatch(c[0]) for c in row[1:])
    ]
    if len(numeric) < 2:
        return None
    count, _ = Counter(len(row) for row in numeric).most_common(1)[0]
    if not 2 <= count <= _MAX_COLUMNS:
        return None
    prototype = next(row for row in numeric if len(row) == count)
    centers = [(box[0] + box[2]) / 2 for _, box in prototype]
    tolerance = min(8.0, min(b - a for a, b in pairwise(centers)) / 5)
    body = [
        row
        for row in numeric
        if len(row) == count
        and all(
            abs((box[0] + box[2]) / 2 - centers[i]) <= tolerance
            for i, (_, box) in enumerate(row)
            if i > 0
        )
    ]
    if len(body) < 2 or len(body) > _MAX_ROWS:
        return None
    first_y = body[0][0][1][1]
    headers = [row for row in rows if len(row) > 1 and 0 < first_y - row[0][1][1] <= 45][-2:]
    if not headers:
        return None
    columns: list[str] = []
    for center in centers:
        labels = [
            min(row, key=lambda cell: abs((cell[1][0] + cell[1][2]) / 2 - center))[0]
            for row in headers
        ]
        columns.append(" / ".join(dict.fromkeys(labels)))
    cells = [cell for row in [*headers, *body] for cell in row]
    if any(len(text) > _MAX_CELL_CHARS for text, _ in cells):
        return None
    return PageStructure(
        kind="table",
        columns=columns,
        rows=[[text for text, _ in row] for row in body],
        bbox=_bbox(
            (
                min(b[0] for _, b in cells),
                min(b[1] for _, b in cells),
                max(b[2] for _, b in cells),
                max(b[3] for _, b in cells),
            )
        ),
    )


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


def _tables(
    page: pymupdf.Page,
    *,
    strategy: str = "lines_strict",
    clip: Box | None = None,
) -> list[PageStructure]:
    items: list[PageStructure] = []
    try:
        finder = page.find_tables(
            strategy=strategy,
            clip=clip,
            min_words_vertical=2,
            min_words_horizontal=1,
        )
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
    # 无边框表格仅在表注附近按文字对齐识别，避免把整页双栏正文当成表格。
    if not structures:
        captions = [
            box
            for text, box in text_blocks
            if CAPTION.match(text.strip()) and text.strip().casefold().startswith(("table", "表"))
        ]
        for box in captions[:2]:
            previous = max((b[3] for b in captions if b[3] < box[1]), default=0.0)
            following = min(
                (b[1] for b in captions if b[1] > box[3]), default=float(page.rect.height)
            )
            regions = [
                (0.0, max(previous, box[1] - 320), float(page.rect.width), box[1]),
                (0.0, box[3], float(page.rect.width), min(following, box[3] + 320)),
            ]
            for region in regions:
                aligned = _aligned_table(page, region)
                candidates = [aligned] if aligned else _tables(page, strategy="text", clip=region)
                for candidate in candidates:
                    numeric_rows = sum(
                        any(re.search(r"\d", cell) for cell in row) for row in candidate.rows
                    )
                    if (
                        numeric_rows >= 2
                        and _credible_unlabelled_table(candidate)
                        and not any(item.bbox == candidate.bbox for item in structures)
                    ):
                        structures.append(candidate)
    structures = structures[:_MAX_ITEMS]
    # 表注可能在上方或下方；按每张表的最近表注分配，避免先遍历的表注抢占相邻表。
    table_captions = [
        (text, _bbox(box))
        for text, box in text_blocks
        if CAPTION.match(text) and text.casefold().startswith(("table", "表"))
    ]
    for table_index, item in enumerate(structures):
        if item.bbox is None:
            continue
        table_box = item.bbox
        matches: list[tuple[float, str, BoundingBox]] = []
        for text, position in table_captions:
            overlap = min(table_box.x1, position.x1) - max(table_box.x0, position.x0)
            if overlap < 0.5 * min(table_box.x1 - table_box.x0, position.x1 - position.x0):
                continue
            above = table_box.y1 <= position.y0 + 2
            below = table_box.y0 >= position.y1 - 2
            if above or below:
                gap = max(0.0, position.y0 - table_box.y1 if above else table_box.y0 - position.y1)
                if gap <= 70:
                    matches.append((gap + (0 if above else 18), text, position))
        matches.sort(key=lambda entry: entry[0])
        if matches and (len(matches) == 1 or matches[1][0] - matches[0][0] >= 8):
            _, text, position = matches[0]
            structures[table_index] = item.model_copy(
                update={
                    "caption": " ".join(text.split())[:800],
                    "caption_bbox": position,
                }
            )
    used_images: set[int] = set()
    for text, box in text_blocks:
        match = CAPTION.match(text)
        if match is None:
            continue
        caption = " ".join(text.split())[:800]
        caption_box = _bbox(box)
        label = match[1].casefold()
        if label in {"table", "表"}:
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
