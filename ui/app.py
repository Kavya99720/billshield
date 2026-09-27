"""Streamlit reviewer console. Talks to the BillShield API over httpx only; imports
nothing from app/ (NFR-07). Covers sign-in, upload, extraction correction, the findings
list with the FR-31 summary card, approve/reject, letter view, and a review queue
(FR-30, FR-32). Amounts are never computed here — they come from the API's `totals`
(rules.compute_totals, FR-16/FR-31); this module only formats paise as rupees for
display.

The actor comes only from the signed-in reviewer session (SEC-21): there is no free-text
actor field any more. `SESSION_COOKIE_NAME` mirrors app.accounts.COOKIE_NAME by value —
duplicated deliberately rather than imported, since this module must not import app/.

Config from the environment (python-dotenv, SEC-08): API_BASE (default
http://127.0.0.1:8000). Talking to a plain-http localhost API needs
SESSION_COOKIE_SECURE=false in the API's own .env — that is a server-side setting, not
read here.
"""
from __future__ import annotations

import base64
import json
import os
from typing import Optional

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000")
SESSION_COOKIE_NAME = "bs_session"

TYPE_LABELS = {
    "package_overcharge": "Package overcharge",
    "package_inclusion_billed_separately": "Package inclusion billed separately",
    "package_match_needs_review": "Package match needs review",
    "room_rent_cap_breach": "Room rent cap breach",
    "estimated_proportionate_deduction": "Estimated proportionate deduction",
    "possible_duplicate": "Possible duplicate charge",
    "possible_non_payable": "Possibly not payable",
    "request_itemisation": "Itemisation requested",
    "not_checked": "Not checked",
    "rate_above_schedule": "Rate above schedule",
    "suspicious_instruction_in_document": "Suspicious instruction detected in document",
}

_STATUS_LEAD = {
    400: "Invalid input.",
    401: "Not signed in or session expired.",
    404: "Not found.",
    409: "This action isn't allowed in the case's current state.",
    503: "AI explanation unavailable; rules-only findings kept.",
}


# ---------------------------------------------------------------- API access


def rupees(paise: int) -> str:
    """Format integer paise as rupees, integer arithmetic only (POLICY §2, display only —
    amounts themselves are computed in rules.py, never here)."""
    if paise is None:
        return "—"
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    rupees_part, sub_paise = paise // 100, paise % 100
    digits = str(rupees_part)
    if len(digits) <= 3:
        grouped = digits
    else:
        head, tail = digits[:-3], digits[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        grouped = ",".join(parts) + "," + tail
    return f"{sign}Rs {grouped}.{sub_paise:02d}"


def _friendly(status: Optional[int], body: object) -> str:
    detail = ""
    fields = None
    if isinstance(body, dict):
        detail = str(body.get("detail") or "")
        fields = body.get("fields")
    if status == 403:
        # The server's own detail is reviewer-facing here: the four-eyes rule (§2),
        # a missing/invalid CSRF token (SEC-17), or a non-reviewer role (SEC-15).
        message = detail or "Not permitted."
    else:
        lead = _STATUS_LEAD.get(status, f"Request failed (status {status}).")
        message = lead if not detail else f"{lead} {detail}"
    if fields:
        message += f" (fields: {', '.join(str(f) for f in fields)})"
    return message


def _session_headers(write: bool) -> dict:
    """Cookie on every call (reads accept a session, SEC-01); X-CSRF-Token added only
    for state-changing calls (SEC-17). No API key, no X-Actor-Id (SEC-21)."""
    headers = {}
    cookie = st.session_state.get("session_cookie")
    if cookie:
        headers["Cookie"] = f"{SESSION_COOKIE_NAME}={cookie}"
    if write:
        csrf = st.session_state.get("csrf_token")
        if csrf:
            headers["X-CSRF-Token"] = csrf
    return headers


def api_call(method: str, path: str, *, json_body: Optional[dict] = None) -> dict:
    """A single request to the API. Never raises: returns {ok, status, data | message}.
    Timeout is generous on /analyse (AI-02's 120s + one retry)."""
    timeout = 300.0 if path.endswith("/analyse") else 30.0
    headers = _session_headers(write=method.upper() != "GET")
    try:
        response = httpx.request(method, f"{API_BASE}{path}", json=json_body, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        return {"ok": False, "status": None, "message": f"API not reachable at {API_BASE}: {exc}"}
    try:
        body = response.json() if response.content else None
    except ValueError:
        body = None
    if 200 <= response.status_code < 300:
        return {"ok": True, "status": response.status_code, "data": body}
    return {"ok": False, "status": response.status_code, "message": _friendly(response.status_code, body), "data": body}


def run_action(key: str, method: str, path: str, *, json_body: Optional[dict] = None) -> dict:
    """Runs a write/read action with the busy flag set for its duration, and stores the
    result in session_state so it survives reruns."""
    st.session_state.busy = True
    with st.spinner("Working..."):
        result = api_call(method, path, json_body=json_body)
    st.session_state.busy = False
    st.session_state.results[key] = result
    return result


def _table(rows: list[dict]) -> list[dict]:
    return [{k: str(v) for k, v in row.items()} for row in rows]


def _case_detail_or_none(detail: object) -> Optional[dict]:
    """Defensively normalizes a CaseDetailOut payload (app/schemas.py): shows a friendly
    error and returns None if the shape doesn't match, instead of crashing on a missing
    key. Fills in defaults for any field that's absent."""
    if not isinstance(detail, dict) or "case" not in detail or not isinstance(detail["case"], dict):
        st.error("Unexpected response from the API (missing case data).")
        return None
    detail.setdefault("bill_lines", [])
    detail.setdefault("findings", [])
    detail.setdefault("totals", {})
    detail.setdefault("gate_reasons", [])
    return detail


# ---------------------------------------------------------------- sign-in (FR-32, FR-33)


def signed_in() -> bool:
    return bool(st.session_state.get("session_cookie"))


def _login(username: str, password: str) -> None:
    """POST /auth/login directly (not via api_call/run_action) so the session cookie
    from the response can be captured — no header is sent on this call (FR-32)."""
    st.session_state.busy = True
    with st.spinner("Signing in..."):
        try:
            response = httpx.request(
                "POST", f"{API_BASE}/auth/login", json={"username": username, "password": password}, timeout=30.0,
            )
        except httpx.HTTPError as exc:
            result = {"ok": False, "message": f"API not reachable at {API_BASE}: {exc}"}
        else:
            try:
                body = response.json() if response.content else None
            except ValueError:
                body = None
            if response.status_code == 200 and isinstance(body, dict):
                cookie = response.cookies.get(SESSION_COOKIE_NAME)
                if cookie:
                    st.session_state.session_cookie = cookie
                    st.session_state.csrf_token = body.get("csrf_token")
                    st.session_state.username = body.get("username")
                    st.session_state.display_name = body.get("display_name")
                    st.session_state.role = body.get("role")
                result = {"ok": True, "status": response.status_code, "data": body}
            else:
                result = {"ok": False, "status": response.status_code, "message": _friendly(response.status_code, body)}
    st.session_state.busy = False
    st.session_state.results["login"] = result


def _logout() -> None:
    run_action("logout", "POST", "/auth/logout")
    for key in ("session_cookie", "csrf_token", "username", "display_name", "role"):
        st.session_state.pop(key, None)
    st.session_state.results.pop("login", None)


def _login_form() -> None:
    st.title("BillShield")
    st.subheader("Sign in")
    username = st.text_input("Username", key="login_username")
    password = st.text_input("Password", type="password", key="login_password")
    if st.button("Sign in", key="login_btn", disabled=busy()):
        if not username.strip() or not password:
            st.warning("Enter a username and password.")
        else:
            _login(username.strip(), password)
            if signed_in():
                st.rerun()  # so the tabs render immediately, in this same interaction

    result = st.session_state.results.get("login")
    if result is not None and not result["ok"]:
        st.error(result["message"])


# ---------------------------------------------------------------- state


def _init_state() -> None:
    st.session_state.setdefault("busy", False)
    st.session_state.setdefault("results", {})
    st.session_state.setdefault("known_case_ids", [])
    st.session_state.setdefault("case_id", None)


def busy() -> bool:
    return bool(st.session_state.busy)


# ---------------------------------------------------------------- tabs


def _tab_upload() -> None:
    st.subheader("Upload a bill")
    policies_result = api_call("GET", "/policies")
    if not policies_result["ok"]:
        st.error(policies_result["message"])
        policies = []
    elif not isinstance(policies_result.get("data"), list):
        st.error("Unexpected response from the API (expected a list of policies).")
        policies = []
    else:
        policies = policies_result["data"]

    if not policies:
        st.info("No policies loaded yet. Ask an admin to load one via POST /admin/policies.")
        return

    labels = [f"{p.get('scheme', '?')} · {p.get('title', '?')} · {p.get('version', '?')}" for p in policies]
    choice = st.selectbox("Policy / scheme", options=range(len(policies)), format_func=lambda i: labels[i], key="upload_policy")
    policy_id = policies[choice].get("id")

    upload_file = st.file_uploader("Bill file (.json or .pdf)", type=["json", "pdf"], key="upload_file")

    if st.button("Upload", key="upload_btn", disabled=busy() or upload_file is None):
        body: dict = {"policy_id": policy_id}
        raw = upload_file.getvalue()
        if upload_file.name.lower().endswith(".pdf"):
            body["pdf_base64"] = base64.b64encode(raw).decode("ascii")
        else:
            try:
                body["bill"] = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                st.error(f"Could not parse the bill JSON: {exc}")
                body = None
        if body is not None:
            result = run_action("upload", "POST", "/cases", json_body=body)
            # POST /cases returns CaseOut directly (app/schemas.py) — not wrapped.
            case = result.get("data") if result["ok"] else None
            if isinstance(case, dict) and "id" in case:
                st.session_state.known_case_ids.append(case["id"])
                st.session_state.case_id = case["id"]

    result = st.session_state.results.get("upload")
    if result is not None:
        if not result["ok"]:
            st.error(result["message"])
        else:
            case = result.get("data")
            if not isinstance(case, dict) or "id" not in case:
                st.error("Unexpected response from the API when creating the case.")
            else:
                st.success(
                    f"Case {case['id']} created ({case.get('patient_ref', '?')}) "
                    f"— status: {case.get('status', '?')}"
                )
                if case.get("status") == "extraction_mismatch":
                    _correction_form(case["id"])


def _correction_form(case_id: int) -> None:
    detail_result = api_call("GET", f"/cases/{case_id}")
    if not detail_result["ok"]:
        st.error(detail_result["message"])
        return
    detail = _case_detail_or_none(detail_result.get("data"))
    if detail is None:
        return
    st.warning("Extraction gate failed — please correct a line:")
    for reason in detail["gate_reasons"]:
        st.write(f"- {reason}")

    lines = detail["bill_lines"]
    if not lines:
        st.info("No bill lines to correct.")
        return
    st.dataframe(_table(lines), width="stretch")

    line_labels = [f"Line {l.get('line_no', '?')}: {l.get('description', '')}" for l in lines]
    line_choice = st.selectbox(
        "Line to correct", options=range(len(lines)), format_func=lambda i: line_labels[i], key="correction_line",
    )
    selected_line = lines[line_choice]
    col1, col2, col3 = st.columns(3)
    amount = col1.number_input("Amount paise (-1 = unchanged)", value=-1, step=1, key="corr_amount")
    quantity = col2.number_input("Quantity (-1 = unchanged)", value=-1, step=1, key="corr_quantity")
    rate = col3.number_input("Rate paise (-1 = unchanged)", value=-1, step=1, key="corr_rate")
    reason = st.text_input("Reason (required)", key="corr_reason")

    if st.button("Submit correction", key="corr_submit", disabled=busy()):
        if not reason.strip():
            st.warning("A reason is required.")
        else:
            body = {"reason": reason}
            if amount != -1:
                body["amount_paise"] = int(amount)
            if quantity != -1:
                body["quantity"] = int(quantity)
            if rate != -1:
                body["rate_paise"] = int(rate)
            run_action("correction", "POST", f"/cases/{case_id}/lines/{selected_line.get('id')}/correct", json_body=body)

    corr_result = st.session_state.results.get("correction")
    if corr_result is not None:
        if not corr_result["ok"]:
            st.error(corr_result["message"])
        elif not isinstance(corr_result.get("data"), dict):
            st.error("Unexpected response from the API for the correction.")
        else:
            data = corr_result["data"]
            if data.get("gate_passed"):
                st.success("Correction applied — the extraction gate now passes.")
            else:
                st.warning("Correction applied, but the gate still fails:")
                for reason_text in data.get("gate_reasons", []):
                    st.write(f"- {reason_text}")


def _case_selector() -> Optional[int]:
    queue_result = api_call("GET", "/review-queue")
    queue_data = queue_result.get("data") if queue_result["ok"] else None
    queue_ids = [c["id"] for c in queue_data if isinstance(c, dict) and "id" in c] if isinstance(queue_data, list) else []
    options = sorted(set(st.session_state.known_case_ids) | set(queue_ids))

    if options:
        choices = options + ["Other (enter case ID)"]
        default_index = choices.index(st.session_state.case_id) if st.session_state.case_id in options else len(choices) - 1
        picked = st.selectbox("Case", options=choices, index=default_index, key="case_picker")
        if picked == "Other (enter case ID)":
            manual = st.number_input("Case ID", min_value=1, step=1, key="case_picker_manual")
            st.session_state.case_id = int(manual)
        else:
            st.session_state.case_id = int(picked)
    else:
        manual = st.number_input(
            "Case ID", min_value=1, step=1, value=st.session_state.case_id or 1, key="case_picker_manual_only",
        )
        st.session_state.case_id = int(manual)
    return st.session_state.case_id


def _tab_findings() -> None:
    st.subheader("Findings")
    case_id = _case_selector()
    if case_id is None:
        st.info("Upload a bill or select a case above.")
        return

    detail_result = api_call("GET", f"/cases/{case_id}")
    if not detail_result["ok"]:
        st.error(detail_result["message"])
        return
    detail = _case_detail_or_none(detail_result.get("data"))
    if detail is None:
        return
    case = detail["case"]
    st.write(f"Case {case.get('id', case_id)} — status: **{case.get('status', '?')}**")

    status = case.get("status")
    if status == "extraction_mismatch":
        st.warning("This case still fails the extraction gate — correct it in the Upload tab first.")
        for reason in detail["gate_reasons"]:
            st.write(f"- {reason}")
        return

    if status in ("extracted", "analysis_partial"):
        label = "Retry analysis" if status == "analysis_partial" else "Analyse"
        if status == "analysis_partial":
            st.warning("rules-only, no AI explanation")
        if st.button(label, key="analyse_btn", disabled=busy()):
            analyse_result = run_action("analyse", "POST", f"/cases/{case_id}/analyse")
            if analyse_result["ok"]:
                refreshed = _case_detail_or_none(analyse_result.get("data"))
                if refreshed is not None:
                    detail = refreshed
                    case = detail["case"]
                    status = case.get("status")
            elif analyse_result["status"] == 503:
                st.error(analyse_result["message"])

    analyse_result = st.session_state.results.get("analyse")
    if analyse_result is not None and not analyse_result["ok"] and analyse_result["status"] == 503:
        st.warning("rules-only, no AI explanation")

    totals = detail.get("totals") or {}
    st.markdown(f"### You may be overcharged {rupees(totals.get('headline_paise', 0))}")
    st.markdown(f"Possibly also {rupees(totals.get('possibly_also_paise', 0))} — needs review")
    st.write(f"Estimated proportionate deduction: {rupees(totals.get('proportionate_deduction_paise', 0))}")
    st.write(f"Itemisation requested: {rupees(totals.get('itemisation_paise', 0))}")
    st.write(f"not_checked: {totals.get('not_checked_count', 0)} items, {rupees(totals.get('not_checked_paise', 0))}")

    lines_by_id = {l["id"]: l for l in detail.get("bill_lines", []) if "id" in l}
    for finding in detail.get("findings", []):
        line = lines_by_id.get(finding.get("bill_line_id"))
        line_label = f"Line {line.get('line_no', '?')} ({line.get('description', '')})" if line else "Package-level"
        label = TYPE_LABELS.get(finding.get("type"), finding.get("type", "unknown"))
        amount = finding.get("amount_paise")
        header = f"{label} — {line_label} — {rupees(amount) if amount is not None else '—'}"
        if finding.get("type") == "suspicious_instruction_in_document":
            st.error(header)
        else:
            st.markdown(f"**{header}**")
        badge = "🟡 needs review" if finding.get("confidence") == "needs_review" else "🟢 sure"
        st.caption(f"{badge} · status: {finding.get('status', '?')}")
        st.write(finding.get("explanation") or "No AI explanation.")
        citation = " / ".join(
            p for p in (finding.get("citation_document"), finding.get("citation_section"), finding.get("citation_version")) if p
        )
        if finding.get("citation_chunk"):
            citation += f" / {finding['citation_chunk']}"
        st.caption(f"Citation: {citation}")
        st.divider()


def _tab_review() -> None:
    st.subheader("Review")
    case_id = st.session_state.case_id
    if case_id is None:
        st.info("Select a case in the Findings tab first.")
        return

    detail_result = api_call("GET", f"/cases/{case_id}")
    if not detail_result["ok"]:
        st.error(detail_result["message"])
        return
    detail = _case_detail_or_none(detail_result.get("data"))
    if detail is None:
        return
    proposed = [f for f in detail.get("findings", []) if f.get("status") == "proposed"]
    if not proposed:
        st.info("No findings awaiting review on this case.")
        return

    for finding in proposed:
        finding_id = finding.get("id")
        label = TYPE_LABELS.get(finding.get("type"), finding.get("type", "unknown"))
        amount = finding.get("amount_paise")
        st.markdown(f"**{label}** — {rupees(amount) if amount is not None else '—'}")
        st.caption(finding.get("explanation") or "No AI explanation.")
        edited = st.text_area("Edited explanation (optional)", key=f"edited_{finding_id}")
        reason = st.text_input("Reject reason (required to reject)", key=f"reason_{finding_id}")

        col1, col2 = st.columns(2)
        if col1.button("Approve", key=f"approve_{finding_id}", disabled=busy()):
            body = {"action": "approve"}
            if edited.strip():
                body["edited_explanation"] = edited
            run_action(f"review_{finding_id}", "POST", f"/findings/{finding_id}/review", json_body=body)
        if col2.button("Reject", key=f"reject_{finding_id}", disabled=busy()):
            if not reason.strip():
                st.warning("A reason is required to reject.")
            else:
                body = {"action": "reject", "reason": reason}
                if edited.strip():
                    body["edited_explanation"] = edited
                run_action(f"review_{finding_id}", "POST", f"/findings/{finding_id}/review", json_body=body)

        review_result = st.session_state.results.get(f"review_{finding_id}")
        if review_result is not None:
            if not review_result["ok"]:
                st.error(review_result["message"])
            elif isinstance(review_result.get("data"), dict) and isinstance(review_result["data"].get("review"), dict):
                action = review_result["data"]["review"].get("action", "?")
                st.success(f"Finding {finding_id}: {action}d")
            else:
                st.error("Unexpected response from the API for the review.")
        st.divider()


def _tab_letter() -> None:
    st.subheader("Dispute letter")
    case_id = st.session_state.case_id
    if case_id is None:
        st.info("Select a case in the Findings tab first.")
        return

    st.info("Draft only — BillShield never sends this letter; you send it yourself.")
    col1, col2 = st.columns(2)
    if col1.button("Generate letter", key="letter_generate", disabled=busy()):
        run_action("letter_generate", "POST", f"/cases/{case_id}/letter")
    if col2.button("View letter", key="letter_view", disabled=busy()):
        run_action("letter_view", "GET", f"/cases/{case_id}/letter")

    for key in ("letter_generate", "letter_view"):
        result = st.session_state.results.get(key)
        if result is not None:
            if not result["ok"]:
                st.error(result["message"])
            elif not isinstance(result.get("data"), dict) or "content" not in result["data"]:
                st.error("Unexpected response from the API for the letter.")
            else:
                st.text(result["data"]["content"])


def _tab_queue() -> None:
    st.subheader("Review queue")
    if st.button("Refresh", key="queue_refresh", disabled=busy()):
        run_action("queue", "GET", "/review-queue")
    result = st.session_state.results.get("queue") or api_call("GET", "/review-queue")
    if not result["ok"]:
        st.error(result["message"])
        return
    if not isinstance(result.get("data"), list):
        st.error("Unexpected response from the API (expected a list of cases).")
        return
    st.dataframe(_table(result["data"]), width="stretch")


# ---------------------------------------------------------------- main


def main() -> None:
    st.set_page_config(page_title="BillShield", layout="wide")
    _init_state()

    if not signed_in():
        _login_form()
        return

    with st.sidebar:
        st.write(f"Signed in as **{st.session_state.get('display_name')}** ({st.session_state.get('role')})")
        if st.button("Sign out", key="logout_btn", disabled=busy()):
            _logout()
            st.rerun()

    st.title("BillShield")
    tab_upload, tab_findings, tab_review, tab_letter, tab_queue = st.tabs(
        ["Upload", "Findings", "Review", "Letter", "Review queue"]
    )
    with tab_upload:
        _tab_upload()
    with tab_findings:
        _tab_findings()
    with tab_review:
        _tab_review()
    with tab_letter:
        _tab_letter()
    with tab_queue:
        _tab_queue()


main()
