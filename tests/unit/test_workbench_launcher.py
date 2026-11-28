"""本地启动器对前端产物和端口的检查。"""

import os
import runpy
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "start_workbench.py"


def test_launcher_reuses_current_bundle_and_detects_changed_source(tmp_path: Path) -> None:
    launcher = runpy.run_path(str(SCRIPT))
    source = tmp_path / "App.vue"
    source.write_text("fixture", encoding="utf-8")
    assert not launcher["frontend_is_current"](tmp_path)

    assets = tmp_path / "dist" / "assets"
    assets.mkdir(parents=True)
    (assets / "app.js").write_text("fixture", encoding="utf-8")
    index = assets.parent / "index.html"
    index.write_text("fixture", encoding="utf-8")
    os.utime(source, (1, 1))
    os.utime(index, (2, 2))
    assert launcher["prepare_frontend"](tmp_path) == assets.parent

    os.utime(source, (3, 3))
    assert not launcher["frontend_is_current"](tmp_path)


def test_launcher_rejects_ports_outside_valid_range(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = runpy.run_path(str(SCRIPT))
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--port", "70000"])
    with pytest.raises(SystemExit) as raised:
        launcher["main"]()
    assert raised.value.code == 2


def test_launcher_rejects_unbounded_qdrant_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = runpy.run_path(str(SCRIPT))
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--live", "--qdrant-wait", "181"])
    with pytest.raises(SystemExit) as raised:
        launcher["main"]()
    assert raised.value.code == 2
