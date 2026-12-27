"""Before You Buy — 100% pure deterministic arithmetic & real ledger impact (zero AI)."""

from __future__ import annotations

from datetime import date, timedelta
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import (
    _now_iso,
    get_active_display_lang,
    get_conn,
    get_last_used_spending_account_id,
    get_or_lock_today_snapshot,
    get_skipped_total_paise,
    record_transaction,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import format_before_you_buy
from app.i18n import get_ui_strings
from app.routes.common import get_session_profile, paise_to_input, topbar, user_avatar_link
from app.ui import MANDALA_SVG, SPARKLE_SVG, e, render_page

router = APIRouter()


@router.get("/buy", response_class=HTMLResponse)
async def buy_page(request: Request, amount: str = "", item: str = "", split_days: int = 3, note: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        snap = get_or_lock_today_snapshot(conn, profile)
        skipped_total = get_skipped_total_paise(conn, str(profile["id"]))
        waiting_items = conn.execute(
            """
            SELECT * FROM buy_decisions
            WHERE profile_id = ? AND decision = 'wait'
            ORDER BY revisit_after_iso ASC, created_at DESC
            """,
            (profile["id"],),
        ).fetchall()

    view = snap["view"]
    days_now = max(1, snap["days_remaining"])
    cycle_days = max(1, int(profile["cycle_days"] or 30))
    safe_split = max(2, min(30, split_days))

    purchase_paise = parse_inr_to_paise(amount) if amount else None
    if purchase_paise and purchase_paise > 0:
        calc = format_before_you_buy(
            purchase_paise=purchase_paise,
            days_until_next_inflow=days_now,
            cycle_days=cycle_days,
            remaining_today_paise=view.remaining_today_paise,
            tomorrow_preview_paise=view.tomorrow_preview_paise,
            opening_allowed_paise=view.opening_allowed_paise,
            pool_end_paise=view.pool_paise,
            set_aside_paise=snap["set_aside_paise"],
            committed_bills_paise=snap["committed_bills_paise"],
            split_days=safe_split,
        )
        now_p = int(calc["per_day_now_paise"])
        split_p = int(calc["per_day_split_paise"])
        after_p = int(calc["per_day_after_paise"])
        max_p = max(now_p, split_p, after_p, 1)
        now_w = round((now_p * 100) / max_p)
        split_w = round((split_p * 100) / max_p)
        after_w = round((after_p * 100) / max_p)
        sentence = str(calc["plain_sentence"])
        now_lbl = f"{format_inr(now_p)}/d"
        split_lbl = f"{format_inr(split_p)}/d"
        after_lbl = f"{format_inr(after_p)}/d"

        today_after = int(calc["today_after_paise"])
        today_after_lbl = f"{format_inr(abs(today_after))} over" if today_after < 0 else f"{format_inr(today_after)} left"
        today_cell_cls = "impact-cell is-warn" if today_after < 0 else "impact-cell"
        buy_btn_cls = "btn-secondary" if today_after < 0 else "btn-primary"
        tmrw_after_lbl = format_inr(int(calc["tomorrow_after_paise"]))
        tenths = calc["allowance_days_equiv_tenths"]
        days_eq_lbl = f"{tenths // 10}.{tenths % 10}d of pace" if isinstance(tenths, int) else "—"
        warn_parts: list[str] = []
        if calc["dips_into_bills"]:
            warn_parts.append("Exceeds spendable pool, Set aside, and touches reserved bills.")
        elif calc["dips_into_set_aside"]:
            warn_parts.append("Exceeds spendable pool and dips into your Set aside amount.")
        warn_html = f'<div class="warn-callout" id="buyWarn">{e(" ".join(warn_parts))}</div>' if warn_parts else '<div class="warn-callout" id="buyWarn" style="display:none;"></div>'
        hidden_style = ""
    else:
        sentence, now_lbl, split_lbl, after_lbl = "", "—", "—", "—"
        now_w, split_w, after_w = 0, 0, 0
        today_after_lbl, tmrw_after_lbl, days_eq_lbl = "—", "—", "—"
        today_cell_cls, buy_btn_cls = "impact-cell", "btn-secondary"
        warn_html = '<div class="warn-callout" id="buyWarn" style="display:none;"></div>'
        hidden_style = "display:none;"

    buy_js = f"""
    <script>
    (function() {{
      const daysNow = {days_now};
      const cycleDays = {cycle_days};
      const splitDays = {safe_split};
      const remTodayP = {view.remaining_today_paise};
      const openAllowP = {view.opening_allowed_paise};
      const poolEndP = {view.pool_paise};
      const setAsideP = {snap['set_aside_paise']};
      const billsP = {snap['committed_bills_paise']};

      const inp = document.getElementById('buyAmt');
      const box = document.getElementById('buyLive');
      const sent = document.getElementById('buySentence');
      const warn = document.getElementById('buyWarn');
      const tAfter = document.getElementById('buyTodayAfter');
      const tmAfter = document.getElementById('buyTmrwAfter');
      const dEq = document.getElementById('buyDaysEq');
      const nv = document.getElementById('buyNowVal');
      const sv = document.getElementById('buySplitVal');
      const av = document.getElementById('buyAfterVal');
      const nb = document.getElementById('buyNowBar');
      const sb = document.getElementById('buySplitBar');
      const ab = document.getElementById('buyAfterBar');
      const itemInp = document.getElementById('buyItem');
      const actBuy = document.getElementById('actBuyLink');
      const waitAmt = document.getElementById('waitAmt');
      const waitItem = document.getElementById('waitItem');
      const skipAmt = document.getElementById('skipAmt');
      const skipItem = document.getElementById('skipItem');
      function syncActions() {{
        const a = (inp.value || '').trim();
        const it = (itemInp && itemInp.value || '').trim();
        if (actBuy) actBuy.href = '/buy/confirm?amount=' + encodeURIComponent(a) + '&item=' + encodeURIComponent(it);
        if (waitAmt) waitAmt.value = a;
        if (waitItem) waitItem.value = it;
        if (skipAmt) skipAmt.value = a;
        if (skipItem) skipItem.value = it;
      }}
      function fmt(r) {{ return '₹' + Math.abs(Math.round(r)).toLocaleString('en-IN'); }}
      function syncPresets() {{
        const clean = (inp.value || '').replace(/,/g, '').trim();
        document.querySelectorAll('[data-preset]').forEach(c => {{
          c.classList.toggle('primary', c.getAttribute('data-preset') === clean);
        }});
      }}
      function renderLive() {{
        syncActions();
        syncPresets();
        const raw = (inp.value || '').replace(/,/g, '').trim();
        const num = parseFloat(raw);
        if (!num || num <= 0) {{ box.style.display = 'none'; return; }}
        const paise = Math.round(num * 100);
        const nowR = Math.floor((paise + Math.floor((daysNow * 100) / 2)) / (daysNow * 100));
        const splR = Math.floor((paise + Math.floor((splitDays * 100) / 2)) / (splitDays * 100));
        const aftR = Math.floor((paise + Math.floor((cycleDays * 100) / 2)) / (cycleDays * 100));
        const maxR = Math.max(nowR, splR, aftR, 1);
        const dWord = daysNow === 1 ? 'day' : 'days';
        const todayAfter = remTodayP - paise;
        tAfter.textContent = todayAfter < 0 ? (fmt(todayAfter / 100) + ' over') : (fmt(todayAfter / 100) + ' left');
        const tCell = document.getElementById('buyTodayCell');
        if (tCell) tCell.classList.toggle('is-warn', todayAfter < 0);
        if (actBuy) {{
          actBuy.className = todayAfter < 0 ? 'btn-secondary' : 'btn-primary';
        }}

        const poolAfter = poolEndP - paise;
        const tmrwDays = Math.max(1, daysNow - 1);
        const tmrwAfter = Math.max(0, Math.floor(poolAfter / tmrwDays));
        tmAfter.textContent = fmt(tmrwAfter / 100);

        if (openAllowP > 0) {{
          const tenths = Math.floor((paise * 10 + Math.floor(openAllowP / 2)) / openAllowP);
          const dStr = (tenths % 10 === 0) ? String(Math.floor(tenths / 10)) : (Math.floor(tenths / 10) + '.' + (tenths % 10));
          const dUnit = dStr === '1' ? 'day' : 'days';
          const newDailyP = Math.max(0, openAllowP - (nowR * 100));
          sent.textContent = 'This is ' + dStr + ' ' + dUnit + ' of spending money. Buy it and ' + fmt(openAllowP / 100) + ' a day becomes ' + fmt(newDailyP / 100) + '.';
          dEq.textContent = Math.floor(tenths / 10) + '.' + (tenths % 10) + 'd of pace';
        }} else {{
          sent.textContent = fmt(num) + ' now costs ' + fmt(nowR) + ' a day for ' + daysNow + ' ' + dWord + '; after payday, about ' + fmt(aftR) + ' a day over ' + cycleDays + '.';
        }}

        if (poolAfter < 0) {{
          const shortP = Math.abs(poolAfter);
          if (billsP > 0 && shortP > setAsideP) {{
            warn.textContent = 'Exceeds spendable pool, Set aside, and touches reserved bills.';
          }} else if (setAsideP > 0) {{
            warn.textContent = 'Exceeds spendable pool and dips into your Set aside amount.';
          }} else {{
            warn.textContent = 'Exceeds your remaining spendable pool before next inflow.';
          }}
          warn.style.display = 'block';
        }} else {{
          warn.style.display = 'none';
        }}

        nv.textContent = fmt(nowR) + '/d';
        sv.textContent = fmt(splR) + '/d';
        av.textContent = fmt(aftR) + '/d';
        nb.style.width = Math.round((nowR * 100) / maxR) + '%';
        sb.style.width = Math.round((splR * 100) / maxR) + '%';
        ab.style.width = Math.round((aftR * 100) / maxR) + '%';
        box.style.display = 'block';
      }}
      inp.addEventListener('input', renderLive);
      if (itemInp) itemInp.addEventListener('input', syncActions);
      document.querySelectorAll('[data-preset]').forEach(c => {{
        c.addEventListener('click', () => {{
          inp.value = c.getAttribute('data-preset');
          renderLive();
        }});
      }});
    }})();
    </script>"""

    notice_html = f'<div class="toast"><span>{e(note)}</span></div>' if note else ""
    skipped_bar = (
        f'<div class="group-card" style="margin-top:14px;"><div class="open-row"><div class="open-row-top" style="margin-bottom:0;"><strong>{e(format_inr(skipped_total))} you chose not to spend</strong><span class="micro">Not in Set aside</span></div></div></div>'
        if skipped_total > 0
        else ""
    )
    wait_rows_html = ""
    if waiting_items:
        rows = []
        for w in waiting_items:
            w_amt_in = paise_to_input(int(w["amount_paise"]))
            buy_href = f"/buy/confirm?amount={quote(w_amt_in)}&item={quote(str(w['item_name']))}&wait_id={quote(str(w['id']))}"
            due_lbl = "Ask today" if str(w["revisit_after_iso"] or "") <= today_iso() else f"Revisit {w['revisit_after_iso']}"
            rows.append(
                f"""<div class="open-row">
                  <div class="open-row-top"><span><strong>{e(w['item_name'])}</strong> ({e(format_inr(int(w['amount_paise'])))})</span><span class="micro">{e(due_lbl)}</span></div>
                  <div class="chip-row">
                    <a href="{buy_href}" class="btn-chip primary" style="text-decoration:none;">Buy</a>
                    <form class="inline" action="/buy/skip" method="post">
                      <input type="hidden" name="item_name" value="{e(w['item_name'])}">
                      <input type="hidden" name="amount" value="{e(w_amt_in)}">
                      <input type="hidden" name="wait_id" value="{e(w['id'])}">
                      <button type="submit" class="btn-chip">Skip</button>
                    </form>
                  </div>
                </div>"""
            )
        wait_rows_html = f'<div class="section-head"><h2 class="section-title">Waiting list</h2></div><div class="group-card">{"".join(rows)}</div>'

    init_buy_href = f"/buy/confirm?amount={quote(amount)}&item={quote(item)}"

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/buy")}
    {notice_html}
    <div class="page-head">
      <h1>{e(ui['buy_title'])}</h1>
      <span class="pill">{e(format_inr(view.opening_allowed_paise))}/day fixed</span>
    </div>
    <div class="guide-line">{e(ui['buy_guide'])}</div>

    <form action="/buy" method="get">
      <div class="big-input-wrap">
        <span class="big-rupee">₹</span>
        <input id="buyAmt" class="big-input" name="amount" type="text" inputmode="decimal" value="{e(amount)}" placeholder="2,000" aria-label="Purchase amount" required>
        <span class="inr-tag">INR</span>
      </div>
      <div class="chip-row" style="justify-content:center;margin-bottom:14px;">
        <button type="button" class="btn-chip{' primary' if amount.replace(',', '').strip() == '500' else ''}" data-preset="500">₹500</button>
        <button type="button" class="btn-chip{' primary' if amount.replace(',', '').strip() == '1500' else ''}" data-preset="1500">₹1,500</button>
        <button type="button" class="btn-chip{' primary' if amount.replace(',', '').strip() == '2000' else ''}" data-preset="2000">₹2,000</button>
        <button type="button" class="btn-chip{' primary' if amount.replace(',', '').strip() == '5000' else ''}" data-preset="5000">₹5,000</button>
      </div>
      <input id="buyItem" name="item" type="text" value="{e(item)}" placeholder="Item name (optional)">
      <button type="submit" class="btn-primary" style="margin-top:12px;">{e(ui['compare_btn'])}</button>
    </form>

    <div id="buyLive" class="cmp-block" style="{hidden_style}">
      {warn_html}
      <div id="buySentence" style="font-family:var(--font-display);font-size:17px;font-weight:500;line-height:1.38;margin-bottom:8px;color:var(--tx);">{e(sentence)}</div>
      <div class="impact-grid">
        <div class="{today_cell_cls}" id="buyTodayCell">
          <div class="mono-label">Safe today after buy</div>
          <strong id="buyTodayAfter">{e(today_after_lbl)}</strong>
        </div>
        <div class="impact-cell">
          <div class="mono-label">Tomorrow after buy</div>
          <strong id="buyTmrwAfter">{e(tmrw_after_lbl)}</strong>
        </div>
        <div class="impact-cell">
          <div class="mono-label">Current tomorrow est.</div>
          <strong>{e(format_inr(view.tomorrow_preview_paise))}</strong>
        </div>
        <div class="impact-cell">
          <div class="mono-label">Share of daily pace</div>
          <strong id="buyDaysEq">{e(days_eq_lbl)}</strong>
        </div>
      </div>

      <div class="cmp-row">
        <div class="cmp-top"><span class="sub">Buy now ({days_now} days)</span><strong id="buyNowVal">{e(now_lbl)}</strong></div>
        <div class="cmp-track"><div class="cmp-bar" id="buyNowBar" style="width:{now_w}%"></div></div>
      </div>
      <div class="cmp-row">
        <div class="cmp-top"><span class="sub">Spread over {safe_split}d</span><strong id="buySplitVal">{e(split_lbl)}</strong></div>
        <div class="cmp-track"><div class="cmp-bar warn" id="buySplitBar" style="width:{split_w}%"></div></div>
      </div>
      <div class="cmp-row">
        <div class="cmp-top"><span class="sub">After inflow ({cycle_days} days)</span><strong id="buyAfterVal">{e(after_lbl)}</strong></div>
        <div class="cmp-track"><div class="cmp-bar pos" id="buyAfterBar" style="width:{after_w}%"></div></div>
      </div>

      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-top:16px;">
        <a id="actBuyLink" href="{init_buy_href}" class="{buy_btn_cls}" style="text-decoration:none;min-height:44px;font-size:15px;">Buy</a>
        <form action="/buy/wait" method="post" style="margin:0;">
          <input id="waitAmt" type="hidden" name="amount" value="{e(amount)}">
          <input id="waitItem" type="hidden" name="item_name" value="{e(item)}">
          <button type="submit" class="btn-secondary" style="min-height:44px;font-size:15px;width:100%;">Wait</button>
        </form>
        <form action="/buy/skip" method="post" style="margin:0;">
          <input id="skipAmt" type="hidden" name="amount" value="{e(amount)}">
          <input id="skipItem" type="hidden" name="item_name" value="{e(item)}">
          <button type="submit" class="btn-secondary" style="min-height:44px;font-size:15px;width:100%;">Skip</button>
        </form>
      </div>
    </div>

    <div class="section-head">
      <div class="section-title-wrap">
        <span class="section-index">01</span>
        <h2 class="section-title">Current baseline</h2>
      </div>
      <span class="sparkle-ico warm">{SPARKLE_SVG}</span>
    </div>
    <div class="feature-trio">
      <div class="mini-showcase-card c-indigo">
        <div class="mono-label">Left today</div>
        <strong>{e(format_inr(abs(view.remaining_today_paise)))}{' over' if view.is_over else ''}</strong>
      </div>
      <div class="mini-showcase-card c-orange">
        <div class="mono-label">Days left</div>
        <strong>{days_now}d</strong>
      </div>
      <div class="mini-showcase-card c-green">
        <div class="mono-label">Tomorrow est.</div>
        <strong>{e(format_inr(view.tomorrow_preview_paise))}</strong>
      </div>
    </div>
    <div class="group-card pad" style="margin-top:10px;display:flex;align-items:center;gap:12px;">
      <div style="flex:1;min-width:0;">
        <div style="font-size:13px;font-weight:600;color:var(--tx);">Deterministic arithmetic</div>
        <div class="micro" style="margin-top:2px;">Tests daily cost against pool, Set aside, and bills.</div>
      </div>
      <span class="pill ok" style="flex-shrink:0;">Exact paise</span>
    </div>
    {skipped_bar}
    {wait_rows_html}
    """
    return render_page(
        "Pocksy: Before you buy",
        body,
        active_tab="buy",
        page_class="buy",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=buy_js,
    )


@router.get("/buy/confirm", response_class=HTMLResponse)
async def buy_confirm_sheet(request: Request, amount: str = "", item: str = "", wait_id: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        last_acc_id = get_last_used_spending_account_id(conn, str(profile["id"]))
        accounts = conn.execute(
            """
            SELECT id, display_name, account_type
            FROM accounts
            WHERE profile_id = ?
              AND account_type IN ('spending', 'cash_pocket', 'upi_lite_pocket', 'credit_card')
              AND needs_classification = 0
            ORDER BY display_name ASC
            """,
            (profile["id"],),
        ).fetchall()

    amt_paise = parse_inr_to_paise(amount) or 0
    btn_amt = format_inr(amt_paise) if amt_paise > 0 else "₹0"
    acc_opts = "".join(
        f'<option value="{e(a["id"])}"{" selected" if str(a["id"]) == (last_acc_id or "") else ""}>{e(a["display_name"])}</option>'
        for a in accounts
    )
    confirm_js = """
    <script>
      (function() {
        const inp = document.getElementById('payAmt');
        const btn = document.getElementById('payBtn');
        if (!inp || !btn) return;
        inp.addEventListener('input', () => {
          const n = parseFloat((inp.value || '').replace(/,/g, ''));
          if (!n || n <= 0) { btn.textContent = 'I paid'; return; }
          btn.textContent = 'I paid ₹' + Math.round(n).toLocaleString('en-IN');
        });
      })();
    </script>"""
    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/buy")}
    <h1>Confirm purchase</h1>
    <div class="guide-line">Adjust the final price and account if needed. You can undo from Home.</div>
    <form action="/buy/pay" method="post" class="group-card pad">
      <input type="hidden" name="wait_id" value="{e(wait_id)}">
      <div class="field" style="margin-top:0;">
        <label for="payItem">Item</label>
        <input id="payItem" name="item_name" type="text" value="{e(item or 'Purchase')}" required>
      </div>
      <div class="field">
        <label for="payAmt">Final amount (₹)</label>
        <input id="payAmt" name="amount" type="text" inputmode="decimal" value="{e(amount)}" required>
      </div>
      <div class="field">
        <label for="payAcc">Paid from</label>
        <select id="payAcc" name="account_id">{acc_opts}</select>
      </div>
      <button id="payBtn" type="submit" class="btn-primary" style="margin-top:16px;">I paid {e(btn_amt)}</button>
    </form>
    <a href="/buy" class="btn-secondary" style="margin-top:10px;">Cancel</a>
    """
    return render_page(
        "Pocksy: Confirm purchase",
        body,
        active_tab="buy",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=confirm_js,
    )


@router.post("/buy/pay")
async def buy_pay(
    request: Request,
    item_name: str = Form(...),
    amount: str = Form(...),
    account_id: str = Form(default=""),
    wait_id: str = Form(default=""),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/buy?note=Enter+a+valid+amount", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        acc_id: str | None = None
        if account_id.strip():
            owned_acc = conn.execute(
                "SELECT id FROM accounts WHERE id = ? AND profile_id = ?",
                (account_id.strip(), profile["id"]),
            ).fetchone()
            if owned_acc is None:
                raise HTTPException(status_code=404, detail="Account not found")
            acc_id = str(owned_acc["id"])
        if wait_id.strip():
            cur = conn.execute(
                "UPDATE buy_decisions SET decision = 'bought' WHERE id = ? AND profile_id = ?",
                (wait_id.strip(), profile["id"]),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Waiting item not found")
        res = record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=amt_paise,
            direction="debit",
            payee=item_name.strip() or "Purchase",
            category="Shopping",
            account_id=acc_id,
            source="buy_check",
            explicit_kind="expense",
        )
        conn.commit()
    return RedirectResponse(
        url=f"/?msg=saved&undo_tx={res['tx_id']}&logged_amt={quote(format_inr(amt_paise))}",
        status_code=303,
    )


@router.post("/buy/wait")
async def buy_wait(request: Request, amount: str = Form(...), item_name: str = Form(default="")) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/buy?note=Enter+a+valid+amount", status_code=303)
    revisit = (date.today() + timedelta(days=2)).isoformat()
    label = (item_name.strip() or "Planned purchase")[:80]
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO buy_decisions(id, profile_id, item_name, amount_paise, decision, revisit_after_iso, created_at)
            VALUES (?, ?, ?, ?, 'wait', ?, ?)
            """,
            ("bd-" + uuid.uuid4().hex[:8], profile["id"], label, amt_paise, revisit, _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url=f"/buy?note={quote(f'Saved {label}. I will ask again in 2 days.')}", status_code=303)


@router.post("/buy/skip")
async def buy_skip(
    request: Request,
    amount: str = Form(...),
    item_name: str = Form(default=""),
    wait_id: str = Form(default=""),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/buy?note=Enter+a+valid+amount", status_code=303)
    label = (item_name.strip() or "Skipped purchase")[:80]
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        if wait_id.strip():
            cur = conn.execute(
                "UPDATE buy_decisions SET decision = 'skip', revisit_after_iso = NULL WHERE id = ? AND profile_id = ?",
                (wait_id.strip(), profile["id"]),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Waiting item not found")
        else:
            conn.execute(
                """
                INSERT INTO buy_decisions(id, profile_id, item_name, amount_paise, decision, revisit_after_iso, created_at)
                VALUES (?, ?, ?, ?, 'skip', NULL, ?)
                """,
                ("bd-" + uuid.uuid4().hex[:8], profile["id"], label, amt_paise, _now_iso()),
            )
        conn.commit()
    return RedirectResponse(url=f"/buy?note={quote(f'Skipped {format_inr(amt_paise)}. Recorded separately from Set aside.')}", status_code=303)
