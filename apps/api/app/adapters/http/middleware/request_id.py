"""Request id + log context propagation middleware."""
from __future__ import annotations

import logging
import uuid
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)


class RequestIdMiddleware(BaseHTTPMiddleware):
    HEADER = "x-request-id"

    async def dispatch(self, request: Request, call_next: Callable):
        rid = request.headers.get(self.HEADER) or str(uuid.uuid4())
        request.state.request_id = rid
        logger.debug("%s %s request_id=%s", request.method, request.url.path, rid)
        response: Response = await call_next(request)
        response.headers[self.HEADER] = rid
        return response
