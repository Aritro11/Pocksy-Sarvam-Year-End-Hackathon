"""Dues ledger: track money lent to / borrowed from people with partial add/settle actions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import _now_iso, get_active_display_lang, get_conn
from app.domain import format_inr, parse_inr_to_paise
from app.i18n import get_ui_strings
from app.routes.common import back_topbar, get_session_profile, topbar, user_avatar_link
from app.ui import e, render_page

router = APIRouter()


@router.get("/dues", response_class=HTMLResponse)
async def dues_page(request: Request, msg: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        rows = conn.execute(
            "SELECT * FROM dues WHERE profile_id = ? ORDER BY status ASC, updated_at DESC",
            (profile["id"],),
        ).fetchall()

    open_rows = [r for r in rows if str(r["status"]) == "open"]
    settled_rows = [r for r in rows if str(r["status"]) != "open"]
    owed_to_me = sum(int(r["remaining_paise"]) for r in open_rows if str(r["direction"]) == "lent")
    i_owe = sum(int(r["remaining_paise"]) for r in open_rows if str(r["direction"]) == "borrowed")
    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""
    chev_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>'

    open_html = ""
    for r in open_rows:
        is_lent = str(r["direction"]) == "lent"
        dir_lbl = "Owes you" if is_lent else "You owe"
        dir_cls = "ok" if is_lent else "warn"
        note_html = f'<div class="micro">{e(r["note"])}</div>' if r["note"] else ""
        open_html += f"""
        <div class="open-row">
          <div class="open-row-top">
            <span><strong>{e(r['person_name'])}</strong> <span class="pill {dir_cls}">{dir_lbl}</span></span>
            <span class="num" style="font-weight:700;">{e(format_inr(int(r['remaining_paise'])))}</span>
          </div>
          {note_html}
          <form action="/dues/{e(r['id'])}/adjust" method="post" style="display:flex;gap:6px;align-items:center;margin-top:8px;flex-wrap:wrap;">
            <input name="amount" type="text" inputmode="decimal" placeholder="₹ amount" aria-label="Adjustment amount" style="width:100px;height:32px;font-size:12.5px;" required>
            <button type="submit" name="mode" value="settle" class="btn-chip primary" style="height:32px;">{'Got back' if is_lent else 'Paid back'}</button>
            <button type="submit" name="mode" value="add" class="btn-chip" style="height:32px;">+ Add</button>
          </form>
        </div>"""

    settled_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <span style="color:var(--tx-3);text-decoration:line-through;">{e(r['person_name'])}</span>
            <span class="micro">{e(format_inr(int(r['amount_paise'])))} · Settled</span>
          </div>
        </div>"""
        for r in settled_rows
    )

    body = f"""
    {back_topbar("/", "Home", user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/dues")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>Dues</h1>
      <a href="/logs" class="btn-chip" style="text-decoration:none;">Transactions</a>
    </div>
    {notice}

    <section class="balance-row" aria-label="Dues summary" style="margin-bottom:14px;">
      <div class="balance-cell">
        <div class="money-k">Owed to you</div>
        <div class="money-v" style="color:var(--green-700);">{e(format_inr(owed_to_me))}</div>
      </div>
      <div class="balance-cell">
        <div class="money-k">You owe</div>
        <div class="money-v" style="color:var(--orange-900);">{e(format_inr(i_owe))}</div>
      </div>
    </section>

    <div class="micro" style="margin-bottom:10px;">Kept separate from spending totals so lending money never distorts your budget.</div>
    <div class="flat-list">{open_html or '<div class="empty">No open dues.</div>'}</div>

    <details class="opt-extras add-toggle" style="margin-top:14px;">
      <summary><span>Add person or due</span>{chev_svg}</summary>
      <form action="/dues" method="post" class="clean-subform" style="margin-top:10px;">
        <div class="grid-2">
          <div>
            <label for="d_person">Person</label>
            <input id="d_person" name="person_name" type="text" placeholder="Rahul" required>
          </div>
          <div>
            <label for="d_amt">Amount (₹)</label>
            <input id="d_amt" name="amount" type="text" inputmode="decimal" placeholder="500" required>
          </div>
        </div>
        <div class="field">
          <label for="d_dir">Type</label>
          <select id="d_dir" name="direction">
            <option value="lent">They owe me (I lent)</option>
            <option value="borrowed">I owe them (I borrowed)</option>
          </select>
        </div>
        <div class="field">
          <label for="d_note">Note (optional)</label>
          <input id="d_note" name="note" type="text" placeholder="Dinner split" maxlength="80">
        </div>
        <button type="submit" class="btn-primary" style="margin-top:12px;">Add due</button>
      </form>
    </details>

    {f'<details class="opt-extras" style="margin-top:12px;"><summary><span>Settled ({len(settled_rows)})</span>{chev_svg}</summary><div class="flat-list" style="margin-top:8px;">{settled_html}</div></details>' if settled_rows else ''}
    """
    return render_page(
        "Pocksy: Dues",
        body,
        active_tab="",
        page_class="dues",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
    )


@router.post("/dues")
async def add_due(
    request: Request,
    person_name: str = Form(...),
    amount: str = Form(...),
    direction: str = Form(default="lent"),
    note: str = Form(default=""),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/dues?msg=Enter+a+valid+amount", status_code=303)
    dir_val = "borrowed" if direction == "borrowed" else "lent"
    now = _now_iso()
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO dues(id, profile_id, person_name, direction, amount_paise, remaining_paise, note, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            ("due-" + uuid.uuid4().hex[:8], profile["id"], person_name.strip()[:60], dir_val, amt_paise, amt_paise, note.strip()[:80], now, now),
        )
        conn.commit()
    return RedirectResponse(url="/dues?msg=Due+added", status_code=303)


@router.post("/dues/{due_id}/adjust")
async def adjust_due(
    request: Request,
    due_id: str,
    amount: str = Form(...),
    mode: str = Form(default="settle"),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/dues?msg=Enter+a+valid+amount", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT * FROM dues WHERE id = ? AND profile_id = ?",
            (due_id, profile["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Due not found")
        cur_rem = int(row["remaining_paise"])
        cur_amt = int(row["amount_paise"])
        if mode == "add":
            new_rem = cur_rem + amt_paise
            new_amt = cur_amt + amt_paise
            new_status = "open"
        else:
            new_rem = max(0, cur_rem - amt_paise)
            new_amt = cur_amt
            new_status = "settled" if new_rem == 0 else "open"
        conn.execute(
            "UPDATE dues SET amount_paise = ?, remaining_paise = ?, status = ?, updated_at = ? WHERE id = ? AND profile_id = ?",
            (new_amt, new_rem, new_status, _now_iso(), due_id, profile["id"]),
        )
        conn.commit()
    msg = "Marked+settled" if new_status == "settled" else "Updated"
    return RedirectResponse(url=f"/dues?msg={msg}", status_code=303)
