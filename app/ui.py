"""Pocksy × Sarvam Design System — Bold Showcase Edition.

Shared HTML shell, reusable Sarvam-inspired SVG motifs (scalloped gateway arch,
concentric mandala rosette, symmetrical flourish, 4-point sparkle), dark twilight
hero ruler, upgraded SVG pacing chart, and 6-family pastel category icons.
CSS and shared JS live in app/static/app.css and app/static/app.js.
All dynamic values MUST be escaped via e().
"""

from __future__ import annotations

import html
import math
from typing import Any

from fastapi.responses import HTMLResponse

from app.i18n import UI_EN, build_lang_options_html, get_lang_spec

ASSET_VER = "20261229j"


def e(val: object) -> str:
    return html.escape(str(val if val is not None else ""))


LOGO_SVG = """<svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
  <path d="M7 19V6.5A1.5 1.5 0 0 1 8.5 5H13a4 4 0 0 1 0 8H7" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="16.8" cy="17.5" r="2.2" fill="#f59970"/>
</svg>"""

SPARKLE_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2l2.1 7.9L22 12l-7.9 2.1L12 22l-2.1-7.9L2 12l7.9-2.1z"/></svg>'

SPEAKER_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>'

FLOURISH_SVG = """<svg width="148" height="22" viewBox="0 0 148 22" fill="none" aria-hidden="true">
  <path d="M2 15h46c10 0 14-9 8-12-5-2-9 3-6 7 3 3 8 1 7-3" stroke="currentColor" stroke-width="1.35" stroke-linecap="round"/>
  <path d="M146 15h-46c-10 0-14-9-8-12 5-2 9 3 6 7-3 3-8 1-7-3" stroke="currentColor" stroke-width="1.35" stroke-linecap="round"/>
  <path d="M74 3l2.2 6.2L82 11l-5.8 1.8L74 19l-2.2-6.2L66 11l5.8-1.8z" fill="currentColor" opacity="0.88"/>
  <circle cx="48" cy="11" r="1.4" fill="currentColor" opacity="0.55"/>
  <circle cx="100" cy="11" r="1.4" fill="currentColor" opacity="0.55"/>
</svg>"""

ARCH_OVERLAY_SVG = """<svg class="twilight-arch" viewBox="0 0 240 190" fill="none" aria-hidden="true">
  <path d="M10 190C10 132 54 114 78 96C98 80 112 58 120 34C128 58 142 80 162 96C186 114 230 132 230 190" stroke="#faf8f5" stroke-width="1.2" opacity="0.9"/>
  <path d="M38 190C38 146 72 132 90 116C104 104 114 88 120 68C126 88 136 104 150 116C168 132 202 146 202 190" stroke="#a7c0f1" stroke-width="1.1" opacity="0.75"/>
  <circle cx="120" cy="40" r="18" stroke="#f59970" stroke-width="1" opacity="0.85"/>
  <circle cx="120" cy="40" r="28" stroke="#faf8f5" stroke-width="0.7" stroke-dasharray="3 4" opacity="0.55"/>
</svg>"""

ONB_ARCH_SVG = """<svg class="onb-arch-svg" viewBox="0 0 460 190" fill="none" aria-hidden="true">
  <path d="M0 190C0 130 56 120 96 100C132 82 152 62 170 42C194 64 218 46 230 14C242 46 266 64 290 42C308 62 328 82 364 100C404 120 460 130 460 190Z" fill="url(#onbArchGrad)" opacity="0.46"/>
  <path d="M40 190C40 142 88 134 122 118C154 102 196 86 230 50C264 86 306 102 338 118C372 134 420 142 420 190" stroke="#ffffff" stroke-width="1.1" opacity="0.55"/>
  <circle cx="230" cy="34" r="16" stroke="#fed7aa" stroke-width="1" opacity="0.7"/>
  <circle cx="230" cy="34" r="26" stroke="#ffffff" stroke-width="0.8" stroke-dasharray="3 4" opacity="0.45"/>
  <defs>
    <linearGradient id="onbArchGrad" x1="230" y1="14" x2="230" y2="190" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#f9bb9e"/>
      <stop offset="48%" stop-color="#a7c0f1"/>
      <stop offset="100%" stop-color="#393cc1" stop-opacity="0"/>
    </linearGradient>
  </defs>
</svg>"""

MANDALA_SVG = """<svg class="metric-watermark" viewBox="0 0 80 80" fill="none" aria-hidden="true">
  <circle cx="40" cy="40" r="30" stroke="currentColor" stroke-width="1.4"/>
  <circle cx="40" cy="40" r="20" stroke="currentColor" stroke-width="1.2" stroke-dasharray="3 3"/>
  <ellipse cx="40" cy="40" rx="12" ry="30" stroke="currentColor" stroke-width="1.1"/>
  <ellipse cx="40" cy="40" rx="12" ry="30" transform="rotate(45 40 40)" stroke="currentColor" stroke-width="1.1"/>
  <ellipse cx="40" cy="40" rx="12" ry="30" transform="rotate(90 40 40)" stroke="currentColor" stroke-width="1.1"/>
  <ellipse cx="40" cy="40" rx="12" ry="30" transform="rotate(135 40 40)" stroke="currentColor" stroke-width="1.1"/>
</svg>"""

INDIC_WATERMARK_TEXT = "अ आ ক ম ત த తె ఓ క అ م ਪ ಙ മലയാളം ग ट र न य स ज প ন ভ চ வ ர ல ల ధ ర"

NAV_ICONS = {
    "home": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5"/></svg>',
    "plan": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v4l3 2"/></svg>',
    "capture": '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>',
    "buy": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12M6 8h12M6 13h3a4 4 0 0 0 0-8M14 21l-5-8"/></svg>',
    "review": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3 8-8"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
    "ask": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
}

# Sarvam 6-family chromatic pastel tokens mapped cleanly to spend categories
CAT_META: dict[str, tuple[str, str, str]] = {
    "food": ("#b84f0a", "linear-gradient(145deg,#fffaf7,#fddcce)", '<path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2v0a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3Zm0 0v7"/>'),
    "transport": ("#212191", "linear-gradient(145deg,#fafcff,#d2dff9)", '<circle cx="7" cy="17" r="2"/><circle cx="17" cy="17" r="2"/><path d="M5 17H3v-5l2-5h12l2 5v5h-2m-8 0h6"/>'),
    "study": ("#393cc1", "linear-gradient(145deg,#f4f7ff,#dde7ff)", '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>'),
    "bills": ("#871f4b", "linear-gradient(145deg,#fceaf0,#f9d5e1)", '<path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/>'),
    "shopping": ("#6b4c1c", "linear-gradient(145deg,#fff8e6,#ffe8b7)", '<path d="M6 2L3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/>'),
    "health": ("#355017", "linear-gradient(145deg,#f2f8eb,#c8e4b0)", '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>'),
    "income": ("#355017", "linear-gradient(145deg,#f2f8eb,#d8edc5)", '<line x1="17" y1="7" x2="7" y2="17"/><polyline points="17 17 7 17 7 7"/>'),
    "transfer": ("#4a4b57", "linear-gradient(145deg,#fafafa,#ececf1)", '<polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>'),
    "other": ("#781a11", "linear-gradient(145deg,#fde7e2,#f8d1c6)", '<circle cx="12" cy="12" r="9"/><path d="M12 8v4l2.5 2.5"/>'),
}

CAT_BAR_CLASS: dict[str, str] = {
    "food": "warn",
    "transport": "teal",
    "study": "",
    "bills": "pink",
    "shopping": "yellow",
    "health": "pos",
    "other": "soft",
}


def category_bar_class(category: str) -> str:
    return CAT_BAR_CLASS.get((category or "other").strip().lower(), "soft")


def upi_row_avatar(
    payee: str,
    category: str,
    kind: str = "expense",
    direction: str = "debit",
    account_label: str = "",
) -> str:
    """Clean single 36px category icon or initial medallion (no corner rail badge)."""
    del account_label  # kept for caller compatibility
    is_transfer = kind in {"transfer", "card_payment", "pocket_topup"}
    if is_transfer:
        fg, bg, path = CAT_META["transfer"]
        return f'<div class="row-mark" style="color:{fg};background:{bg};"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">{path}</svg></div>'
    if direction == "credit":
        initials = "".join(w[0] for w in (payee or "?").strip().split()[:2]).upper()[:2] or "?"
        return f'<div class="row-mark person" style="color:#355017;background:#eef6e6;">{e(initials)}</div>'
    cat_key = (category or "other").strip().lower()
    if cat_key in CAT_META and cat_key != "other":
        fg, bg, path = CAT_META[cat_key]
        return f'<div class="row-mark" style="color:{fg};background:{bg};"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">{path}</svg></div>'
    initials = "".join(w[0] for w in (payee or "?").strip().split()[:2]).upper()[:2] or "?"
    return f'<div class="row-mark person" style="color:#212191;background:#eef2fd;">{e(initials)}</div>'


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
    action_html: str = "",
    footer_action_html: str = "",
    pace_pct: int | None = None,
) -> str:
    """Open editorial spend hero (Option B): quiet label, anchored figure + audio, pace ruler."""
    del remaining_paise, fixed_label, fixed_value
    if opening_paise <= 0:
        spent_pct = 100 if spent_paise > 0 else 0
    else:
        spent_pct = min(100, round((spent_paise * 100) / opening_paise))
    card_cls = "hero-open is-over" if is_over else "hero-open"
    val_cls = "hero-open-amount is-over" if is_over else "hero-open-amount"
    fill_cls = "hero-bar-fill is-over" if is_over else "hero-bar-fill"
    status_cls = "hero-open-kicker is-over" if is_over else "hero-open-kicker"
    over_mark = '<div class="ruler-over" aria-hidden="true"></div>' if is_over else ""
    pace_mark = (
        f'<span class="hero-pace-tick" style="left:{max(2, min(98, int(pace_pct)))}%" aria-hidden="true"></span>'
        if pace_pct is not None
        else ""
    )
    big_num = value_text.split(" ", 1)[0]
    if big_num.startswith("₹"):
        amount_html = f'<span class="hero-cur">₹</span>{e(big_num[1:])}'
    elif big_num.startswith("-₹") or big_num.startswith("−₹"):
        amount_html = f'<span class="hero-cur">−₹</span>{e(big_num[2:])}'
    else:
        amount_html = e(big_num)
    spent_lbl_clean = spent_label.lower() if spent_label.isascii() else spent_label
    return f"""
    <div class="{card_cls}">
      <div class="{status_cls}">{e(kicker)}</div>
      <div class="hero-open-main">
        <div class="{val_cls}">{amount_html}</div>
        {action_html}
      </div>
      <div class="hero-bar-wrap" role="img" aria-label="Spent {spent_pct} percent of budget">
        <div class="hero-bar-track">
          <div class="{fill_cls}" style="width:{spent_pct}%"></div>
          {over_mark}
        </div>
        {pace_mark}
      </div>
      <div class="hero-open-meta">
        <span><strong>{e(spent_value)}</strong> {e(spent_lbl_clean)}</span>
        <span class="hero-open-sub">{e(sub_text)}</span>
      </div>
      {f'<div class="hero-open-foot">{footer_action_html}</div>' if footer_action_html else ''}
    </div>"""


def render_mini_ring(percent: int | None, *, size: int = 40, on_dark: bool = False, show_value: bool = True) -> str:
    """Crisp circular reconciliation indicator (supports light surfaces and dark twilight banners)."""
    r = (size - 6) / 2
    c = 2 * math.pi * r
    center = size / 2
    if percent is None:
        stroke = "rgba(250,248,245,0.4)" if on_dark else "#c8c8d2"
        return (
            f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" class="mini-ring" aria-hidden="true">'
            f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" stroke="{stroke}" '
            f'stroke-width="2.6" stroke-dasharray="3 3.5"/></svg>'
        )
    clamped = max(0, min(100, percent))
    offset = c * (1 - clamped / 100.0)
    track = "rgba(255,255,255,0.18)" if on_dark else "#ececf1"
    color = ("#a8dc7a" if clamped >= 85 else "#f9bb9e") if on_dark else ("#496d21" if clamped >= 85 else "#d5650f")
    txt_col = "#faf8f5" if on_dark else "#1f1f1f"
    inner_svg = (
        f'<text x="{center}" y="{center + 3.5}" text-anchor="middle" fill="{txt_col}" '
        f'font-family="Plus Jakarta Sans, sans-serif" font-size="10.5" font-weight="700">{clamped}</text>'
        if show_value
        else f'<path d="M{center - 5:.1f} {center:.1f}l3.5 3.5 6.5-7" fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
    )
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" class="mini-ring" aria-hidden="true">'
        f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" stroke="{track}" stroke-width="3.2"/>'
        f'<circle cx="{center}" cy="{center}" r="{r:.1f}" fill="none" '
        f'stroke="{color}" stroke-width="3.2" stroke-linecap="round" '
        f'transform="rotate(-90 {center} {center})" '
        f'stroke-dasharray="{c:.2f}" stroke-dashoffset="{offset:.2f}"/>'
        f'{inner_svg}</svg>'
    )


def _short_inr(paise: int) -> str:
    rupees = round(paise / 100)
    if rupees >= 100000:
        return f"₹{rupees / 100000:.1f}L"
    if rupees >= 1000:
        v = rupees / 1000
        return f"₹{v:.0f}k" if abs(v - round(v)) < 0.05 else f"₹{v:.1f}k"
    return f"₹{rupees}"


def render_pacing_svg(pacing: dict[str, Any]) -> str:
    """Editorial cumulative spend vs even-pace SVG chart with y-axis, ticks, and area gradient."""
    points = pacing.get("points") or []
    if not points:
        return '<div class="empty">Not enough spending history to chart this cycle yet.</div>'
    w, h, pad_l, pad_r, pad_t, pad_b = 340, 152, 42, 14, 16, 24
    max_val = max(
        int(pacing.get("budget_paise") or 1),
        max((int(p["actual_paise"]) for p in points), default=1),
        max((int(p["even_paise"]) for p in points), default=1),
        1,
    )
    total_days = max(1, int(pacing.get("total_days") or len(points)))
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    def _xy(day: int, val: int) -> tuple[float, float]:
        x = pad_l + ((day - 1) / max(1, total_days - 1)) * plot_w
        y = (h - pad_b) - (val / max_val) * plot_h
        return (x, y)

    even_end_x, even_end_y = _xy(total_days, int(pacing.get("budget_paise") or max_val))
    start_x, start_y = _xy(1, 0)
    mid_y = (h - pad_b) - 0.5 * plot_h
    top_y = pad_t
    actual_coords = [_xy(int(p["day"]), int(p["actual_paise"])) for p in points]
    actual_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in actual_coords)
    last_x, last_y = actual_coords[-1]
    area_pts = f"{actual_coords[0][0]:.1f},{h - pad_b:.1f} {actual_pts} {last_x:.1f},{h - pad_b:.1f}"

    over_pace = int(pacing.get("diff_paise") or 0) > 0
    line_color = "#d5650f" if over_pace else "#393cc1"
    grad_stop = "#f59970" if over_pace else "#6a88e2"
    mid_day = max(1, round(total_days / 2))
    mid_x = _xy(mid_day, 0)[0]

    return f"""
    <svg viewBox="0 0 {w} {h}" dir="ltr" style="direction:ltr;" class="pacing-svg" role="img" aria-label="Actual spending versus even pace">
      <defs>
        <linearGradient id="paceArea" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="{grad_stop}" stop-opacity="0.28"/>
          <stop offset="100%" stop-color="{grad_stop}" stop-opacity="0.01"/>
        </linearGradient>
      </defs>
      <line x1="{pad_l}" y1="{top_y:.1f}" x2="{w - pad_r}" y2="{top_y:.1f}" stroke="#f0f0f0" stroke-width="1"/>
      <line x1="{pad_l}" y1="{mid_y:.1f}" x2="{w - pad_r}" y2="{mid_y:.1f}" stroke="#f0f0f0" stroke-width="1"/>
      <line x1="{pad_l}" y1="{h - pad_b:.1f}" x2="{w - pad_r}" y2="{h - pad_b:.1f}" stroke="#e2e2e8" stroke-width="1"/>
      <text x="{pad_l - 6}" y="{top_y + 3:.1f}" text-anchor="end" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">{e(_short_inr(max_val))}</text>
      <text x="{pad_l - 6}" y="{mid_y + 3:.1f}" text-anchor="end" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">{e(_short_inr(max_val // 2))}</text>
      <text x="{pad_l - 6}" y="{h - pad_b + 3:.1f}" text-anchor="end" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">₹0</text>
      <text x="{start_x:.1f}" y="{h - 7}" text-anchor="start" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">Day 1</text>
      <text x="{mid_x:.1f}" y="{h - 7}" text-anchor="middle" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">Day {mid_day}</text>
      <text x="{w - pad_r}" y="{h - 7}" text-anchor="end" fill="#6e6e77" font-family="IBM Plex Mono, monospace" font-size="9.5">Day {total_days}</text>
      <line x1="{start_x:.1f}" y1="{start_y:.1f}" x2="{even_end_x:.1f}" y2="{even_end_y:.1f}" stroke="#9ca3af" stroke-width="1.5" stroke-dasharray="4 4"/>
      <polygon fill="url(#paceArea)" points="{area_pts}"/>
      <polyline fill="none" stroke="{line_color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="{actual_pts}"/>
      <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="8" fill="{line_color}" opacity="0.18"/>
      <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="4.2" fill="{line_color}" stroke="#ffffff" stroke-width="1.8"/>
    </svg>"""


def render_sarvam_engine_strip() -> str:
    """Compact showcase strip highlighting all 6 Sarvam AI capabilities via semantic pills."""
    return f"""
    <div class="engine-showcase">
      <div class="engine-showcase-head">
        <span class="mono-label">Powered by Sarvam AI</span>
        <span class="sparkle-ico warm">{SPARKLE_SVG}</span>
      </div>
      <div class="chip-row">
        <span class="pill">Document AI</span>
        <span class="pill ok">Saaras v4</span>
        <span class="pill warn">Sarvam 105B</span>
        <span class="pill pink">Mayura Translate</span>
        <span class="pill yellow">Bulbul v4</span>
        <span class="pill neutral">Prism</span>
      </div>
    </div>"""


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
    page_class: str = "",
    is_demo: bool = False,
    show_nav: bool = True,
    show_watermark: bool = False,
    auto_refresh_sec: int | None = None,
    extra_script: str = "",
    display_lang: str = "en-IN",
    ui: dict[str, str] | None = None,
) -> HTMLResponse:
    strings = ui or UI_EN
    spec = get_lang_spec(display_lang)
    dir_attr = ' dir="rtl"' if spec.rtl else ""
    shell_cls = f"app-shell page-{page_class or active_tab or 'default'}{' is-demo' if is_demo else ''}"
    refresh_tag = (
        f'<meta http-equiv="refresh" content="{auto_refresh_sec}">'
        if auto_refresh_sec
        else ""
    )
    demo_banner = ""
    drawer_demo_html = (
        f"""<div class="drawer-demo-card">
          <div class="drawer-demo-top">
            <span class="demo-pill">{e(strings['demo_profile'])}</span>
          </div>
          <a href="/onboarding" class="drawer-demo-link">{e(strings['my_data'])} &rsaquo;</a>
        </div>"""
        if is_demo
        else ""
    )
    drawer_foot_html = (
        '<div class="drawer-foot"><a href="/onboarding" class="drawer-foot-link">Start fresh or switch profile</a></div>'
        if not is_demo
        else ""
    )
    watermark_html = (
        f'<div class="shell-watermark" aria-hidden="true">{INDIC_WATERMARK_TEXT} {INDIC_WATERMARK_TEXT}</div>'
        if show_watermark
        else ""
    )
    nav_html = ""
    if show_nav:
        def _tab(href: str, label: str, key: str) -> str:
            cls = "tabbar-link active" if active_tab == key else "tabbar-link"
            return f'<a class="{cls}" href="{href}" aria-label="{e(label)}">{NAV_ICONS[key]}<span>{e(label)}</span></a>'

        add_cls = "tabbar-add active" if active_tab == "capture" else "tabbar-add"
        nav_html = f"""
        <div class="tabbar-mask" aria-hidden="true"></div>
        <nav class="tabbar-wrap" aria-label="Primary navigation">
          <div class="tabbar">
            {_tab("/", strings['nav_home'], "home")}
            {_tab("/plan", "Plan", "plan")}
            <button type="button" class="tabbar-mic{ ' active' if active_tab == 'capture' else '' }" id="globalVoiceBtn" data-voice-trigger aria-label="Speak to log expense">
              <span class="tabbar-mic-slot"><span class="tabbar-mic-circle">{NAV_ICONS["capture"]}</span></span>
              <span class="tabbar-mic-lbl">Speak</span>
            </button>
            {_tab("/review", strings['nav_review'], "review")}
            {_tab("/ask", strings['nav_ask'], "ask")}
          </div>
        </nav>
        <div class="voice-sheet-layer" id="voiceSheetLayer" hidden>
          <div class="voice-sheet-backdrop" id="voiceSheetBackdrop"></div>
          <div class="voice-sheet" id="voiceSheet" role="dialog" aria-modal="true" aria-label="Voice capture">
            <div class="vs-handle" aria-hidden="true"></div>
            <div class="vs-orb-wrap" id="vsOrbWrap">
              <span class="vs-ring r1" aria-hidden="true"></span>
              <span class="vs-ring r2" aria-hidden="true"></span>
              <div class="vs-orb">{NAV_ICONS["capture"]}</div>
            </div>
            <div class="vs-wave" id="vsWave" aria-hidden="true">
              <span></span><span></span><span></span><span></span><span></span>
            </div>
            <div class="vs-title" id="vsTitle">Listening…</div>
            <div class="vs-sub" id="vsSub">“Chai 20, auto 60” · <span id="vsTimer">0:30</span></div>
            <div class="vs-actions">
              <button type="button" class="btn-secondary vs-btn" id="vsCancelBtn">Cancel</button>
              <button type="button" class="btn-primary vs-btn" id="vsStopBtn">Stop &amp; save</button>
            </div>
          </div>
        </div>
        <div class="drawer-layer" id="drawerLayer" hidden>
          <div class="drawer-backdrop" id="drawerBackdrop"></div>
          <aside class="profile-drawer" id="profileDrawer" aria-label="Account menu" aria-hidden="true">
            <div class="drawer-head">
              <span class="drawer-title">Menu</span>
              <button type="button" class="drawer-close" data-close-drawer aria-label="Close menu">&times;</button>
            </div>
            {drawer_demo_html}
            <nav class="drawer-links">
              <a href="/logs" class="drawer-link"><span class="drawer-link-row"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg><span>Transactions</span></span><span class="drawer-sub">Searchable history</span></a>
              <a href="/dues" class="drawer-link"><span class="drawer-link-row"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg><span>Dues</span></span><span class="drawer-sub">Money lent &amp; borrowed</span></a>
              <a href="/buy" class="drawer-link"><span class="drawer-link-row"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h12M6 8h12M6 13h3a4 4 0 0 0 0-8M14 21l-5-8"/></svg><span>Buy? calculator</span></span><span class="drawer-sub">Check before spending</span></a>
              <div class="drawer-sep"></div>
              <a href="/settings" class="drawer-link"><span class="drawer-link-row"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg><span>Settings</span></span><span class="drawer-sub">Profile, accounts &amp; limits</span></a>
              <a href="/ask/settings" class="drawer-link"><span class="drawer-link-row"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg><span>Pip Controls</span></span><span class="drawer-sub">Permissions &amp; activity</span></a>
            </nav>
            {drawer_foot_html}
          </aside>
        </div>"""

    doc = f"""<!doctype html>
<html lang="{e(spec.code)}"{dir_attr}>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
  <meta name="theme-color" content="#fcfcfc">
  <meta name="description" content="Know what you can spend today and make your money last.">
  {refresh_tag}
  <title>{e(title)}</title>
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="icon" href="/static/icon-192.png">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=Newsreader:wght@400;500&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/static/app.css?v={ASSET_VER}">
</head>
<body>
  <div class="{shell_cls}">
    <div class="horizon-aura" aria-hidden="true"></div>
    {watermark_html}
    {demo_banner}
    <main>
      {body_html}
    </main>
  </div>
  {nav_html}
  <script src="/static/app.js?v={ASSET_VER}"></script>
  {extra_script}
</body>
</html>"""
    return HTMLResponse(doc)
