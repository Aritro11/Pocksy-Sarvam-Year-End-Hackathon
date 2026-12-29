"""Capture routes: Receipt (incl. Try Sample Receipt + Confidence + Prism), Voice (uniform display_lang),
Type (confirm stage), Statement (CSV + Document AI PDF statement), Inflows & Pending Invoices.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any
import uuid

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.db import (
    UPLOADS_DIR,
    _days_until_with_status,
    _now_iso,
    consume_sarvam_quota,
    ensure_account,
    get_active_display_lang,
    get_conn,
    get_last_used_spending_account_id,
    get_money_accounted_for,
    load_tx_facts,
    recalculate_today_snapshot,
    record_savings_lock,
    record_transaction,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import advance_inflow_date
from app.domain.insights import check_statement_reconciliation
from app.domain.proactive import get_frequent_spend_chips
from app.domain.parsing import (
    extract_time_hhmm,
    extract_utr,
    infer_account_type_hint,
    normalize_account_key,
    normalize_status,
    parse_receipt_datetime,
    parse_receipt_datetime_checked,
)
from app.i18n import get_lang_spec, get_ui_strings
from app.pip_agent import trigger_proactive_income_suggestion
from app.routes.common import (
    ALLOWED_EXACT_MIMES,
    ALLOWED_MIME_PREFIXES,
    MAX_UPLOAD_BYTES,
    STATIC_DIR,
    back_topbar,
    client_ip,
    friendly_date,
    get_session_profile,
    safe_ext,
    sarvam_configured,
    status_class,
    status_label,
    topbar,
    user_avatar_link,
)
from app.sarvam_client import extract_bank_statement_pdf, extract_payment_receipt
from app.services import (
    evaluate_prism_tx_checks,
    parse_csv_statement,
    parse_text_entries_with_105b,
    suggest_category_with_prism,
    transcribe_and_extract_voice,
    translate_and_cache,
)
from app.ui import ARCH_OVERLAY_SVG, e, render_page

router = APIRouter()


@router.get("/capture", response_class=HTMLResponse)
async def capture_page(request: Request, note: str = "", tab: str = "voice") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        spec = get_lang_spec(lang)
        accounted = get_money_accounted_for(conn, profile)
        jobs = conn.execute(
            "SELECT * FROM capture_jobs WHERE profile_id = ? ORDER BY received_at DESC LIMIT 6",
            (profile["id"],),
        ).fetchall()
        invoices = conn.execute(
            "SELECT * FROM pending_invoices WHERE profile_id = ? AND status = 'pending' ORDER BY expected_date_iso ASC",
            (profile["id"],),
        ).fetchall()
        last_acc_id = get_last_used_spending_account_id(conn, str(profile["id"]))
        spend_accounts = conn.execute(
            """
            SELECT id, display_name FROM accounts
            WHERE profile_id = ?
              AND account_type IN ('spending', 'cash_pocket', 'upi_lite_pocket', 'credit_card')
              AND needs_classification = 0
            ORDER BY display_name ASC
            """,
            (profile["id"],),
        ).fetchall()
        facts_cap = load_tx_facts(conn, str(profile["id"]))
    freq_chips = get_frequent_spend_chips(facts_cap, limit=4)
    freq_html = (
        '<div class="chip-row" style="margin-bottom:10px;">'
        + "".join(
            f'<form class="inline" action="/capture/manual" method="post">'
            f'<input type="hidden" name="amount" value="{e(fc["amount_input"])}">'
            f'<input type="hidden" name="payee" value="{e(fc["payee"])}">'
            f'<input type="hidden" name="direction" value="debit">'
            f'<input type="hidden" name="category" value="{e(fc["category"])}">'
            f'<input type="hidden" name="date_iso" value="{e(today_iso())}">'
            f'<button type="submit" class="btn-chip quick-add-chip">+ {e(fc["payee"])} {e(fc["amount_label"])}</button>'
            f'</form>'
            for fc in freq_chips
        )
        + "</div>"
        if freq_chips
        else ""
    )
    sf_pct = int(profile["save_first_pct"] or 0) if "save_first_pct" in profile.keys() else 0
    floor_paise = int(profile["floor_amount_paise"] or 0) if "floor_amount_paise" in profile.keys() else 0
    shape = str(profile["cashflow_shape"] or "") if "cashflow_shape" in profile.keys() else ""
    inflow_hint = (
        f"Above your {format_inr(floor_paise)} base? Save the extra first."
        if shape == "mixed" and floor_paise > 0
        else (
            "Extra income? Split into Set aside and spending balance."
            if shape == "mixed"
            else ("Counts once received." + (f" Suggests saving {sf_pct}%." if sf_pct > 0 else ""))
        )
    )

    manual_acc_opts = "".join(
        f'<option value="{e(a["id"])}"{" selected" if str(a["id"]) == (last_acc_id or "") else ""}>{e(a["display_name"])}</option>'
        for a in spend_accounts
    )
    manual_cat_opts = "".join(
        f'<option value="{c}">{c}</option>'
        for c in ("Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other")
    )

    if tab == "csv":
        return RedirectResponse(url="/review?tab=balances", status_code=303)
    valid_tabs = {"shot", "type", "income"}
    active = tab if tab in valid_tabs else "type"

    jobs_html = "".join(
        f"""<a class="ledger-row" href="/receipts/{e(j['id'])}">
          <div class="ledger-mid">
            <div class="ledger-title" style="font-size:13.5px;">{e(j['filename'])}</div>
            <div class="ledger-meta">{e(j['received_at'])}</div>
          </div>
          <span class="pill {status_class(j['parse_status'])}">{e(status_label(j['parse_status']))}</span>
        </a>"""
        for j in jobs
    )

    inv_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <div style="min-width:0;">
              <strong>{e(inv['client_name'])}</strong>
              <div class="micro">Due {e(friendly_date(str(inv['expected_date_iso'])))}</div>
            </div>
            <span class="num" style="color:var(--orange-800);font-weight:600;">{e(format_inr(int(inv['amount_paise'])))}</span>
          </div>
          <form class="inline" action="/capture/invoice/{e(inv['id'])}/confirm" method="post" style="display:block;margin-top:8px;">
            <button type="submit" class="btn-chip">Mark received</button>
          </form>
        </div>"""
        for inv in invoices
    )

    notice = f'<div class="toast"><span>{e(note)}</span></div>' if note else ""
    key_warn = "" if sarvam_configured() else '<span class="pill warn">No key</span>'

    def _utab(key: str, label: str) -> str:
        is_active = active == key
        cls = "utab active" if is_active else "utab"
        return f'<button type="button" role="tab" aria-selected="{"true" if is_active else "false"}" class="{cls}" data-tab="{key}">{e(label)}</button>'

    def _pane(key: str) -> str:
        return "pane active" if active == key else "pane"

    capture_js = """
    <script>
    (function() {
      document.querySelectorAll('[data-fill]').forEach(chip => {
        chip.addEventListener('click', () => {
          const inp = document.getElementById('typedQuickInput');
          if (inp) { inp.value = chip.getAttribute('data-fill'); inp.focus(); }
        });
      });

      const incAmt = document.getElementById('inc_amt');
      const incAside = document.getElementById('inc_aside');
      const pvAside = document.getElementById('pvAside');
      const pvPool = document.getElementById('pvPool');
      const sfPct = __SF_PCT__;
      let asideTouched = false;
      function updateSplit() {
        const a = parseFloat((incAmt && incAmt.value || '0').replace(/,/g, '')) || 0;
        if (!asideTouched && sfPct > 0 && incAside && a > 0) {
          incAside.value = String(Math.round((a * sfPct) / 100));
        }
        const s = parseFloat((incAside && incAside.value || '0').replace(/,/g, '')) || 0;
        const wrap = document.getElementById('splitPreviewLine');
        if (wrap) {
          wrap.hidden = a <= 0;
        }
        if (pvAside) pvAside.textContent = '₹' + Math.max(0, Math.round(s)).toLocaleString('en-IN');
        if (pvPool) pvPool.textContent = '₹' + Math.max(0, Math.round(a - s)).toLocaleString('en-IN');
      }
      if (incAmt) incAmt.addEventListener('input', updateSplit);
      if (incAside) incAside.addEventListener('input', () => { asideTouched = true; updateSplit(); });

      const mic = document.getElementById('voiceBtn');
      const stage = document.getElementById('micStage');
      const status = document.getElementById('voiceStatus');
      if (!mic || !navigator.mediaDevices || !window.MediaRecorder) {
        if (status) status.textContent = 'Microphone is unavailable in this browser. Switch to Type.';
        return;
      }
      let recorder = null, chunks = [], recording = false, timerId = null, secondsLeft = 30;
      const MAX_SECS = 30;
      function stopRec() {
        if (!recording) return;
        recording = false;
        if (timerId) { clearInterval(timerId); timerId = null; }
        mic.classList.remove('recording');
        if (stage) stage.classList.remove('recording');
        if (recorder && recorder.state !== 'inactive') recorder.stop();
      }
      mic.addEventListener('click', async function() {
        if (!recording) {
          try {
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            recorder = new MediaRecorder(stream);
            chunks = [];
            recorder.ondataavailable = (ev) => { if (ev.data.size > 0) chunks.push(ev.data); };
            recorder.onstop = async () => {
              if (timerId) { clearInterval(timerId); timerId = null; }
              stream.getTracks().forEach(t => t.stop());
              status.textContent = 'Transcribing and saving preview...';
              const cleanType = (recorder.mimeType || 'audio/webm').split(';')[0].trim() || 'audio/webm';
              const ext = cleanType.includes('mp4') ? 'm4a' : (cleanType.includes('ogg') ? 'ogg' : 'webm');
              const blob = new Blob(chunks, { type: cleanType });
              const fd = new FormData();
              fd.append('audio', blob, 'note.' + ext);
              fd.append('spoken_lang', 'unknown');
              try {
                const resp = await fetch('/capture/voice', { method: 'POST', body: fd });
                const data = await resp.json();
                if (!resp.ok || !data.ok) {
                  status.textContent = data.error || 'Could not log voice note.';
                  return;
                }
                if (data.stage_url) {
                  window.location.href = data.stage_url;
                  return;
                }
                status.textContent = data.transcript ? ('"' + data.transcript + '" had no recognizable amount. Try again.') : 'No amount detected. Try speaking the rupee amount clearly.';
              } catch (err) {
                status.textContent = 'Upload failed. Check connection.';
              }
            };
            recorder.start();
            recording = true;
            secondsLeft = MAX_SECS;
            mic.classList.add('recording');
            if (stage) stage.classList.add('recording');
            status.textContent = 'Listening: 0:' + String(secondsLeft).padStart(2, '0') + ' left (tap to stop)';
            timerId = setInterval(() => {
              secondsLeft -= 1;
              if (secondsLeft <= 0) {
                status.textContent = '30-second limit reached. Finishing...';
                stopRec();
              } else {
                status.textContent = 'Listening: 0:' + String(secondsLeft).padStart(2, '0') + ' left (tap to stop)';
              }
            }, 1000);
          } catch (err) {
            status.textContent = 'Microphone blocked in browser.';
          }
        } else {
          stopRec();
        }
      });
    })();
    </script>""".replace("__SF_PCT__", str(sf_pct))

    mic_svg = '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>'
    scan_svg = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2"/><line x1="7" y1="12" x2="17" y2="12"/></svg>'
    csv_svg = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/></svg>'
    default_due = (date.today() + timedelta(days=10)).isoformat()

    demo_receipt_html = (
        f"""<form action="/capture/sample-receipt" method="post" style="margin-top:14px;text-align:center;">
        <button type="submit" class="link-btn-quiet">{e(ui['try_sample_receipt'])}</button>
      </form>"""
        if bool(profile["is_demo"])
        else ""
    )

    body = f"""
    {topbar(key_warn + user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/capture")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>{e(ui['add_title'])}</h1>
    </div>
    {notice}

    <div class="tabs-shell">
      <div class="underline-tabs" role="tablist">
        {_utab("type", ui["tab_type"])}
        {_utab("shot", ui["tab_receipt"])}
        {_utab("income", ui["tab_inflow"])}
      </div>
    </div>

    <div id="pane-shot" class="{_pane('shot')}">
      <form action="/share-target" method="post" enctype="multipart/form-data">
        <label class="drop-label drop-centered" for="receiptFile">
          <div class="drop-icon">{scan_svg}</div>
          <span class="drop-title" id="receiptFileName">Choose a file</span>
          <span class="drop-sub">UPI screenshot or PDF receipt</span>
        </label>
        <input id="receiptFile" class="file-hidden" type="file" name="media" data-file-label="receiptFileName" accept="image/png,image/jpeg,image/webp,image/*,application/pdf" required>
        <div class="field">
          <label for="receiptNote">Note (optional)</label>
          <input id="receiptNote" type="text" name="text" placeholder="e.g., Dinner with friends">
        </div>
        <button type="submit" class="btn-primary" style="margin-top:12px;">Scan receipt</button>
      </form>
      {demo_receipt_html}
      {f'<div class="section-head"><h2 class="section-title">Recent scans</h2></div><div class="flat-list">{jobs_html}</div>' if jobs_html else ''}
    </div>

    <div id="pane-type" class="{_pane('type')}">
      {f'<div style="margin-bottom:14px;"><div class="field-label" style="margin-bottom:6px;">Quick add</div>{freq_html}</div>' if freq_html else ''}
      <form action="/capture/text" method="post" class="cap-form">
        <div class="field" style="margin-top:0;">
          <label for="typedQuickInput">What did you spend?</label>
          <input id="typedQuickInput" type="text" name="text" placeholder="chai 20, auto 60, canteen 120" required>
        </div>
        <div class="chip-row" style="margin-top:10px;">
          <button type="button" class="btn-chip" data-fill="chai 20, auto 60">chai 20, auto 60</button>
          <button type="button" class="btn-chip" data-fill="lunch 140">lunch 140</button>
          <button type="button" class="btn-chip" data-fill="metro 45, snacks 30">metro 45, snacks 30</button>
        </div>
        <div class="micro" style="margin-top:8px;">{e(ui['type_guide'])}</div>
        <button type="submit" class="btn-primary" style="margin-top:14px;">Preview</button>
      </form>

      <details class="opt-extras" style="margin-top:18px;">
        <summary><span>Detailed entry</span><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></summary>
        <form action="/capture/manual" method="post" class="cap-form" style="margin-top:12px;">
          <div class="grid-2">
            <div>
              <label for="man_amt">Amount (₹)</label>
              <input id="man_amt" name="amount" type="text" inputmode="decimal" placeholder="140" required>
            </div>
            <div>
              <label for="man_dir">Type</label>
              <select id="man_dir" name="direction">
                <option value="debit">Expense</option>
                <option value="credit">Income</option>
              </select>
            </div>
          </div>
          <div class="field">
            <label for="man_payee">Name</label>
            <input id="man_payee" name="payee" type="text" placeholder="Canteen lunch" required>
          </div>
          <div class="grid-2 field">
            <div>
              <label for="man_cat">Category</label>
              <select id="man_cat" name="category">{manual_cat_opts}</select>
            </div>
            <div>
              <label for="man_date">Date</label>
              <input id="man_date" name="date_iso" type="date" value="{e(today_iso())}" required>
            </div>
          </div>
          <div class="field">
            <label for="man_acc">Account</label>
            <select id="man_acc" name="account_id">{manual_acc_opts}</select>
          </div>
          <button type="submit" class="btn-secondary" style="margin-top:14px;">Save entry</button>
        </form>
      </details>
    </div>

    <div id="pane-income" class="{_pane('income')}">
      <div class="guide-line" style="margin-top:2px;">{e(inflow_hint)}</div>
      <form action="/capture/income" method="post" class="cap-form">
        <div class="grid-2">
          <div>
            <label for="inc_amt">Amount (₹)</label>
            <input id="inc_amt" name="amount" type="text" inputmode="decimal" placeholder="12,000" required>
          </div>
          <div>
            <label for="inc_aside">Set aside (₹)</label>
            <input id="inc_aside" name="set_aside_add" type="text" inputmode="decimal" placeholder="0">
          </div>
        </div>
        <p id="splitPreviewLine" class="onb-preview-line" style="margin-top:10px;" hidden><strong id="pvPool">₹0</strong> to spending · <span id="pvAside">₹0</span> set aside</p>
        <div class="field">
          <label for="inc_src">Source</label>
          <input id="inc_src" name="source_label" type="text" placeholder="Allowance, salary, or client" required>
        </div>
        <div class="field">
          <label for="inc_next">Next income date (optional)</label>
          <input id="inc_next" name="next_inflow_date" type="date" value="">
        </div>
        <button type="submit" class="btn-primary" style="margin-top:14px;">Save income</button>
      </form>

      {f'<div class="flat-list" style="margin-top:16px;"><div class="sub-group-label"><span>{e(ui["pending_invoices"])}</span><span>{len(invoices)}</span></div>{inv_html}</div>' if inv_html else ''}
      <details class="opt-extras" style="margin-top:14px;">
        <summary><span>Add pending invoice</span><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></summary>
        <form action="/capture/invoice" method="post" class="clean-subform" style="margin-top:10px;">
          <div class="grid-2">
            <div>
              <label for="inv_src">Client or source</label>
              <input id="inv_src" name="client_name" type="text" placeholder="Design gig" required>
            </div>
            <div>
              <label for="inv_amt">Amount (₹)</label>
              <input id="inv_amt" name="amount" type="text" inputmode="decimal" placeholder="5,000" required>
            </div>
          </div>
          <div class="field">
            <label for="inv_due">Expected date</label>
            <input id="inv_due" name="expected_date_iso" type="date" value="{e(default_due)}" required>
          </div>
          <button type="submit" class="btn-secondary" style="margin-top:12px;">Add invoice</button>
        </form>
      </details>
    </div>
    """
    return render_page(
        "Pocksy: Add entry",
        body,
        active_tab="capture",
        page_class="capture",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=capture_js,
    )


async def _run_document_ai_job(job_id: str, file_bytes: bytes, filename: str, content_type: str) -> None:
    try:
        result = await extract_payment_receipt(file_bytes, filename, content_type)
        status = "parsed" if result.get("ok") else "error"
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("pocksy.capture").exception("Document AI job %s failed: %s", job_id, type(exc).__name__)
        result = {"ok": False, "stage": "exception", "error": "Receipt extraction failed. Please try again."}
        status = "error"

    linked_tx_id: str | None = None
    tx_action: str | None = None
    with get_conn() as conn:
        job = conn.execute("SELECT * FROM capture_jobs WHERE id = ?", (job_id,)).fetchone()
        if job and status == "parsed":
            profile = conn.execute("SELECT * FROM profiles WHERE id = ?", (job["profile_id"],)).fetchone()
            parsed = (result.get("data") or {}).get("result") or {}
            confs = result.get("confidences") or {}
            amt_paise = parse_inr_to_paise(parsed.get("amount_inr"))
            pay_status = normalize_status(parsed.get("status"))
            if profile and amt_paise and amt_paise > 0 and pay_status != "failed":
                display_lang = get_active_display_lang(conn, profile)
                acc_hint = parsed.get("source_account_hint")
                account_id: str | None = None
                if acc_hint:
                    key_hint = normalize_account_key(str(acc_hint))
                    type_hint = infer_account_type_hint(str(acc_hint))
                    existing_acc = conn.execute(
                        "SELECT id FROM accounts WHERE profile_id = ? AND key_hint = ?",
                        (profile["id"], key_hint),
                    ).fetchone()
                    if existing_acc:
                        account_id = str(existing_acc["id"])
                    else:
                        account_id = ensure_account(
                            conn,
                            str(profile["id"]),
                            key_hint=key_hint,
                            display_name=str(acc_hint),
                            account_type_hint=type_hint,
                            needs_classification=True,
                        )
                raw_dir = str(parsed.get("direction") or "").strip().lower()
                dir_valid = raw_dir in {"debit", "credit"}
                direction = raw_dir if dir_valid else "debit"
                dt_raw = parsed.get("payment_date_time")
                tx_date, date_fallback = parse_receipt_datetime_checked(dt_raw, fallback_date_iso=today_iso())
                tx_time = extract_time_hhmm(dt_raw)
                utr = extract_utr(str(parsed.get("utr_or_ref") or ""))
                payee_raw = str(parsed.get("payee_or_sender") or parsed.get("app_name") or "UPI receipt")

                amt_conf = confs.get("amount_inr") if isinstance(confs.get("amount_inr"), (int, float)) else None
                dir_conf = confs.get("direction") if isinstance(confs.get("direction"), (int, float)) else None
                must_confirm = (
                    pay_status == "pending"
                    or not dir_valid
                    or (amt_conf is not None and amt_conf < 0.75)
                    or (dir_conf is not None and dir_conf < 0.75)
                )
                if must_confirm:
                    stage_id = _create_stage(
                        str(profile["id"]),
                        "screenshot",
                        f"{payee_raw} ({pay_status})",
                        "en-IN",
                        [
                            {
                                "payee": payee_raw[:100],
                                "amount_paise": amt_paise,
                                "direction": direction,
                                "category": "Other",
                                "date_iso": tx_date,
                            }
                        ],
                    )
                    status = "needs_confirm"
                    tx_action = f"stage:{stage_id}"
                else:
                    payee = (
                        await translate_and_cache(conn, payee_raw, target_lang=display_lang, source_lang="en-IN", has_key=sarvam_configured())
                        if display_lang != "en-IN"
                        else payee_raw
                    )
                    # Sarvam Prism checks: auto-category above high threshold, near-miss self-transfer, duplicate hint (never auto-merges)
                    cat = "Other"
                    extra_reason: str | None = "check_date" if (dt_raw and date_fallback) else None
                    if direction == "debit" and sarvam_configured():
                        cat, conf_val, needs_check = await suggest_category_with_prism(payee_raw, str(job["share_text"] or ""))
                        if needs_check:
                            extra_reason = "low_confidence_category"
                        confs = {**(confs or {}), "prism_category_conf": conf_val}
                    prism_checks = await evaluate_prism_tx_checks(
                        conn,
                        profile,
                        date_iso=tx_date,
                        amount_paise=amt_paise,
                        direction=direction,
                        payee=payee_raw,
                        source="screenshot",
                        tx_time_hhmm=tx_time,
                        has_key=sarvam_configured(),
                    )
                    if not extra_reason and prism_checks.get("extra_review_reason"):
                        extra_reason = str(prism_checks["extra_review_reason"])
                    if prism_checks.get("prism_dup_hint"):
                        confs = {**(confs or {}), "prism_dup_hint": str(prism_checks["prism_dup_hint"])}

                    tx_res = record_transaction(
                        conn,
                        profile,
                        date_iso=tx_date,
                        amount_paise=amt_paise,
                        direction=direction,
                        payee=payee,
                        category=cat,
                        utr=utr,
                        account_id=account_id,
                        source="screenshot",
                        raw_note=str(job["share_text"] or payee_raw),
                        receipt_file_path=str(job["saved_path"]),
                        tx_time_hhmm=tx_time,
                        confidence_json=json.dumps(confs) if confs else None,
                        source_lang="en-IN",
                        extra_review_reason=extra_reason,
                    )
                    linked_tx_id = tx_res.get("tx_id")
                    tx_action = str(tx_res.get("status") or "")

        conn.execute(
            "UPDATE capture_jobs SET parse_status = ?, parse_result_json = ?, linked_tx_id = ?, tx_action = ? WHERE id = ?",
            (status, json.dumps(result, ensure_ascii=False, indent=2), linked_tx_id, tx_action, job_id),
        )
        conn.commit()


def _create_receipt_job(
    profile_id: str,
    file_bytes: bytes,
    filename: str,
    content_type: str,
    title: str = "",
    text: str = "",
    *,
    allow_ai: bool = True,
) -> tuple[str, str]:
    job_id = uuid.uuid4().hex[:12]
    safe_filename = Path(filename or "shared-receipt").name[:120]
    save_path = UPLOADS_DIR / f"{job_id}{safe_ext(safe_filename, content_type)}"
    save_path.write_bytes(file_bytes)
    initial_status = "processing" if (sarvam_configured() and allow_ai) else ("rate_limited" if sarvam_configured() else "skipped_no_key")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO capture_jobs
            (id, profile_id, received_at, filename, content_type, size_bytes, share_title, share_text,
             saved_path, parse_status, parse_result_json, linked_tx_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
            """,
            (job_id, profile_id, _now_iso(), safe_filename, content_type, len(file_bytes), title[:200], text[:1000], str(save_path), initial_status),
        )
        conn.commit()
    return job_id, initial_status


@router.post("/share-target")
async def share_target(
    request: Request,
    background_tasks: BackgroundTasks,
    media: list[UploadFile] = File(default=[]),
    title: str = Form(default=""),
    text: str = Form(default=""),
) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        profile_id = str(profile["id"])
        allow_ai = True
        quota_err = ""
        if sarvam_configured():
            allow_ai, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
    uploaded = media[0] if media else None
    if uploaded is None:
        return RedirectResponse(url="/capture?note=No+file", status_code=303)
    if not allow_ai:
        return RedirectResponse(url=f"/capture?note={quota_err.replace(' ', '+')}", status_code=303)
    content_type = (uploaded.content_type or "application/octet-stream").lower()
    if not (content_type.startswith(ALLOWED_MIME_PREFIXES) or content_type in ALLOWED_EXACT_MIMES):
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {content_type}")
    file_bytes = await uploaded.read(MAX_UPLOAD_BYTES + 1)
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 10 MB limit.")
    safe_filename = Path(uploaded.filename or "shared-receipt").name[:120]
    job_id, initial_status = _create_receipt_job(profile_id, file_bytes, safe_filename, content_type, title, text, allow_ai=allow_ai)
    if initial_status == "processing":
        background_tasks.add_task(_run_document_ai_job, job_id, file_bytes, safe_filename, content_type)
    return RedirectResponse(url=f"/receipts/{job_id}", status_code=303)


@router.post("/capture/sample-receipt")
async def capture_sample_receipt(request: Request, background_tasks: BackgroundTasks) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        profile_id = str(profile["id"])
        allow_ai = True
        quota_err = ""
        if sarvam_configured():
            allow_ai, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
    if not allow_ai:
        return RedirectResponse(url=f"/capture?note={quota_err.replace(' ', '+')}", status_code=303)
    sample_path = STATIC_DIR / "sample-receipt.png"
    if not sample_path.is_file():
        return RedirectResponse(url="/capture?note=Sample+receipt+file+missing", status_code=303)
    file_bytes = sample_path.read_bytes()
    job_id, initial_status = _create_receipt_job(
        profile_id, file_bytes, "sample-upi-receipt.png", "image/png", "Sample receipt", "Synthetic demo payment", allow_ai=allow_ai
    )
    if initial_status == "processing":
        background_tasks.add_task(_run_document_ai_job, job_id, file_bytes, "sample-upi-receipt.png", "image/png")
    return RedirectResponse(url=f"/receipts/{job_id}", status_code=303)


def _create_stage(profile_id: str, source: str, transcript: str, detected_lang: str, items: list[dict[str, Any]]) -> str:
    stage_id = "stg-" + uuid.uuid4().hex[:10]
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO staged_entries(id, profile_id, source, transcript, detected_lang, items_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (stage_id, profile_id, source, transcript, detected_lang, json.dumps(items, ensure_ascii=False), _now_iso()),
        )
        conn.commit()
    return stage_id


@router.post("/capture/voice")
async def capture_voice(request: Request, audio: UploadFile = File(...), spoken_lang: str = Form(default="unknown")) -> JSONResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Complete setup first."}, status_code=400)
        display_lang = get_active_display_lang(conn, profile, session_token=token)
        profile_id = str(profile["id"])
        if not sarvam_configured():
            return JSONResponse({"ok": False, "error": "Add SARVAM_API_KEY in .env.local."}, status_code=400)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return JSONResponse({"ok": False, "error": quota_err}, status_code=429)
    audio_bytes = await audio.read(MAX_UPLOAD_BYTES + 1)
    if len(audio_bytes) > MAX_UPLOAD_BYTES:
        return JSONResponse({"ok": False, "error": "Audio exceeds 10 MB limit."}, status_code=413)
    parsed = await transcribe_and_extract_voice(
        audio_bytes,
        audio.filename or "note.webm",
        audio.content_type or "audio/webm",
        fallback_date_iso=today_iso(),
        display_lang=display_lang,
        spoken_lang=spoken_lang,
    )
    if not parsed.get("ok"):
        return JSONResponse({"ok": False, "error": str(parsed.get("error") or "Voice logging failed.")}, status_code=502)
    items = list(parsed.get("items") or [])
    if not items:
        return JSONResponse({"ok": True, "transcript": parsed.get("transcript", ""), "inserted": 0})
    stage_id = _create_stage(
        profile_id,
        "voice",
        str(parsed.get("transcript") or ""),
        str(parsed.get("detected_lang") or spoken_lang),
        items,
    )
    return JSONResponse({
        "ok": True,
        "transcript": parsed.get("transcript", ""),
        "detected_lang": parsed.get("detected_lang", ""),
        "stage_url": f"/capture/stage/{stage_id}",
    })


@router.post("/capture/manual")
async def capture_manual(
    request: Request,
    amount: str = Form(...),
    payee: str = Form(...),
    direction: str = Form(default="debit"),
    category: str = Form(default="Other"),
    date_iso: str = Form(default=""),
    account_id: str = Form(default=""),
) -> RedirectResponse:
    """Deterministic zero-AI manual expense/income entry."""
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/capture?tab=type&note=Enter+a+valid+amount", status_code=303)
    dir_val = "credit" if direction == "credit" else "debit"
    cat_val = category if category in {"Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other", "Income"} else "Other"
    if dir_val == "credit":
        cat_val = "Income"
    dt_val = date_iso.strip() or today_iso()
    try:
        date.fromisoformat(dt_val)
    except ValueError:
        dt_val = today_iso()
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        acc_id: str | None = None
        if account_id.strip():
            owned = conn.execute(
                "SELECT id FROM accounts WHERE id = ? AND profile_id = ?",
                (account_id.strip(), profile["id"]),
            ).fetchone()
            if owned is None:
                raise HTTPException(status_code=404, detail="Account not found")
            acc_id = str(owned["id"])
        res = record_transaction(
            conn,
            profile,
            date_iso=dt_val,
            amount_paise=amt_paise,
            direction=dir_val,
            payee=payee.strip() or ("Income" if dir_val == "credit" else "Expense"),
            category=cat_val,
            account_id=acc_id,
            source="manual",
            explicit_kind="income" if dir_val == "credit" else "expense",
        )
        conn.commit()
        if dir_val == "debit":
            try:
                from app.pip_agent import trigger_proactive_promise_check

                trigger_proactive_promise_check(conn, profile)
            except Exception:  # noqa: BLE001
                pass
    prefix = "+" if dir_val == "credit" else ""
    return RedirectResponse(
        url=f"/?msg=saved&undo_tx={res['tx_id']}&logged_amt={prefix}{format_inr(amt_paise)}",
        status_code=303,
    )


@router.post("/capture/text")
async def capture_text(request: Request, text: str = Form(...)) -> RedirectResponse:
    raw = text.strip()[:2000]
    if not raw:
        return RedirectResponse(url="/capture?tab=type&note=Enter+a+note", status_code=303)
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        display_lang = get_active_display_lang(conn, profile, session_token=token)
        profile_id = str(profile["id"])
        allow_ai = False
        quota_err = ""
        if sarvam_configured():
            allow_ai, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
    if sarvam_configured() and not allow_ai:
        return RedirectResponse(url=f"/capture?tab=type&note={quota_err.replace(' ', '+')}", status_code=303)
    items = (
        await parse_text_entries_with_105b(raw, fallback_date_iso=today_iso(), display_lang=display_lang)
        if allow_ai
        else []
    )
    if not items:
        return RedirectResponse(url="/capture?tab=type&note=No+amount+found+—+check+key+or+try+formats+like+'chai+20'", status_code=303)
    stage_id = _create_stage(profile_id, "typed", raw, "auto", items)
    return RedirectResponse(url=f"/capture/stage/{stage_id}", status_code=303)


@router.get("/capture/stage/{stage_id}", response_class=HTMLResponse)
async def view_stage(request: Request, stage_id: str) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute("SELECT * FROM staged_entries WHERE id = ? AND profile_id = ?", (stage_id, profile["id"])).fetchone()
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
    if row is None:
        raise HTTPException(status_code=404, detail="Staged entry not found")
    items = json.loads(row["items_json"])
    cats = ("Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other")
    rows_html = ""
    for i, item in enumerate(items):
        rupees = f"{int(item['amount_paise']) / 100:.2f}".rstrip("0").rstrip(".")
        cat_opts = "".join(f'<option value="{c}"{" selected" if item.get("category") == c else ""}>{c}</option>' for c in cats)
        rows_html += f"""
        <div class="stage-row stage-row-labeled">
          <label class="stage-field">
            <span class="stage-lbl">Item</span>
            <input name="payee_{i}" type="text" value="{e(item['payee'])}" placeholder="Item" aria-label="Item">
          </label>
          <label class="stage-field">
            <span class="stage-lbl">Amount (₹)</span>
            <input name="amount_{i}" type="text" inputmode="decimal" class="mono" value="{e(rupees)}" aria-label="Amount">
          </label>
          <label class="stage-field">
            <span class="stage-lbl">Category</span>
            <select name="cat_{i}" aria-label="Category">{cat_opts}</select>
          </label>
          <input type="hidden" name="dir_{i}" value="{e(item.get('direction', 'debit'))}">
          <input type="hidden" name="date_{i}" value="{e(item.get('date_iso', today_iso()))}">
        </div>"""

    body = f"""
    {back_topbar("/capture", "Add", display_lang=lang, next_url=f"/capture/stage/{stage_id}")}
    <h1>Confirm entries</h1>
    <div class="goal-anchor"><span><strong>{e(row['transcript'])}</strong></span><span class="pill">{e(row['source'])}</span></div>
    <form action="/capture/stage/{e(stage_id)}/confirm" method="post" class="group-card pad">
      <input type="hidden" name="count" value="{len(items)}">
      {rows_html}
      <button type="submit" class="btn-primary" style="margin-top:16px;">{e(ui['confirm_save'])}</button>
    </form>
    <a href="/capture" class="btn-secondary" style="margin-top:10px;">{e(ui['cancel'])}</a>
    """
    return render_page("Pocksy: Confirm entries", body, active_tab="capture", is_demo=bool(profile["is_demo"]), display_lang=lang, ui=ui)


@router.post("/capture/stage/{stage_id}/confirm")
async def confirm_stage(stage_id: str, request: Request) -> RedirectResponse:
    form = await request.form()
    try:
        raw_count = int(form.get("count") or 0)
    except (ValueError, TypeError):
        raw_count = 0
    saved_ids: list[str] = []
    total_paise = 0
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        stage = conn.execute(
            "SELECT * FROM staged_entries WHERE id = ? AND profile_id = ?",
            (stage_id, profile["id"]),
        ).fetchone()
        if stage is None:
            raise HTTPException(status_code=404, detail="Staged entry not found")
        try:
            staged_items = json.loads(str(stage["items_json"] or "[]"))
        except json.JSONDecodeError:
            staged_items = []
        max_items = min(len(staged_items) if isinstance(staged_items, list) else 0, 50)
        count = max(0, min(raw_count, max_items))
        for i in range(count):
            payee = str(form.get(f"payee_{i}") or "").strip()
            paise = parse_inr_to_paise(str(form.get(f"amount_{i}") or ""))
            cat = str(form.get(f"cat_{i}") or "Other")
            direction = str(form.get(f"dir_{i}") or "debit")
            dt = str(form.get(f"date_{i}") or today_iso())
            if not payee or not paise or paise <= 0:
                continue
            res = record_transaction(
                conn,
                profile,
                date_iso=dt,
                amount_paise=paise,
                direction=direction if direction in {"debit", "credit"} else "debit",
                payee=payee,
                category=cat,
                source=str(stage["source"]),
                raw_note=str(stage["transcript"]),
                source_lang=str(stage["detected_lang"] or ""),
            )
            tx_id = str(res.get("tx_id") or "")
            if tx_id:
                saved_ids.append(tx_id)
            total_paise += paise
        conn.execute("DELETE FROM staged_entries WHERE id = ? AND profile_id = ?", (stage_id, profile["id"]))
        conn.commit()
    undo_param = ",".join(saved_ids)
    return RedirectResponse(
        url=f"/?msg=saved&undo_tx={undo_param}&logged_amt={format_inr(total_paise)}",
        status_code=303,
    )


@router.post("/capture/statement")
async def capture_statement(request: Request, statement: UploadFile = File(...)) -> RedirectResponse:
    fname = (statement.filename or "").lower()
    ctype = (statement.content_type or "").lower()
    if fname.endswith(".pdf") or ctype == "application/pdf":
        return await capture_pdf_statement(request, statement_pdf=statement)
    raw = await statement.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Statement exceeds 10 MB limit.")
    rows = parse_csv_statement(raw, fallback_date_iso=today_iso())
    max_csv_rows = 500
    truncated_csv = len(rows) > max_csv_rows
    if truncated_csv:
        rows = rows[:max_csv_rows]
    inserted = 0
    merged = 0
    fallback_dates = 0
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        for r in rows:
            d_fb = bool(r.get("date_fallback"))
            if d_fb:
                fallback_dates += 1
            res = record_transaction(
                conn,
                profile,
                date_iso=r["date_iso"],
                amount_paise=r["amount_paise"],
                direction=r["direction"],
                payee=r["payee"],
                utr=r["utr"],
                source="statement",
                raw_note=r["raw_note"],
                extra_review_reason="check_date" if d_fb else None,
            )
            if res["status"] == "merged":
                merged += 1
            else:
                inserted += 1
        # CSV import never counts as a balance check; keep last_balance_checked_at untouched.
        conn.commit()
    fb_note = f",+{fallback_dates}+date(s)+need+review" if fallback_dates else ""
    trunc_note = f"+(capped+at+{max_csv_rows}+rows)" if truncated_csv else ""
    return RedirectResponse(
        url=f"/capture?tab=csv&note=Imported+{inserted}+new,+merged+{merged}+exact+UTR+matches{fb_note}{trunc_note}",
        status_code=303,
    )


@router.post("/capture/pdf-statement")
async def capture_pdf_statement(request: Request, statement_pdf: UploadFile = File(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        if not sarvam_configured():
            return RedirectResponse(url="/capture?tab=csv&note=Add+SARVAM_API_KEY+for+PDF+statements", status_code=303)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return RedirectResponse(url=f"/capture?tab=csv&note={quota_err.replace(' ', '+')}", status_code=303)
    raw = await statement_pdf.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="PDF exceeds 10 MB limit.")
    if not raw.startswith(b"%PDF-"):
        return RedirectResponse(url="/capture?tab=csv&note=Invalid+PDF+file", status_code=303)
    res = await extract_bank_statement_pdf(raw, statement_pdf.filename or "statement.pdf")
    if not res.get("ok"):
        err = str(res.get("error") or "PDF extraction failed")[:100]
        return RedirectResponse(url=f"/capture?tab=csv&note={err}", status_code=303)
    parsed = (res.get("data") or {}).get("result") or {}
    tx_rows = parsed.get("transactions") or []
    opening_p = parse_inr_to_paise(parsed.get("opening_balance"))
    closing_p = parse_inr_to_paise(parsed.get("closing_balance"))
    inserted = 0
    merged = 0
    tot_deb = 0
    tot_cred = 0
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        for item in tx_rows:
            if not isinstance(item, dict):
                continue
            deb_p = parse_inr_to_paise(item.get("debit"))
            cred_p = parse_inr_to_paise(item.get("credit"))
            if deb_p and deb_p > 0:
                amt, direction = deb_p, "debit"
                tot_deb += deb_p
            elif cred_p and cred_p > 0:
                amt, direction = cred_p, "credit"
                tot_cred += cred_p
            else:
                continue
            desc = str(item.get("description") or "PDF row").strip()
            utr = extract_utr(str(item.get("utr_or_ref") or "")) or extract_utr(desc)
            raw_dt = str(item.get("date") or "")
            dt, d_fb = parse_receipt_datetime_checked(raw_dt, fallback_date_iso=today_iso())
            tx_res = record_transaction(
                conn,
                profile,
                date_iso=dt,
                amount_paise=amt,
                direction=direction,
                payee=desc[:100],
                utr=utr,
                source="pdf_statement",
                raw_note=desc[:200],
                extra_review_reason="check_date" if d_fb else None,
            )
            if tx_res["status"] == "merged":
                merged += 1
            else:
                inserted += 1
        conn.commit()
    rec = check_statement_reconciliation(
        opening_balance_paise=opening_p,
        closing_balance_paise=closing_p,
        total_debits_paise=tot_deb,
        total_credits_paise=tot_cred,
    )
    msg = f"PDF imported {inserted} new, merged {merged}. {rec['message']}"
    return RedirectResponse(url=f"/capture?tab=csv&note={msg.replace(' ', '+')}", status_code=303)


@router.post("/capture/income")
async def capture_income(
    request: Request,
    amount: str = Form(...),
    set_aside_add: str = Form(default="0"),
    source_label: str = Form(...),
    next_inflow_date: str = Form(default=""),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/capture?tab=income&note=Invalid+amount", status_code=303)
    aside_paise = parse_inr_to_paise(set_aside_add) or 0
    if aside_paise > amt_paise:
        return RedirectResponse(
            url="/capture?tab=income&note=Set+aside+cannot+exceed+income+amount",
            status_code=303,
        )
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        _, was_overdue = _days_until_with_status(
            str(profile["next_inflow_date"]),
            today_iso(),
            int(profile["cycle_days"] or 30),
        )
        # Never mutate accounts.balance_paise here; balance is derived from checkpoint + transactions.
        conn.execute("UPDATE profiles SET set_aside_paise = set_aside_paise + ? WHERE id = ?", (aside_paise, profile["id"]))
        if aside_paise > 0:
            record_savings_lock(conn, str(profile["id"]), aside_paise, kind="inflow_lock", note=source_label.strip() or "Income")
        res = record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=amt_paise,
            direction="credit",
            payee=source_label.strip() or "Income",
            category="Income",
            account_id=None,
            source="typed",
            explicit_kind="income",
        )
        date_changed = False
        new_date = next_inflow_date.strip()
        if new_date:
            try:
                date.fromisoformat(new_date)
                conn.execute("UPDATE profiles SET next_inflow_date = ? WHERE id = ?", (new_date, profile["id"]))
                date_changed = True
            except ValueError:
                pass
        elif was_overdue:
            cadence = str(profile["inflow_cadence"] or "monthly") if "inflow_cadence" in profile.keys() else "monthly"
            rolled = advance_inflow_date(str(profile["next_inflow_date"]), cadence, int(profile["cycle_days"] or 30))
            conn.execute("UPDATE profiles SET next_inflow_date = ? WHERE id = ?", (rolled, profile["id"]))
            date_changed = True
        if was_overdue or date_changed or aside_paise > 0:
            recalculate_today_snapshot(conn, str(profile["id"]))
        lang = get_active_display_lang(conn, profile)
        conn.commit()
        if aside_paise == 0:
            await trigger_proactive_income_suggestion(
                conn,
                profile,
                income_paise=amt_paise,
                source_label=source_label.strip() or "Income",
                display_lang=lang,
            )
    return RedirectResponse(
        url=f"/?msg=saved&undo_tx={res['tx_id']}&logged_amt=+{format_inr(amt_paise)}",
        status_code=303,
    )


@router.post("/capture/invoice")
async def add_pending_invoice(
    request: Request,
    client_name: str = Form(...),
    amount: str = Form(...),
    expected_date_iso: str = Form(...),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/capture?tab=income&note=Invalid+invoice+amount", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO pending_invoices(id, profile_id, client_name, amount_paise, expected_date_iso, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            ("inv-" + uuid.uuid4().hex[:8], profile["id"], client_name.strip()[:80], amt_paise, expected_date_iso, _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url="/capture?tab=income&note=Pending+invoice+tracked+(excluded+from+Safe+today)", status_code=303)


@router.post("/capture/invoice/{inv_id}/confirm")
async def confirm_invoice(request: Request, inv_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        inv = conn.execute("SELECT * FROM pending_invoices WHERE id = ? AND profile_id = ?", (inv_id, profile["id"])).fetchone()
        if inv is None:
            raise HTTPException(status_code=404, detail="Invoice not found")
        cur = conn.execute(
            "UPDATE pending_invoices SET status = 'received' WHERE id = ? AND profile_id = ? AND status = 'pending'",
            (inv_id, profile["id"]),
        )
        if cur.rowcount == 0:
            return RedirectResponse(url="/capture?tab=income&note=Invoice+already+marked+received", status_code=303)
        _, was_overdue = _days_until_with_status(
            str(profile["next_inflow_date"]),
            today_iso(),
            int(profile["cycle_days"] or 30),
        )
        # Never mutate accounts.balance_paise here; balance is derived from checkpoint + transactions.
        record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=int(inv["amount_paise"]),
            direction="credit",
            payee=str(inv["client_name"]),
            category="Income",
            account_id=None,
            source="invoice",
            explicit_kind=None,
        )
        if was_overdue:
            recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


_REDACTED_KEYS = {
    "url",
    "signed_url",
    "presigned_url",
    "download_url",
    "upload_url",
    "file_url",
    "image_url",
    "document_url",
    "s3_url",
    "access_key",
    "credential",
    "signature",
}


def _redact_sensitive_json(obj: Any) -> Any:
    """Strip presigned S3 URLs and AWS credential metadata before rendering raw JSON in UI."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in _REDACTED_KEYS or "credential" in kl or "signature" in kl or "amz-" in kl:
                cleaned[k] = "[redacted]"
            else:
                cleaned[k] = _redact_sensitive_json(v)
        return cleaned
    if isinstance(obj, list):
        return [_redact_sensitive_json(item) for item in obj]
    if isinstance(obj, str) and ("x-amz-" in obj.lower() or "amazonaws.com" in obj.lower()):
        return "[redacted URL]"
    return obj


def _sanitize_receipt_json(raw_json: str) -> str:
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return raw_json
    return json.dumps(_redact_sensitive_json(parsed), ensure_ascii=False, indent=2)


@router.get("/receipts/{job_id}", response_class=HTMLResponse)
async def view_receipt(request: Request, job_id: str) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT * FROM capture_jobs WHERE id = ? AND profile_id = ?",
            (job_id, profile["id"]),
        ).fetchone()
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
    if row is None:
        raise HTTPException(status_code=404, detail="Receipt not found")

    status = row["parse_status"]
    auto_refresh = 2 if status == "processing" else None
    raw_json = row["parse_result_json"]

    tl_cls2 = "done" if status in {"parsed", "needs_confirm"} else ("active" if status == "processing" else "")
    tl_cls3 = "done" if status == "parsed" else ("active" if status == "needs_confirm" else "")
    tx_action = str(row["tx_action"] or "")
    stage_ref = tx_action[6:] if tx_action.startswith("stage:") else ""
    step3_label = "Confirm" if status == "needs_confirm" else ("Merged" if tx_action == "merged" else "Logged")
    outcome_label = "Needs confirmation" if status == "needs_confirm" else ("Merged by exact UTR match" if tx_action == "merged" else "Added to ledger")

    timeline_html = f"""
    <div class="timeline">
      <div class="tl-step done"><span class="tl-dot"></span>Uploaded</div>
      <div class="tl-line"></div>
      <div class="tl-step {tl_cls2}"><span class="tl-dot"></span>Extracted</div>
      <div class="tl-line"></div>
      <div class="tl-step {tl_cls3}"><span class="tl-dot"></span>{e(step3_label)}</div>
    </div>"""

    retry_html = (
        f'<form action="/receipts/{e(job_id)}/retry" method="post" style="margin-top:12px;">'
        '<button type="submit" class="btn-secondary">Retry scan</button></form>'
        if row["saved_path"] and status in {"error", "skipped_no_key"} and sarvam_configured()
        else ""
    )

    if not raw_json:
        detail_html = (
            '<div class="sub">Reading receipt...</div>'
            if status == "processing"
            else f'<div class="sub">Add your API key in .env.local to scan receipts.</div>{retry_html}'
        )
    else:
        try:
            outer = json.loads(raw_json)
        except json.JSONDecodeError:
            outer = None
        if not isinstance(outer, dict):
            detail_html = '<div class="sub">Finalizing receipt extraction...</div>'
            auto_refresh = 2
        elif not outer.get("ok"):
            detail_html = f'<div class="warn-callout">{e(outer.get("error") or "Scan failed. Try uploading a clearer image.")}</div>{retry_html}'
        else:
            parsed = (outer.get("data") or {}).get("result") or {}
            confs = outer.get("confidences") or {}
            elapsed = outer.get("elapsed_sec", "")

            def _kv_row(label: str, key: str) -> str:
                val = parsed.get(key) or "Not shown"
                c = confs.get(key)
                badge = ""
                if isinstance(c, (int, float)):
                    cls = "ok" if c >= 0.8 else "warn"
                    lbl = f"{round(c * 100)}%" if c >= 0.8 else f"Check ({round(c * 100)}%)"
                    badge = f' <span class="pill {cls}">{lbl}</span>'
                return f'<div class="kv-row"><span class="kv-k">{e(label)}</span><span class="kv-v">{e(val)}{badge}</span></div>'

            rows_html = "".join(
                _kv_row(label, key)
                for label, key in [
                    ("Direction", "direction"),
                    ("UTR", "utr_or_ref"),
                    ("Date", "payment_date_time"),
                    ("Account", "source_account_hint"),
                    ("App", "app_name"),
                    ("Status", "status"),
                ]
            )
            pill_cls = "warn" if status == "needs_confirm" else "ok"
            confirm_cta = (
                f'<a href="/capture/stage/{e(stage_ref)}" class="btn-primary" style="margin-top:12px;">Review &amp; confirm entry</a>'
                if stage_ref
                else ""
            )
            detail_html = f"""
            <div class="twilight-card" style="margin-bottom:12px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
                <span class="pill {pill_cls}">{e(outcome_label)}</span>
                <span class="mono-label" style="color:var(--tx-inverse-2);">{e(elapsed)}s</span>
              </div>
              <div class="hero-amount" style="margin:12px 0 4px;">{e('₹' + str(parsed['amount_inr']) if parsed.get('amount_inr') else 'Unknown')}</div>
              <div style="font-size:14px;color:var(--tx-inverse-2);">{e(parsed.get('payee_or_sender') or 'Unknown payee')}</div>
            </div>
            {confirm_cta}
            <div class="group-card pad" style="margin-top:{'12px' if confirm_cta else '0'};">
              {rows_html}
              <details>
                <summary>Raw JSON output</summary>
                <pre>{e(_sanitize_receipt_json(raw_json))}</pre>
              </details>
            </div>"""

    body = f"""
    {back_topbar("/", "Home", f'<span class="pill {status_class(status)}">{e(status_label(status))}</span>', display_lang=lang, next_url=f"/receipts/{job_id}")}
    {timeline_html}
    {detail_html}
    """
    return render_page(
        f"Pocksy: Receipt {job_id}",
        body,
        active_tab="capture",
        is_demo=bool(profile["is_demo"]) if profile else False,
        auto_refresh_sec=auto_refresh,
        display_lang=lang,
        ui=ui,
    )


@router.post("/receipts/{job_id}/retry")
async def retry_receipt(request: Request, job_id: str, background_tasks: BackgroundTasks) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT filename, content_type, saved_path FROM capture_jobs WHERE id = ? AND profile_id = ?",
            (job_id, profile["id"]),
        ).fetchone()
        if row is None or not row["saved_path"]:
            raise HTTPException(status_code=404, detail="Receipt file not found.")
        if not sarvam_configured():
            raise HTTPException(status_code=400, detail="SARVAM_API_KEY is not configured.")
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            raise HTTPException(status_code=429, detail=quota_err)
        file_path = Path(str(row["saved_path"])).resolve()
        if not file_path.is_relative_to(UPLOADS_DIR.resolve()) or not file_path.is_file():
            raise HTTPException(status_code=404, detail="Saved file missing on disk.")
        conn.execute(
            "UPDATE capture_jobs SET parse_status = 'processing', parse_result_json = NULL, tx_action = NULL WHERE id = ? AND profile_id = ?",
            (job_id, profile["id"]),
        )
        conn.commit()
    background_tasks.add_task(_run_document_ai_job, job_id, file_path.read_bytes(), str(row["filename"]), str(row["content_type"]))
    return RedirectResponse(url=f"/receipts/{job_id}", status_code=303)
