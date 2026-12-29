"""Logs page: full searchable transaction history grouped by month and day."""

from __future__ import annotations

from collections import OrderedDict
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import get_active_display_lang, get_conn
from app.domain import format_inr
from app.i18n import get_ui_strings
from app.routes.common import back_topbar, get_session_profile, topbar, user_avatar_link
from app.ui import e, render_page, upi_row_avatar

router = APIRouter()


@router.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request, q: str = "") -> HTMLResponse:
    query = q.strip()
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        if query:
            like = f"%{query}%"
            rows = conn.execute(
                """
                SELECT * FROM transactions
                WHERE profile_id = ? AND (payee LIKE ? OR category LIKE ? OR COALESCE(worth_it_note, '') LIKE ?)
                ORDER BY date_iso DESC, created_at DESC
                LIMIT 250
                """,
                (profile["id"], like, like, like),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM transactions
                WHERE profile_id = ?
                ORDER BY date_iso DESC, created_at DESC
                LIMIT 250
                """,
                (profile["id"],),
            ).fetchall()
        accounts = conn.execute(
            "SELECT id, display_name FROM accounts WHERE profile_id = ?",
            (profile["id"],),
        ).fetchall()

    acct_map = {str(a["id"]): str(a["display_name"]) for a in accounts}

    # Group by month ("YYYY-MM"), then by day ("YYYY-MM-DD")
    months: OrderedDict[str, OrderedDict[str, list[Any]]] = OrderedDict()
    for r in rows:
        dt = str(r["date_iso"] or "")
        mk = dt[:7] if len(dt) >= 7 else "unknown"
        months.setdefault(mk, OrderedDict()).setdefault(dt, []).append(r)

    sections: list[str] = []
    for mk, days in months.items():
        try:
            m_label = date.fromisoformat(f"{mk}-01").strftime("%B %Y")
        except ValueError:
            m_label = mk
        month_spent = sum(
            int(r["amount_paise"])
            for day_rows in days.values()
            for r in day_rows
            if r["kind"] == "expense" and r["direction"] == "debit"
        )
        day_blocks: list[str] = []
        for dt_iso, day_rows in days.items():
            try:
                d_obj = date.fromisoformat(dt_iso)
                dow = d_obj.strftime("%a").upper()
                dom = str(d_obj.day)
            except ValueError:
                dow, dom = "", dt_iso
            day_spent = sum(
                int(r["amount_paise"])
                for r in day_rows
                if r["kind"] == "expense" and r["direction"] == "debit"
            )
            items_html = ""
            for t in day_rows:
                is_credit = t["direction"] == "credit"
                is_neutral = t["kind"] in {"transfer", "card_payment", "pocket_topup", "bill_payment"}
                amt_txt = (
                    f"+{format_inr(int(t['amount_paise']))}"
                    if (is_credit and not is_neutral)
                    else (format_inr(int(t["amount_paise"])) if is_neutral else f"−{format_inr(int(t['amount_paise']))}")
                )
                amt_cls = "ledger-amt muted" if is_neutral else ("ledger-amt credit" if is_credit else "ledger-amt")
                avatar = upi_row_avatar(
                    str(t["payee"]),
                    str(t["category"]),
                    kind=str(t["kind"]),
                    direction=str(t["direction"]),
                    account_label=acct_map.get(str(t["account_id"] or ""), ""),
                )
                items_html += f"""
                <a href="/transactions/{e(t['id'])}/edit" class="ledger-row ledger-edit-link" style="padding:8px 0;border-bottom:none;">
                  <div class="ledger-left">
                    {avatar}
                    <div class="ledger-mid">
                      <div class="ledger-title">{e(t['payee'])}</div>
                      <div class="ledger-meta">{e(t['category'])}</div>
                    </div>
                  </div>
                  <div class="ledger-right">
                    <div class="{amt_cls}">{e(amt_txt)}</div>
                  </div>
                </a>"""
            if day_spent > 0:
                day_total_html = f'<div class="logs-day-total">{e(format_inr(day_spent))}</div>'
            else:
                kinds = {str(r["kind"]) for r in day_rows}
                if kinds == {"income"}:
                    dlbl = "Income"
                elif kinds == {"bill_payment"}:
                    dlbl = "Bill payment"
                elif kinds == {"pocket_topup"}:
                    dlbl = "Top-up"
                elif kinds == {"card_payment"}:
                    dlbl = "Card payment"
                else:
                    dlbl = "Transfer"
                day_total_html = f'<div class="logs-day-total muted">{dlbl}</div>'
            day_blocks.append(
                f"""<div class="logs-day-grid">
                  <div class="logs-day-rail">
                    <div class="logs-dow">{e(dow)}</div>
                    <div class="logs-dom">{e(dom)}</div>
                  </div>
                  <div>{day_total_html}{items_html}</div>
                </div>"""
            )
        sections.append(
            f"""<div class="logs-month-card">
              <span class="logs-month-name">{e(m_label)}</span>
              <span class="logs-month-total">Total spent: {e(format_inr(month_spent))}</span>
            </div>
            <div class="flat-list">{''.join(day_blocks)}</div>"""
        )

    empty_msg = (
        f'<div class="empty">No entries matching “{e(query)}”.</div>'
        if query
        else '<div class="empty">No entries logged yet.</div>'
    )
    body = f"""
    {back_topbar("/", "Home", user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/logs")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>Transactions</h1>
      <a href="/dues" class="btn-chip" style="text-decoration:none;">Dues</a>
    </div>
    <form action="/logs" method="get" style="display:flex;gap:8px;margin-bottom:6px;align-items:center;">
      <div class="logs-search-wrap">
        <svg class="logs-search-ico" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
        <input type="search" name="q" value="{e(query)}" placeholder="Search payee or category…" class="logs-search" aria-label="Search transactions">
      </div>
      {f'<a href="/logs" class="btn-chip" style="height:40px;display:grid;place-items:center;text-decoration:none;flex-shrink:0;">Clear</a>' if query else ''}
    </form>
    {''.join(sections) or empty_msg}
    """
    return render_page(
        "Pocksy: Transactions",
        body,
        active_tab="",
        page_class="logs",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
    )
