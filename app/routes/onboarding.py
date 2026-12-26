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
    return {"ok": True, "app": "lasto", "sarvam_key_configured": sarvam_configured()}


@router.get("/manifest.webmanifest")
async def manifest() -> Response:
    data = {
        "name": "Lasto: Safe to spend today",
        "short_name": "Lasto",
        "description": "Know what is safe to spend today and make your money last.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#08080A",
        "theme_color": "#08080A",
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

    body = f"""
    <section style="padding:10px 0 4px;">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
        <div style="display:flex;align-items:center;gap:10px;">
          <span class="brand-icon" style="width:34px;height:34px;border-radius:8px;">{LOGO_SVG}</span>
          <div>
            <h1 style="font-size:22px;margin:0;">Lasto</h1>
            <div class="micro">{e(ui['tagline'])}</div>
          </div>
        </div>
        <form action="/language" method="post" class="inline">
          <input type="hidden" name="next" value="/onboarding">
          <select name="lang" class="lang-select" aria-label="Display language" onchange="this.form.submit()">
            {build_lang_options_html(lang)}
          </select>
        </form>
      </div>
      <h1 style="font-size:21px;line-height:1.3;margin:14px 0 10px;">Know what you can spend today without running out before payday.</h1>
      <ul class="intro-points">
        <li>Fixed morning daily allowance across pooled accounts and upcoming bills</li>
        <li>Receipt, voice, statement, and text capture across 11 Indian languages</li>
        <li>Instant purchase comparisons showing what a buy costs each day</li>
      </ul>
      <form action="/demo/start" method="post">
        <button type="submit" class="btn-primary">Try Live Demo</button>
      </form>
      <div class="micro" style="text-align:center;margin-top:7px;">Loads sample accounts, bills, and transactions in your own browser session.</div>
    </section>

    <div class="or-line">Or set up your own ledger</div>
    <div class="micro" style="text-align:center;margin:4px 0 10px;">Your ledger is tied to this browser. Clearing browser data or switching devices loses access to this profile.</div>

    <form action="/onboarding" method="post">
      <div class="form-section" style="padding-top:4px;">
        <div class="form-kicker">Profile</div>
        <div class="grid-2 field">
          <div>
            <label for="user_name">Name</label>
            <input id="user_name" name="user_name" type="text" placeholder="Flags self-transfers" required>
          </div>
          <div>
            <label for="display_lang">Display language</label>
            <select id="display_lang" name="display_lang">{build_lang_options_html(lang)}</select>
          </div>
        </div>
        <div class="field">
          <label for="income_pattern">Income pattern</label>
          <select id="income_pattern" name="income_pattern" required>
            <option value="fixed_date">Fixed date (salary)</option>
            <option value="lump_sum">Lump sum (allowance or scholarship)</option>
            <option value="irregular">Irregular (freelance or gigs)</option>
            <option value="mixed">Mixed</option>
          </select>
        </div>
      </div>

      <div class="form-section">
        <div class="form-kicker">Savings goal</div>
        <div class="field">
          <label for="main_problem">Main focus</label>
          <select id="main_problem" name="main_problem">
            <option value="Small daily spends">Small daily spends</option>
            <option value="Running short early">Running short early</option>
            <option value="Impulse buys">Impulse buys</option>
            <option value="Missing cash and UPI">Missing cash and UPI</option>
          </select>
        </div>
        <div class="field">
          <label for="resolution_text">One-line resolution</label>
          <input id="resolution_text" name="resolution_text" type="text" placeholder="End each month with ₹3,000 left" required>
        </div>
      </div>

      <div class="form-section">
        <div class="form-kicker">Starting numbers</div>
        <div class="grid-2 field">
          <div>
            <label for="starting_balance">Spending balance (₹)</label>
            <input id="starting_balance" name="starting_balance" type="text" inputmode="decimal" placeholder="9000" required>
          </div>
          <div>
            <label for="next_inflow_date">Next inflow date</label>
            <input id="next_inflow_date" name="next_inflow_date" type="date" value="{e(default_next)}" required>
          </div>
        </div>
        <div class="grid-2 field">
          <div>
            <label for="set_aside">Set aside (₹, optional)</label>
            <input id="set_aside" name="set_aside" type="text" inputmode="decimal" placeholder="0">
          </div>
          <div>
            <label for="set_aside_target">Goal target (₹, optional)</label>
            <input id="set_aside_target" name="set_aside_target" type="text" inputmode="decimal" placeholder="20000">
          </div>
        </div>
        <div class="field">
          <label for="set_aside_target_date">Goal target date (optional)</label>
          <input id="set_aside_target_date" name="set_aside_target_date" type="date" value="">
        </div>
        <button type="submit" class="btn-primary" style="margin-top:16px;">Create ledger</button>
      </div>
    </form>
    """
    return render_page("Lasto setup", body, show_nav=False, display_lang=lang, ui=ui)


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
