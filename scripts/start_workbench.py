"""在本机同一端口启动 Vue 工作台与 FastAPI。"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def frontend_is_current(ui: Path) -> bool:
    index = ui / "dist" / "index.html"
    if not index.is_file() or not any((index.parent / "assets").glob("*.js")):
        return False
    sources = {".css", ".html", ".js", ".json", ".mjs", ".ts", ".vue"}
    output_time = index.stat().st_mtime_ns
    candidates = [*ui.iterdir(), *(ui / "src").rglob("*"), *(ui / "public").rglob("*")]
    return all(
        path.stat().st_mtime_ns <= output_time
        for path in candidates
        if path.is_file() and path.suffix in sources and not path.name.endswith(".test.ts")
    )


def prepare_frontend(ui: Path) -> Path:
    if not frontend_is_current(ui):
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if npm is None:
            raise RuntimeError("需要 Node.js 和 npm 来构建工作台。")
        if not (ui / "node_modules" / "vite" / "package.json").is_file():
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ui, check=True)  # noqa: S603
        subprocess.run([npm, "run", "build"], cwd=ui, check=True)  # noqa: S603
    return ui / "dist"


def check_port(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((HOST, port))
        except OSError as exc:
            raise RuntimeError(f"端口 {port} 无法使用，可用 --port 指定其他端口。") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7860, help="本地工作台端口，默认 7860")
    parser.add_argument("--live", action="store_true", help="按本地配置启用实时问答和索引构建")
    parser.add_argument(
        "--no-start-qdrant", action="store_true", help="跳过默认本地 Qdrant 自动准备"
    )
    parser.add_argument(
        "--qdrant-wait", type=int, default=60, help="Qdrant 就绪等待秒数，1 到 180，默认 60"
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port 必须在 1 到 65535 之间")
    if not 1 <= args.qdrant_wait <= 180:
        parser.error("--qdrant-wait 必须在 1 到 180 之间")

    venv = ROOT / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    try:
        if python.is_file() and Path(sys.prefix).resolve() != venv.resolve():
            # 复用项目解释器，调用者无需先激活虚拟环境。
            return subprocess.run(  # noqa: S603
                [str(python), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=ROOT, check=False
            ).returncode

        os.chdir(ROOT)
        check_port(args.port)
        import uvicorn

        from kg_crag.api.app import create_app
        from kg_crag.application.local_startup import prepare_local_qdrant
        from kg_crag.settings import get_settings

        dist = prepare_frontend(ROOT / "ui")
        settings = get_settings().model_copy(update={"enable_live_query": args.live})
        prepare_local_qdrant(
            settings, ROOT, auto_start=not args.no_start_qdrant, wait_seconds=args.qdrant_wait
        )
        application = create_app(settings=settings, workbench_dir=dist)
        print(f"工作台 http://{HOST}:{args.port}", flush=True)
        uvicorn.run(application, host=HOST, port=args.port)
    except ModuleNotFoundError:
        print('请先安装 Python 依赖，运行 python -m pip install -e "."', file=sys.stderr)
        return 1
    except subprocess.CalledProcessError:
        print("Vue 构建未完成，请检查上方 npm 输出。", file=sys.stderr)
        return 1
    except (RuntimeError, OSError) as exc:
        print(f"启动失败。{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
