"""Onboarding, Demo Mode, Language Switcher, Health, PWA manifest, SW, and static files."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app.db import (
    _now_iso,
    bind_session_profile,
    consume_sarvam_quota,
    get_active_display_lang,
    get_conn,
    set_display_lang,
)
from app.demo_seed import create_demo_profile
from app.domain import parse_inr_to_paise
from app.domain.daily_budget import (
    cadence_to_days,
    normalize_budget_period,
    normalize_cashflow_shape,
    normalize_saving_style,
)
from app.i18n import build_lang_options_html, get_ui_strings, normalize_lang_code
from app.routes.common import (
    STATIC_DIR,
    client_ip,
    ensure_session_token,
    get_session_profile,
    sarvam_configured,
    set_session_cookie,
)
from app.services import warm_ui_translations
from app.ui import LOGO_SVG, e, render_page

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "app": "pocksy", "sarvam_key_configured": sarvam_configured()}


@router.get("/manifest.webmanifest")
async def manifest() -> Response:
    data = {
        "name": "Pocksy: Safe to spend today",
        "short_name": "Pocksy",
        "description": "Know what is safe to spend today and make your money last.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#fcfcfc",
        "theme_color": "#fcfcfc",
        "icons": [
            {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        ],
        "shortcuts": [
            {"name": "Quick Add", "short_name": "Add", "url": "/capture?tab=type"},
            {"name": "Before you buy", "short_name": "Buy?", "url": "/buy"},
            {"name": "Chat with Pip", "short_name": "Pip", "url": "/ask"},
        ],
        "share_target": {
            "action": "/share-target",
            "method": "POST",
            "enctype": "multipart/form-data",
            "params": {
                "title": "title",
                "text": "text",
                "files": [
                    {
                        "name": "media",
                        "accept": [
                            "image/png",
                            "image/jpeg",
                            "image/jpg",
                            "image/webp",
                            "image/*",
                            "application/pdf",
                        ],
                    }
                ],
            },
        },
    }
    return JSONResponse(content=data, media_type="application/manifest+json")


@router.get("/sw.js")
async def service_worker() -> Response:
    js = """self.addEventListener("install", (event) => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener("fetch", (event) => {
  // Pass-through: keeps POST /share-target going straight to FastAPI.
});
"""
    return Response(
        content=js,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@router.get("/static/{filename}")
async def static_file(filename: str) -> FileResponse:
    target = (STATIC_DIR / filename).resolve()
    if target.parent != STATIC_DIR.resolve() or not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)


@router.post("/language")
async def switch_language(request: Request, lang: str = Form(...), next: str = Form(default="/")) -> RedirectResponse:
    import asyncio as _asyncio

    norm = normalize_lang_code(lang)
    should_warm = False
    quota_note = ""
    with get_conn() as conn:
        token, is_new = ensure_session_token(conn, request)
        _, profile = get_session_profile(conn, request)
        set_display_lang(conn, norm, profile, session_token=token)
        if norm != "en-IN" and sarvam_configured():
            should_warm, q_err = consume_sarvam_quota(conn, client_ip(request), units=1)
            if not should_warm:
                quota_note = q_err or "Daily translation limit reached."
        conn.commit()
    if should_warm:
        try:
            with get_conn() as conn:
                await _asyncio.wait_for(warm_ui_translations(conn, norm, has_key=True), timeout=30.0)
        except Exception:  # noqa: BLE001
            # Never fail a language switch with 500; uncached keys fall back cleanly to English.
            pass
    safe_next = (
        next
        if next.startswith("/")
        and not next.startswith("//")
        and "\\" not in next
        and not any(ord(ch) < 32 for ch in next)
        else "/"
    )
    if quota_note and safe_next == "/onboarding":
        from urllib.parse import quote as _quote
        safe_next = f"/onboarding?err={_quote('Translation limit reached for today — some labels are shown in English.')}"
    resp = RedirectResponse(url=safe_next, status_code=303)
    if is_new:
        set_session_cookie(resp, token, request)
    return resp


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding_page(request: Request, err: str = "", step: str = "") -> HTMLResponse:
    default_next = (date.today() + timedelta(days=15)).isoformat()
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)

    err_html = f'<div class="warn-callout" id="onbErrBanner" style="margin-bottom:12px;">{e(err)}</div>' if err else ""
    start_step = int(step) if step in {"0", "1", "2"} else -1

    back_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>'
    chev_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>'

    wizard_js = f"""
    <script>
    (function() {{
      const DRAFT_KEY = 'pocksy_onb_draft_v1';
      const SERVER_STEP = {start_step};
      const landing = document.getElementById('onbLanding');
      const wizard = document.getElementById('onbWizard');
      const startBtn = document.getElementById('startFreshBtn');
      const backBtn = document.getElementById('wizBackBtn');
      const label = document.getElementById('wizStepLabel');
      const form = document.getElementById('onbForm');
      const langForm = document.getElementById('onbLangForm');
      const demoForm = document.getElementById('onbDemoForm');
      const steps = Array.from(document.querySelectorAll('.wiz-step'));
      const segs = Array.from(document.querySelectorAll('.wiz-seg'));
      let current = 0;
      let advanceTimer = null;

      function saveDraft(inWizard) {{
        if (!form) return;
        const data = {{ inWizard: Boolean(inWizard), step: current, fields: {{}} }};
        form.querySelectorAll('input[name]').forEach(el => {{
          if (el.type === 'hidden' || el.name === 'display_lang') return;
          if (el.type === 'radio') {{
            if (el.checked) data.fields[el.name] = el.value;
          }} else {{
            data.fields[el.name] = el.value;
          }}
        }});
        try {{ sessionStorage.setItem(DRAFT_KEY, JSON.stringify(data)); }} catch (_e) {{}}
      }}

      function clearDraft() {{
        try {{ sessionStorage.removeItem(DRAFT_KEY); }} catch (_e) {{}}
      }}

      function restoreDraft() {{
        let raw = null;
        try {{ raw = sessionStorage.getItem(DRAFT_KEY); }} catch (_e) {{ return false; }}
        if (!raw) return false;
        try {{
          const data = JSON.parse(raw);
          if (form && data.fields) {{
            Object.entries(data.fields).forEach(([k, v]) => {{
              const els = form.querySelectorAll('[name="' + k + '"]');
              els.forEach(el => {{
                if (el.type === 'radio') el.checked = (el.value === v);
                else el.value = String(v);
              }});
            }});
          }}
          if (SERVER_STEP >= 0) {{
            landing.hidden = true;
            wizard.hidden = false;
            showStep(SERVER_STEP, {{ dir: 'fwd', focus: true }});
            return true;
          }}
          if (data.inWizard) {{
            landing.hidden = true;
            wizard.hidden = false;
            showStep(Math.max(0, Math.min(steps.length - 1, Number(data.step) || 0)), {{ dir: 'fwd', focus: false }});
            return true;
          }}
        }} catch (_e) {{}}
        return false;
      }}

      function clearPendingAdvance() {{
        if (advanceTimer) {{ clearTimeout(advanceTimer); advanceTimer = null; }}
      }}

      function calcDaysUntil(dateStr) {{
        if (!dateStr) return 30;
        const t = new Date();
        t.setHours(0, 0, 0, 0);
        const p = dateStr.split('-').map(Number);
        if (p.length !== 3) return 30;
        const d = new Date(p[0], p[1] - 1, p[2]);
        const diff = Math.round((d - t) / 86400000);
        return Math.max(1, diff);
      }}

      function parseAmt(str) {{
        const n = parseFloat(String(str || '').replace(/,/g, '').trim());
        return isNaN(n) || n < 0 ? 0 : n;
      }}

      function fmtInr(n) {{
        return '₹' + Math.round(n).toLocaleString('en-IN');
      }}

      function inferAccountType(name) {{
        const low = String(name || '').toLowerCase();
        if (low.includes('cash')) return 'cash_pocket';
        if (low.includes('lite')) return 'upi_lite_pocket';
        return 'spending';
      }}

      function collectAccounts() {{
        const list = document.getElementById('onbAccountsList');
        if (!list) return [];
        return Array.from(list.querySelectorAll('.onb-acct-row')).map(row => {{
          const name = (row.querySelector('.acct-name-inp')?.value || '').trim() || 'Account';
          return {{
            name,
            type: inferAccountType(name),
            balance: parseAmt(row.querySelector('.acct-bal-inp')?.value || ''),
          }};
        }});
      }}

      function syncAccountsTotalAndPreview() {{
        const rows = collectAccounts();
        const total = rows.reduce((s, r) => s + r.balance, 0);
        const hiddenBal = document.getElementById('starting_balance');
        const hiddenJson = document.getElementById('accounts_json');
        const totalWrap = document.getElementById('onbTotalWrap');
        const totalEl = document.getElementById('onbTotalBalance');
        if (hiddenBal) hiddenBal.value = total > 0 ? String(Math.round(total * 100) / 100) : '';
        if (hiddenJson) hiddenJson.value = JSON.stringify(rows);
        if (totalEl) totalEl.textContent = fmtInr(total);
        if (totalWrap) totalWrap.hidden = total <= 0;

        const preview = document.getElementById('onbPreview');
        const previewText = document.getElementById('onbPreviewText');
        if (!preview || !previewText) return;

        if (total <= 0) {{
          preview.hidden = true;
          return;
        }}
        preview.hidden = false;

        const shape = form.querySelector('input[name="cashflow_shape"]:checked')?.value || 'fixed_periodic';
        const style = form.querySelector('input[name="saving_style"]:checked')?.value || 'save_first';
        const days = shape === 'irregular'
          ? Math.max(7, parseInt(document.getElementById('target_runway_days')?.value || '30', 10) || 30)
          : calcDaysUntil(document.getElementById('next_inflow_date')?.value || '');
        const existingAside = parseAmt(document.getElementById('set_aside')?.value || '');

        if (style === 'spend_cap') {{
          const cap = parseAmt(document.getElementById('cycle_cap')?.value || '');
          const pool = cap > 0 ? Math.min(Math.max(0, total - existingAside), cap) : Math.max(0, total - existingAside);
          const daily = pool / days;
          if (cap > 0 && total > cap) {{
            previewText.innerHTML = '<strong>' + fmtInr(daily) + '/day</strong> from your ' + fmtInr(cap) + ' limit over ' + days + ' days. ' + fmtInr(Math.max(0, total - pool)) + ' stays untouched.';
          }} else {{
            previewText.innerHTML = '<strong>' + fmtInr(daily) + '/day</strong> over ' + days + ' days.';
          }}
        }} else if (style === 'balance_floor') {{
          const floor = parseAmt(document.getElementById('balance_floor')?.value || '');
          const reserved = existingAside + floor;
          const pool = Math.max(0, total - reserved);
          const daily = pool / days;
          previewText.innerHTML = '<strong>' + fmtInr(daily) + '/day</strong>' + (floor > 0 ? ' keeping ' + fmtInr(floor) + ' floor untouched' : '') + ', over ' + days + ' days.';
        }} else {{
          const sfAmt = parseAmt(document.getElementById('save_first_target')?.value || '');
          const poolNow = Math.max(0, total - existingAside);
          const poolLocked = Math.max(0, total - existingAside - sfAmt);
          const dailyLocked = poolLocked / days;
          if (sfAmt > 0) {{
            previewText.innerHTML = '<strong>' + fmtInr(dailyLocked) + '/day</strong> once ' + fmtInr(sfAmt) + ' is reserved (<strong>' + fmtInr(poolNow / days) + '/day</strong> until you lock it), over ' + days + ' days.';
          }} else {{
            previewText.innerHTML = '<strong>' + fmtInr(poolNow / days) + '/day</strong>' + (existingAside > 0 ? ' after ' + fmtInr(existingAside) + ' already saved' : '') + ', over ' + days + ' days.';
          }}
        }}
      }}

      function bindAccountRow(row) {{
        const rm = row.querySelector('.acct-remove-btn');
        if (rm) {{
          rm.addEventListener('click', () => {{
            row.remove();
            syncAccountsTotalAndPreview();
            saveDraft(true);
          }});
        }}
        row.querySelectorAll('input, select').forEach(el => {{
          el.addEventListener('input', syncAccountsTotalAndPreview);
          el.addEventListener('change', syncAccountsTotalAndPreview);
        }});
      }}

      const addAcctBtn = document.getElementById('addAccountBtn');
      const acctsList = document.getElementById('onbAccountsList');
      let extraAcctIdx = 2;
      if (addAcctBtn && acctsList) {{
        acctsList.querySelectorAll('.onb-acct-row').forEach(bindAccountRow);
        addAcctBtn.addEventListener('click', () => {{
          extraAcctIdx += 1;
          const row = document.createElement('div');
          row.className = 'onb-acct-row';
          row.innerHTML =
            '<input id="acct_name_' + extraAcctIdx + '" name="acct_name_' + extraAcctIdx + '" type="text" class="acct-name-inp" placeholder="Account name" aria-label="Account name">' +
            '<input id="acct_bal_' + extraAcctIdx + '" name="acct_bal_' + extraAcctIdx + '" type="text" class="acct-bal-inp" inputmode="decimal" placeholder="₹ 0" aria-label="Amount">' +
            '<button type="button" class="acct-remove-btn" aria-label="Remove account">Remove</button>';
          acctsList.appendChild(row);
          bindAccountRow(row);
          row.querySelector('.acct-name-inp')?.focus();
          syncAccountsTotalAndPreview();
        }});
      }}

      function syncModeFields() {{
        const shapeEl = form && form.querySelector('input[name="cashflow_shape"]:checked');
        const styleEl = form && form.querySelector('input[name="saving_style"]:checked');
        const shape = shapeEl ? shapeEl.value : 'fixed_periodic';
        const style = styleEl ? styleEl.value : 'save_first';
        const isIrreg = shape === 'irregular';
        const isMixed = shape === 'mixed';
        const isCap = style === 'spend_cap';
        const isFloor = style === 'balance_floor';
        const fixedGrp = document.getElementById('onbFixedFields');
        const irregGrp = document.getElementById('onbIrregFields');
        const mixedGrp = document.getElementById('onbMixedFields');
        const capGrp = document.getElementById('onbCapFields');
        const sfGrp = document.getElementById('onbSaveFirstFields');
        const floorGrp = document.getElementById('onbFloorBalFields');
        const nextInp = document.getElementById('next_inflow_date');
        if (fixedGrp) fixedGrp.hidden = isIrreg;
        if (irregGrp) irregGrp.hidden = !isIrreg;
        if (mixedGrp) mixedGrp.hidden = !isMixed;
        if (capGrp) capGrp.hidden = !isCap;
        if (sfGrp) sfGrp.hidden = (isCap || isFloor);
        if (floorGrp) floorGrp.hidden = !isFloor;
        if (nextInp) nextInp.required = !isIrreg;
        syncAccountsTotalAndPreview();
      }}

      function showStep(idx, opts) {{
        clearPendingAdvance();
        const dir = (opts && opts.dir) || 'fwd';
        const focusFirst = Boolean(opts && opts.focus);
        current = idx;
        steps.forEach((s, i) => {{
          const on = i === idx;
          s.classList.remove('active', 'from-back');
          if (on) {{
            void s.offsetWidth;
            if (dir === 'back') s.classList.add('from-back');
            s.classList.add('active');
          }}
        }});
        segs.forEach((g, i) => g.classList.toggle('done', i <= idx));
        const stepTpl = {json.dumps(ui['onb_step_of'], ensure_ascii=False)};
        if (label) label.textContent = stepTpl.replace('{{cur}}', String(idx + 1)).replace('{{total}}', String(steps.length));
        const errBanner = document.getElementById('onbErrBanner');
        if (errBanner && opts && opts.clearErr) errBanner.hidden = true;
        syncModeFields();
        if (focusFirst && idx !== 1) {{
          const inp = steps[idx].querySelector('input[type="text"]:not([hidden])');
          if (inp && !inp.value.trim()) setTimeout(() => inp.focus({{ preventScroll: true }}), 120);
        }}
        saveDraft(true);
        window.scrollTo({{ top: 0, behavior: 'smooth' }});
      }}

      function validateStep(idx) {{
        if (idx === 2) {{
          syncAccountsTotalAndPreview();
          const bal = parseAmt(document.getElementById('starting_balance')?.value || '');
          if (bal <= 0) {{
            const firstBal = document.querySelector('#onbAccountsList .acct-bal-inp');
            if (firstBal) {{ firstBal.focus(); firstBal.setCustomValidity('Enter at least one account balance.'); firstBal.reportValidity(); firstBal.setCustomValidity(''); }}
            return false;
          }}
        }}
        const fields = Array.from(steps[idx].querySelectorAll('input, select, textarea'));
        for (const el of fields) {{
          if (el.type === 'hidden') continue;
          if (!el.reportValidity()) return false;
        }}
        return true;
      }}

      function scheduleAdvance() {{
        clearPendingAdvance();
        if (current >= steps.length - 1) return;
        advanceTimer = setTimeout(() => {{
          advanceTimer = null;
          if (validateStep(current)) showStep(current + 1, {{ dir: 'fwd', focus: true }});
        }}, 260);
      }}

      if (startBtn) {{
        startBtn.addEventListener('click', () => {{
          landing.hidden = true;
          wizard.hidden = false;
          showStep(0, {{ dir: 'fwd', focus: true }});
        }});
      }}

      if (backBtn) {{
        backBtn.addEventListener('click', () => {{
          clearPendingAdvance();
          if (current === 0) {{
            wizard.hidden = true;
            landing.hidden = false;
            saveDraft(false);
          }} else {{
            showStep(current - 1, {{ dir: 'back', focus: false, clearErr: true }});
          }}
        }});
      }}

      document.querySelectorAll('[data-wiz-next]').forEach(btn => {{
        btn.addEventListener('click', () => {{
          clearPendingAdvance();
          if (!validateStep(current)) return;
          if (current < steps.length - 1) showStep(current + 1, {{ dir: 'fwd', focus: true, clearErr: true }});
        }});
      }});

      document.querySelectorAll('.opt-card input[type="radio"]').forEach(radio => {{
        radio.addEventListener('click', () => {{
          syncModeFields();
          saveDraft(true);
        }});
      }});
      syncModeFields();

      if (form) {{
        form.addEventListener('input', () => {{ syncAccountsTotalAndPreview(); saveDraft(!wizard.hidden); }});
        form.addEventListener('change', () => {{ syncAccountsTotalAndPreview(); saveDraft(!wizard.hidden); }});
        form.addEventListener('submit', (ev) => {{
          syncAccountsTotalAndPreview();
          const bal = parseAmt(document.getElementById('starting_balance')?.value || '');
          if (bal <= 0) {{
            ev.preventDefault();
            const firstBal = document.querySelector('#onbAccountsList .acct-bal-inp');
            if (firstBal) {{ firstBal.focus(); firstBal.setCustomValidity('Enter at least one amount.'); firstBal.reportValidity(); firstBal.setCustomValidity(''); }}
            return;
          }}
          saveDraft(true);
        }});
        form.addEventListener('keydown', (ev) => {{
          if (ev.key === 'Enter' && ev.target.tagName === 'INPUT' && ev.target.type !== 'submit' && current < steps.length - 1) {{
            ev.preventDefault();
            clearPendingAdvance();
            if (validateStep(current)) showStep(current + 1, {{ dir: 'fwd', focus: true }});
          }}
        }});
      }}

      if (langForm) {{
        langForm.addEventListener('submit', () => saveDraft(!wizard.hidden));
        const sel = langForm.querySelector('select[name="lang"]');
        if (sel) sel.addEventListener('change', () => saveDraft(!wizard.hidden));
      }}
      if (demoForm) demoForm.addEventListener('submit', () => clearDraft());

      if (!restoreDraft() && SERVER_STEP >= 0) {{
        landing.hidden = true;
        wizard.hidden = false;
        showStep(SERVER_STEP, {{ dir: 'fwd', focus: true }});
      }}
    }})();
    </script>"""

    try:
        step_label_1 = ui["onb_step_of"].format(cur=1, total=3)
    except (KeyError, ValueError):
        step_label_1 = "Step 1 of 3"

    has_active_profile = profile is not None
    back_to_app_html = (
        f'<a href="/" class="onb-back-app">{back_svg}<span>Back to app</span></a>'
        if has_active_profile
        else ""
    )
    body = f"""
    <header class="topbar" style="position:static;margin-bottom:4px;">
      <div class="brand">
        <span class="brand-wordmark">Pocksy<span class="brand-dot">.</span></span>
      </div>
      <div class="topbar-right" style="gap:10px;">
        {back_to_app_html}
        <form action="/language" method="post" class="inline" id="onbLangForm">
          <input type="hidden" name="next" value="/onboarding">
          <select name="lang" class="lang-select" aria-label="Display language" onchange="this.form.submit()">
            {build_lang_options_html(lang)}
          </select>
        </form>
      </div>
    </header>
    {err_html}

    <section class="onb-minimal" id="onbLanding">
      <div class="onb-hero-center">
        <span class="onb-mark-lg" aria-hidden="true">{LOGO_SVG}</span>
        <h1>{e(ui['onb_headline'])}</h1>
        <p class="onb-audience">{e(ui['onb_audience'])}</p>
      </div>
      <div class="onb-footer-cta">
        <div class="onb-actions">
          <button type="button" id="startFreshBtn" class="btn-primary">{e(ui['onb_start_fresh'])}</button>
          <form action="/demo/start" method="post" id="onbDemoForm">
            <button type="submit" class="btn-secondary">{e(ui['onb_try_demo'])}</button>
          </form>
        </div>
        <p class="onb-note">No bank login needed. Your data stays in this browser.</p>
      </div>
    </section>

    <section class="onb-wizard" id="onbWizard" hidden>
      <div class="wiz-nav">
        <button type="button" id="wizBackBtn" class="wiz-back">{back_svg}<span>{e(ui['onb_back'])}</span></button>
        <span id="wizStepLabel" class="mono-label">{e(step_label_1)}</span>
      </div>
      <div class="wiz-progress" aria-hidden="true">
        <span class="wiz-seg done"></span>
        <span class="wiz-seg"></span>
        <span class="wiz-seg"></span>
      </div>

      <form action="/onboarding" method="post" id="onbForm">
        <input type="hidden" name="display_lang" value="{e(lang)}">

        <div class="wiz-step active" data-step="0">
          <h2 class="wiz-title">{e(ui['onb_step1_title'])}</h2>
          <p class="wiz-sub">{e(ui['onb_step1_sub'])}</p>
          <div class="field" style="margin-top:0;">
            <label for="user_name">{e(ui['onb_name_label'])}</label>
            <input id="user_name" name="user_name" type="text" placeholder="Your name" autocomplete="given-name" required>
          </div>
          <div class="field" style="margin-top:18px;">
            <span class="field-label" id="lbl_cashflow_q">{e(ui['onb_cashflow_q'])}</span>
            <div class="micro" style="margin-bottom:8px;">{e(ui['onb_cashflow_note'])}</div>
            <div class="opt-list" role="radiogroup" aria-labelledby="lbl_cashflow_q">
              <label class="opt-card">
                <input type="radio" name="cashflow_shape" value="fixed_periodic" required>
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_cf_fixed_t'])}</span><span class="opt-desc">{e(ui['onb_cf_fixed_d'])}</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="cashflow_shape" value="irregular">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_cf_irreg_t'])}</span><span class="opt-desc">{e(ui['onb_cf_irreg_d'])}</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="cashflow_shape" value="mixed">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_cf_mixed_t'])}</span><span class="opt-desc">{e(ui['onb_cf_mixed_d'])}</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
            </div>
          </div>
          <div class="wiz-footer">
            <button type="button" class="btn-primary" data-wiz-next>{e(ui['onb_continue'])}</button>
          </div>
        </div>

        <div class="wiz-step" data-step="1">
          <h2 class="wiz-title">{e(ui['onb_step2_title'])}</h2>
          <p class="wiz-sub">{e(ui['onb_step2_sub'])}</p>
          <div class="field" style="margin-top:0;">
            <span class="field-label" id="lbl_style_q">{e(ui['onb_style_q'])}</span>
            <div class="opt-list" role="radiogroup" aria-labelledby="lbl_style_q">
              <label class="opt-card">
                <input type="radio" name="saving_style" value="save_first" checked required>
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_style_sf_t'])}</span><span class="opt-desc">{e(ui['onb_style_sf_d'])}</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="saving_style" value="spend_cap">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_style_cap_t'])}</span><span class="opt-desc">{e(ui['onb_style_cap_d'])}</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="saving_style" value="balance_floor">
                <span class="opt-copy"><span class="opt-title">Balance floor</span><span class="opt-desc">Keep at least a set amount untouched; spend the rest</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
            </div>
          </div>
          <div class="field" style="margin-top:16px;">
            <span class="field-label" id="lbl_focus_q">{e(ui['onb_focus_label'])}</span>
            <div class="opt-grid-2" role="radiogroup" aria-labelledby="lbl_focus_q">
              <label class="opt-card opt-card-compact">
                <input type="radio" name="main_problem" value="Small daily spends" required>
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_focus_small'])}</span></span>
              </label>
              <label class="opt-card opt-card-compact">
                <input type="radio" name="main_problem" value="Running short early">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_focus_short'])}</span></span>
              </label>
              <label class="opt-card opt-card-compact">
                <input type="radio" name="main_problem" value="Impulse buys">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_focus_impulse'])}</span></span>
              </label>
              <label class="opt-card opt-card-compact">
                <input type="radio" name="main_problem" value="Missing cash and UPI">
                <span class="opt-copy"><span class="opt-title">{e(ui['onb_focus_missing'])}</span></span>
              </label>
            </div>
          </div>
          <div class="field" style="margin-top:16px;">
            <label for="resolution_text">{e(ui['onb_resolution_label'])}</label>
            <input id="resolution_text" name="resolution_text" type="text" placeholder="e.g. Keep weekend spends under ₹500" required>
          </div>
          <div class="wiz-footer">
            <button type="button" class="btn-primary" data-wiz-next>{e(ui['onb_continue'])}</button>
          </div>
        </div>

        <div class="wiz-step" data-step="2">
          <h2 class="wiz-title">{e(ui['onb_step3_title'])}</h2>
          <p class="wiz-sub">{e(ui['onb_step3_sub'])}</p>
          <div class="field" style="margin-top:0;">
            <span class="field-label">Where is your money right now?</span>
            <div class="micro" style="margin:-2px 0 8px;">Spending accounts only — skip long-term savings.</div>
            <input id="starting_balance" name="starting_balance" type="hidden" value="">
            <input id="accounts_json" name="accounts_json" type="hidden" value="">
            <div id="onbAccountsList" class="onb-accounts-list">
              <div class="onb-acct-row">
                <input id="acct_name_1" name="acct_name_1" type="text" class="acct-name-inp" value="Bank account" placeholder="e.g. HDFC, SBI" aria-label="Account name">
                <input id="acct_bal_1" name="acct_bal_1" type="text" class="acct-bal-inp" inputmode="decimal" placeholder="₹ 0" aria-label="Amount">
              </div>
              <div class="onb-acct-row">
                <input id="acct_name_2" name="acct_name_2" type="text" class="acct-name-inp" value="Cash" placeholder="Cash" aria-label="Account name">
                <input id="acct_bal_2" name="acct_bal_2" type="text" class="acct-bal-inp" inputmode="decimal" placeholder="₹ 0" aria-label="Amount">
              </div>
            </div>
            <div class="onb-accounts-foot">
              <button type="button" id="addAccountBtn" class="onb-add-acct">+ Add another</button>
              <span class="onb-total-lbl" id="onbTotalWrap" hidden>Total <strong id="onbTotalBalance">₹0</strong></span>
            </div>
          </div>
          <div id="onbFixedFields">
            <div class="grid-2 field">
              <div>
                <label for="inflow_cadence">{e(ui['onb_cadence_label'])}</label>
                <select id="inflow_cadence" name="inflow_cadence">
                  <option value="monthly" selected>{e(ui['onb_cad_monthly'])}</option>
                  <option value="biweekly">{e(ui['onb_cad_biweekly'])}</option>
                  <option value="weekly">{e(ui['onb_cad_weekly'])}</option>
                </select>
              </div>
              <div>
                <label for="next_inflow_date">{e(ui['onb_next_inflow_label'])}</label>
                <input id="next_inflow_date" name="next_inflow_date" type="date" value="{e(default_next)}">
              </div>
            </div>
          </div>
          <div id="onbIrregFields" hidden>
            <div class="field">
              <label for="target_runway_days">{e(ui['onb_runway_label'])}</label>
              <input id="target_runway_days" name="target_runway_days" type="number" min="7" max="365" value="45" placeholder="45">
              <div class="micro" style="margin-top:4px;">{e(ui['onb_runway_note'])}</div>
            </div>
          </div>
          <div id="onbMixedFields" hidden>
            <div class="field">
              <label for="floor_amount">{e(ui['onb_floor_label'])}</label>
              <input id="floor_amount" name="floor_amount" type="text" inputmode="decimal" placeholder="0">
            </div>
          </div>
          <div id="onbCapFields" hidden>
            <div class="grid-2 field">
              <div>
                <label for="cycle_cap">{e(ui['onb_cap_label'])}</label>
                <input id="cycle_cap" name="cycle_cap" type="text" inputmode="decimal" placeholder="12,000">
              </div>
              <div>
                <label for="cycle_cap_buffer_pct">{e(ui['onb_buffer_label'])}</label>
                <input id="cycle_cap_buffer_pct" name="cycle_cap_buffer_pct" type="number" min="0" max="50" value="10">
              </div>
            </div>
          </div>
          <div id="onbSaveFirstFields">
            <div class="grid-2 field">
              <div>
                <label for="save_first_target">{e(ui['onb_sf_target_label'])}</label>
                <input id="save_first_target" name="save_first_target" type="text" inputmode="decimal" placeholder="2,000">
              </div>
              <div>
                <label for="save_first_pct">{e(ui['onb_sf_pct_label'])}</label>
                <input id="save_first_pct" name="save_first_pct" type="number" min="0" max="90" value="" placeholder="20">
              </div>
            </div>
          </div>
          <div id="onbFloorBalFields" hidden>
            <div class="field">
              <label for="balance_floor">Keep at least (₹)</label>
              <input id="balance_floor" name="balance_floor" type="text" inputmode="decimal" placeholder="5,000">
            </div>
          </div>
          <div class="field">
            <label for="budget_period">Show safe limit as</label>
            <select id="budget_period" name="budget_period">
              <option value="daily" selected>Daily</option>
              <option value="weekly">Weekly</option>
              <option value="monthly">Monthly</option>
            </select>
          </div>

          <details class="opt-extras">
            <summary><span>{e(ui['onb_optional_goal'])}</span>{chev_svg}</summary>
            <div class="grid-2 field">
              <div>
                <label for="set_aside">Set aside (₹)</label>
                <input id="set_aside" name="set_aside" type="text" inputmode="decimal" placeholder="0">
              </div>
              <div>
                <label for="set_aside_target">Goal target (₹)</label>
                <input id="set_aside_target" name="set_aside_target" type="text" inputmode="decimal" placeholder="20,000">
              </div>
            </div>
            <div class="field">
              <label for="set_aside_target_date">Goal target date</label>
              <input id="set_aside_target_date" name="set_aside_target_date" type="date" value="">
            </div>
          </details>

          <p class="onb-preview-line" id="onbPreview" aria-live="polite" hidden>
            <span id="onbPreviewText"></span>
          </p>

          <div class="wiz-footer">
            <button type="submit" class="btn-primary">{e(ui['onb_create_ledger'])}</button>
          </div>
        </div>
      </form>
    </section>
    """
    return render_page(
        "Pocksy setup",
        body,
        page_class="onboarding",
        show_nav=False,
        show_watermark=False,
        display_lang=lang,
        ui=ui,
        extra_script=wizard_js,
    )


@router.post("/demo/start")
async def start_demo(request: Request) -> RedirectResponse:
    with get_conn() as conn:
        token, _ = ensure_session_token(conn, request)
        create_demo_profile(conn, token)
    resp = RedirectResponse(url="/?msg=demo_ready", status_code=303)
    set_session_cookie(resp, token, request)
    return resp


@router.post("/onboarding")
async def submit_onboarding(
    request: Request,
    user_name: str = Form(...),
    main_problem: str = Form(...),
    resolution_text: str = Form(...),
    starting_balance: str = Form(...),
    accounts_json: str = Form(default=""),
    cashflow_shape: str = Form(default=""),
    income_pattern: str = Form(default=""),
    saving_style: str = Form(default="save_first"),
    inflow_cadence: str = Form(default="monthly"),
    next_inflow_date: str = Form(default=""),
    target_runway_days: int = Form(default=45),
    floor_amount: str = Form(default="0"),
    cycle_cap: str = Form(default="0"),
    cycle_cap_buffer_pct: int = Form(default=10),
    save_first_target: str = Form(default="0"),
    save_first_pct: str = Form(default="0"),
    balance_floor: str = Form(default="0"),
    budget_period: str = Form(default="daily"),
    set_aside: str = Form(default="0"),
    set_aside_target: str = Form(default="0"),
    set_aside_target_date: str = Form(default=""),
    display_lang: str = Form(default="en-IN"),
) -> RedirectResponse:
    parsed_accounts: list[tuple[str, str, int]] = []
    if accounts_json.strip():
        try:
            raw_list = json.loads(accounts_json)
            if isinstance(raw_list, list):
                for item in raw_list[:10]:
                    if not isinstance(item, dict):
                        continue
                    a_name = str(item.get("name") or "").strip()[:60] or "Account"
                    low_name = a_name.lower()
                    raw_type = str(item.get("type") or "").strip()
                    if raw_type in {"spending", "cash_pocket", "upi_lite_pocket"}:
                        a_type = raw_type
                    elif "cash" in low_name:
                        a_type = "cash_pocket"
                    elif "lite" in low_name:
                        a_type = "upi_lite_pocket"
                    else:
                        a_type = "spending"
                    a_bal = parse_inr_to_paise(str(item.get("balance", "0")))
                    if a_bal is not None and a_bal > 0:
                        parsed_accounts.append((a_name, a_type, a_bal))
        except (ValueError, TypeError):
            parsed_accounts = []

    if parsed_accounts:
        bal_paise = sum(b for _, _, b in parsed_accounts)
    else:
        bal_paise = parse_inr_to_paise(starting_balance)
        if bal_paise is None:
            return RedirectResponse(
                url="/onboarding?step=2&err=Enter+a+valid+starting+balance.",
                status_code=303,
            )
    shape = normalize_cashflow_shape(cashflow_shape or income_pattern or "fixed_periodic")
    legacy_pattern = income_pattern.strip() or (
        "irregular" if shape == "irregular" else ("mixed" if shape == "mixed" else "fixed_date")
    )
    style = normalize_saving_style(saving_style)
    cadence = inflow_cadence.strip().lower() if inflow_cadence.strip().lower() in {"weekly", "biweekly", "monthly", "custom"} else "monthly"
    cyc_days = cadence_to_days(cadence, 30)
    runway_d = max(7, min(365, int(target_runway_days or 45)))
    floor_paise = parse_inr_to_paise(floor_amount) or 0
    cap_paise = parse_inr_to_paise(cycle_cap) or 0
    buf_pct = max(0, min(50, int(cycle_cap_buffer_pct or 10)))
    sf_target_paise = parse_inr_to_paise(save_first_target) or 0
    sf_pct = max(0, min(90, int(save_first_pct.strip() or "0"))) if save_first_pct.strip().isdigit() else 0
    bal_floor_paise = parse_inr_to_paise(balance_floor) or 0
    norm_period = normalize_budget_period(budget_period)

    safe_inflow_date = next_inflow_date.strip()
    if not safe_inflow_date:
        safe_inflow_date = (date.today() + timedelta(days=runway_d if shape == "irregular" else cyc_days)).isoformat()
    else:
        try:
            date.fromisoformat(safe_inflow_date)
        except ValueError:
            safe_inflow_date = (date.today() + timedelta(days=runway_d if shape == "irregular" else cyc_days)).isoformat()

    aside_paise = parse_inr_to_paise(set_aside) or 0
    target_paise = parse_inr_to_paise(set_aside_target) or 0
    target_date_val = set_aside_target_date.strip() or None
    if target_date_val:
        try:
            date.fromisoformat(target_date_val)
        except ValueError:
            target_date_val = None
    norm_lang = normalize_lang_code(display_lang)

    # Preserve the user's exact resolution wording and currency figures verbatim.
    goal_summary = resolution_text.strip()[:200]

    profile_id = "usr-" + uuid.uuid4().hex[:8]
    with get_conn() as conn:
        token, _ = ensure_session_token(conn, request)
        conn.execute(
            """
            INSERT INTO profiles
            (id, is_demo, user_name, income_pattern, main_problem, resolution_text,
             resolution_goal_summary, next_inflow_date, cycle_days, set_aside_paise,
             set_aside_target_paise, set_aside_label, set_aside_target_date, display_lang,
             opening_baseline_balance_paise, last_balance_checked_at, created_at,
             cashflow_shape, saving_style, inflow_cadence, target_runway_days,
             floor_amount_paise, cycle_cap_paise, cycle_cap_buffer_pct,
             save_first_target_paise, save_first_pct, cycle_start_date,
             balance_floor_paise, budget_period)
            VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                user_name.strip()[:80],
                legacy_pattern,
                main_problem.strip()[:120],
                resolution_text.strip()[:200],
                goal_summary,
                safe_inflow_date,
                cyc_days,
                aside_paise,
                target_paise,
                "Set aside goal" if target_paise > 0 else "",
                target_date_val,
                norm_lang,
                _now_iso(),
                shape,
                style,
                cadence,
                runway_d,
                floor_paise,
                cap_paise,
                buf_pct,
                sf_target_paise,
                sf_pct,
                date.today().isoformat(),
                bal_floor_paise,
                norm_period,
            ),
        )
        if parsed_accounts:
            for idx, (a_name, a_type, a_bal) in enumerate(parsed_accounts):
                key_hint = "primary" if idx == 0 else f"acct-{idx}"
                conn.execute(
                    """
                    INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (f"{profile_id}-a{idx}", profile_id, key_hint, a_name, a_type, a_bal, _now_iso()),
                )
        else:
            conn.execute(
                """
                INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
                VALUES (?, ?, 'primary', 'Main Account', 'spending', ?, ?, 0)
                """,
                (f"{profile_id}-main", profile_id, bal_paise, _now_iso()),
            )
        # Auto-activate the user's onboarding resolution as their first monitored promise.
        from app.db import get_week_start_iso

        res_clean = resolution_text.strip()[:160]
        if res_clean:
            rt = "budget_adherence" if main_problem.strip() == "Running short early" else "custom_habit"
            conn.execute(
                """
                INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at,
                                     rule_type, period, retry_count, check_ins_json)
                VALUES (?, ?, ?, ?, 'active', ?, ?, 'week', 0, '[]')
                """,
                ("p-" + uuid.uuid4().hex[:8], profile_id, get_week_start_iso(), res_clean, _now_iso(), rt),
            )
        if target_paise > 0:
            conn.execute(
                """
                INSERT INTO goals(id, profile_id, name, kind, priority, target_paise, saved_paise, target_date_iso, status, created_at)
                VALUES (?, ?, ?, 'save_goal', 'must', ?, ?, ?, 'active', ?)
                """,
                (
                    "g-" + uuid.uuid4().hex[:8],
                    profile_id,
                    "Savings target",
                    target_paise,
                    min(aside_paise, target_paise),
                    target_date_val,
                    _now_iso(),
                ),
            )
        bind_session_profile(conn, token, profile_id)
        set_display_lang(conn, norm_lang, session_token=token)
        conn.commit()
    resp = RedirectResponse(url="/", status_code=303)
    set_session_cookie(resp, token, request)
    return resp
