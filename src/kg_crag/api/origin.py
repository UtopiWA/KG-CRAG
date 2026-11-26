"""本地工作台接口的同源边界。"""

from fastapi import Request

from kg_crag.application.services import ApplicationServiceError
from kg_crag.models import ApplicationErrorCode


def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
    if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
        raise ApplicationServiceError(
            ApplicationErrorCode.VALIDATION,
            "工作台只接受同源浏览器请求。",
            status_code=403,
        )
