from pathlib import Path
from types import SimpleNamespace

import pymupdf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kg_crag.api.library import create_library_router


def test_pdf_table_browser_reads_source_and_calculates(tmp_path: Path) -> None:
    path = tmp_path / "table.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 75), "Table 1: Accuracy")
    page.draw_rect(pymupdf.Rect(50, 90, 350, 180))
    for y in (120, 150):
        page.draw_line((50, y), (350, y))
    page.draw_line((200, 90), (200, 180))
    for x, y, text in (
        (60, 110, "Model"),
        (210, 110, "Accuracy"),
        (60, 140, "A"),
        (210, 140, "90%"),
        (60, 170, "B"),
        (210, 170, "80%"),
    ):
        page.insert_text((x, y), text)
    document.save(path)
    document.close()

    class Library:
        settings = SimpleNamespace(api_request_timeout_seconds=2)

        async def pdf(self, paper_id: str) -> Path:
            assert paper_id == "paper"
            return path

    app = FastAPI()
    app.include_router(create_library_router(Library()))  # type: ignore[arg-type]
    with TestClient(app) as client:
        response = client.get(
            "/v1/library/documents/by-id/tables",
            params={
                "paper_id": "paper",
                "page": 1,
                "operation": "difference",
                "column": 1,
                "first": 0,
                "second": 1,
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["tables"][0]["columns"] == ["Model", "Accuracy"]
        assert result["calculation"]["difference"] == "10"
        assert result["calculation"]["unit"] == "百分点"
        location = client.get(
            "/v1/library/documents/by-id/locate",
            params={"paper_id": "paper", "page": 1, "quote": "Table 1: Accuracy"},
        )
        assert location.status_code == 200
        assert location.json()["page"] == 1
        assert location.json()["regions"]
        assert (
            client.get(
                "/v1/library/documents/by-id/tables",
                params={
                    "paper_id": "paper",
                    "page": 501,
                },
            ).status_code
            == 422
        )
