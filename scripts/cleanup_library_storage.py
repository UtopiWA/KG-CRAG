"""通过运行中的工作台安全回收旧索引；默认只预览，不离线绕过并发保护。"""

from __future__ import annotations

import argparse
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:7860")
    parser.add_argument("--apply", action="store_true", help="实际删除；默认仅预览")
    args = parser.parse_args()
    parsed = urlparse(args.url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost"}:
        parser.error("仅支持本机工作台 URL")
    url = args.url.rstrip("/") + "/v1/library/maintenance/cleanup"
    if args.apply:
        url += "?apply=true"
    request = Request(url, data=b"", method="POST")  # noqa: S310 — 已限制为本机 HTTP(S)
    try:
        with urlopen(request, timeout=60) as response:  # noqa: S310 — 已限制为本机 HTTP(S)
            payload = json.load(response)
    except (HTTPError, URLError, TimeoutError, ValueError):
        print("无法完成维护；请先启动工作台，不会绕过服务直接删除索引。")
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if payload.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
