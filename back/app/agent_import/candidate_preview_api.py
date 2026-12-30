"""HTTP reads for unpublished, version-pinned candidate data."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.agent_import.authorization import guard_workspace_request
from app.agent_import.candidate_preview import PreviewSection, preview_candidate, preview_spectrum, require_preview_candidate
from app.agent_import.case_service import get_case_service
from app.agent_import.errors import AgentImportError
from app.agent_import.local_sessions import check_resource


router = APIRouter(tags=["agent-preview"], dependencies=[Depends(guard_workspace_request)])


def _read(case_id, version, candidate_sha256, request, response, callback):
    response.headers["Cache-Control"] = "private, no-store"
    check_resource(request, "case", case_id)
    service = get_case_service()
    try:
        case = service.get_case(case_id)
        require_preview_candidate(case, version, candidate_sha256)
        result = callback(case)
        require_preview_candidate(service.get_case(case_id), version, candidate_sha256)
        return result
    except AgentImportError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}, headers={"Cache-Control": "private, no-store"}) from exc


@router.get("/agent-import-cases/{case_id}/preview")
def get_candidate_preview(
    case_id: str, request: Request, response: Response,
    version: int = Query(ge=1), candidate_sha256: str = Query(pattern=r"^[0-9a-f]{64}$"),
    section: PreviewSection = "matches", page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=50), search: str = Query(default="", max_length=200),
):
    return _read(case_id, version, candidate_sha256, request, response,
                 lambda case: preview_candidate(case, section=section, page=page, page_size=page_size, search=search))


@router.get("/agent-import-cases/{case_id}/preview/spectrum")
def get_candidate_spectrum(
    case_id: str, request: Request, response: Response,
    version: int = Query(ge=1), candidate_sha256: str = Query(pattern=r"^[0-9a-f]{64}$"),
    spectrum_id: str = Query(min_length=1, max_length=1000),
):
    return _read(case_id, version, candidate_sha256, request, response, lambda case: preview_spectrum(case, spectrum_id))
