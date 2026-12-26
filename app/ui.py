"""Lasto design system: Ruled Passbook.

Grounded in Indian bank passbooks and ruled pocket ledgers:
cool neutral paper (#F5F6F8), crisp white sheets (#FFFFFF), deep charcoal-navy ink (#111827),
slate rules (#E2E8F0 / #64748B), and bank-stamp cobalt (#1D4ED8) with restrained semantic ink
(#15803D cleared, #B45309 overdraft). Single typeface family: IBM Plex Sans (tabular-nums).

Avoids default dark/acid-green and cream/terracotta templates, all-caps eyebrows,
middle-dot meta strings, decorative monospace labels, and section fade-in cascades.
All dynamic values MUST be escaped via e().
"""

from __future__ import annotations

import html
import math
from typing import Any

from fastapi.responses import HTMLResponse

from app.i18n import UI_EN, build_lang_options_html, get_lang_spec


def e(val: object) -> str:
    return html.escape(str(val if val is not None else ""))


LOGO_SVG = """<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
  <path d="M6.5 5v12.5A1.5 1.5 0 0 0 8 19h10" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
  <rect x="14.5" y="5.5" width="4" height="4" rx="1" fill="currentColor"/>
</svg>"""

SPEAKER_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>'

NAV_ICONS = {
    "home": '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5"/></svg>',
    "capture": '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>',
    "buy": '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12M6 8h12M6 13h3a4 4 0 0 0 0-8M14 21l-5-8"/></svg>',
    "review": '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3 8-8"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
    "ask": '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
}

CAT_META = {
    "food": ("#92400E", "#FEF3C7", '<path d="M3 11h18M5 11v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7M8 11V7a4 4 0 0 1 8 0v4"/>'),
    "transport": ("#075985", "#E0F2FE", '<circle cx="7" cy="17" r="2"/><circle cx="17" cy="17" r="2"/><path d="M5 17H3v-5l2-5h12l2 5v5h-2m-8 0h6"/>'),
    "study": ("#3730A3", "#E0E7FF", '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>'),
    "bills": ("#9F1239", "#FFE4E6", '<path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/>'),
    "shopping": ("#1E40AF", "#DBEAFE", '<path d="M6 2L3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/>'),
    "health": ("#065F46", "#D1FAE5", '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>'),
    "income": ("#166534", "#DCFCE7", '<line x1="17" y1="7" x2="7" y2="17"/><polyline points="17 17 7 17 7 7"/>'),
    "transfer": ("#334155", "#E2E8F0", '<polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>'),
    "other": ("#334155", "#F1F5F9", '<circle cx="12" cy="12" r="9"/><path d="M12 8v4l2.5 2.5"/>'),
}


def upi_row_avatar(payee: str, category: str, kind: str = "expense", direction: str = "debit", account_label: str = "") -> str:
    """Restrained 38px bank-stamp icon with corner direction or rail mark."""
    is_transfer = kind in {"transfer", "card_payment", "pocket_topup"}
    is_lite = kind == "pocket_topup" or "lite" in account_label.lower()
    is_card = "card" in account_label.lower() or "cc" in account_label.lower()
    if is_transfer:
        fg, bg, path = CAT_META["transfer"]
        core = f'<div class="row-mark" style="color:{fg};background:{bg};"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">{path}</svg></div>'
        badge_cls, badge_svg = "rail-badge xfer", '<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M5 12h14M13 6l6 6-6 6"/></svg>'
    elif direction == "credit":
        initials = "".join(w[0] for w in (payee or "?").strip().split()[:2]).upper()[:2] or "?"
        core = f'<div class="row-mark person" style="color:#166534;background:#DCFCE7;">{e(initials)}</div>'
        badge_cls, badge_svg = "rail-badge in", '<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M17 7L7 17M17 17H7V7"/></svg>'
    else:
        cat_key = (category or "other").strip().lower()
        if cat_key in CAT_META and cat_key != "other":
            fg, bg, path = CAT_META[cat_key]
            core = f'<div class="row-mark" style="color:{fg};background:{bg};"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">{path}</svg></div>'
        else:
            initials = "".join(w[0] for w in (payee or "?").strip().split()[:2]).upper()[:2] or "?"
            core = f'<div class="row-mark person" style="color:#1E293B;background:#E2E8F0;">{e(initials)}</div>'
        if is_lite:
            badge_cls, badge_svg = "rail-badge lite", '<svg width="8" height="8" viewBox="0 0 24 24" fill="currentColor"><path d="M13 2L4 14h6l-1 8 9-12h-6l1-8z"/></svg>'
        elif is_card:
            badge_cls, badge_svg = "rail-badge card", '<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><rect x="2" y="5" width="20" height="14" rx="2"/></svg>'
        else:
            badge_cls, badge_svg = "rail-badge out", '<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M7 17L17 7M7 7h10v10"/></svg>'
    return f'<div class="row-avatar-wrap">{core}<span class="{badge_cls}">{badge_svg}</span></div>'


def render_allowance_ruler(
    *,
    opening_paise: int,
    spent_paise: int,
    remaining_paise: int,
    is_over: bool,
    kicker: str,
    value_text: str,
    sub_text: str,
    fixed_label: str,
    spent_label: str,
    fixed_value: str,
    spent_value: str,
) -> str:
    """Characteristic passbook allowance ruler: left-aligned figure, crisp horizontal scale with ticks."""
    if opening_paise <= 0:
        spent_pct = 100 if spent_paise > 0 else 0
    else:
        spent_pct = min(100, round((spent_paise * 100) / opening_paise))
    val_cls = "hero-amount is-over" if is_over else "hero-amount"
    fill_cls = "ruler-fill is-over" if is_over else "ruler-fill"
    status_cls = "hero-label is-over" if is_over else "hero-label"
    over_mark = (
        '<div class="ruler-over" aria-hidden="true"></div>'
        if is_over
        else ""
    )
    return f"""
    <div class="hero-sheet">
      <div class="hero-top">
        <div>
          <div class="{status_cls}">{e(kicker)}</div>
          <div class="{val_cls}">{e(value_text)}</div>
        </div>
        <div class="hero-side">
          <div class="hero-kv"><span>{e(fixed_label)}</span><strong>{e(fixed_value)}</strong></div>
          <div class="hero-kv"><span>{e(spent_label)}</span><strong>{e(spent_value)}</strong></div>
        </div>
      </div>
      <div class="ruler-wrap" role="img" aria-label="Spent {spent_pct} percent of fixed daily allowance">
        <div class="ruler-track">
          <div class="{fill_cls}" style="width:{spent_pct}%"></div>
          {over_mark}
        </div>
        <div class="ruler-ticks" aria-hidden="true">
          <span></span><span></span><span></span><span></span><span></span>
        </div>
        <div class="ruler-scale">
          <span>₹0</span>
          <span>{spent_pct}% used</span>
          <span>{e(fixed_value)}</span>
        </div>
      </div>
      <div class="hero-sub">{e(sub_text)}</div>
    </div>"""


def render_mini_ring(percent: int | None, *, size: int = 38) -> str:
    """Compact bank-stamp match indicator (dashed when unchecked)."""
    r = (size - 6) / 2
    c = 2 * math.pi * r
    center = size / 2
    if percent is None:
        return (
            f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" class="mini-ring" aria-hidden="true">'
            f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" stroke="#CBD5E1" '
            f'stroke-width="2.6" stroke-dasharray="3 3.5"/></svg>'
        )
    clamped = max(0, min(100, percent))
    offset = c * (1 - clamped / 100.0)
    color = "#15803D" if clamped >= 85 else "#B45309"
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" class="mini-ring" aria-hidden="true">'
        f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" stroke="#E2E8F0" stroke-width="3"/>'
        f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" '
        f'stroke="{color}" stroke-width="3" stroke-linecap="round" '
        f'transform="rotate(-90 {center} {center})" '
        f'stroke-dasharray="{c:.2f}" stroke-dashoffset="{offset:.2f}"/>'
        f'<text x="{center}" y="{center + 3.5}" text-anchor="middle" fill="#111827" '
        f'font-family="IBM Plex Sans, sans-serif" font-size="10" font-weight="600">{clamped}</text></svg>'
    )


def render_pacing_svg(pacing: dict[str, Any]) -> str:
    """Clean passbook SVG cumulative spend vs even-pace line chart."""
    points = pacing.get("points") or []
    if not points:
        return '<div class="empty">Not enough spending history to chart this cycle yet.</div>'
    w, h, pad_x, pad_y = 320, 124, 12, 16
    max_val = max(
        int(pacing.get("budget_paise") or 1),
        max((int(p["actual_paise"]) for p in points), default=1),
        max((int(p["even_paise"]) for p in points), default=1),
        1,
    )
    total_days = max(1, int(pacing.get("total_days") or len(points)))

    def _xy(day: int, val: int) -> tuple[float, float]:
        x = pad_x + ((day - 1) / max(1, total_days - 1)) * (w - 2 * pad_x)
        y = (h - pad_y) - (val / max_val) * (h - 2 * pad_y)
        return (x, y)

    even_end_x, even_end_y = _xy(total_days, int(pacing.get("budget_paise") or max_val))
    start_x, start_y = _xy(1, 0)
    mid_y = (h - pad_y) - 0.5 * (h - 2 * pad_y)
    actual_pts = " ".join(
        f"{_xy(int(p['day']), int(p['actual_paise']))[0]:.1f},{_xy(int(p['day']), int(p['actual_paise']))[1]:.1f}"
        for p in points
    )
    last_x, last_y = _xy(int(points[-1]["day"]), int(points[-1]["actual_paise"]))
    over_pace = int(pacing.get("diff_paise") or 0) > 0
    line_color = "#B45309" if over_pace else "#1D4ED8"

    return f"""
    <svg viewBox="0 0 {w} {h}" class="pacing-svg" role="img" aria-label="Actual spending versus even pace">
      <line x1="{pad_x}" y1="{mid_y:.1f}" x2="{w - pad_x}" y2="{mid_y:.1f}" stroke="#E2E8F0" stroke-width="1"/>
      <line x1="{start_x:.1f}" y1="{h - pad_y:.1f}" x2="{w - pad_x:.1f}" y2="{h - pad_y:.1f}" stroke="#CBD5E1" stroke-width="1"/>
      <line x1="{start_x:.1f}" y1="{start_y:.1f}" x2="{even_end_x:.1f}" y2="{even_end_y:.1f}" stroke="#94A3B8" stroke-width="1.5" stroke-dasharray="4 4"/>
      <polyline fill="none" stroke="{line_color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" points="{actual_pts}"/>
      <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="4" fill="{line_color}" stroke="#FFFFFF" stroke-width="1.5"/>
    </svg>"""


def render_lang_picker(display_lang: str, next_url: str = "/") -> str:
    return f"""
    <form action="/language" method="post" class="inline">
      <input type="hidden" name="next" value="{e(next_url)}">
      <select name="lang" class="lang-select" aria-label="Display language" onchange="this.form.submit()">
        {build_lang_options_html(display_lang)}
      </select>
    </form>"""


def render_page(
    title: str,
    body_html: str,
    *,
    active_tab: str = "",
    is_demo: bool = False,
    show_nav: bool = True,
    auto_refresh_sec: int | None = None,
    extra_script: str = "",
    display_lang: str = "en-IN",
    ui: dict[str, str] | None = None,
) -> HTMLResponse:
    strings = ui or UI_EN
    spec = get_lang_spec(display_lang)
    dir_attr = ' dir="rtl"' if spec.rtl else ""
    refresh_tag = (
        f'<meta http-equiv="refresh" content="{auto_refresh_sec}">'
        if auto_refresh_sec
        else ""
    )
    demo_banner = (
        f"""<div class="demo-strip">
          <div class="demo-strip-inner">
            <span><span class="dot" aria-hidden="true"></span>{e(strings['demo_profile'])}</span>
            <a href="/onboarding">{e(strings['my_data'])}</a>
          </div>
        </div>"""
        if is_demo
        else ""
    )
    nav_html = ""
    if show_nav:
        def _tab(href: str, label: str, key: str) -> str:
            cls = "tabbar-link active" if active_tab == key else "tabbar-link"
            return f'<a class="{cls}" href="{href}" aria-label="{e(label)}">{NAV_ICONS[key]}<span>{e(label)}</span></a>'

        add_cls = "tabbar-add active" if active_tab == "capture" else "tabbar-add"
        nav_html = f"""
        <nav class="tabbar-wrap" aria-label="Primary navigation">
          <div class="tabbar">
            {_tab("/", strings['nav_home'], "home")}
            {_tab("/buy", strings['nav_buy'], "buy")}
            <a class="{add_cls}" href="/capture" aria-label="{e(strings['nav_add'])}">{NAV_ICONS["capture"]}</a>
            {_tab("/review", strings['nav_review'], "review")}
            {_tab("/ask", strings['nav_ask'], "ask")}
          </div>
        </nav>"""

    doc = f"""<!doctype html>
<html lang="{e(spec.code)}"{dir_attr}>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#F5F6F8">
  {refresh_tag}
  <title>{e(title)}</title>
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="icon" href="/static/icon-192.png">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>
    :root {{
      --paper: #F5F6F8;
      --sheet: #FFFFFF;
      --tint: #EEF1F5;
      --rule: #E2E8F0;
      --rule-strong: #CBD5E1;
      --ink: #111827;
      --ink-2: #475569;
      --ink-3: #64748B;
      --cobalt: #1D4ED8;
      --cobalt-soft: #EFF6FF;
      --forest: #15803D;
      --forest-soft: #DCFCE7;
      --ochre: #B45309;
      --ochre-soft: #FEF3C7;
      --crimson: #B91C1C;
      --crimson-soft: #FEE2E2;
      --font: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Noto Sans Devanagari", "Noto Sans Bengali", "Noto Sans Tamil", "Noto Sans Telugu", "Noto Sans Oriya", "Noto Sans Kannada", "Noto Sans Malayalam", "Noto Sans Gurmukhi", "Noto Nastaliq Urdu", sans-serif;
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-lg: 14px;
    }}

    *, *::before, *::after {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
    html, body {{ margin: 0; padding: 0; background: var(--paper); color: var(--ink); }}
    body {{
      font-family: var(--font);
      font-size: 14.5px;
      line-height: 1.48;
      font-variant-numeric: tabular-nums;
      padding-bottom: 92px;
      -webkit-font-smoothing: antialiased;
    }}
    a {{ color: inherit; text-decoration: none; }}
    a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, summary:focus-visible {{
      outline: 2px solid var(--cobalt);
      outline-offset: 2px;
    }}
    .num {{ font-variant-numeric: tabular-nums; }}
    .mono {{ font-variant-numeric: tabular-nums; }}

    @keyframes pulseRing {{
      0% {{ transform: scale(1); opacity: 0.45; }}
      100% {{ transform: scale(1.9); opacity: 0; }}
    }}
    @keyframes pulseDot {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      .pulse-ring, .tl-dot, .ruler-fill, .cmp-bar {{ animation: none !important; transition: none !important; }}
    }}

    /* Demo strip */
    .demo-strip {{
      background: #E8EEF9;
      border-bottom: 1px solid #C7D7F6;
    }}
    .demo-strip-inner {{
      max-width: 468px; margin: 0 auto; padding: 7px 18px;
      display: flex; justify-content: space-between; align-items: center;
      font-size: 12px; color: #1E3A8A; font-weight: 500;
    }}
    .demo-strip .dot {{
      display: inline-block; width: 6px; height: 6px; border-radius: 50%;
      background: var(--cobalt); margin-inline-end: 7px; vertical-align: middle;
    }}
    .demo-strip a {{ color: #1E3A8A; font-weight: 600; text-decoration: underline; text-underline-offset: 2px; }}

    main {{ max-width: 468px; margin: 0 auto; padding: 14px 18px 28px; }}

    /* Topbar */
    .topbar {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      padding-bottom: 12px; margin-bottom: 14px;
      border-bottom: 1px solid var(--rule);
    }}
    .topbar-right {{ display: flex; align-items: center; gap: 8px; }}
    .brand {{ display: flex; align-items: center; gap: 8px; color: var(--ink); }}
    .brand-icon {{
      width: 28px; height: 28px; border-radius: var(--radius-sm);
      background: var(--ink); color: var(--sheet);
      display: grid; place-items: center;
    }}
    .brand-title {{ font-size: 16px; font-weight: 700; letter-spacing: -0.02em; }}
    .lang-select {{
      width: auto; height: 32px; padding: 0 8px;
      border-radius: var(--radius-sm); border: 1px solid var(--rule-strong);
      background: var(--sheet); color: var(--ink);
      font-family: var(--font); font-size: 12px; font-weight: 500; cursor: pointer;
    }}
    .avatar-btn {{
      width: 32px; height: 32px; border-radius: 50%;
      background: var(--tint); color: var(--ink);
      display: grid; place-items: center;
      font-size: 12.5px; font-weight: 700;
      border: 1px solid var(--rule-strong);
    }}
    .ghost-link {{
      display: inline-block; font-size: 12.5px; font-weight: 600; color: var(--cobalt);
      padding: 4px 0; text-decoration: underline; text-underline-offset: 2px;
    }}

    /* Headings & prose (sentence case, generous measure) */
    h1 {{ font-size: 24px; font-weight: 700; letter-spacing: -0.025em; margin: 0 0 4px; line-height: 1.2; color: var(--ink); }}
    .guide-line {{ font-size: 13px; color: var(--ink-2); margin: 2px 0 14px; line-height: 1.48; }}
    .section-head {{
      display: flex; justify-content: space-between; align-items: baseline; gap: 10px;
      margin: 24px 0 4px; padding-bottom: 6px;
      border-bottom: 1.5px solid var(--ink);
    }}
    .section-title {{
      font-size: 14px; font-weight: 700; letter-spacing: -0.01em; color: var(--ink); margin: 0;
    }}
    .sub-group-label {{
      font-size: 12px; font-weight: 600; color: var(--ink-2);
      padding: 12px 0 4px; display: flex; justify-content: space-between;
      border-bottom: 1px solid var(--rule);
    }}
    .sub {{ color: var(--ink-2); font-size: 13px; }}
    .micro {{ color: var(--ink-3); font-size: 12px; line-height: 1.42; }}

    /* Resolution goal line */
    .goal-anchor {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      padding: 8px 0 10px; margin-bottom: 10px;
      border-bottom: 1px solid var(--rule);
      font-size: 12.5px; color: var(--ink-2);
    }}
    .goal-anchor strong {{ color: var(--ink); font-weight: 600; }}

    /* Characteristic Passbook Hero (Day-Ruler Scale) */
    .hero-sheet {{
      background: var(--sheet);
      border: 1px solid var(--rule-strong);
      border-radius: var(--radius-lg);
      padding: 18px 18px 14px;
      margin-bottom: 10px;
    }}
    .hero-top {{
      display: flex; justify-content: space-between; align-items: flex-start; gap: 14px;
    }}
    .hero-label {{ font-size: 13px; font-weight: 600; color: var(--ink-2); margin-bottom: 2px; }}
    .hero-label.is-over {{ color: var(--ochre); }}
    .hero-amount {{
      font-size: 40px; font-weight: 700; letter-spacing: -0.035em; line-height: 1.05;
      color: var(--ink);
    }}
    .hero-amount.is-over {{ font-size: 30px; color: var(--ochre); }}
    .hero-side {{ text-align: end; flex-shrink: 0; padding-top: 2px; }}
    .hero-kv {{ font-size: 12px; color: var(--ink-3); line-height: 1.55; }}
    .hero-kv strong {{ color: var(--ink); font-weight: 600; margin-inline-start: 6px; }}

    .ruler-wrap {{ margin-top: 16px; }}
    .ruler-track {{
      position: relative; height: 12px; border-radius: 3px;
      background: var(--tint); overflow: hidden;
      border: 1px solid var(--rule);
    }}
    .ruler-fill {{
      height: 100%; background: var(--cobalt);
      transition: width 320ms ease;
    }}
    .ruler-fill.is-over {{ background: var(--ochre); }}
    .ruler-over {{
      position: absolute; inset-inline-end: 0; top: 0; bottom: 0; width: 4px;
      background: #78350F;
    }}
    .ruler-ticks {{
      display: flex; justify-content: space-between; padding: 0 1px; margin-top: 3px;
    }}
    .ruler-ticks span {{ width: 1px; height: 5px; background: var(--rule-strong); display: block; }}
    .ruler-scale {{
      display: flex; justify-content: space-between; margin-top: 2px;
      font-size: 11px; color: var(--ink-3);
    }}
    .hero-sub {{ margin-top: 10px; font-size: 12.5px; color: var(--ink-2); }}

    .hero-meta-row {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      margin: 8px 0 10px;
    }}
    .calc-toggle {{
      display: inline-flex; align-items: center; gap: 5px;
      background: transparent; border: none; padding: 4px 2px;
      cursor: pointer; color: var(--cobalt); font-family: var(--font);
      font-size: 12.5px; font-weight: 600;
    }}
    .calc-toggle svg {{ transition: transform 160ms ease; }}
    .calc-toggle[aria-expanded="true"] svg {{ transform: rotate(180deg); }}
    .calc-sheet {{
      width: 100%;
      background: var(--sheet);
      border: 1px solid var(--rule);
      border-radius: var(--radius-md);
      padding: 12px 14px;
      margin: 0 0 12px;
    }}
    .calc-row {{
      display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
      padding: 4px 0; font-size: 13px; color: var(--ink-2);
    }}
    .calc-row.is-deduct {{ color: var(--ink-3); font-size: 12.5px; }}
    .calc-row.is-subtotal {{
      border-top: 1px dashed var(--rule-strong);
      margin-top: 4px; padding-top: 7px;
      font-weight: 600; color: var(--ink);
    }}
    .calc-row.is-final {{
      border-top: 1.5px solid var(--ink);
      margin-top: 5px; padding-top: 8px;
      font-size: 14px; font-weight: 700; color: var(--ink);
    }}
    .calc-row.is-final.is-over {{ color: var(--ochre); }}
    .calc-row strong {{ color: inherit; font-weight: 600; font-variant-numeric: tabular-nums; flex-shrink: 0; }}
    .calc-row.is-final strong {{ font-weight: 700; }}
    .calc-summary-line {{
      margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--rule);
      font-size: 11.5px; color: var(--ink-2); line-height: 1.45;
    }}
    .calc-foot-note {{
      margin-top: 4px; font-size: 11.5px; color: var(--ink-3); line-height: 1.45;
    }}
    .disclosure-inline summary {{
      cursor: pointer; color: var(--cobalt); font-size: 12px; font-weight: 600; list-style: none;
    }}
    .disclosure-inline summary::-webkit-details-marker {{ display: none; }}
    .disclosure-body {{
      background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--radius-md);
      padding: 10px 12px; margin-top: 8px; font-size: 12px; color: var(--ink-2); line-height: 1.5;
    }}

    /* Open ruled ledger metrics (zero shadow card-soup) */
    .metric-row {{
      display: grid; grid-template-columns: 1fr 1fr;
      background: var(--sheet);
      border: 1px solid var(--rule); border-radius: var(--radius-md);
      margin-top: 4px; overflow: hidden;
    }}
    .metric-link {{ padding: 12px 14px; display: block; }}
    .metric-link + .metric-link {{ border-inline-start: 1px solid var(--rule); }}
    .metric-link:hover {{ background: #FAFBFC; }}
    .money-k {{ font-size: 12px; color: var(--ink-2); }}
    .money-v {{ font-size: 19px; font-weight: 700; color: var(--ink); margin-top: 2px; letter-spacing: -0.02em; }}
    .money-note {{ font-size: 11.5px; color: var(--ink-3); margin-top: 2px; line-height: 1.35; }}

    /* Compact ruled strips (Trust check / Promise) */
    .strip-link {{
      display: flex; align-items: center; gap: 12px;
      padding: 12px 2px; border-bottom: 1px solid var(--rule);
    }}
    .mini-ring {{ flex-shrink: 0; }}
    .strip-body {{ flex: 1; min-width: 0; }}
    .strip-title {{ font-size: 13.5px; font-weight: 600; color: var(--ink); }}
    .strip-sub {{ font-size: 12px; color: var(--ink-3); margin-top: 1px; }}
    .strip-action {{ font-size: 12px; font-weight: 600; color: var(--cobalt); flex-shrink: 0; }}

    /* Passbook transaction rows */
    .row-avatar-wrap {{ position: relative; width: 38px; height: 38px; flex-shrink: 0; }}
    .row-mark {{
      width: 38px; height: 38px; border-radius: 10px;
      display: grid; place-items: center; font-size: 12.5px; font-weight: 700;
    }}
    .row-mark.person {{ border-radius: 50%; }}
    .rail-badge {{
      position: absolute; inset-inline-end: -3px; bottom: -3px;
      width: 15px; height: 15px; border-radius: 50%;
      background: var(--sheet); border: 1.5px solid var(--paper);
      display: grid; place-items: center; color: var(--ink-2);
    }}
    .rail-badge.in {{ color: var(--forest); }}
    .rail-badge.xfer {{ color: var(--ink-3); }}
    .rail-badge.lite {{ color: var(--ochre); }}
    .rail-badge.card {{ color: var(--cobalt); }}

    .ledger-date-head {{
      display: flex; justify-content: space-between; align-items: baseline;
      padding: 14px 0 5px;
      font-size: 12px; font-weight: 600; color: var(--ink-2);
      border-bottom: 1px solid var(--rule);
    }}
    .ledger-row {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; padding: 11px 0;
      border-bottom: 1px solid var(--rule);
    }}
    .ledger-left {{ display: flex; align-items: center; gap: 11px; min-width: 0; flex: 1; }}
    .ledger-mid {{ min-width: 0; flex: 1; }}
    .ledger-title {{
      font-size: 14px; font-weight: 600; color: var(--ink);
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }}
    .ledger-meta {{
      font-size: 12px; color: var(--ink-3); margin-top: 1px;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }}
    .ledger-right {{ text-align: end; flex-shrink: 0; }}
    .ledger-amt {{ font-size: 14.5px; font-weight: 600; color: var(--ink); }}
    .ledger-amt.credit {{ color: var(--forest); }}
    .ledger-amt.muted {{ color: var(--ink-3); font-weight: 500; }}
    .ledger-status {{
      font-size: 11px; color: var(--ink-3); margin-top: 1px;
      display: inline-flex; align-items: center; gap: 3px; justify-content: flex-end;
    }}
    .ledger-status.verified {{ color: var(--forest); font-weight: 600; }}

    .open-row {{ padding: 12px 0; border-bottom: 1px solid var(--rule); }}
    .open-row:last-child {{ border-bottom: none; }}
    .open-row-top {{
      display: flex; justify-content: space-between; align-items: baseline; gap: 10px;
      margin-bottom: 5px; font-size: 13.5px;
    }}
    .group-card {{
      background: var(--sheet);
      border: 1px solid var(--rule);
      border-radius: var(--radius-md);
      padding: 2px 14px;
      margin-top: 8px;
    }}
    .sweep-card {{
      background: var(--sheet);
      border: 1px solid var(--rule-strong);
      border-inline-start: 3px solid var(--forest);
      border-radius: var(--radius-md);
      padding: 12px 14px;
      margin: 12px 0 6px;
    }}
    .meta-strip {{
      display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px 12px;
      padding: 8px 2px 0; font-size: 11.5px; color: var(--ink-3);
    }}

    /* Underlined tabs */
    .underline-tabs {{
      display: flex; gap: 18px; overflow-x: auto; scrollbar-width: none;
      border-bottom: 1px solid var(--rule-strong); margin-bottom: 16px;
    }}
    .underline-tabs::-webkit-scrollbar {{ display: none; }}
    .utab {{
      position: relative; padding: 10px 0; flex-shrink: 0;
      background: transparent; border: none; width: auto; height: auto;
      font-family: var(--font); font-size: 13.5px; font-weight: 500;
      color: var(--ink-3); border-radius: 0; cursor: pointer;
    }}
    .utab.active {{ color: var(--cobalt); font-weight: 600; }}
    .utab.active::after {{
      content: ""; position: absolute; left: 0; right: 0; bottom: -1px;
      height: 2px; background: var(--cobalt);
    }}
    .pane {{ display: none; }}
    .pane.active {{ display: block; }}

    /* Buttons (explicit classes — no broad element clashes) */
    .btn-primary, .btn-secondary, .btn-chip, .outcome-btn, .rate-btn {{
      font-family: var(--font); cursor: pointer;
      display: inline-flex; justify-content: center; align-items: center; gap: 7px;
      transition: background-color 120ms ease, border-color 120ms ease;
    }}
    .btn-primary {{
      width: 100%; height: 44px; padding: 0 16px;
      border-radius: var(--radius-md); border: 1px solid var(--cobalt);
      background: var(--cobalt); color: #FFFFFF;
      font-size: 14px; font-weight: 600;
    }}
    .btn-primary:hover {{ background: #1E40AF; border-color: #1E40AF; }}
    .btn-secondary {{
      width: 100%; height: 42px; padding: 0 14px;
      border-radius: var(--radius-md); border: 1px solid var(--rule-strong);
      background: var(--sheet); color: var(--ink);
      font-size: 13.5px; font-weight: 600;
    }}
    .btn-secondary:hover {{ background: var(--tint); }}
    .btn-quiet {{
      width: auto; height: 32px; padding: 0 11px;
      border-radius: var(--radius-sm); border: 1px solid var(--rule-strong);
      background: var(--sheet); color: var(--ink);
      font-family: var(--font); font-size: 12px; font-weight: 600;
      display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
    }}
    .btn-chip {{
      width: auto; height: 30px; padding: 0 11px; border-radius: var(--radius-sm);
      font-size: 12px; font-weight: 600;
      background: var(--sheet); color: var(--ink-2); border: 1px solid var(--rule-strong);
    }}
    .btn-chip.primary {{ background: var(--ink); color: #FFFFFF; border-color: var(--ink); }}
    .btn-chip.pos {{ background: var(--forest-soft); color: var(--forest); border-color: #86EFAC; }}
    .btn-chip.warn {{ background: var(--ochre-soft); color: var(--ochre); border-color: #FCD34D; }}
    .chip-row {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}

    /* Forms */
    .field {{ margin-top: 12px; }}
    label {{ display: block; font-size: 12.5px; font-weight: 600; color: var(--ink-2); margin-bottom: 5px; }}
    input, select, textarea {{
      width: 100%; height: 42px; padding: 0 12px;
      border-radius: var(--radius-sm); border: 1px solid var(--rule-strong);
      background: var(--sheet); color: var(--ink);
      font-family: var(--font); font-size: 14px;
    }}
    input:focus, select:focus {{ border-color: var(--cobalt); }}
    .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
    .form-section {{ padding: 14px 0 16px; border-bottom: 1px solid var(--rule); }}
    .form-section:last-of-type {{ border-bottom: none; }}
    .form-kicker {{ font-size: 13.5px; font-weight: 700; color: var(--ink); margin-bottom: 4px; }}

    /* Custom file dropzone */
    .file-hidden {{ position: absolute; width: 1px; height: 1px; opacity: 0; overflow: hidden; }}
    .drop-label {{
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      border: 1.5px dashed var(--rule-strong); border-radius: var(--radius-md);
      padding: 24px 16px; text-align: center; background: var(--sheet);
      cursor: pointer; margin: 0;
    }}
    .drop-label:hover {{ border-color: var(--cobalt); background: var(--cobalt-soft); }}
    .drop-icon {{
      width: 40px; height: 40px; border-radius: var(--radius-sm); margin-bottom: 9px;
      background: var(--tint); color: var(--cobalt); display: grid; place-items: center;
    }}
    .drop-title {{ font-size: 14px; font-weight: 600; color: var(--ink); }}
    .drop-sub {{ font-size: 12px; color: var(--ink-3); margin-top: 3px; }}

    /* Voice mic stage */
    .mic-stage {{ position: relative; height: 144px; display: grid; place-items: center; }}
    .pulse-ring {{
      position: absolute; width: 76px; height: 76px; border-radius: 50%;
      border: 1.5px solid var(--crimson); opacity: 0; pointer-events: none;
    }}
    .mic-stage.recording .pulse-ring {{ animation: pulseRing 1.5s ease-out infinite; }}
    .mic-stage.recording .pulse-ring.r2 {{ animation-delay: 0.45s; }}
    .mic-stage.recording .pulse-ring.r3 {{ animation-delay: 0.9s; }}
    .mic-btn {{
      position: relative; z-index: 2; width: 76px; height: 76px; border-radius: 50%; padding: 0;
      background: var(--ink); color: #FFFFFF; border: none;
      display: grid; place-items: center; cursor: pointer;
    }}
    .mic-btn.recording {{ background: var(--crimson); }}
    .mic-hint {{ font-size: 13px; color: var(--ink-2); text-align: center; min-height: 20px; }}

    /* Buy? calculator */
    .big-input-wrap {{
      display: flex; align-items: center; justify-content: center; gap: 4px;
      padding: 14px 12px; margin: 10px 0 12px;
      background: var(--sheet); border: 1px solid var(--rule-strong); border-radius: var(--radius-md);
    }}
    .big-rupee {{ font-size: 28px; color: var(--ink-3); font-weight: 500; }}
    .big-input {{
      width: auto; max-width: 220px; height: auto; padding: 0;
      background: transparent; border: none; color: var(--ink);
      font-size: 42px; font-weight: 700; letter-spacing: -0.03em; text-align: left;
    }}
    .big-input:focus {{ outline: none; border: none; }}
    .big-input::placeholder {{ color: #CBD5E1; }}

    .cmp-block {{
      background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--radius-md);
      padding: 16px; margin-top: 16px;
    }}
    .cmp-row {{ margin-bottom: 12px; }}
    .cmp-row:last-child {{ margin-bottom: 0; }}
    .cmp-top {{ display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 5px; }}
    .cmp-track {{ height: 8px; border-radius: 3px; background: var(--tint); overflow: hidden; }}
    .cmp-bar {{ height: 100%; background: var(--cobalt); transition: width 260ms ease; }}
    .cmp-bar.soft {{ background: #94A3B8; }}
    .cmp-bar.pos {{ background: var(--forest); }}
    .cmp-bar.warn {{ background: var(--ochre); }}

    .impact-grid {{
      display: grid; grid-template-columns: 1fr 1fr; gap: 12px;
      padding: 12px 0; border-top: 1px solid var(--rule); border-bottom: 1px solid var(--rule);
      margin: 12px 0 14px;
    }}
    .impact-cell strong {{ display: block; font-size: 16.5px; color: var(--ink); margin-top: 2px; }}
    .warn-callout {{
      padding: 10px 12px; border-radius: var(--radius-sm); background: var(--ochre-soft);
      color: #78350F; font-size: 12.5px; margin-bottom: 12px;
      border: 1px solid #FCD34D;
    }}
    .leak-card {{ padding: 12px 0; border-bottom: 1px solid var(--rule); }}
    .pacing-svg {{
      width: 100%; height: auto; display: block; margin: 8px 0 6px;
      background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--radius-md);
      padding: 6px;
    }}

    /* Balance rows */
    .bal-row {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; padding: 11px 0; border-bottom: 1px solid var(--rule);
    }}
    .bal-input-wrap {{ position: relative; width: 128px; flex-shrink: 0; }}
    .bal-prefix {{
      position: absolute; left: 10px; top: 50%; transform: translateY(-50%);
      color: var(--ink-3); font-size: 13.5px; pointer-events: none;
    }}
    .bal-input {{ height: 38px; padding: 0 10px 0 24px; text-align: right; font-weight: 600; }}

    .split-preview {{
      display: grid; grid-template-columns: 1fr 1fr;
      background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--radius-md);
      margin-top: 12px; padding: 12px 14px;
    }}
    .split-preview > div + div {{ border-inline-start: 1px solid var(--rule); padding-inline-start: 14px; }}

    /* Receipt timeline */
    .timeline {{ display: flex; align-items: center; gap: 8px; margin: 12px 0 16px; font-size: 12px; }}
    .tl-step {{ display: flex; align-items: center; gap: 6px; color: var(--ink-3); font-weight: 500; }}
    .tl-step.done {{ color: var(--forest); font-weight: 600; }}
    .tl-step.active {{ color: var(--cobalt); font-weight: 600; }}
    .tl-dot {{ width: 7px; height: 7px; border-radius: 50%; background: var(--rule-strong); }}
    .tl-step.done .tl-dot {{ background: var(--forest); }}
    .tl-step.active .tl-dot {{ background: var(--cobalt); animation: pulseDot 1.1s ease-in-out infinite; }}
    .tl-line {{ flex: 1; height: 1px; background: var(--rule-strong); }}

    /* Rating & outcome controls */
    .rate-btn {{
      width: 34px; height: 34px; border-radius: 50%; padding: 0;
      background: var(--sheet); color: var(--ink-3);
      border: 1px solid var(--rule-strong); flex-shrink: 0;
    }}
    .rate-btn.yes-on {{ background: var(--forest-soft); color: var(--forest); border-color: #86EFAC; }}
    .rate-btn.no-on {{ background: var(--ochre-soft); color: var(--ochre); border-color: #FCD34D; }}

    .outcome-bar {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 12px; }}
    .outcome-btn {{
      height: 38px; padding: 0 8px; border-radius: var(--radius-sm);
      background: var(--sheet); color: var(--ink-2);
      border: 1px solid var(--rule-strong); font-size: 13px; font-weight: 600;
    }}
    .outcome-btn.kept {{ color: var(--forest); border-color: #86EFAC; }}
    .outcome-btn.partial {{ color: var(--ochre); border-color: #FCD34D; }}

    .hist-row {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--rule); font-size: 13px;
    }}
    .hist-left {{ display: flex; align-items: center; gap: 10px; min-width: 0; }}
    .hist-dot {{ width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; background: var(--rule-strong); }}
    .hist-dot.kept {{ background: var(--forest); }}
    .hist-dot.partial {{ background: var(--ochre); }}
    .hist-txt {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--ink-2); }}

    .pool-sum {{
      display: flex; justify-content: space-between; align-items: baseline;
      padding: 12px 0 4px; font-size: 13.5px; color: var(--ink-2);
    }}
    .pool-sum strong {{ font-size: 17px; color: var(--ink); }}

    .kv-row {{
      display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
      padding: 10px 0; border-bottom: 1px solid var(--rule); font-size: 13.5px;
    }}
    .kv-k {{ color: var(--ink-2); flex-shrink: 0; }}
    .kv-v {{ font-weight: 500; text-align: end; word-break: break-word; color: var(--ink); }}

    .stage-row {{
      display: grid; grid-template-columns: 1.5fr 0.9fr 1fr; gap: 6px;
      padding: 8px 0; border-bottom: 1px solid var(--rule); align-items: center;
    }}
    .stage-row input, .stage-row select {{ height: 38px; font-size: 13px; padding: 0 8px; }}

    .ask-answer {{
      padding: 14px; border-radius: var(--radius-md); background: var(--sheet);
      border: 1px solid var(--rule-strong); font-size: 14px; line-height: 1.5; margin-top: 14px;
    }}

    .pill {{
      display: inline-flex; align-items: center; padding: 2px 8px;
      border-radius: var(--radius-sm); font-size: 11px; font-weight: 600;
      background: var(--tint); color: var(--ink-2);
    }}
    .pill.ok {{ background: var(--forest-soft); color: var(--forest); }}
    .pill.warn {{ background: var(--ochre-soft); color: var(--ochre); }}
    .pill.err {{ background: var(--crimson-soft); color: var(--crimson); }}

    .toast {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      background: var(--sheet); border: 1px solid var(--rule-strong);
      border-inline-start: 3px solid var(--forest); color: var(--ink);
      border-radius: var(--radius-sm); padding: 9px 12px; font-size: 12.5px; margin-bottom: 12px;
    }}
    .intro-points {{
      margin: 10px 0 14px; padding: 0; list-style: none;
      font-size: 13px; color: var(--ink-2); line-height: 1.6;
    }}
    .intro-points li {{ padding-inline-start: 14px; position: relative; }}
    .intro-points li::before {{
      content: ""; width: 5px; height: 5px; border-radius: 50%;
      background: var(--cobalt); position: absolute; inset-inline-start: 0; top: 9px;
    }}

    details {{ margin-top: 12px; }}
    summary {{ cursor: pointer; color: var(--ink-2); font-size: 12.5px; font-weight: 600; }}
    pre {{
      background: #0F172A; color: #E2E8F0; border-radius: var(--radius-sm);
      padding: 10px; overflow-x: auto; font-size: 11px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      margin-top: 8px; white-space: pre-wrap; word-break: break-word;
    }}

    /* Anchored crisp bottom tab bar (replaces floating blur dock) */
    .tabbar-wrap {{
      position: fixed; left: 0; right: 0; bottom: 0; z-index: 40;
      background: var(--sheet); border-top: 1px solid var(--rule-strong);
      padding-bottom: env(safe-area-inset-bottom);
    }}
    .tabbar {{
      max-width: 468px; margin: 0 auto; height: 60px;
      display: grid; grid-template-columns: 1fr 1fr auto 1fr 1fr; align-items: center;
      padding: 0 6px;
    }}
    .tabbar-link {{
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
      height: 100%; font-size: 11px; font-weight: 500; color: var(--ink-3);
    }}
    .tabbar-link.active {{ color: var(--cobalt); font-weight: 600; }}
    .tabbar-add {{
      width: 42px; height: 42px; border-radius: var(--radius-md);
      background: var(--cobalt); color: #FFFFFF;
      display: grid; place-items: center; margin: 0 6px;
    }}
    .tabbar-add.active {{ background: var(--ink); }}

    form.inline {{ display: inline; margin: 0; }}
    .or-line {{
      display: flex; align-items: center; gap: 10px;
      color: var(--ink-3); font-size: 12px; margin: 18px 0 8px;
    }}
    .or-line::before, .or-line::after {{ content: ""; flex: 1; height: 1px; background: var(--rule); }}
    .empty {{ padding: 18px 0; text-align: center; color: var(--ink-3); font-size: 13px; }}
    .link-subtle {{ color: var(--cobalt); font-size: 12.5px; font-weight: 600; }}
    .foot-note {{ margin-top: 22px; text-align: center; font-size: 11.5px; color: var(--ink-3); }}
  </style>
</head>
<body>
  {demo_banner}
  <main>
    {body_html}
  </main>
  {nav_html}
  <script>
    if ("serviceWorker" in navigator) {{
      navigator.serviceWorker.register("/sw.js").catch(function(err) {{
        console.warn("SW register failed:", err);
      }});
    }}
  </script>
  {extra_script}
</body>
</html>"""
    return HTMLResponse(doc)
