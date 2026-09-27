"""Streamlit reviewer console. Talks to the BillShield API over httpx only; imports
nothing from app/ (NFR-07). Covers upload, extraction correction, the findings list with
the FR-31 summary card, approve/reject, letter view, and a review queue (FR-30). Amounts
are never computed here — they come from the API's `totals` (rules.compute_totals,
FR-16/FR-31); this module only formats paise as rupees for display.

Config from the environment (python-dotenv, SEC-08): API_BASE (default
http://127.0.0.1:8000) and BILLSHIELD_API_KEY.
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
API_KEY = os.environ.get("BILLSHIELD_API_KEY", "")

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
    401: "Invalid or missing API key.",
    403: "Four-eyes rule: you uploaded this case, so a different reviewer must approve or reject its findings.",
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
    lead = _STATUS_LEAD.get(status, f"Request failed (status {status}).")
    message = lead if not detail else f"{lead} {detail}"
    if fields:
        message += f" (fields: {', '.join(str(f) for f in fields)})"
    return message


def _headers(actor: Optional[str]) -> dict:
    headers = {"X-API-Key": API_KEY}
    if actor:
        headers["X-Actor-Id"] = actor
    return headers


def api_call(method: str, path: str, *, json_body: Optional[dict] = None, actor: Optional[str] = None) -> dict:
    """A single request to the API. Never raises: returns {ok, status, data | message}.
    Timeout is generous on /analyse (AI-02's 120s + one retry)."""
    timeout = 300.0 if path.endswith("/analyse") else 30.0
    try:
        response = httpx.request(
            method, f"{API_BASE}{path}", json=json_body, headers=_headers(actor), timeout=timeout,
        )
    except httpx.HTTPError as exc:
        return {"ok": False, "status": None, "message": f"API not reachable at {API_BASE}: {exc}"}
    try:
        body = response.json() if response.content else None
    except ValueError:
        body = None
    if 200 <= response.status_code < 300:
        return {"ok": True, "status": response.status_code, "data": body}
    return {"ok": False, "status": response.status_code, "message": _friendly(response.status_code, body), "data": body}


def run_action(key: str, method: str, path: str, *, json_body: Optional[dict] = None, actor: Optional[str] = None) -> dict:
    """Runs a write/read action with the busy flag set for its duration, and stores the
    result in session_state so it survives reruns."""
    st.session_state.busy = True
    with st.spinner("Working..."):
        result = api_call(method, path, json_body=json_body, actor=actor)
    st.session_state.busy = False
    st.session_state.results[key] = result
    return result


def _table(rows: list[dict]) -> list[dict]:
    return [{k: str(v) for k, v in row.items()} for row in rows]


# ---------------------------------------------------------------- state


def _init_state() -> None:
    st.session_state.setdefault("actor", "")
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
    else:
        policies = policies_result["data"] or []

    if not policies:
        st.info("No policies loaded yet. Ask an admin to load one via POST /admin/policies.")
        return

    labels = [f"{p['scheme']} · {p['title']} · {p['version']}" for p in policies]
    choice = st.selectbox("Policy / scheme", options=range(len(policies)), format_func=lambda i: labels[i], key="upload_policy")
    policy_id = policies[choice]["id"]

    upload_file = st.file_uploader("Bill file (.json or .pdf)", type=["json", "pdf"], key="upload_file")

    if st.button("Upload", key="upload_btn", disabled=busy() or upload_file is None):
        actor = st.session_state.actor
        if not actor.strip():
            st.warning("Enter who you're signed in as in the sidebar before uploading.")
        else:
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
                result = run_action("upload", "POST", "/cases", json_body=body, actor=actor)
                if result["ok"]:
                    case = result["data"]["case"]
                    st.session_state.known_case_ids.append(case["id"])
                    st.session_state.case_id = case["id"]

    result = st.session_state.results.get("upload")
    if result is not None:
        if not result["ok"]:
            st.error(result["message"])
        else:
            case = result["data"]["case"]
            st.success(f"Case {case['id']} created ({case['patient_ref']}) — status: {case['status']}")
            if case["status"] == "extraction_mismatch":
                _correction_form(case["id"])


def _correction_form(case_id: int) -> None:
    detail_result = api_call("GET", f"/cases/{case_id}")
    if not detail_result["ok"]:
        st.error(detail_result["message"])
        return
    detail = detail_result["data"]
    st.warning("Extraction gate failed — please correct a line:")
    for reason in detail["gate_reasons"]:
        st.write(f"- {reason}")

    lines = detail["bill_lines"]
    st.dataframe(_table(lines), use_container_width=True)

    line_labels = [f"Line {l['line_no']}: {l['description']}" for l in lines]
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
        actor = st.session_state.actor
        if not actor.strip():
            st.warning("Enter who you're signed in as in the sidebar first.")
        elif not reason.strip():
            st.warning("A reason is required.")
        else:
            body = {"reason": reason}
            if amount != -1:
                body["amount_paise"] = int(amount)
            if quantity != -1:
                body["quantity"] = int(quantity)
            if rate != -1:
                body["rate_paise"] = int(rate)
            run_action(
                "correction", "POST", f"/cases/{case_id}/lines/{selected_line['id']}/correct",
                json_body=body, actor=actor,
            )

    corr_result = st.session_state.results.get("correction")
    if corr_result is not None:
        if not corr_result["ok"]:
            st.error(corr_result["message"])
        else:
            data = corr_result["data"]
            if data["gate_passed"]:
                st.success("Correction applied — the extraction gate now passes.")
            else:
                st.warning("Correction applied, but the gate still fails:")
                for reason_text in data["gate_reasons"]:
                    st.write(f"- {reason_text}")


def _case_selector() -> Optional[int]:
    queue_result = api_call("GET", "/review-queue")
    queue_ids = [c["id"] for c in queue_result["data"]] if queue_result["ok"] and queue_result["data"] else []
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
    detail = detail_result["data"]
    case = detail["case"]
    st.write(f"Case {case['id']} — status: **{case['status']}**")

    if case["status"] == "extraction_mismatch":
        st.warning("This case still fails the extraction gate — correct it in the Upload tab first.")
        for reason in detail["gate_reasons"]:
            st.write(f"- {reason}")
        return

    if case["status"] in ("extracted", "analysis_partial"):
        label = "Retry analysis" if case["status"] == "analysis_partial" else "Analyse"
        if case["status"] == "analysis_partial":
            st.warning("rules-only, no AI explanation")
        if st.button(label, key="analyse_btn", disabled=busy()):
            actor = st.session_state.actor
            if not actor.strip():
                st.warning("Enter who you're signed in as in the sidebar first.")
            else:
                analyse_result = run_action("analyse", "POST", f"/cases/{case_id}/analyse", actor=actor)
                if analyse_result["ok"]:
                    detail = analyse_result["data"]
                    case = detail["case"]
                elif analyse_result["status"] == 503:
                    st.error(analyse_result["message"])

    analyse_result = st.session_state.results.get("analyse")
    if analyse_result is not None and not analyse_result["ok"] and analyse_result["status"] == 503:
        st.warning("rules-only, no AI explanation")

    totals = detail["totals"]
    st.markdown(f"### You may be overcharged {rupees(totals['headline_paise'])}")
    st.markdown(f"Possibly also {rupees(totals['possibly_also_paise'])} — needs review")
    st.write(f"Estimated proportionate deduction: {rupees(totals['proportionate_deduction_paise'])}")
    st.write(f"Itemisation requested: {rupees(totals['itemisation_paise'])}")
    st.write(f"not_checked: {totals['not_checked_count']} items, {rupees(totals['not_checked_paise'])}")

    lines_by_id = {l["id"]: l for l in detail["bill_lines"]}
    for finding in detail["findings"]:
        line = lines_by_id.get(finding["bill_line_id"])
        line_label = f"Line {line['line_no']} ({line['description']})" if line else "Package-level"
        label = TYPE_LABELS.get(finding["type"], finding["type"])
        header = f"{label} — {line_label} — {rupees(finding['amount_paise']) if finding['amount_paise'] is not None else '—'}"
        if finding["type"] == "suspicious_instruction_in_document":
            st.error(header)
        else:
            st.markdown(f"**{header}**")
        badge = "🟡 needs review" if finding["confidence"] == "needs_review" else "🟢 sure"
        st.caption(f"{badge} · status: {finding['status']}")
        st.write(finding["explanation"] or "No AI explanation.")
        citation = " / ".join(
            p for p in (finding["citation_document"], finding["citation_section"], finding["citation_version"]) if p
        )
        if finding["citation_chunk"]:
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
    proposed = [f for f in detail_result["data"]["findings"] if f["status"] == "proposed"]
    if not proposed:
        st.info("No findings awaiting review on this case.")
        return

    for finding in proposed:
        label = TYPE_LABELS.get(finding["type"], finding["type"])
        st.markdown(f"**{label}** — {rupees(finding['amount_paise']) if finding['amount_paise'] is not None else '—'}")
        st.caption(finding["explanation"] or "No AI explanation.")
        edited = st.text_area("Edited explanation (optional)", key=f"edited_{finding['id']}")
        reason = st.text_input("Reject reason (required to reject)", key=f"reason_{finding['id']}")

        col1, col2 = st.columns(2)
        if col1.button("Approve", key=f"approve_{finding['id']}", disabled=busy()):
            actor = st.session_state.actor
            if not actor.strip():
                st.warning("Enter who you're signed in as in the sidebar first.")
            else:
                body = {"action": "approve"}
                if edited.strip():
                    body["edited_explanation"] = edited
                run_action(f"review_{finding['id']}", "POST", f"/findings/{finding['id']}/review", json_body=body, actor=actor)
        if col2.button("Reject", key=f"reject_{finding['id']}", disabled=busy()):
            actor = st.session_state.actor
            if not actor.strip():
                st.warning("Enter who you're signed in as in the sidebar first.")
            elif not reason.strip():
                st.warning("A reason is required to reject.")
            else:
                body = {"action": "reject", "reason": reason}
                if edited.strip():
                    body["edited_explanation"] = edited
                run_action(f"review_{finding['id']}", "POST", f"/findings/{finding['id']}/review", json_body=body, actor=actor)

        review_result = st.session_state.results.get(f"review_{finding['id']}")
        if review_result is not None:
            if not review_result["ok"]:
                st.error(review_result["message"])
            else:
                st.success(f"Finding {finding['id']}: {review_result['data']['review']['action']}d")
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
        actor = st.session_state.actor
        if not actor.strip():
            st.warning("Enter who you're signed in as in the sidebar first.")
        else:
            run_action("letter_generate", "POST", f"/cases/{case_id}/letter", actor=actor)
    if col2.button("View letter", key="letter_view", disabled=busy()):
        run_action("letter_view", "GET", f"/cases/{case_id}/letter")

    for key in ("letter_generate", "letter_view"):
        result = st.session_state.results.get(key)
        if result is not None:
            if not result["ok"]:
                st.error(result["message"])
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
    st.dataframe(_table(result["data"]), use_container_width=True)


# ---------------------------------------------------------------- main


def main() -> None:
    st.set_page_config(page_title="BillShield", layout="wide")
    _init_state()

    with st.sidebar:
        st.text_input("Signed in as", key="actor")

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
