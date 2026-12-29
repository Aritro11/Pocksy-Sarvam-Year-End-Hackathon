"""Per-account bank statement import with pypdf pre-flight, Sarvam Document AI extraction,
staged progress polling, Slice interest aggregation (Option A), and confirmation preview.

Privacy guarantees:
- Raw PDF bytes and passwords are processed in memory only; never written to disk or logged.
- Only parsed transaction rows (without Page 1 KYC/customer headers) are stored temporarily
  in `statement_import_jobs.result_json` until the user commits or discards the preview.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.db import (
    _now_iso,
    consume_sarvam_quota,
    get_active_display_lang,
    get_conn,
    recalculate_today_snapshot,
    record_transaction,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.insights import check_statement_reconciliation
from app.domain.parsing import (
    aggregate_interest_rows,
    clean_statement_payee,
    extract_utr,
    parse_receipt_datetime_checked,
)
from app.domain.pdf_preflight import DEFAULT_MAX_PAGES_PER_JOB, inspect_and_prepare_pdf
from app.i18n import get_ui_strings
from app.routes.common import (
    MAX_UPLOAD_BYTES,
    back_topbar,
    client_ip,
    friendly_date,
    get_session_profile,
    sarvam_configured,
)
from app.sarvam_client import extract_bank_statement_pdf
from app.services import parse_csv_statement
from app.ui import e, render_page

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_owned_account(conn: Any, profile_id: str, account_id: str) -> Any | None:
    return conn.execute(
        "SELECT * FROM accounts WHERE id = ? AND profile_id = ?",
        (account_id, profile_id),
    ).fetchone()


def _normalize_statement_rows(
    raw_items: list[dict[str, Any]],
    *,
    is_pdf: bool,
    fallback_date_iso: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """Normalize PDF or CSV rows into preview items and compute total debits/credits."""
    normalized: list[dict[str, Any]] = []
    tot_deb = 0
    tot_cred = 0

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if is_pdf:
            deb_p = parse_inr_to_paise(item.get("debit"))
            cred_p = parse_inr_to_paise(item.get("credit"))
            if deb_p and deb_p > 0:
                amt, direction = deb_p, "debit"
            elif cred_p and cred_p > 0:
                amt, direction = cred_p, "credit"
            else:
                raw_amt = str(item.get("amount") or "").strip()
                if not raw_amt:
                    continue
                if raw_amt.startswith("-") or raw_amt.startswith("−"):
                    amt = parse_inr_to_paise(raw_amt[1:])
                    direction = "debit"
                else:
                    amt = parse_inr_to_paise(raw_amt.lstrip("+"))
                    direction = "credit"
                if not amt or amt <= 0:
                    continue
            desc = str(item.get("description") or "").strip()
            utr = extract_utr(str(item.get("utr_or_ref") or "")) or extract_utr(desc)
            raw_dt = str(item.get("date") or "")
            dt, d_fb = parse_receipt_datetime_checked(raw_dt, fallback_date_iso=fallback_date_iso)
            payee = clean_statement_payee(desc)
        else:
            amt = int(item.get("amount_paise") or 0)
            if amt <= 0:
                continue
            direction = "credit" if str(item.get("direction")) == "credit" else "debit"
            desc = str(item.get("raw_note") or item.get("payee") or "").strip()
            utr = item.get("utr") or extract_utr(desc)
            dt = str(item.get("date_iso") or fallback_date_iso)
            d_fb = bool(item.get("date_fallback"))
            payee = clean_statement_payee(desc) if desc else str(item.get("payee") or "Statement entry")

        if direction == "debit":
            tot_deb += amt
        else:
            tot_cred += amt

        normalized.append(
            {
                "date_iso": dt,
                "amount_paise": amt,
                "direction": direction,
                "payee": payee[:100],
                "category": "Income" if direction == "credit" else "Other",
                "kind": "income" if direction == "credit" else "expense",
                "utr": utr,
                "raw_note": desc[:200],
                "date_fallback": d_fb,
                "is_interest_summary": False,
            }
        )

    aggregated = aggregate_interest_rows(normalized)
    return aggregated, tot_deb, tot_cred


def _mark_duplicates(conn: Any, profile_id: str, account_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag rows that already exist via exact UTR or matching monthly interest summary."""
    utrs = {str(r["utr"]) for r in rows if r.get("utr")}
    existing_utrs: set[str] = set()
    if utrs:
        placeholders = ",".join("?" for _ in utrs)
        found = conn.execute(
            f"SELECT utr FROM transactions WHERE profile_id = ? AND utr IN ({placeholders})",
            (profile_id, *utrs),
        ).fetchall()
        existing_utrs = {str(f["utr"]) for f in found if f["utr"]}

    existing_interests: set[tuple[str, int]] = set()
    int_rows = conn.execute(
        """
        SELECT payee, amount_paise FROM transactions
        WHERE profile_id = ? AND account_id = ? AND source IN ('statement', 'pdf_statement') AND payee LIKE 'Interest earned (%'
        """,
        (profile_id, account_id),
    ).fetchall()
    for ir in int_rows:
        existing_interests.add((str(ir["payee"]), int(ir["amount_paise"])))

    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        dup = False
        if item.get("utr") and str(item["utr"]) in existing_utrs:
            dup = True
        elif item.get("is_interest_summary") and (str(item.get("payee")), int(item["amount_paise"])) in existing_interests:
            dup = True
        item["already_logged"] = dup
        item["selected"] = not dup
        out.append(item)
    return out


def _update_job(
    job_id: str,
    *,
    status: str,
    stage_label: str = "",
    error_message: str = "",
    result_obj: dict[str, Any] | None = None,
) -> None:
    with get_conn() as conn:
        if result_obj is not None:
            conn.execute(
                """
                UPDATE statement_import_jobs
                SET status = ?, stage_label = ?, error_message = ?, result_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, stage_label, error_message, json.dumps(result_obj), _now_iso(), job_id),
            )
        else:
            conn.execute(
                """
                UPDATE statement_import_jobs
                SET status = ?, stage_label = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, stage_label, error_message, _now_iso(), job_id),
            )
        conn.commit()


async def _run_pdf_import_job(
    job_id: str,
    profile_id: str,
    account_id: str,
    pdf_bytes: bytes,
    filename: str,
    page_meta: dict[str, Any],
) -> None:
    """Background task: send pre-flighted PDF to Sarvam Document AI and build preview JSON."""
    try:
        _update_job(job_id, status="processing", stage_label="Reading transactions with Document AI…")
        res = await extract_bank_statement_pdf(pdf_bytes, filename or "statement.pdf")
        if not res.get("ok"):
            err = str(res.get("error") or "Document AI could not read this statement.")[:200]
            _update_job(job_id, status="failed", stage_label="Failed", error_message=err)
            return

        _update_job(job_id, status="processing", stage_label="Checking dates, duplicates & totals…")
        parsed = (res.get("data") or {}).get("result") or {}
        tx_rows = parsed.get("transactions") or []
        opening_p = parse_inr_to_paise(parsed.get("opening_balance"))
        closing_p = parse_inr_to_paise(parsed.get("closing_balance"))

        rows, tot_deb, tot_cred = _normalize_statement_rows(
            tx_rows,
            is_pdf=True,
            fallback_date_iso=today_iso(),
        )
        with get_conn() as conn:
            preview_rows = _mark_duplicates(conn, profile_id, account_id, rows)

        rec = check_statement_reconciliation(
            opening_balance_paise=opening_p,
            closing_balance_paise=closing_p,
            total_debits_paise=tot_deb,
            total_credits_paise=tot_cred,
        )
        result_obj = {
            "source": "pdf_statement",
            "opening_balance_paise": opening_p,
            "closing_balance_paise": closing_p,
            "total_debits_paise": tot_deb,
            "total_credits_paise": tot_cred,
            "reconciliation": rec,
            "page_meta": page_meta,
            "rows": preview_rows,
        }
        _update_job(job_id, status="ready", stage_label="Ready to review", result_obj=result_obj)
    except Exception:  # noqa: BLE001
        logger.exception("PDF statement import job %s failed", job_id)
        _update_job(
            job_id,
            status="failed",
            stage_label="Failed",
            error_message="Unexpected error while reading the PDF. Please try again.",
        )


def _elapsed_sec(created_at_iso: str) -> int:
    try:
        dt = datetime.fromisoformat(created_at_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return 0


@router.get("/review/balances/{account_id}/import", response_class=HTMLResponse)
async def statement_import_page(request: Request, account_id: str, msg: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        acct = _get_owned_account(conn, str(profile["id"]), account_id)
        if acct is None:
            return RedirectResponse(url="/review?tab=balances&msg=Account+not+found", status_code=303)

    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""
    acct_name = str(acct["display_name"])
    has_key = sarvam_configured()

    import_js = f"""
    <script>
    (function() {{
      const form = document.getElementById('stmtImportForm');
      const zone = document.getElementById('stmtDropZone');
      const input = document.getElementById('stmtFileInput');
      const titleEl = document.getElementById('stmtFileName');
      const subEl = document.getElementById('stmtFileMeta');
      const errBox = document.getElementById('stmtErrBox');
      const pwdWrap = document.getElementById('stmtPwdWrap');
      const pwdInput = document.getElementById('stmtPwdInput');
      const rangeWrap = document.getElementById('stmtRangeWrap');
      const pStart = document.getElementById('stmtPageStart');
      const pEnd = document.getElementById('stmtPageEnd');
      const rangeMeta = document.getElementById('stmtRangeMeta');
      const privacyNote = document.getElementById('stmtPrivacyNote');
      const submitBtn = document.getElementById('stmtSubmitBtn');
      const MAX_BYTES = {MAX_UPLOAD_BYTES};
      const PREFLIGHT_URL = '/review/balances/{e(account_id)}/import/preflight';
      const isTouch = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
      let preflightOk = false;

      if (isTouch && titleEl && titleEl.dataset.touchLabel) {{
        titleEl.textContent = titleEl.dataset.touchLabel;
      }}

      function showErr(txt) {{
        if (!errBox) return;
        errBox.textContent = txt;
        errBox.hidden = !txt;
      }}

      function resetExtra() {{
        preflightOk = false;
        if (pwdWrap) pwdWrap.hidden = true;
        if (rangeWrap) rangeWrap.hidden = true;
        if (privacyNote) privacyNote.hidden = true;
        if (submitBtn) submitBtn.textContent = 'Continue';
      }}

      function acceptFile(file) {{
        if (!file) return false;
        const name = (file.name || '').toLowerCase();
        if (!name.endsWith('.csv') && !name.endsWith('.pdf')) {{
          showErr('Only CSV or PDF bank statements are supported.');
          zone?.classList.add('is-reject');
          setTimeout(() => zone?.classList.remove('is-reject'), 900);
          return false;
        }}
        if (file.size > MAX_BYTES) {{
          showErr('File exceeds the 10 MB limit.');
          zone?.classList.add('is-reject');
          setTimeout(() => zone?.classList.remove('is-reject'), 900);
          return false;
        }}
        showErr('');
        if (titleEl) titleEl.textContent = file.name;
        if (subEl) subEl.textContent = (file.size / 1024).toFixed(0) + ' KB · Ready';
        zone?.classList.add('is-selected');
        if (privacyNote) privacyNote.hidden = !name.endsWith('.pdf');
        preflightOk = false;
        return true;
      }}

      async function runPreflight() {{
        if (!input?.files?.[0]) {{ showErr('Choose a CSV or PDF statement first.'); return false; }}
        const file = input.files[0];
        if (submitBtn) {{ submitBtn.disabled = true; submitBtn.textContent = 'Checking file…'; }}
        showErr('');
        try {{
          const fd = new FormData();
          fd.append('statement', file);
          if (pwdInput && !pwdWrap.hidden && pwdInput.value) fd.append('pdf_password', pwdInput.value);
          if (pStart && !rangeWrap.hidden && pStart.value) fd.append('page_start', pStart.value);
          if (pEnd && !rangeWrap.hidden && pEnd.value) fd.append('page_end', pEnd.value);
          const resp = await fetch(PREFLIGHT_URL, {{ method: 'POST', body: fd }});
          const data = await resp.json();
          if (data.ok) {{
            preflightOk = true;
            if (data.file_type === 'pdf' && privacyNote) privacyNote.hidden = false;
            if (submitBtn) {{
              submitBtn.disabled = false;
              submitBtn.textContent = data.file_type === 'pdf' ? 'Scan statement' : 'Preview entries';
            }}
            return true;
          }}
          if (data.needs_password) {{
            if (pwdWrap) pwdWrap.hidden = false;
            if (pwdInput) pwdInput.focus();
          }}
          if (data.needs_page_range) {{
            if (rangeWrap) rangeWrap.hidden = false;
            if (pStart && !pStart.value) pStart.value = String(data.suggested_start || 1);
            if (pEnd && !pEnd.value) pEnd.value = String(data.suggested_end || data.max_pages || 10);
            if (rangeMeta) rangeMeta.textContent = 'Total ' + data.total_pages + ' pages · max ' + data.max_pages + ' per scan';
          }}
          showErr(data.error || 'Could not validate this file.');
          if (submitBtn) {{ submitBtn.disabled = false; submitBtn.textContent = 'Continue'; }}
          return false;
        }} catch (_err) {{
          showErr('Could not check file. Please try again.');
          if (submitBtn) {{ submitBtn.disabled = false; submitBtn.textContent = 'Continue'; }}
          return false;
        }}
      }}

      if (input) {{
        input.addEventListener('change', () => {{
          resetExtra();
          if (input.files && input.files[0]) acceptFile(input.files[0]);
        }});
      }}
      if (zone) {{
        ['dragenter', 'dragover'].forEach(evt => {{
          zone.addEventListener(evt, (ev) => {{ ev.preventDefault(); zone.classList.add('is-dragover'); }});
        }});
        ['dragleave', 'drop'].forEach(evt => {{
          zone.addEventListener(evt, (ev) => {{ ev.preventDefault(); zone.classList.remove('is-dragover'); }});
        }});
        zone.addEventListener('drop', (ev) => {{
          const dt = ev.dataTransfer;
          if (!dt || !dt.files || !dt.files.length) return;
          const file = dt.files[0];
          if (acceptFile(file) && input) {{
            try {{
              const d = new DataTransfer();
              d.items.add(file);
              input.files = d.files;
              resetExtra();
              acceptFile(file);
            }} catch (_e) {{}}
          }}
        }});
      }}
      window.addEventListener('dragover', (ev) => ev.preventDefault());
      window.addEventListener('drop', (ev) => {{
        if (!zone || !zone.contains(ev.target)) ev.preventDefault();
      }});

      if (form) {{
        form.addEventListener('submit', async (ev) => {{
          if (preflightOk) {{
            if (submitBtn) {{ submitBtn.disabled = true; submitBtn.textContent = 'Starting…'; }}
            return;
          }}
          ev.preventDefault();
          const ok = await runPreflight();
          if (ok) {{
            if (submitBtn) {{ submitBtn.disabled = true; submitBtn.textContent = 'Starting…'; }}
            form.submit();
          }}
        }});
      }}
    }})();
    </script>"""

    body = f"""
    {back_topbar("/review?tab=balances", "Balances", display_lang=lang, next_url=f"/review/balances/{account_id}/import")}
    <div class="page-head" style="margin-bottom:6px;">
      <h1>Import statement</h1>
    </div>
    <div class="micro" style="margin-bottom:14px;">Account: <strong>{e(acct_name)}</strong></div>
    {notice}
    {"" if has_key else '<div class="warn-callout" style="margin-bottom:12px;">CSV import works offline. PDF scanning requires <code>SARVAM_API_KEY</code>.</div>'}

    <form id="stmtImportForm" action="/review/balances/{e(account_id)}/import/start" method="post" enctype="multipart/form-data">
      <label id="stmtDropZone" class="drop-label drop-centered stmt-drop" for="stmtFileInput">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="color:var(--accent);margin-bottom:6px;">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="12" y1="18" x2="12" y2="12"/><polyline points="9 15 12 12 15 15"/>
        </svg>
        <span class="drop-title" id="stmtFileName" data-touch-label="Choose CSV or PDF">Drop CSV or PDF, or choose file</span>
        <span class="drop-sub" id="stmtFileMeta">Max 10 MB · Slice, SBI, HDFC, ICICI, Axis, Kotak</span>
      </label>
      <input id="stmtFileInput" class="file-hidden" type="file" name="statement" accept=".csv,text/csv,.pdf,application/pdf" required>

      <div id="stmtErrBox" class="warn-callout" style="margin-top:10px;" hidden role="alert"></div>

      <div id="stmtPwdWrap" class="group-card pad" style="margin-top:12px;" hidden>
        <div class="field" style="margin-top:0;">
          <label for="stmtPwdInput">PDF password</label>
          <input id="stmtPwdInput" name="pdf_password" type="password" autocomplete="off" placeholder="Enter statement password">
        </div>
        <div class="micro" style="margin-top:6px;">Unlocked in memory only. Password is never saved.</div>
      </div>

      <div id="stmtRangeWrap" class="group-card pad" style="margin-top:12px;" hidden>
        <div class="micro" id="stmtRangeMeta" style="margin-bottom:8px;">Pick pages to scan</div>
        <div class="grid-2">
          <div>
            <label for="stmtPageStart">From page</label>
            <input id="stmtPageStart" name="page_start" type="number" min="1" placeholder="1">
          </div>
          <div>
            <label for="stmtPageEnd">To page</label>
            <input id="stmtPageEnd" name="page_end" type="number" min="1" placeholder="10">
          </div>
        </div>
      </div>

      <div id="stmtPrivacyNote" class="stmt-privacy-note" hidden>
        PDF extraction sends the selected pages to Sarvam Document AI. Omit personal-info headers if your bank provides that option.
      </div>

      <button id="stmtSubmitBtn" type="submit" class="btn-primary" style="margin-top:16px;">Continue</button>
    </form>
    """
    return render_page(
        "Pocksy: Import statement",
        body,
        active_tab="review",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=import_js,
    )


@router.post("/review/balances/{account_id}/import/preflight")
async def statement_import_preflight(
    request: Request,
    account_id: str,
    statement: UploadFile = File(...),
    pdf_password: str = Form(default=""),
    page_start: str = Form(default=""),
    page_end: str = Form(default=""),
) -> JSONResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Session expired."}, status_code=401)
        if _get_owned_account(conn, str(profile["id"]), account_id) is None:
            return JSONResponse({"ok": False, "error": "Account not found."}, status_code=404)

    raw = await statement.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        return JSONResponse({"ok": False, "error": "File exceeds the 10 MB limit."}, status_code=413)

    fname = (statement.filename or "").lower()
    ctype = (statement.content_type or "").lower()
    is_pdf = fname.endswith(".pdf") or ctype == "application/pdf" or raw.startswith(b"%PDF-")
    if not is_pdf:
        return JSONResponse({"ok": True, "file_type": "csv"})

    if not sarvam_configured():
        return JSONResponse({"ok": False, "error": "Add SARVAM_API_KEY to scan PDF statements."}, status_code=400)

    ps = int(page_start) if page_start.strip().isdigit() else None
    pe = int(page_end) if page_end.strip().isdigit() else None
    res = inspect_and_prepare_pdf(raw, password=pdf_password, page_start=ps, page_end=pe)
    if not res.get("ok"):
        return JSONResponse(
            {
                "ok": False,
                "file_type": "pdf",
                "needs_password": bool(res.get("needs_password")),
                "wrong_password": bool(res.get("wrong_password")),
                "needs_page_range": bool(res.get("needs_page_range")),
                "total_pages": res.get("total_pages"),
                "max_pages": res.get("max_pages", DEFAULT_MAX_PAGES_PER_JOB),
                "suggested_start": res.get("suggested_start"),
                "suggested_end": res.get("suggested_end"),
                "error": str(res.get("error") or "Invalid PDF."),
            }
        )
    return JSONResponse(
        {
            "ok": True,
            "file_type": "pdf",
            "total_pages": res["total_pages"],
            "selected_start": res["selected_start"],
            "selected_end": res["selected_end"],
            "is_scanned": res["is_scanned"],
        }
    )


@router.post("/review/balances/{account_id}/import/start")
async def statement_import_start(
    request: Request,
    account_id: str,
    statement: UploadFile = File(...),
    pdf_password: str = Form(default=""),
    page_start: str = Form(default=""),
    page_end: str = Form(default=""),
) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        acct = _get_owned_account(conn, str(profile["id"]), account_id)
        if acct is None:
            return RedirectResponse(url="/review?tab=balances&msg=Account+not+found", status_code=303)
        profile_id = str(profile["id"])

    raw = await statement.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Statement exceeds 10 MB limit.")

    fname = (statement.filename or "statement").strip()[:120]
    ctype = (statement.content_type or "").lower()
    is_pdf = fname.lower().endswith(".pdf") or ctype == "application/pdf" or raw.startswith(b"%PDF-")
    job_id = str(uuid.uuid4())
    now = _now_iso()

    if not is_pdf:
        csv_rows = parse_csv_statement(raw, fallback_date_iso=today_iso())[:500]
        rows, tot_deb, tot_cred = _normalize_statement_rows(csv_rows, is_pdf=False, fallback_date_iso=today_iso())
        with get_conn() as conn:
            preview_rows = _mark_duplicates(conn, profile_id, account_id, rows)
            result_obj = {
                "source": "statement",
                "opening_balance_paise": None,
                "closing_balance_paise": None,
                "total_debits_paise": tot_deb,
                "total_credits_paise": tot_cred,
                "reconciliation": {"checked": False, "balanced": None, "diff_paise": None, "message": "CSV imported without opening/closing balance"},
                "page_meta": None,
                "rows": preview_rows,
            }
            conn.execute(
                """
                INSERT INTO statement_import_jobs(id, profile_id, account_id, filename, status, stage_label, error_message, result_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'ready', 'Ready to review', '', ?, ?, ?)
                """,
                (job_id, profile_id, account_id, fname, json.dumps(result_obj), now, now),
            )
            conn.commit()
        return RedirectResponse(url=f"/review/balances/{account_id}/import/{job_id}", status_code=303)

    # PDF path: enforce key & quota, run pypdf pre-flight in memory, launch async Document AI job
    if not sarvam_configured():
        return RedirectResponse(url=f"/review/balances/{account_id}/import?msg=Add+SARVAM_API_KEY+for+PDF+statements", status_code=303)

    with get_conn() as conn:
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return RedirectResponse(
                url=f"/review/balances/{account_id}/import?msg={quota_err.replace(' ', '+')}",
                status_code=303,
            )

    ps = int(page_start) if page_start.strip().isdigit() else None
    pe = int(page_end) if page_end.strip().isdigit() else None
    prep = inspect_and_prepare_pdf(raw, password=pdf_password, page_start=ps, page_end=pe)
    if not prep.get("ok"):
        err = str(prep.get("error") or "Invalid PDF")[:120].replace(" ", "+")
        return RedirectResponse(url=f"/review/balances/{account_id}/import?msg={err}", status_code=303)

    page_meta = {
        "total_pages": prep["total_pages"],
        "selected_start": prep["selected_start"],
        "selected_end": prep["selected_end"],
        "selected_count": prep["selected_count"],
        "is_scanned": prep["is_scanned"],
    }
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO statement_import_jobs(id, profile_id, account_id, filename, status, stage_label, error_message, result_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'processing', 'Checking & unlocking PDF…', '', NULL, ?, ?)
            """,
            (job_id, profile_id, account_id, fname, now, now),
        )
        conn.commit()

    asyncio.create_task(
        _run_pdf_import_job(job_id, profile_id, account_id, prep["pdf_bytes"], fname, page_meta)
    )
    return RedirectResponse(url=f"/review/balances/{account_id}/import/{job_id}", status_code=303)


@router.get("/review/balances/{account_id}/import/{job_id}/status")
async def statement_import_status(request: Request, account_id: str, job_id: str) -> JSONResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"error": "Session expired"}, status_code=401)
        job = conn.execute(
            "SELECT * FROM statement_import_jobs WHERE id = ? AND profile_id = ? AND account_id = ?",
            (job_id, profile["id"], account_id),
        ).fetchone()
    if job is None:
        return JSONResponse({"error": "Job not found"}, status_code=404)
    status = str(job["status"])
    err_msg = str(job["error_message"] or "")
    elapsed = _elapsed_sec(str(job["created_at"]))
    if status == "processing" and elapsed >= 300:
        status = "failed"
        err_msg = "Scan timed out. Please upload the statement again."
        with get_conn() as conn:
            conn.execute(
                "UPDATE statement_import_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ? AND status = 'processing'",
                (err_msg, _now_iso(), job_id),
            )
            conn.commit()
    return JSONResponse(
        {
            "status": status,
            "stage_label": str(job["stage_label"] or ""),
            "error_message": err_msg,
            "elapsed_sec": elapsed,
        }
    )


@router.get("/review/balances/{account_id}/import/{job_id}", response_class=HTMLResponse)
async def statement_import_job_page(request: Request, account_id: str, job_id: str) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        acct = _get_owned_account(conn, str(profile["id"]), account_id)
        if acct is None:
            return RedirectResponse(url="/review?tab=balances&msg=Account+not+found", status_code=303)
        job = conn.execute(
            "SELECT * FROM statement_import_jobs WHERE id = ? AND profile_id = ? AND account_id = ?",
            (job_id, profile["id"], account_id),
        ).fetchone()
    if job is None:
        return RedirectResponse(url=f"/review/balances/{account_id}/import?msg=Import+session+expired", status_code=303)

    status = str(job["status"])
    acct_name = str(acct["display_name"])

    if status == "processing":
        elapsed = _elapsed_sec(str(job["created_at"]))
        poll_js = f"""
        <script>
        (function() {{
          const url = '/review/balances/{e(account_id)}/import/{e(job_id)}/status';
          const stageEl = document.getElementById('stmtStageLabel');
          const timeEl = document.getElementById('stmtElapsed');
          const s2 = document.getElementById('stageDot2');
          const s3 = document.getElementById('stageDot3');
          async function poll() {{
            try {{
              const r = await fetch(url);
              const d = await r.json();
              if (stageEl && d.stage_label) stageEl.textContent = d.stage_label;
              if (timeEl && typeof d.elapsed_sec === 'number') timeEl.textContent = d.elapsed_sec + 's elapsed';
              if (d.stage_label && d.stage_label.includes('Document AI') && s2) s2.classList.add('active');
              if (d.stage_label && d.stage_label.includes('Checking dates') && s3) {{
                if (s2) s2.classList.add('done');
                s3.classList.add('active');
              }}
              if (d.status === 'ready' || d.status === 'failed') {{
                window.location.reload();
                return;
              }}
            }} catch (_e) {{}}
            setTimeout(poll, 1500);
          }}
          setTimeout(poll, 1200);
        }})();
        </script>"""
        body = f"""
        {back_topbar(f"/review/balances/{account_id}/import", "Import", display_lang=lang, next_url=f"/review/balances/{account_id}/import/{job_id}")}
        <div class="page-head" style="margin-bottom:6px;"><h1>Scanning statement</h1></div>
        <div class="micro" style="margin-bottom:16px;">{e(job['filename'])} · {e(acct_name)}</div>
        <div class="group-card pad">
          <div class="stmt-progress-stage">
            <span class="stmt-spinner" aria-hidden="true"></span>
            <strong id="stmtStageLabel">{e(job['stage_label'] or 'Reading transactions with Document AI…')}</strong>
          </div>
          <div class="stmt-stage-list">
            <div class="stmt-stage-item done"><span class="stmt-dot"></span><span>Checking &amp; unlocking PDF</span></div>
            <div class="stmt-stage-item active" id="stageDot2"><span class="stmt-dot"></span><span>Reading transactions with Document AI</span></div>
            <div class="stmt-stage-item" id="stageDot3"><span class="stmt-dot"></span><span>Checking dates, duplicates &amp; totals</span></div>
          </div>
          <div class="micro" id="stmtElapsed" style="margin-top:12px;">{elapsed}s elapsed</div>
        </div>
        <a href="/review/balances/{e(account_id)}/import" class="btn-secondary" style="margin-top:12px;text-decoration:none;text-align:center;display:flex;align-items:center;justify-content:center;">Cancel</a>
        """
        return render_page(
            "Pocksy: Scanning statement",
            body,
            active_tab="review",
            is_demo=bool(profile["is_demo"]),
            display_lang=lang,
            ui=ui,
            extra_script=poll_js,
        )

    if status == "failed":
        body = f"""
        {back_topbar(f"/review/balances/{account_id}/import", "Import", display_lang=lang, next_url=f"/review/balances/{account_id}/import/{job_id}")}
        <div class="page-head" style="margin-bottom:12px;"><h1>Import failed</h1></div>
        <div class="warn-callout">{e(job['error_message'] or 'Could not extract transactions from this file.')}</div>
        <a href="/review/balances/{e(account_id)}/import" class="btn-primary" style="margin-top:16px;text-decoration:none;display:flex;align-items:center;justify-content:center;">Try again</a>
        """
        return render_page(
            "Pocksy: Import failed",
            body,
            active_tab="review",
            is_demo=bool(profile["is_demo"]),
            display_lang=lang,
            ui=ui,
        )

    # Ready -> confirmation preview
    data = json.loads(str(job["result_json"] or "{}"))
    rows = list(data.get("rows") or [])
    rec = data.get("reconciliation") or {}
    closing_p = data.get("closing_balance_paise")
    page_meta = data.get("page_meta")

    rec_cls = "ok" if rec.get("balanced") is True else ("warn" if rec.get("balanced") is False else "")
    rec_lbl = "Matched" if rec.get("balanced") is True else ("Check total" if rec.get("balanced") is False else "Review")
    page_note = (
        f"Pages {page_meta['selected_start']}–{page_meta['selected_end']} of {page_meta['total_pages']}"
        if page_meta
        else ""
    )

    row_html_parts: list[str] = []
    selected_count = 0
    total_raw_tx = 0
    combined_int_count = 0
    for idx, r in enumerate(rows):
        if r.get("is_interest_summary"):
            cnt = int(r.get("summary_count") or 1)
            total_raw_tx += cnt
            combined_int_count += cnt
        else:
            total_raw_tx += 1
        is_sel = bool(r.get("selected", not r.get("already_logged")))
        if is_sel:
            selected_count += 1
        is_credit = r.get("direction") == "credit"
        amt_txt = f"+{format_inr(int(r['amount_paise']))}" if is_credit else f"−{format_inr(int(r['amount_paise']))}"
        amt_cls = "ledger-amt credit" if is_credit else "ledger-amt"
        tags = []
        if r.get("already_logged"):
            tags.append('<span class="pill">Already logged</span>')
        if r.get("date_fallback"):
            tags.append('<span class="pill warn">Check date</span>')
        if r.get("is_interest_summary"):
            tags.append(f'<span class="pill ok">{int(r.get("summary_count") or 0)} days combined</span>')
        tag_html = f'<div class="stmt-prev-tags">{"".join(tags)}</div>' if tags else ""

        breakdown_html = ""
        if r.get("is_interest_summary") and r.get("interest_breakdown"):
            b_items = "".join(
                f'<div class="stmt-bd-row"><span>{e(friendly_date(str(b["date_iso"])))}</span><span class="num">+{e(format_inr(int(b["amount_paise"])))}</span></div>'
                for b in r["interest_breakdown"]
            )
            breakdown_html = f'<details class="stmt-bd"><summary class="micro">View daily credits ({int(r.get("summary_count") or 0)})</summary><div class="stmt-bd-list">{b_items}</div></details>'

        display_payee = clean_statement_payee(str(r.get("raw_note") or r["payee"])) if not r.get("is_interest_summary") else str(r["payee"])
        row_html_parts.append(
            f"""<div class="stmt-prev-row">
              <label class="stmt-prev-label">
                <input type="checkbox" class="stmt-row-chk stmt-chk" name="sel_{idx}" value="1"{" checked" if is_sel else ""}>
                <div class="stmt-prev-mid">
                  <div class="ledger-title">{e(display_payee)}</div>
                  <div class="ledger-meta">{e(friendly_date(str(r['date_iso'])))}{f' · {e(r["utr"])}' if r.get("utr") else ''}</div>
                  {tag_html}
                </div>
                <div class="{amt_cls}">{e(amt_txt)}</div>
              </label>
              {breakdown_html}
            </div>"""
        )

    close_chk_html = (
        f"""<label class="stmt-close-opt">
          <input type="checkbox" class="stmt-chk" name="update_closing" value="1" checked>
          <span style="flex:1;min-width:0;">Update <strong>{e(acct_name)}</strong> balance to <strong>{e(format_inr(int(closing_p)))}</strong></span>
        </label>"""
        if closing_p is not None
        else ""
    )

    count_summary = (
        f"{total_raw_tx} transactions found · {combined_int_count} daily interest credits combined into 1 row"
        if combined_int_count > 1
        else f"{total_raw_tx} transactions found"
    )

    preview_js = """
    <script>
    (function() {
      const chks = Array.from(document.querySelectorAll('.stmt-row-chk'));
      const btn = document.getElementById('stmtCommitBtn');
      function sync() {
        const n = chks.filter(c => c.checked).length;
        if (btn) {
          btn.disabled = (n === 0);
          btn.textContent = n === 1 ? 'Import 1 entry' : 'Import ' + n + ' entries';
        }
      }
      chks.forEach(c => c.addEventListener('change', sync));
      sync();
    })();
    </script>"""

    body = f"""
    {back_topbar(f"/review/balances/{account_id}/import", "Import", display_lang=lang, next_url=f"/review/balances/{account_id}/import/{job_id}")}
    <div class="page-head" style="margin-bottom:6px;">
      <h1>Review entries</h1>
      <span class="pill {rec_cls}">{e(rec_lbl)}</span>
    </div>
    <div class="micro" style="margin-bottom:12px;">
      {e(count_summary)}<br>
      {e(acct_name)}{f' · {e(page_note)}' if page_note else ''} · {e(rec.get('message') or '')}
    </div>

    <form action="/review/balances/{e(account_id)}/import/{e(job_id)}/commit" method="post">
      {close_chk_html}
      <div class="group-card stmt-prev-list">
        {"".join(row_html_parts) or '<div class="empty">No transactions found in this statement.</div>'}
      </div>
      <div class="stmt-sticky-cta">
        <button id="stmtCommitBtn" type="submit" class="btn-primary">Import {selected_count} entries</button>
      </div>
    </form>
    """
    return render_page(
        "Pocksy: Review statement import",
        body,
        active_tab="review",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=preview_js,
    )


@router.post("/review/balances/{account_id}/import/{job_id}/commit")
async def statement_import_commit(request: Request, account_id: str, job_id: str) -> RedirectResponse:
    form = await request.form()
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        acct = _get_owned_account(conn, str(profile["id"]), account_id)
        if acct is None:
            return RedirectResponse(url="/review?tab=balances&msg=Account+not+found", status_code=303)
        job = conn.execute(
            "SELECT * FROM statement_import_jobs WHERE id = ? AND profile_id = ? AND account_id = ?",
            (job_id, profile["id"], account_id),
        ).fetchone()
        if job is None or str(job["status"]) != "ready":
            return RedirectResponse(url=f"/review/balances/{account_id}/import?msg=Import+expired", status_code=303)

        data = json.loads(str(job["result_json"] or "{}"))
        rows = list(data.get("rows") or [])
        source = str(data.get("source") or "pdf_statement")
        inserted = 0
        merged = 0
        for idx, r in enumerate(rows):
            if form.get(f"sel_{idx}") != "1":
                continue
            raw_cat = str(r.get("category") or "").strip()
            if not raw_cat or raw_cat == "Other":
                if r["direction"] == "credit":
                    cat = "Income"
                else:
                    pl = str(r["payee"] or "").lower()
                    if any(k in pl for k in ("swiggy", "zomato", "chai", "cafe", "coffee", "restaurant", "bakery", "domino", "kfc", "mcdonald", "blinkit", "zepto", "instamart", "bigbasket", "food", "hotel", "mess", "canteen")):
                        cat = "Food"
                    elif any(k in pl for k in ("uber", "ola", "rapido", "metro", "irctc", "petrol", "fuel", "shell", "hpcl", "bpcl", "redbus", "indigo", "airline", "auto", "cab")):
                        cat = "Transport"
                    elif any(k in pl for k in ("jio", "airtel", "vi ", "vodafone", "bsnl", "electricity", "bescom", "tata power", "broadband", "wifi", "gas", "bill", "netflix", "spotify", "hotstar", "prime")):
                        cat = "Bills"
                    elif any(k in pl for k in ("amazon", "flipkart", "myntra", "ajio", "meesho", "nykaa", "lifestyle", "decathlon", "westside", "zudio", "dmart", "mall")):
                        cat = "Shopping"
                    elif any(k in pl for k in ("apollo", "pharmacy", "medplus", "1mg", "pharmeasy", "hospital", "clinic", "doctor", "diagnostic")):
                        cat = "Health"
                    elif any(k in pl for k in ("udemy", "coursera", "book", "tuition", "college", "school", "university", "exam")):
                        cat = "Study"
                    else:
                        cat = "Other"
            else:
                cat = raw_cat
            res = record_transaction(
                conn,
                profile,
                date_iso=str(r["date_iso"]),
                amount_paise=int(r["amount_paise"]),
                direction=str(r["direction"]),
                payee=str(r["payee"]),
                category=cat,
                utr=r.get("utr"),
                account_id=account_id,
                source=source,
                raw_note=str(r.get("raw_note") or ""),
                extra_review_reason="check_date" if r.get("date_fallback") else None,
            )
            if res["status"] == "merged":
                merged += 1
            else:
                inserted += 1

        bal_updated = False
        if form.get("update_closing") == "1" and data.get("closing_balance_paise") is not None:
            conn.execute(
                "UPDATE accounts SET balance_paise = ?, balance_checked_at = ? WHERE id = ? AND profile_id = ?",
                (int(data["closing_balance_paise"]), _now_iso(), account_id, profile["id"]),
            )
            bal_updated = True
        if bal_updated or inserted > 0:
            recalculate_today_snapshot(conn, str(profile["id"]))

        conn.execute(
            "DELETE FROM statement_import_jobs WHERE id = ? AND profile_id = ?",
            (job_id, profile["id"]),
        )
        conn.commit()

    msg = f"Imported {inserted} new, merged {merged}"
    return RedirectResponse(url=f"/review?tab=balances&msg={msg.replace(' ', '+')}", status_code=303)
