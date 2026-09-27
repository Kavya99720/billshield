"""HTTP endpoints, exactly as listed in SPEC §12. Parses requests, calls app.services
(or, for the three /auth/* routes, app.accounts directly — thin auth CRUD, no case or
finding logic), and maps domain errors to HTTP responses. No business logic lives here:
amounts come from app/rules.py (via services), LLM calls from app/agent.py / app/llm.py.

Layering (NFR-07): imports app.auth, app.accounts, app.schemas and app.services; never
app.db, app.extract, app.letters, app.models or app.llm directly.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import accounts, services
from app.auth import (
    get_session,
    require_actor,
    require_api_key,
    require_logout_session,
    require_me_session,
    require_reader,
    require_review_session,
    require_writer,
)
from app.schemas import (
    CaseDetailOut,
    CaseOut,
    CaseUpload,
    CorrectionOut,
    FindingOut,
    LetterOut,
    LineCorrection,
    LoginRequest,
    MeOut,
    PolicyLoadOut,
    PolicyOut,
    PolicyUpload,
    RateTableLoadOut,
    RateTableUpload,
    ReviewRequest,
    ReviewResultOut,
)

router = APIRouter()


def get_provider(request: Request) -> Optional[object]:
    """The LLM provider configured on the app; None means app.llm's default (the real
    Claude CLI). Tests set a FakeProvider (NFR-02)."""
    return getattr(request.app.state, "provider", None)


# ---------------------------------------------------------------- auth (FR-32-FR-34)


def _set_session_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        key=accounts.COOKIE_NAME,
        value=accounts.sign_cookie(raw_token),
        max_age=accounts.session_ttl_minutes() * 60,
        httponly=True,
        samesite="strict",
        secure=accounts.session_cookie_secure(),
        path="/",
    )


def _me_out(reviewer: object, session_row: object, raw_token: str) -> dict:
    return {
        "username": reviewer.username,
        "display_name": reviewer.display_name,
        "role": reviewer.role,
        "csrf_token": accounts.csrf_token_for(raw_token),
        "expires_at": session_row.expires_at,
    }


@router.post("/auth/login", response_model=MeOut)
def login(body: LoginRequest, response: Response, db: Session = Depends(get_session)) -> object:
    """FR-32, SEC-18, SEC-19. Every failure returns an identical 401 body; a locked
    username returns 429."""
    from fastapi import HTTPException

    try:
        reviewer = accounts.authenticate(db, body.username, body.password)
    except accounts.LoginLocked:
        db.commit()
        retry_after = accounts.login_window_minutes() * 60
        raise HTTPException(
            status_code=429, detail="too many failed attempts; try again later",
            headers={"Retry-After": str(retry_after)},
        )
    except accounts.SessionSecretUnset:
        raise HTTPException(status_code=503, detail="session_secret_unset")
    if reviewer is None:
        db.commit()
        raise HTTPException(status_code=401, detail="invalid username or password")
    raw_token, session_row = accounts.create_session(db, reviewer)
    db.commit()
    _set_session_cookie(response, raw_token)
    return _me_out(reviewer, session_row, raw_token)


@router.post("/auth/logout", status_code=204)
def logout(response: Response, resolved: tuple = Depends(require_logout_session), db: Session = Depends(get_session)) -> None:
    """FR-33."""
    reviewer, session_row = resolved
    accounts.revoke_session(db, session_row, reviewer.username)
    db.commit()
    response.delete_cookie(accounts.COOKIE_NAME, path="/")


@router.get("/auth/me", response_model=MeOut)
def me(resolved: tuple = Depends(require_me_session), request: Request = None) -> object:
    """FR-34."""
    reviewer, session_row = resolved
    raw_token = accounts.unsign_cookie(request.cookies.get(accounts.COOKIE_NAME))
    return _me_out(reviewer, session_row, raw_token)


# ---------------------------------------------------------------- cases (§12)


@router.post("/cases", response_model=CaseOut, status_code=201, dependencies=[])
def upload_case(
    body: CaseUpload,
    db: Session = Depends(get_session),
    actor: str = Depends(require_writer),
    provider: Optional[object] = Depends(get_provider),
) -> object:
    """FR-01, FR-02. Session + CSRF only (SEC-21)."""
    return services.upload_case(
        db, body.policy_id, actor, bill_json=body.bill, pdf_base64=body.pdf_base64, provider=provider,
    )


@router.get("/policies", response_model=list[PolicyOut], dependencies=[Depends(require_reader)])
def list_policies(db: Session = Depends(get_session)) -> object:
    """FR-01: policy metadata for the upload picker."""
    return services.list_policies(db)


@router.get("/cases/{case_id}", response_model=CaseDetailOut, dependencies=[Depends(require_reader)])
def get_case(case_id: int, db: Session = Depends(get_session)) -> object:
    case, lines, findings, totals, gate_reasons = services.get_case_detail(db, case_id)
    return {
        "case": case, "bill_lines": lines, "findings": findings,
        "totals": totals, "gate_reasons": gate_reasons,
    }


@router.post("/cases/{case_id}/lines/{line_id}/correct", response_model=CorrectionOut)
def correct_line(
    case_id: int,
    line_id: int,
    body: LineCorrection,
    db: Session = Depends(get_session),
    actor: str = Depends(require_writer),
) -> object:
    """FR-04. Session + CSRF only (SEC-21)."""
    changes = body.model_dump(exclude={"reason"}, exclude_none=True)
    line, gate, audit_event = services.correct_line(db, case_id, line_id, changes, body.reason, actor)
    return {
        "bill_line": line, "audit_event": audit_event,
        "gate_passed": gate.passed, "gate_reasons": gate.reasons,
    }


@router.post("/cases/{case_id}/analyse", response_model=CaseDetailOut)
def analyse(
    case_id: int,
    db: Session = Depends(get_session),
    actor: str = Depends(require_writer),
    provider: Optional[object] = Depends(get_provider),
) -> object:
    """AI-02, AI-06. Session + CSRF only (SEC-21)."""
    case = services.analyse(db, case_id, actor, provider=provider)
    _, lines, findings, totals, gate_reasons = services.get_case_detail(db, case.id)
    return {
        "case": case, "bill_lines": lines, "findings": findings,
        "totals": totals, "gate_reasons": gate_reasons,
    }


@router.get("/cases/{case_id}/findings", response_model=list[FindingOut], dependencies=[Depends(require_reader)])
def get_findings(case_id: int, db: Session = Depends(get_session)) -> object:
    return services.list_findings(db, case_id)


@router.post("/findings/{finding_id}/review", response_model=ReviewResultOut)
def review_finding(
    finding_id: int,
    body: ReviewRequest,
    db: Session = Depends(get_session),
    actor: str = Depends(require_review_session),
) -> object:
    """FR-17, FR-18, §2. Session-only; the API key can never review (SEC-12-SEC-15)."""
    finding, review = services.review_finding(
        db, finding_id, body.action, body.reason, body.edited_explanation, actor,
    )
    return {"finding": finding, "review": review}


@router.post("/cases/{case_id}/letter", response_model=LetterOut, status_code=201)
def generate_letter(
    case_id: int, db: Session = Depends(get_session), actor: str = Depends(require_writer),
) -> object:
    """FR-19. Returns the masked stored content, not the real one (SEC-09). Session +
    CSRF only (SEC-21)."""
    return services.generate_letter(db, case_id, actor)


@router.get("/cases/{case_id}/letter", response_model=LetterOut, dependencies=[Depends(require_reader)])
def view_letter(case_id: int, db: Session = Depends(get_session)) -> object:
    """SEC-09: real case_identity details are substituted only in this response."""
    letter, filled_content = services.view_letter(db, case_id)
    return {
        "id": letter.id, "case_id": letter.case_id, "finding_ids": letter.finding_ids,
        "content": filled_content, "status": letter.status, "generated_at": letter.generated_at,
    }


@router.get("/review-queue", response_model=list[CaseOut], dependencies=[Depends(require_reader)])
def get_review_queue(db: Session = Depends(get_session)) -> object:
    """FR-20."""
    return services.review_queue(db)


@router.post(
    "/admin/rate-tables", response_model=RateTableLoadOut, status_code=201,
    dependencies=[Depends(require_api_key)],
)
def load_rate_table(
    body: RateTableUpload, db: Session = Depends(get_session), actor: str = Depends(require_actor),
) -> object:
    """FR-26. API key + X-Actor-Id (SEC-01) — the only routes still using this path."""
    table, count = services.load_rate_table_csv(
        db, body.csv_text, body.scheme, body.effective_from, body.effective_to, body.source_file, actor,
    )
    return {"rate_table": table, "entry_count": count}


@router.post(
    "/admin/policies", response_model=PolicyLoadOut, status_code=201,
    dependencies=[Depends(require_api_key)],
)
def load_policy(
    body: PolicyUpload, db: Session = Depends(get_session), actor: str = Depends(require_actor),
) -> object:
    """FR-26."""
    policy, chunk_count = services.load_policy_document(
        db, body.text, body.scheme, body.effective_from, body.effective_to, body.source_file, actor,
        limits=body.limits,
    )
    return {"policy": policy, "chunk_count": chunk_count}


# ---------------------------------------------------------------- error handlers (§12, AI-06)


def install_error_handlers(app: FastAPI) -> None:
    """Map every app.services domain error to its SPEC §12 status code. Bodies carry only
    a message/error_code — never bill text or PHI (SEC-07)."""

    @app.exception_handler(services.NotFound)
    async def _not_found(request: Request, exc: services.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(services.Forbidden)
    async def _forbidden(request: Request, exc: services.Forbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.exception_handler(services.Conflict)
    async def _conflict(request: Request, exc: services.Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(services.BadRequest)
    async def _bad_request(request: Request, exc: services.BadRequest) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(services.Unavailable)
    async def _unavailable(request: Request, exc: services.Unavailable) -> JSONResponse:
        """AI-06: {detail, case_id}."""
        detail = f"AI explanation unavailable ({exc.error_code}); rules-only findings kept"
        return JSONResponse(status_code=503, content={"detail": detail, "case_id": exc.case_id})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        """400, not FastAPI's default 422 — SPEC §12 lists only 400 for bad input, and the
        default body echoes submitted values, which could leak PHI (SEC-07)."""
        fields = [".".join(str(p) for p in error["loc"]) for error in exc.errors()]
        return JSONResponse(status_code=400, content={"detail": "invalid request", "fields": fields})
