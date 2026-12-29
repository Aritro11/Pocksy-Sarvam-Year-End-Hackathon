"""Shared route helpers: topbar, date formatting, Sarvam key check, status pills."""

from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
import sqlite3

from fastapi import Request, Response

from app.db import create_session, get_active_profile, get_session
from app.ui import LOGO_SVG, e, render_lang_picker

SESSION_COOKIE_NAME = "pocksy_sid"
SESSION_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
ALLOWED_MIME_PREFIXES = ("image/",)
ALLOWED_EXACT_MIMES = {"application/pdf"}


def sarvam_configured() -> bool:
    return bool(os.getenv("SARVAM_API_KEY", "").strip())


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    return request.url.scheme == "https"


def client_ip(request: Request) -> str:
    """Resolve client IP without trusting spoofable client-supplied proxy headers."""
    if os.getenv("POCKSY_TRUST_CF", "") == "1":
        cf_ip = request.headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return cf_ip[:64]
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        # Take the rightmost hop written by our reverse proxy, never the spoofable leftmost client value.
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-1][:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "unknown"


def set_session_cookie(response: Response, token: str, request: Request) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_COOKIE_MAX_AGE,
        httponly=True,
        secure=is_https_request(request),
        samesite="lax",
        path="/",
    )


def get_valid_session_token(conn: sqlite3.Connection, request: Request) -> str | None:
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw:
        return None
    return raw if get_session(conn, raw) is not None else None


def ensure_session_token(conn: sqlite3.Connection, request: Request) -> tuple[str, bool]:
    """Return (valid_token, is_new). Never accepts a cookie token we did not issue."""
    existing = get_valid_session_token(conn, request)
    if existing:
        return (existing, False)
    return (create_session(conn), True)


def get_session_profile(conn: sqlite3.Connection, request: Request) -> tuple[str | None, sqlite3.Row | None]:
    token = get_valid_session_token(conn, request)
    if not token:
        return (None, None)
    return (token, get_active_profile(conn, token))


def safe_ext(filename: str, content_type: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".pdf"}:
        return ext
    if content_type == "image/png":
        return ".png"
    if content_type == "image/webp":
        return ".webp"
    if content_type == "application/pdf":
        return ".pdf"
    return ".jpg"


def status_class(status: str) -> str:
    if status == "parsed":
        return "ok"
    if status in {"processing", "skipped_no_key", "rate_limited", "needs_confirm"}:
        return "warn"
    if status == "error":
        return "err"
    return ""


def status_label(status: str) -> str:
    return {
        "parsed": "Parsed",
        "needs_confirm": "Confirm",
        "processing": "Parsing…",
        "skipped_no_key": "No key",
        "rate_limited": "Limit hit",
        "text_only": "Text",
        "error": "Error",
    }.get(status, status)


def topbar(right_html: str = "", *, display_lang: str = "en-IN", next_url: str = "/") -> str:
    return f"""
    <header class="topbar">
      <a href="/" class="brand">
        <span class="brand-icon">{LOGO_SVG}</span>
        <span class="brand-wordmark">Pocksy<span class="brand-dot">.</span></span>
        <span class="demo-chip">Demo</span>
      </a>
      <div class="topbar-right">
        {render_lang_picker(display_lang, next_url)}
        {right_html}
      </div>
    </header>"""


def back_topbar(
    back_href: str,
    back_label: str = "Back",
    right_html: str = "",
    *,
    display_lang: str = "en-IN",
    next_url: str = "/",
) -> str:
    chev = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>'
    return f"""
    <header class="topbar">
      <div style="display:flex;align-items:center;gap:8px;min-width:0;">
        <a href="{e(back_href)}" class="topbar-back" aria-label="{e(back_label)}">{chev}<span>{e(back_label)}</span></a>
        <span class="demo-chip">Demo</span>
      </div>
      <div class="topbar-right">
        {render_lang_picker(display_lang, next_url)}
        {right_html}
      </div>
    </header>"""


def user_avatar_link(name: str) -> str:
    initial = (name or "U").strip()[:1].upper() or "U"
    return f'<button type="button" class="avatar-btn" data-open-drawer aria-label="Open menu" aria-controls="profileDrawer" aria-expanded="false">{e(initial)}</button>'


def friendly_date(iso: str) -> str:
    today = date.today()
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return iso
    if d == today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    return d.strftime("%d %b")


def friendly_age(iso: str | None) -> str:
    if not iso:
        return "Never checked"
    try:
        days = max(0, (date.today() - date.fromisoformat(str(iso)[:10])).days)
    except ValueError:
        return str(iso)
    if days == 0:
        return "Today"
    if days == 1:
        return "1 day ago"
    return f"{days} days ago"


def paise_to_input(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    rupees, rem = divmod(abs(paise), 100)
    return f"{sign}{rupees}.{rem:02d}" if rem else f"{sign}{rupees}"
