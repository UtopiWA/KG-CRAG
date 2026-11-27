"""有界的 PDF 原始表格浏览与原文定位。"""

import re
import unicodedata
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

    needle = normalize(re.sub(r"(?:…|\.{3})\s*$", "", quote))
    if len(needle) < 8:
        return {"page": None, "regions": []}
    # 记录每个原生词的字符位置，完整匹配之后再投影坐标，避免共用前缀误标。
    words: list[tuple[int, int, int, tuple[float, float, float, float]]] = []
    pieces: list[str] = []
    offset = 0
    with _PDF_TABLE_LOCK, pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        for number in range(max(1, first), min(last, document.page_count) + 1):
            for word in document[number - 1].get_text("words"):
                text = normalize(word[4])
                if text:
                    pieces.append(text)
                    words.append((offset, offset + len(text), number, tuple(word[:4])))
                    offset += len(text)
        start = "".join(pieces).find(needle)
        if start < 0:
            return {"page": None, "regions": []}
        matches = [
            (number, box)
            for left, right, number, box in words
            if left < start + len(needle) and right > start
        ]
        page_number = matches[0][0]
        return {
            "page": page_number,
            "regions": [
                {"x0": b[0], "y0": b[1], "x1": b[2], "y1": b[3]}
                for number, b in matches
                if number == page_number
            ][:2000],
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
