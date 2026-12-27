"""Weekly Review: Balances, Bills & Goal, Insights (Pacing + Recurring + Leaks), Promise, Worth it?."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import (
    _now_iso,
    compute_derived_balances,
    get_active_display_lang,
    get_conn,
    get_money_accounted_for,
    get_or_lock_today_snapshot,
    get_week_start_iso,
    load_tx_facts,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.insights import (
    compute_category_totals,
    compute_pacing_series,
    compute_promise_progress,
    compute_worth_it_summary,
    detect_recurring_spends,
    income_pattern_label_and_note,
)
from app.i18n import get_ui_strings
from app.routes.common import friendly_age, friendly_date, get_session_profile, paise_to_input, topbar, user_avatar_link
from app.ui import ARCH_OVERLAY_SVG, SPARKLE_SVG, category_bar_class, e, render_mini_ring, render_pacing_svg, render_page, upi_row_avatar

router = APIRouter()


@router.get("/review", response_class=HTMLResponse)
async def review_page(request: Request, msg: str = "", tab: str = "balances") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        snap = get_or_lock_today_snapshot(conn, profile)
        accounted = get_money_accounted_for(conn, profile)
        accounts_all = conn.execute("SELECT * FROM accounts WHERE profile_id = ?", (profile["id"],)).fetchall()
        spending_accounts = conn.execute(
            "SELECT * FROM accounts WHERE profile_id = ? AND account_type IN ('spending','cash_pocket','upi_lite_pocket') ORDER BY display_name",
            (profile["id"],),
        ).fetchall()
        derived = compute_derived_balances(conn, profile)
        derived_by_acc = derived["derived_by_acc"]
        bills = conn.execute(
            "SELECT * FROM recurring_bills WHERE profile_id = ? ORDER BY is_paid ASC, due_date_iso ASC",
            (profile["id"],),
        ).fetchall()
        expenses = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? AND kind = 'expense' AND direction = 'debit' ORDER BY (worth_it IS NOT NULL) ASC, date_iso DESC, created_at DESC LIMIT 20",
            (profile["id"],),
        ).fetchall()
        active_promise = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1",
            (profile["id"],),
        ).fetchone()
        past_promises = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome != 'active' ORDER BY created_at DESC LIMIT 6",
            (profile["id"],),
        ).fetchall()
        sweeps = conn.execute(
            "SELECT * FROM goal_sweeps WHERE profile_id = ? ORDER BY for_date_iso DESC LIMIT 10",
            (profile["id"],),
        ).fetchall()
        facts = load_tx_facts(conn, str(profile["id"]))

    valid_tabs = {"balances", "bills", "insights", "promise", "worth"}
    active = tab if tab in valid_tabs else "balances"
    unrated = [t for t in expenses if t["worth_it"] is None]
    rated = [t for t in expenses if t["worth_it"] is not None]

    accounts_map = {str(a["id"]): str(a["display_name"]) for a in accounts_all}
    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""
    oldest = snap["oldest_balance_age_days"]
    oldest_txt = f"Oldest check {oldest} days ago" if oldest is not None else "No balance check yet"

    if accounted["status"] == "pending":
        acct_title = ui["pending_check"]
        acct_sub = oldest_txt
    else:
        gap = int(accounted["gap_paise"] or 0)
        gap_txt = "Exact match" if gap == 0 else f"{format_inr(abs(gap))} unlogged"
        acct_title = f"{accounted['percent']}% accounted for"
        acct_sub = f"{gap_txt}, {oldest_txt.lower()}"

    def _utab(key: str, label: str, badge_count: int = 0) -> str:
        cls = "utab active" if active == key else "utab"
        badge = f'<span class="tab-badge">{badge_count}</span>' if badge_count else ""
        return f'<button type="button" class="{cls}" data-tab="{key}">{e(label)}{badge}</button>'

    def _pane(key: str) -> str:
        return "pane active" if active == key else "pane"

    rail_labels = {"spending": "Bank", "upi_lite_pocket": "UPI Lite", "cash_pocket": "Cash"}
    acc_rows = "".join(
        f"""<div class="bal-row">
          <div style="min-width:0;">
            <div style="font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{e(a['display_name'])}</div>
            <div class="micro">{e(rail_labels.get(str(a['account_type']), 'Account'))} · {e(friendly_age(a['balance_checked_at'])) if not a['balance_checked_at'] else 'Checked ' + e(friendly_age(a['balance_checked_at']).lower())}</div>
          </div>
          <div class="bal-input-wrap">
            <span class="bal-prefix">₹</span>
            <input class="bal-input bal-live" name="bal_{e(a['id'])}" type="text" inputmode="decimal" value="{e(paise_to_input(int(derived_by_acc.get(str(a['id']), a['balance_paise']))))}" aria-label="{e(a['display_name'])} balance">
          </div>
        </div>"""
        for a in spending_accounts
    )

    target_paise = int(profile["set_aside_target_paise"] or 0) if "set_aside_target_paise" in profile.keys() else 0
    target_label = str(profile["set_aside_label"] or "") if "set_aside_label" in profile.keys() else ""
    target_date_str = str(profile["set_aside_target_date"] or "") if "set_aside_target_date" in profile.keys() else ""
    pct_goal = min(100, round((snap["set_aside_paise"] * 100) / target_paise)) if target_paise > 0 else 0
    mode_info = income_pattern_label_and_note(
        str(profile["income_pattern"]),
        set_aside_paise=snap["set_aside_paise"],
        opening_allowed_paise=snap["view"].opening_allowed_paise,
    )
    goal_summary = str(profile["resolution_goal_summary"] or profile["resolution_text"] or "").strip()

    bills_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <span style="{'text-decoration:line-through;color:var(--tx-3);' if int(b['is_paid']) else ''}"><strong>{e(b['name'])}</strong> <span class="micro" style="white-space:nowrap;">due {e(friendly_date(str(b['due_date_iso'])))}</span></span>
            <span class="num" style="font-weight:600;">{e(format_inr(int(b['amount_paise'])))}</span>
          </div>
          <div class="chip-row">
            <form class="inline" action="/review/bills/{e(b['id'])}/toggle" method="post">
              <button type="submit" class="btn-chip {'pos' if int(b['is_paid']) else 'primary'}">{'Paid' if int(b['is_paid']) else 'Mark paid'}</button>
            </form>
            <form class="inline" action="/review/bills/{e(b['id'])}/delete" method="post">
              <button type="submit" class="btn-chip">Remove</button>
            </form>
          </div>
        </div>"""
        for b in bills
    ) or '<div class="empty">No upcoming bills yet. Add rent, Wi-Fi, or recharge below to hold it out of today\'s allowance.</div>'

    default_bill_due = (date.today() + timedelta(days=5)).isoformat()
    sweeps_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <span><strong>{e(format_inr(int(sw['amount_paise'])))}</strong> <span class="micro">from {e(friendly_date(str(sw['for_date_iso'])))}</span></span>
            <form class="inline" action="/goal/sweep/{e(sw['id'])}/undo" method="post">
              <button type="submit" class="btn-chip">Undo</button>
            </form>
          </div>
        </div>"""
        for sw in sweeps
    ) or '<div class="micro" style="padding:6px 0;">No leftover sweeps recorded yet.</div>'

    goal_bar_html = (
        f"""<div class="cmp-row" style="margin-top:8px;">
          <div class="cmp-top"><span class="sub">{e(target_label or ui['set_aside'])}</span><strong>{e(format_inr(snap['set_aside_paise']))} of {e(format_inr(target_paise))}{f' by {friendly_date(target_date_str)}' if target_date_str else ''}</strong></div>
          <div class="cmp-track"><div class="cmp-bar pos" style="width:{pct_goal}%"></div></div>
        </div>"""
        if target_paise > 0
        else ""
    )

    worth_sum = compute_worth_it_summary(facts)
    cat_rows = compute_category_totals(facts)
    recurring = detect_recurring_spends(facts)
    cycle_days = max(1, int(profile["cycle_days"] or 30))
    try:
        next_d = date.fromisoformat(str(profile["next_inflow_date"]))
        cycle_start = (next_d - timedelta(days=cycle_days)).isoformat()
    except ValueError:
        cycle_start = (date.today() - timedelta(days=19)).isoformat()
    spent_cycle = sum(f.amount_paise for f in facts if f.kind == "expense" and f.direction == "debit" and f.date_iso >= cycle_start)
    pacing = compute_pacing_series(
        facts,
        cycle_start_iso=cycle_start,
        today_iso=today_iso(),
        next_inflow_iso=str(profile["next_inflow_date"]),
        pool_at_cycle_start_paise=max(0, snap["view"].pool_paise + spent_cycle),
    )

    cat_bars = "".join(
        f"""<div class="cmp-row">
          <div class="cmp-top"><span><strong>{e(c['category'])}</strong> <span class="micro">({c['count']})</span></span><strong>{e(format_inr(c['total_paise']))} <span class="micro">({c['share_pct']}%)</span></strong></div>
          <div class="cmp-track"><div class="cmp-bar {category_bar_class(str(c['category']))}" style="width:{max(4, c['share_pct'])}%"></div></div>
        </div>"""
        for c in cat_rows
    ) or '<div class="empty">No categorized expenses yet.</div>'

    rec_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <span><strong>{e(r['payee'])}</strong> <span class="pill">{e(r['cadence'])}</span></span>
            <span class="num" style="font-weight:600;">{e(format_inr(r['amount_paise']))}</span>
          </div>
          <div class="micro">Estimated {e(format_inr(r['monthly_est_paise']))}/mo · Next around <span style="white-space:nowrap;">{e(friendly_date(str(r['next_due_iso'])))}</span></div>
        </div>"""
        for r in recurring
    ) or '<div class="micro" style="padding:8px 0;">No recurring patterns detected yet. Requires two or more entries 5 to 36 days apart.</div>'

    leak_lines_html = ""
    if worth_sum["not_worth_count"] > 0:
        items_li = "".join(f'<div class="micro" style="margin-top:4px;">{e(line)}</div>' for line in worth_sum["leak_lines"])
        promise_cta = (
            f"""<form action="/promises/from-leak" method="post" style="margin-top:12px;">
              <input type="hidden" name="text" value="{e(worth_sum['suggested_promise'])}">
              <button type="submit" class="btn-chip primary wrap-pill">Use as next week’s promise: “{e(worth_sum['suggested_promise'])}”</button>
            </form>"""
            if worth_sum["suggested_promise"]
            else ""
        )
        leak_lines_html = f"""
        <div class="leak-card">
          <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
            <strong style="font-family:var(--font-display);font-size:19px;font-weight:500;color:var(--orange-900);">{e(format_inr(worth_sum['not_worth_total_paise']))} marked not worth it</strong>
            <span class="pill warn">{worth_sum['not_worth_count']} of {worth_sum['not_worth_count'] + worth_sum['worth_count']} marked no</span>
          </div>
          {items_li}
          {promise_cta}
        </div>"""

    check_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'
    cross_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>'

    def _worth_row(t: Any) -> str:
        w = t["worth_it"]
        yes_cls = "rate-btn yes-on" if w == "yes" else "rate-btn"
        no_cls = "rate-btn no-on" if w == "no" else "rate-btn"
        acct_name = accounts_map.get(str(t["account_id"] or ""), "")
        avatar = upi_row_avatar(str(t["payee"]), str(t["category"]), kind=str(t["kind"]), direction=str(t["direction"]), account_label=acct_name)
        return f"""
        <div class="ledger-row">
          <div class="ledger-left">
            {avatar}
            <div class="ledger-mid">
              <div class="ledger-title">{e(t['payee'])}</div>
              <div class="ledger-meta">{e(format_inr(int(t['amount_paise'])))}, {e(friendly_date(str(t['date_iso'])))}</div>
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-shrink:0;">
            <form class="inline" action="/transactions/{e(t['id'])}/worth" method="post">
              <input type="hidden" name="worth_it" value="yes">
              <button type="submit" class="{yes_cls}" aria-label="Worth it">{check_svg}</button>
            </form>
            <form class="inline" action="/transactions/{e(t['id'])}/worth" method="post">
              <input type="hidden" name="worth_it" value="no">
              <button type="submit" class="{no_cls}" aria-label="Not worth it">{cross_svg}</button>
            </form>
          </div>
        </div>"""

    worth_parts: list[str] = [leak_lines_html]
    if unrated:
        worth_parts.append(f'<div class="sub-group-label" style="padding-top:8px;"><span>To rate</span><span>{len(unrated)}</span></div>')
        worth_parts.extend(_worth_row(t) for t in unrated)
    if rated:
        worth_parts.append(f'<div class="sub-group-label"><span>Rated</span><span>{len(rated)}</span></div>')
        worth_parts.extend(_worth_row(t) for t in rated)
    worth_html = "".join(worth_parts) or '<div class="empty">No expenses to rate yet.</div>'

    if active_promise:
        p_progress = compute_promise_progress(str(active_promise["text"]), str(active_promise["week_start_iso"]), facts)
        promise_block = f"""
        <div class="twilight-card">
          <div class="hero-label"><span>{e(ui['this_week_promise'])}</span></div>
          <div style="font-family:var(--font-display);font-size:24px;font-weight:500;margin:2px 0 6px;line-height:1.22;color:var(--tx-inverse);">{e(active_promise['text'])}</div>
          <div style="font-size:12.5px;color:var(--tx-inverse-2);">{e(p_progress)}</div>
          <div class="outcome-bar">
            <form action="/promises/{e(active_promise['id'])}/outcome" method="post">
              <input type="hidden" name="outcome" value="kept">
              <button type="submit" class="outcome-btn kept" style="width:100%;">{e(ui['kept'])}</button>
            </form>
            <form action="/promises/{e(active_promise['id'])}/outcome" method="post">
              <input type="hidden" name="outcome" value="partial">
              <button type="submit" class="outcome-btn partial" style="width:100%;">{e(ui['partial'])}</button>
            </form>
            <form action="/promises/{e(active_promise['id'])}/outcome" method="post">
              <input type="hidden" name="outcome" value="missed">
              <button type="submit" class="outcome-btn" style="width:100%;">{e(ui['missed'])}</button>
            </form>
          </div>
        </div>"""
    else:
        promise_block = """
        <form action="/promises" method="post" class="group-card pad">
          <label for="promise_text">Next week's promise (one realistic habit)</label>
          <input id="promise_text" name="text" type="text" placeholder="Skip food orders after 10 PM" required>
          <button type="submit" class="btn-primary" style="margin-top:12px;">Set promise</button>
        </form>"""

    past_html = ""
    if past_promises:
        rows = "".join(
            f'<div class="hist-row"><div class="hist-left"><span class="hist-dot {e(p["outcome"])}"></span>'
            f'<span class="hist-txt">{e(p["text"])}</span></div>'
            f'<span class="micro" style="flex-shrink:0;">{e(str(p["outcome"]).capitalize())}</span></div>'
            for p in past_promises
        )
        past_html = f'<div class="section-head"><div class="section-title-wrap"><span class="section-index">01</span><h2 class="section-title">History</h2></div></div><div class="group-card">{rows}</div>'

    review_js = """
    <script>
    (function() {
      const inputs = document.querySelectorAll('.bal-live');
      const sumEl = document.getElementById('poolSumVal');
      function updateSum() {
        let total = 0;
        inputs.forEach(i => {
          const n = parseFloat((i.value || '0').replace(/,/g, ''));
          if (!isNaN(n) && n > 0) total += Math.round(n * 100);
        });
        const r = Math.floor(total / 100), rem = total % 100;
        if (sumEl) sumEl.textContent = '₹' + r.toLocaleString('en-IN') + (rem ? '.' + String(rem).padStart(2, '0') : '');
      }
      inputs.forEach(i => i.addEventListener('input', updateSum));
    })();
    </script>"""

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/review")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>{e(ui['review_title'])}</h1>
    </div>
    {notice}

    <div class="twilight-card compact" style="display:flex;align-items:center;gap:14px;">
      {render_mini_ring(accounted['percent'], size=44, on_dark=True)}
      <div style="min-width:0;flex:1;">
        <div class="mono-label" style="color:var(--tx-inverse-3);margin-bottom:2px;">Ledger reconciliation</div>
        <div style="font-family:var(--font-display);font-size:20px;font-weight:500;line-height:1.15;color:var(--tx-inverse);">{e(acct_title)}</div>
        <div style="font-size:12px;color:var(--tx-inverse-2);margin-top:2px;">{e(acct_sub)}</div>
      </div>
    </div>

    <div class="tabs-shell">
      <div class="underline-tabs" role="tablist">
        {_utab("balances", ui["tab_balances"])}
        {_utab("bills", ui["tab_bills"])}
        {_utab("insights", ui["tab_insights"])}
        {_utab("promise", ui["tab_promise"])}
        {_utab("worth", ui["tab_worth"], len(unrated))}
      </div>
    </div>

    <div id="pane-balances" class="{_pane('balances')}">
      <div class="guide-line" style="margin-top:0;">{e(ui['balances_guide'])}</div>
      <form action="/review/balances" method="post">
        <div class="group-card">{acc_rows}</div>
        <div class="pool-sum">
          <span>Pooled total</span>
          <strong id="poolSumVal">{e(format_inr(snap['spending_balance_paise']))}</strong>
        </div>
        <button type="submit" class="btn-primary" style="margin-top:10px;">Save balances</button>
      </form>
      <div style="text-align:center;margin-top:14px;">
        <a class="link-subtle" href="/capture?tab=csv">Import CSV or PDF statement</a>
      </div>
    </div>

    <div id="pane-bills" class="{_pane('bills')}">
      <div class="goal-anchor" style="margin-top:0;flex-direction:column;align-items:stretch;gap:8px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
          <span style="display:inline-flex;align-items:center;gap:6px;min-width:0;"><span class="sparkle-ico">{SPARKLE_SVG}</span><strong>{e(goal_summary)}</strong></span>
          <span class="pill" style="flex-shrink:0;">{e(mode_info['label'])}</span>
        </div>
        <div class="micro">{e(mode_info['note'])}</div>
      </div>
      <div class="group-card pad">
        {goal_bar_html}
        <form action="/review/goal" method="post" style="margin-top:{'12px' if goal_bar_html else '0'};">
          <div class="grid-2">
            <div>
              <label for="goal_label">Set aside label</label>
              <input id="goal_label" name="set_aside_label" type="text" value="{e(target_label)}" placeholder="2-month cushion">
            </div>
            <div>
              <label for="goal_target">Target (₹)</label>
              <input id="goal_target" name="set_aside_target" type="text" inputmode="decimal" value="{e(paise_to_input(target_paise) if target_paise else '')}" placeholder="20000">
            </div>
          </div>
          <div class="grid-2" style="margin-top:8px;">
            <div>
              <label for="goal_date">Target date</label>
              <input id="goal_date" name="set_aside_target_date" type="date" value="{e(target_date_str)}">
            </div>
            <div style="display:flex;align-items:flex-end;">
              <button type="submit" class="btn-secondary" style="min-height:44px;width:100%;">Save target</button>
            </div>
          </div>
        </form>
      </div>

      <div class="section-head"><div class="section-title-wrap"><span class="section-index">01</span><h2 class="section-title">Goal sweeps</h2></div></div>
      <div class="group-card">{sweeps_html}</div>

      <div class="section-head"><div class="section-title-wrap"><span class="section-index">02</span><h2 class="section-title">{e(ui['bills_reserved'])}</h2></div><span class="pill pink">{e(format_inr(snap['committed_bills_paise']))} unpaid</span></div>
      <div class="group-card">{bills_html}</div>
      <form action="/review/bills" method="post" class="group-card pad" style="margin-top:10px;">
        <div class="grid-2">
          <input name="name" type="text" placeholder="Rent, Wi-Fi, or mess" required>
          <input name="amount" type="text" inputmode="decimal" placeholder="₹ amount" required>
        </div>
        <div class="grid-2" style="margin-top:8px;">
          <input name="due_date_iso" type="date" value="{e(default_bill_due)}" required>
          <button type="submit" class="btn-primary" style="min-height:44px;">Add bill</button>
        </div>
      </form>
    </div>

    <div id="pane-insights" class="{_pane('insights')}">
      <div class="section-head" style="margin-top:0;"><div class="section-title-wrap"><span class="section-index">01</span><h2 class="section-title">{e(ui['pacing_title'])}</h2></div><span class="pill ok">{e(pacing['status'])}</span></div>
      <div class="pacing-card">
        {render_pacing_svg(pacing)}
        <div class="pacing-legend">
          <span><span class="legend-dot" style="background:#393cc1;"></span>Actual spend</span>
          <span><span class="legend-dot" style="border-top:2px dashed #9ca3af;background:transparent;height:0;"></span>Even pace</span>
          <span>Weekday <strong>{e(format_inr(int(pacing.get('weekday_paise') or 0)))}</strong></span>
          <span>Weekend <strong>{e(format_inr(int(pacing.get('weekend_paise') or 0)))}</strong></span>
        </div>
      </div>

      <div class="section-head"><div class="section-title-wrap"><span class="section-index">02</span><h2 class="section-title">By category</h2></div></div>
      <div class="group-card pad">{cat_bars}</div>

      <div class="section-head"><div class="section-title-wrap"><span class="section-index">03</span><h2 class="section-title">{e(ui['recurring_title'])}</h2></div></div>
      <div class="group-card">{rec_html}</div>
    </div>

    <div id="pane-promise" class="{_pane('promise')}">
      {promise_block}
      {past_html}
    </div>

    <div id="pane-worth" class="{_pane('worth')}">
      {f'<div class="group-card" style="padding:0 14px;">{worth_html}</div>' if not leak_lines_html else f'{leak_lines_html}<div class="group-card" style="padding:0 14px;">{"".join(worth_parts[1:])}</div>'}
    </div>
    """
    return render_page(
        "Pocksy: Weekly review",
        body,
        active_tab="review",
        page_class="review",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=review_js,
    )


@router.post("/review/balances")
async def save_review_balances(request: Request) -> RedirectResponse:
    form = await request.form()
    check_ts = _now_iso()
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        # Compute expected balance BEFORE overwriting checkpoints so the gap is preserved.
        derived = compute_derived_balances(conn, profile)
        expected_total = int(derived["spending_balance_paise"])
        checked_base_total = int(derived["checked_spending_balance_paise"])

        submitted: list[tuple[str, int]] = []
        typed_total = 0
        for key, val in form.items():
            if not key.startswith("bal_"):
                continue
            acc_id = key[4:]
            paise = parse_inr_to_paise(str(val))
            if paise is None:
                continue
            submitted.append((acc_id, paise))
            typed_total += paise

        gap_paise = typed_total - expected_total
        tracked_delta = expected_total - checked_base_total
        actual_delta = typed_total - checked_base_total

        for acc_id, paise in submitted:
            conn.execute(
                "UPDATE accounts SET balance_paise = ?, balance_checked_at = ? WHERE id = ? AND profile_id = ?",
                (paise, check_ts, acc_id, profile["id"]),
            )
        baseline = profile["opening_baseline_balance_paise"]
        if baseline is None:
            conn.execute(
                """
                UPDATE profiles
                SET opening_baseline_balance_paise = ?,
                    last_balance_checked_at = ?,
                    last_check_gap_paise = ?,
                    last_check_tracked_delta_paise = ?,
                    last_check_actual_delta_paise = ?
                WHERE id = ?
                """,
                (checked_base_total, check_ts, gap_paise, tracked_delta, actual_delta, profile["id"]),
            )
        else:
            conn.execute(
                """
                UPDATE profiles
                SET last_balance_checked_at = ?,
                    last_check_gap_paise = ?,
                    last_check_tracked_delta_paise = ?,
                    last_check_actual_delta_paise = ?
                WHERE id = ?
                """,
                (check_ts, gap_paise, tracked_delta, actual_delta, profile["id"]),
            )
        conn.commit()
    return RedirectResponse(url="/review?tab=balances&msg=Balances+saved", status_code=303)


@router.post("/review/bills")
async def add_bill(request: Request, name: str = Form(...), amount: str = Form(...), due_date_iso: str = Form(...)) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/review?tab=bills&msg=Invalid+bill+amount", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO recurring_bills(id, profile_id, name, amount_paise, due_date_iso, is_paid, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            ("bill-" + uuid.uuid4().hex[:8], profile["id"], name.strip()[:80], amt_paise, due_date_iso, _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url="/review?tab=bills&msg=Bill+added", status_code=303)


@router.post("/review/bills/{bill_id}/toggle")
async def toggle_bill(request: Request, bill_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE recurring_bills SET is_paid = CASE WHEN is_paid = 1 THEN 0 ELSE 1 END WHERE id = ? AND profile_id = ?",
            (bill_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Bill not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=bills", status_code=303)


@router.post("/review/bills/{bill_id}/delete")
async def delete_bill(request: Request, bill_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute("DELETE FROM recurring_bills WHERE id = ? AND profile_id = ?", (bill_id, profile["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Bill not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=bills&msg=Bill+removed", status_code=303)


@router.post("/review/goal")
async def save_goal(
    request: Request,
    set_aside_label: str = Form(default=""),
    set_aside_target: str = Form(default="0"),
    set_aside_target_date: str = Form(default=""),
) -> RedirectResponse:
    target_paise = parse_inr_to_paise(set_aside_target) or 0
    date_val = set_aside_target_date.strip() or None
    if date_val:
        try:
            date.fromisoformat(date_val)
        except ValueError:
            date_val = None
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            "UPDATE profiles SET set_aside_label = ?, set_aside_target_paise = ?, set_aside_target_date = ? WHERE id = ?",
            (set_aside_label.strip()[:60], target_paise, date_val, profile["id"]),
        )
        conn.commit()
    return RedirectResponse(url="/review?tab=bills&msg=Goal+updated", status_code=303)


@router.post("/transactions/{tx_id}/worth")
async def tag_worth_it(request: Request, tx_id: str, worth_it: str = Form(...)) -> RedirectResponse:
    if worth_it not in {"yes", "no"}:
        raise HTTPException(status_code=400, detail="Invalid value")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE transactions SET worth_it = ? WHERE id = ? AND profile_id = ?",
            (worth_it, tx_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=worth", status_code=303)


@router.post("/promises")
async def create_promise(request: Request, text: str = Form(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at)
            VALUES (?, ?, ?, ?, 'active', ?)
            """,
            ("p-" + uuid.uuid4().hex[:8], profile["id"], get_week_start_iso(), text.strip()[:160], _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url="/review?tab=promise&msg=Promise+saved", status_code=303)


@router.post("/promises/from-leak")
async def create_promise_from_leak(request: Request, text: str = Form(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        # Archive previous active promise cleanly if any
        conn.execute("UPDATE promises SET outcome = 'partial' WHERE profile_id = ? AND outcome = 'active'", (profile["id"],))
        conn.execute(
            """
            INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at)
            VALUES (?, ?, ?, ?, 'active', ?)
            """,
            ("p-" + uuid.uuid4().hex[:8], profile["id"], get_week_start_iso(), text.strip()[:160], _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url="/review?tab=promise&msg=Promise+updated+from+leak+summary", status_code=303)


@router.post("/promises/{promise_id}/outcome")
async def update_promise_outcome(request: Request, promise_id: str, outcome: str = Form(...)) -> RedirectResponse:
    if outcome not in {"kept", "partial", "missed"}:
        raise HTTPException(status_code=400, detail="Invalid outcome")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE promises SET outcome = ? WHERE id = ? AND profile_id = ?",
            (outcome, promise_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Promise not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=promise&msg=Promise+updated", status_code=303)
