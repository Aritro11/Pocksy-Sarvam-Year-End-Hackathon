"""Onboarding, Demo Mode, Language Switcher, Health, PWA manifest, SW, and static files."""

from __future__ import annotations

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
from app.i18n import build_lang_options_html, get_ui_strings, normalize_lang_code
from app.routes.common import (
    STATIC_DIR,
    client_ip,
    ensure_session_token,
    get_session_profile,
    sarvam_configured,
    set_session_cookie,
)
from app.services import summarize_resolution_with_105b, warm_ui_translations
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
    norm = normalize_lang_code(lang)
    with get_conn() as conn:
        token, is_new = ensure_session_token(conn, request)
        _, profile = get_session_profile(conn, request)
        set_display_lang(conn, norm, profile, session_token=token)
        conn.commit()
        if norm not in {"en-IN", "hi-IN"} and sarvam_configured():
            allowed, _ = consume_sarvam_quota(conn, client_ip(request), units=1)
            if allowed:
                await warm_ui_translations(conn, norm, has_key=True)
    safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
    resp = RedirectResponse(url=safe_next, status_code=303)
    if is_new:
        set_session_cookie(resp, token, request)
    return resp


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding_page(request: Request) -> HTMLResponse:
    default_next = (date.today() + timedelta(days=15)).isoformat()
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)

    back_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>'
    chev_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>'

    wizard_js = """
    <script>
    (function() {
      const landing = document.getElementById('onbLanding');
      const wizard = document.getElementById('onbWizard');
      const startBtn = document.getElementById('startFreshBtn');
      const backBtn = document.getElementById('wizBackBtn');
      const label = document.getElementById('wizStepLabel');
      const form = document.getElementById('onbForm');
      const steps = Array.from(document.querySelectorAll('.wiz-step'));
      const segs = Array.from(document.querySelectorAll('.wiz-seg'));
      let current = 0;
      let advanceTimer = null;

      function clearPendingAdvance() {
        if (advanceTimer) { clearTimeout(advanceTimer); advanceTimer = null; }
      }

      function showStep(idx, opts) {
        clearPendingAdvance();
        const dir = (opts && opts.dir) || 'fwd';
        const focusFirst = Boolean(opts && opts.focus);
        current = idx;
        steps.forEach((s, i) => {
          const on = i === idx;
          s.classList.remove('active', 'from-back');
          if (on) {
            void s.offsetWidth;
            if (dir === 'back') s.classList.add('from-back');
            s.classList.add('active');
          }
        });
        segs.forEach((g, i) => g.classList.toggle('done', i <= idx));
        if (label) label.textContent = 'Step ' + (idx + 1) + ' of ' + steps.length;
        if (focusFirst && idx !== 1) {
          const inp = steps[idx].querySelector('input[type="text"]:not([hidden])');
          if (inp && !inp.value.trim()) setTimeout(() => inp.focus({ preventScroll: true }), 120);
        }
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }

      function validateStep(idx) {
        const fields = Array.from(steps[idx].querySelectorAll('input, select, textarea'));
        for (const el of fields) {
          if (el.type === 'hidden') continue;
          if (!el.reportValidity()) return false;
        }
        return true;
      }

      function scheduleAdvance() {
        clearPendingAdvance();
        if (current >= steps.length - 1) return;
        advanceTimer = setTimeout(() => {
          advanceTimer = null;
          if (validateStep(current)) showStep(current + 1, { dir: 'fwd', focus: true });
        }, 260);
      }

      if (startBtn) {
        startBtn.addEventListener('click', () => {
          landing.hidden = true;
          wizard.hidden = false;
          showStep(0, { dir: 'fwd', focus: true });
        });
      }

      if (backBtn) {
        backBtn.addEventListener('click', () => {
          clearPendingAdvance();
          if (current === 0) {
            wizard.hidden = true;
            landing.hidden = false;
          } else {
            showStep(current - 1, { dir: 'back', focus: false });
          }
        });
      }

      document.querySelectorAll('[data-wiz-next]').forEach(btn => {
        btn.addEventListener('click', () => {
          clearPendingAdvance();
          if (!validateStep(current)) return;
          if (current < steps.length - 1) showStep(current + 1, { dir: 'fwd', focus: true });
        });
      });

      // Auto-advance when a radio option is selected and the step's text input is already filled
      document.querySelectorAll('.opt-card input[type="radio"]').forEach(radio => {
        radio.addEventListener('click', () => {
          const stepEl = radio.closest('.wiz-step');
          if (!stepEl || !stepEl.classList.contains('active')) return;
          const textInp = stepEl.querySelector('input[type="text"]');
          if (textInp && !textInp.value.trim()) {
            setTimeout(() => textInp.focus({ preventScroll: true }), 80);
            return;
          }
          scheduleAdvance();
        });
      });

      if (form) {
        form.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' && ev.target.tagName === 'INPUT' && ev.target.type !== 'submit' && current < steps.length - 1) {
            ev.preventDefault();
            clearPendingAdvance();
            if (validateStep(current)) showStep(current + 1, { dir: 'fwd', focus: true });
          }
        });
      }
    })();
    </script>"""

    body = f"""
    <header class="topbar" style="position:static;margin-bottom:4px;">
      <div class="brand">
        <span class="brand-icon">{LOGO_SVG}</span>
        <span class="brand-wordmark">Pocksy<span class="brand-dot">.</span></span>
      </div>
      <form action="/language" method="post" class="inline">
        <input type="hidden" name="next" value="/onboarding">
        <select name="lang" class="lang-select" aria-label="Display language" onchange="this.form.submit()">
          {build_lang_options_html(lang)}
        </select>
      </form>
    </header>

    <section class="onb-minimal" id="onbLanding">
      <h1>Know what you can spend today without running out before payday.</h1>
      <div class="onb-actions">
        <form action="/demo/start" method="post">
          <button type="submit" class="btn-primary">Try Live Demo</button>
        </form>
        <button type="button" id="startFreshBtn" class="btn-secondary">Start fresh</button>
      </div>
    </section>

    <section class="onb-wizard" id="onbWizard" hidden>
      <div class="wiz-nav">
        <button type="button" id="wizBackBtn" class="wiz-back">{back_svg}<span>Back</span></button>
        <span id="wizStepLabel" class="mono-label">Step 1 of 3</span>
      </div>
      <div class="wiz-progress" aria-hidden="true">
        <span class="wiz-seg done"></span>
        <span class="wiz-seg"></span>
        <span class="wiz-seg"></span>
      </div>

      <form action="/onboarding" method="post" id="onbForm">
        <input type="hidden" name="display_lang" value="{e(lang)}">

        <div class="wiz-step active" data-step="0">
          <h2 class="wiz-title">Your profile</h2>
          <p class="wiz-sub">Stored in this browser. Clearing site data resets it.</p>
          <div class="field" style="margin-top:0;">
            <label for="user_name">Name</label>
            <input id="user_name" name="user_name" type="text" placeholder="Your name" autocomplete="given-name" required>
          </div>
          <div class="field" style="margin-top:18px;">
            <label>Income pattern</label>
            <div class="opt-list" role="radiogroup" aria-label="Income pattern">
              <label class="opt-card">
                <input type="radio" name="income_pattern" value="fixed_date" required>
                <span class="opt-copy"><span class="opt-title">Fixed date</span><span class="opt-desc">Monthly salary</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="income_pattern" value="lump_sum">
                <span class="opt-copy"><span class="opt-title">Lump sum</span><span class="opt-desc">Allowance or scholarship</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="income_pattern" value="irregular">
                <span class="opt-copy"><span class="opt-title">Irregular</span><span class="opt-desc">Freelance or gigs</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="income_pattern" value="mixed">
                <span class="opt-copy"><span class="opt-title">Mixed</span><span class="opt-desc">Multiple sources</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
            </div>
          </div>
          <div class="wiz-footer">
            <button type="button" class="btn-primary" data-wiz-next>Continue</button>
          </div>
        </div>

        <div class="wiz-step" data-step="1">
          <h2 class="wiz-title">Your goal</h2>
          <p class="wiz-sub">Pick what you want to keep an eye on.</p>
          <div class="field" style="margin-top:0;">
            <label>Main focus</label>
            <div class="opt-list" role="radiogroup" aria-label="Main focus">
              <label class="opt-card">
                <input type="radio" name="main_problem" value="Small daily spends" required>
                <span class="opt-copy"><span class="opt-title">Small daily spends</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="main_problem" value="Running short early">
                <span class="opt-copy"><span class="opt-title">Running short early</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="main_problem" value="Impulse buys">
                <span class="opt-copy"><span class="opt-title">Impulse buys</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
              <label class="opt-card">
                <input type="radio" name="main_problem" value="Missing cash and UPI">
                <span class="opt-copy"><span class="opt-title">Missing cash and UPI</span></span>
                <span class="opt-radio" aria-hidden="true"></span>
              </label>
            </div>
          </div>
          <div class="field" style="margin-top:18px;">
            <label for="resolution_text">One-line resolution</label>
            <input id="resolution_text" name="resolution_text" type="text" placeholder="End each month with ₹3,000 left" required>
          </div>
          <div class="wiz-footer">
            <button type="button" class="btn-primary" data-wiz-next>Continue</button>
          </div>
        </div>

        <div class="wiz-step" data-step="2">
          <h2 class="wiz-title">Starting numbers</h2>
          <p class="wiz-sub">Used to calculate your daily allowance.</p>
          <div class="field" style="margin-top:0;">
            <label for="starting_balance">Spending balance (₹)</label>
            <input id="starting_balance" name="starting_balance" type="text" inputmode="decimal" placeholder="9,000" required>
          </div>
          <div class="field">
            <label for="next_inflow_date">Next inflow date</label>
            <input id="next_inflow_date" name="next_inflow_date" type="date" value="{e(default_next)}" required>
          </div>

          <details class="opt-extras">
            <summary><span>Optional goal target</span>{chev_svg}</summary>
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

          <div class="wiz-footer">
            <button type="submit" class="btn-primary">Create ledger</button>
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
    income_pattern: str = Form(...),
    main_problem: str = Form(...),
    resolution_text: str = Form(...),
    starting_balance: str = Form(...),
    next_inflow_date: str = Form(...),
    set_aside: str = Form(default="0"),
    set_aside_target: str = Form(default="0"),
    set_aside_target_date: str = Form(default=""),
    display_lang: str = Form(default="en-IN"),
) -> RedirectResponse:
    bal_paise = parse_inr_to_paise(starting_balance)
    if bal_paise is None:
        raise HTTPException(status_code=400, detail="Enter a valid starting balance.")
    aside_paise = parse_inr_to_paise(set_aside) or 0
    target_paise = parse_inr_to_paise(set_aside_target) or 0
    target_date_val = set_aside_target_date.strip() or None
    if target_date_val:
        try:
            date.fromisoformat(target_date_val)
        except ValueError:
            target_date_val = None
    norm_lang = normalize_lang_code(display_lang)

    goal_summary = resolution_text.strip()[:80]
    if sarvam_configured():
        with get_conn() as conn:
            allowed, _ = consume_sarvam_quota(conn, client_ip(request), units=1)
        if allowed:
            goal_summary = await summarize_resolution_with_105b(resolution_text, display_lang=norm_lang)

    profile_id = "usr-" + uuid.uuid4().hex[:8]
    with get_conn() as conn:
        token, _ = ensure_session_token(conn, request)
        conn.execute(
            """
            INSERT INTO profiles
            (id, is_demo, user_name, income_pattern, main_problem, resolution_text,
             resolution_goal_summary, next_inflow_date, cycle_days, set_aside_paise,
             set_aside_target_paise, set_aside_label, set_aside_target_date, display_lang,
             opening_baseline_balance_paise, last_balance_checked_at, created_at)
            VALUES (?, 0, ?, ?, ?, ?, ?, ?, 30, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (
                profile_id,
                user_name.strip()[:80],
                income_pattern,
                main_problem.strip()[:120],
                resolution_text.strip()[:200],
                goal_summary,
                next_inflow_date,
                aside_paise,
                target_paise,
                "Set aside goal" if target_paise > 0 else "",
                target_date_val,
                norm_lang,
                _now_iso(),
            ),
        )
        conn.execute(
            """
            INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
            VALUES (?, ?, 'primary', 'Main Account', 'spending', ?, ?, 0)
            """,
            (f"{profile_id}-main", profile_id, bal_paise, _now_iso()),
        )
        bind_session_profile(conn, token, profile_id)
        set_display_lang(conn, norm_lang, session_token=token)
        conn.commit()
    resp = RedirectResponse(url="/", status_code=303)
    set_session_cookie(resp, token, request)
    return resp
