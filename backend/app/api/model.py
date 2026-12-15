"""Expose the loaded classifier's supported labels to app clients."""

import json
from http.client import HTTPException as UpstreamHTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from app.core.config import settings


router = APIRouter(tags=["model"])


class SupportedClassesResponse(BaseModel):
    version_name: str = Field(min_length=1)
    classes: list[str] = Field(min_length=1)


@router.get(
    "/model/classes",
    response_model=SupportedClassesResponse,
    responses={204: {"description": "Class list unchanged"}, 503: {"description": "Class list unavailable"}},
)
def supported_classes(response: Response, version_name: str | None = None) -> SupportedClassesResponse | Response:
    headers = {"Cache-Control": "no-store"}
    url = settings.classification_api_url.rstrip("/") + "/model/classes"
    if version_name is not None:
        url += "?" + urlencode({"version_name": version_name})
    try:
        with urlopen(url, timeout=5) as upstream:
            if upstream.status == 204:
                return Response(status_code=204, headers=headers)
            classes = SupportedClassesResponse.model_validate(json.load(upstream))
    except (OSError, ValueError, UpstreamHTTPException) as error:
        raise HTTPException(status_code=503, detail="Supported plants are temporarily unavailable.", headers=headers) from error
    response.headers.update(headers)
    return classes
