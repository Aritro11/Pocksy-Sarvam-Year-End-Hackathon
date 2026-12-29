"""Weekly Review: Balances, Bills & Goal, Insights (Pacing + Recurring + Leaks), Promise, Worth it?."""

from __future__ import annotations

import json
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
    get_monthly_savings_summary,
    get_or_lock_today_snapshot,
    get_week_start_iso,
    load_tx_facts,
    recalculate_today_snapshot,
    record_transaction,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import compute_suggested_cap_paise, normalize_saving_style
from app.domain.insights import (
    analyze_spending_patterns,
    compute_category_totals,
    compute_pacing_series,
    compute_promise_progress,
    compute_rolling_consistency,
    compute_worth_it_summary,
    detect_recurring_spends,
    evaluate_structured_promise,
    income_pattern_label_and_note,
)
from app.i18n import get_ui_strings
from app.routes.common import friendly_age, friendly_date, get_session_profile, paise_to_input, topbar, user_avatar_link
from app.routes.home import _count_open_reviews, _render_grouped_reviews
from app.ui import ARCH_OVERLAY_SVG, SPARKLE_SVG, category_bar_class, e, render_mini_ring, render_pacing_svg, render_page, upi_row_avatar

router = APIRouter()


@router.get("/review", response_class=HTMLResponse)
async def review_page(request: Request, msg: str = "", tab: str = "balances") -> HTMLResponse:
    if tab == "bills":
        return RedirectResponse(url="/plan?tab=goals", status_code=303)
    if tab == "promise":
        return RedirectResponse(url="/plan?tab=promises", status_code=303)
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        snap = get_or_lock_today_snapshot(conn, profile)
        accounted = get_money_accounted_for(conn, profile)
        monthly_savings = get_monthly_savings_summary(conn, profile)
        accounts_all = conn.execute("SELECT * FROM accounts WHERE profile_id = ?", (profile["id"],)).fetchall()
        review_txs = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? AND needs_review_reason IS NOT NULL ORDER BY date_iso DESC, created_at DESC",
            (profile["id"],),
        ).fetchall()
        recent_lookup_rows = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? ORDER BY date_iso DESC, created_at DESC LIMIT 60",
            (profile["id"],),
        ).fetchall()
        tx_lookup = {str(t["id"]): t for t in recent_lookup_rows}
        open_review_count = _count_open_reviews(accounts_all, review_txs)
        reviews_section_html = _render_grouped_reviews(accounts_all, review_txs, ui, tx_lookup)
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
        snap_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT date_iso, opening_allowed_paise FROM daily_snapshots WHERE profile_id = ? ORDER BY date_iso DESC LIMIT 14",
                (profile["id"],),
            ).fetchall()
        ]
        facts = load_tx_facts(conn, str(profile["id"]))

    valid_tabs = {"balances", "insights", "worth"}
    active = tab if tab in valid_tabs else "balances"
    unrated = [
        t for t in expenses
        if (t["worth_it_rating"] if "worth_it_rating" in t.keys() else None) is None and t["worth_it"] is None
    ]
    rated = [t for t in expenses if t not in unrated]

    accounts_map = {str(a["id"]): str(a["display_name"]) for a in accounts_all}
    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""
    if msg.startswith("Imported ") and "new" in msg:
        notice = (
            f'<div class="toast" style="justify-content:space-between;gap:10px;flex-wrap:wrap;">'
            f'<span>{e(msg)}</span>'
            f'<a href="/ask?q=Review+my+recent+imported+transactions+and+tell+me+what+changed" class="btn-chip primary" style="text-decoration:none;flex-shrink:0;">Ask Pip</a>'
            f'</div>'
        )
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
        is_active = active == key
        cls = "utab active" if is_active else "utab"
        badge = f'<span class="tab-badge">{badge_count}</span>' if badge_count else ""
        return f'<button type="button" role="tab" aria-selected="{"true" if is_active else "false"}" class="{cls}" data-tab="{key}">{e(label)}{badge}</button>'

    def _pane(key: str) -> str:
        return "pane active" if active == key else "pane"

    rail_labels = {"spending": "Bank", "upi_lite_pocket": "UPI Lite", "cash_pocket": "Cash"}
    unassigned_delta = int(derived.get("unassigned_delta_paise") or 0)
    unassigned_row_html = (
        f"""<div class="bal-row">
          <div style="min-width:0;">
            <div style="font-size:13.5px;font-weight:600;color:var(--tx-2);">Unassigned entries</div>
            <div class="micro">Logged without an account</div>
          </div>
          <div class="num" style="font-size:14px;font-weight:600;color:var(--tx-2);flex-shrink:0;">{'+' if unassigned_delta > 0 else '−'}{e(format_inr(abs(unassigned_delta)))}</div>
        </div>"""
        if unassigned_delta != 0
        else ""
    )

    bal_rem_days = int(profile["balance_check_interval_days"] if "balance_check_interval_days" in profile.keys() and profile["balance_check_interval_days"] else 30)
    if bal_rem_days not in {7, 15, 30, 90}:
        bal_rem_days = 30

    def _acct_age_meta(acc: Any) -> str:
        rail = rail_labels.get(str(acc["account_type"]), "Account")
        raw_ts = acc["balance_checked_at"]
        if not raw_ts:
            return f"{e(rail)} · {e(friendly_age(raw_ts))}"
        age_txt = "Checked " + friendly_age(raw_ts).lower()
        overdue = False
        try:
            ts_d = date.fromisoformat(str(raw_ts)[:10])
            if (date.today() - ts_d).days >= bal_rem_days:
                overdue = True
        except ValueError:
            pass
        if overdue:
            return f'{e(rail)} · <span style="color:var(--warn);font-weight:600;">{e(age_txt)} · Overdue</span>'
        return f"{e(rail)} · {e(age_txt)}"

    chev_sm = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>'
    acc_rows = "".join(
        f"""<div class="bal-row bal-row-with-import">
          <div style="min-width:0;flex:1;">
            <div style="font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{e(a['display_name'])}</div>
            <div class="micro">{_acct_age_meta(a)}</div>
            <a href="/review/balances/{e(a['id'])}/import" class="bal-import-link">Import statement {chev_sm}</a>
          </div>
          <div class="bal-input-wrap">
            <span class="bal-prefix">₹</span>
            <input class="bal-input bal-live" name="bal_{e(a['id'])}" type="text" inputmode="decimal" value="{e(paise_to_input(int(derived_by_acc.get(str(a['id']), a['balance_paise']))))}" aria-label="{e(a['display_name'])} balance">
          </div>
        </div>"""
        for a in spending_accounts
    ) + unassigned_row_html

    target_paise = int(profile["set_aside_target_paise"] or 0) if "set_aside_target_paise" in profile.keys() else 0
    target_label = str(profile["set_aside_label"] or "") if "set_aside_label" in profile.keys() else ""
    target_date_str = str(profile["set_aside_target_date"] or "") if "set_aside_target_date" in profile.keys() else ""
    pct_goal = min(100, round((snap["set_aside_paise"] * 100) / target_paise)) if target_paise > 0 else 0
    mode_info = income_pattern_label_and_note(
        str(profile["income_pattern"]),
        set_aside_paise=snap["set_aside_paise"],
        opening_allowed_paise=snap["view"].opening_allowed_paise,
        cashflow_shape=str(snap["cashflow_shape"]),
        saving_style=str(snap["saving_style"]),
        target_runway_days=int(snap["target_runway_days"]),
        cycle_cap_paise=int(snap["cycle_cap_paise"]),
        floor_amount_paise=int(snap["floor_amount_paise"]),
    )
    goal_summary = str(profile["resolution_goal_summary"] or profile["resolution_text"] or "").strip()

    bills_html = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <span style="{'text-decoration:line-through;color:var(--tx-3);' if int(b['is_paid']) else ''}"><strong>{e(b['name'])}</strong> <span class="micro" style="white-space:nowrap;">due {e(friendly_date(str(b['due_date_iso'])))}</span></span>
            <span class="num" style="font-weight:600;">{e(format_inr(int(b['amount_paise'])))}</span>
          </div>
          <div class="chip-row">
            {f'<form class="inline" action="/review/bills/{e(b["id"])}/pay" method="post"><button type="submit" class="btn-chip primary">Pay &amp; mark paid</button></form>' if not int(b['is_paid']) else ''}
            <form class="inline" action="/review/bills/{e(b['id'])}/toggle" method="post">
              <button type="submit" class="btn-chip {'pos' if int(b['is_paid']) else ''}">{'Paid' if int(b['is_paid']) else 'Mark paid'}</button>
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

    goal_plan = snap["goals_plan"]
    unalloc_aside = int(goal_plan["unallocated_set_aside_paise"])
    goal_items_html = []
    for g in goal_plan["goals"]:
        gid = str(g["id"])
        g_status = str(g["status"])
        if g_status in {"bought", "skipped"}:
            continue
        prio_cls = "warn" if g["priority"] == "must" else ("ok" if g["priority"] == "want" else "")
        kind_lbl = "Planned buy" if g["kind"] == "planned_buy" else "Savings goal"
        req_txt = (
            f" · Need {format_inr(int(g['required_per_day_paise']))}/d"
            if g.get("required_per_day_paise") and g_status == "active"
            else ""
        )
        due_txt = f" · by {friendly_date(str(g['target_date_iso']))}" if g.get("target_date_iso") else ""
        can_fund = min(unalloc_aside, max(0, int(g["remaining_paise"])))
        fund_btn = (
            f'<form class="inline" action="/review/goals/{e(gid)}/fund" method="post">'
            f'<input type="hidden" name="amount_paise" value="{can_fund}">'
            f'<button type="submit" class="btn-chip primary">Fund {e(format_inr(can_fund))}</button></form>'
            if can_fund > 0 and g_status == "active"
            else ""
        )
        buy_btn = (
            f'<form class="inline" action="/review/goals/{e(gid)}/buy" method="post">'
            f'<button type="submit" class="btn-chip primary">Mark bought</button></form>'
            if g["kind"] == "planned_buy" and g_status in {"active", "funded"}
            else ""
        )
        toggle_act = "resume" if g_status == "paused" else "pause"
        toggle_lbl = "Resume" if g_status == "paused" else "Pause"
        goal_items_html.append(
            f"""<div class="open-row">
              <div class="open-row-top">
                <span><strong>{e(g['name'])}</strong> <span class="pill {prio_cls}">{e(str(g['priority']).capitalize())}</span></span>
                <span class="num" style="font-weight:600;">{e(format_inr(int(g['saved_paise'])))} / {e(format_inr(int(g['target_paise'])))}</span>
              </div>
              <div class="micro">{e(kind_lbl)}{e(due_txt)}{e(req_txt)}{' · Paused' if g_status == 'paused' else ''}</div>
              <div class="cmp-track" style="margin:6px 0;height:6px;"><div class="cmp-bar pos" style="width:{int(g['percent'])}%"></div></div>
              <div class="chip-row">
                {fund_btn}
                {buy_btn}
                <form class="inline" action="/review/goals/{e(gid)}/status" method="post">
                  <input type="hidden" name="action" value="{toggle_act}">
                  <button type="submit" class="btn-chip">{toggle_lbl}</button>
                </form>
                <form class="inline" action="/review/goals/{e(gid)}/status" method="post" onsubmit="return confirm('Skip this goal and return its saved money to unallocated Set aside?');">
                  <input type="hidden" name="action" value="skip">
                  <button type="submit" class="btn-chip">Skip</button>
                </form>
              </div>
            </div>"""
        )

    shortfall_note = (
        f'<div class="warn-callout" style="margin-bottom:8px;">Goals need {e(format_inr(int(goal_plan["total_required_per_day_paise"])))}/day vs {e(format_inr(int(snap["view"].opening_allowed_paise)))}/day available. Focus on Must goals or push a date back.</div>'
        if int(goal_plan["shortfall_per_day_paise"]) > 0
        else ""
    )
    unlock_form = (
        f"""<form action="/review/set-aside/unlock" method="post" class="open-row" onsubmit="return confirm('Unlocking moves money back to spending cash and slows your goals. Continue?');">
          <div class="open-row-top" style="flex-wrap:wrap;gap:8px;">
            <span class="micro" style="white-space:nowrap;">Free Set aside: <strong>{e(format_inr(unalloc_aside))}</strong></span>
            <div style="display:flex;gap:6px;align-items:center;">
              <input name="amount" type="text" inputmode="decimal" placeholder="₹" aria-label="Amount to unlock" style="width:90px;height:32px;" required>
              <button type="submit" class="btn-chip">Unlock</button>
            </div>
          </div>
        </form>"""
        if unalloc_aside > 0
        else ""
    )
    goals_manager_html = f"""
      <div class="section-head" style="margin-top:0;"><h2 class="section-title">Goals &amp; Planned buys</h2><span class="micro">{e(format_inr(unalloc_aside))} free</span></div>
      {shortfall_note}
      <div class="flat-list">{''.join(goal_items_html) or '<div class="micro" style="padding:8px 0;">Add a savings goal or planned buy below.</div>'}{unlock_form}</div>
      <form action="/review/goals" method="post" class="clean-subform" style="margin-top:12px;">
        <div class="field-label" style="margin-bottom:8px;">Add goal or planned buy</div>
        <div class="grid-2">
          <div>
            <label for="g_name">Name</label>
            <input id="g_name" name="name" type="text" placeholder="Laptop fund" autocomplete="off" required>
          </div>
          <div>
            <label for="g_target">Target (₹)</label>
            <input id="g_target" name="target" type="text" inputmode="decimal" placeholder="5,000" autocomplete="off" required>
          </div>
        </div>
        <div class="grid-2 field">
          <div>
            <label for="g_kind">Type</label>
            <select id="g_kind" name="kind">
              <option value="save_goal">Savings goal</option>
              <option value="planned_buy">Planned buy</option>
            </select>
          </div>
          <div>
            <label for="g_prio">Priority</label>
            <select id="g_prio" name="priority">
              <option value="must">Must</option>
              <option value="want" selected>Want</option>
              <option value="someday">Someday</option>
            </select>
          </div>
        </div>
        <div class="field">
          <label for="g_date">Target date (optional)</label>
          <input id="g_date" name="target_date_iso" type="date">
        </div>
        <button type="submit" class="btn-secondary" style="margin-top:12px;">Add goal</button>
      </form>"""

    sw_m = int(monthly_savings["swept_month_paise"])
    sw_cnt = int(monthly_savings["swept_count"])
    lk_m = int(monthly_savings["locked_month_paise"])
    tot_m = int(monthly_savings["total_saved_month_paise"])
    sw_word = "sweep" if sw_cnt == 1 else "sweeps"
    av_m = int(monthly_savings["skipped_month_paise"])
    gp = snap["goal_pacing"]
    pace_note = ""
    if gp["status"] == "active" and gp["required_per_day_paise"]:
        pace_note = f' · Need {format_inr(int(gp["required_per_day_paise"]))}/day ({format_inr(int(gp["required_per_week_paise"]))}/wk)'
    elif gp["status"] == "achieved":
        pace_note = " · Goal reached"
    elif gp["status"] == "overdue":
        pace_note = f' · Target date passed ({format_inr(int(gp["remaining_paise"]))} remaining)'
    goal_saved_html = f"""
      <div class="group-card pad" style="margin-bottom:10px;">
        <div class="mono-label">Saved in {e(monthly_savings['month_label'])}</div>
        <div style="display:flex;justify-content:space-between;align-items:baseline;gap:10px;margin-top:4px;">
          <strong style="font-family:var(--font-display);font-size:24px;font-weight:500;color:var(--tx);">{e(format_inr(tot_m))}</strong>
          <span class="micro">{e(format_inr(lk_m))} locked · {sw_cnt} leftover {sw_word} ({e(format_inr(sw_m))})</span>
        </div>
        <div class="micro" style="margin-top:4px;">Total Set aside: <strong>{e(format_inr(snap['set_aside_paise']))}</strong>{e(pace_note)}{f' · Avoided in Buy?: {e(format_inr(av_m))} (separate)' if av_m > 0 else ''}</div>
      </div>"""

    cur_style = str(snap["saving_style"])
    suggested_cap = compute_suggested_cap_paise(
        bills_paise=int(snap["committed_bills_paise"]),
        estimated_discretionary_paise=int(snap["cycle_spent_paise"]),
        buffer_pct=int(snap["cycle_cap_buffer_pct"]),
    )
    budget_style_html = f"""
      <form action="/review/budget-style" method="post" class="group-card pad" style="margin-top:8px;">
        <div class="field" style="margin-top:0;">
          <label for="rv_style">Saving method</label>
          <select id="rv_style" name="saving_style">
            <option value="save_first"{" selected" if cur_style == "save_first" else ""}>Save first</option>
            <option value="spend_cap"{" selected" if cur_style == "spend_cap" else ""}>Spending limit (incl. bills)</option>
          </select>
        </div>
        <div class="grid-2 field">
          <div>
            <label for="rv_cap">Spending limit (₹, incl. bills)</label>
            <input id="rv_cap" name="cycle_cap" type="text" inputmode="decimal" value="{e(paise_to_input(int(snap['cycle_cap_paise'])) if int(snap['cycle_cap_paise']) else '')}" placeholder="{e(paise_to_input(suggested_cap))}">
          </div>
          <div>
            <label for="rv_buf">Extra cushion %</label>
            <input id="rv_buf" name="cycle_cap_buffer_pct" type="number" min="0" max="50" value="{int(snap['cycle_cap_buffer_pct'])}">
          </div>
        </div>
        <div class="grid-2 field">
          <div>
            <label for="rv_sft">Save each cycle (₹)</label>
            <input id="rv_sft" name="save_first_target" type="text" inputmode="decimal" value="{e(paise_to_input(int(snap['save_first_target_paise'])) if int(snap['save_first_target_paise']) else '')}" placeholder="2000">
          </div>
          <div>
            <label for="rv_sfp">Or % of income</label>
            <input id="rv_sfp" name="save_first_pct" type="number" min="0" max="90" value="{int(snap['save_first_pct'])}">
          </div>
        </div>
        <button type="submit" class="btn-secondary" style="margin-top:10px;min-height:44px;">Save method</button>
      </form>"""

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
    patterns_30 = analyze_spending_patterns(facts, days=30, today_date_iso=today_iso())
    pattern_highlights = list(patterns_30.get("highlights") or [])
    if pattern_highlights:
        ph_items = "".join(f'<div class="open-row" style="padding:10px 0;"><div style="font-size:13px;color:var(--tx);line-height:1.4;">{e(h)}</div></div>' for h in pattern_highlights)
        pattern_card_html = f"""
      <div class="section-head" style="margin-top:0;">
        <h2 class="section-title">Patterns (30 days)</h2>
        <a href="/ask?q=Explain+my+spending+patterns+and+suggest+one+change" class="link-subtle">Ask Pip</a>
      </div>
      <div class="group-card" style="padding:2px 14px;margin-bottom:14px;">{ph_items}</div>"""
    else:
        pattern_card_html = ""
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
    ) or '<div class="micro" style="padding:8px 0;">Shows after 2+ repeat spends.</div>'

    leak_lines_html = ""
    if worth_sum["not_worth_count"] > 0:
        items_li = "".join(f'<div class="micro" style="margin-top:4px;">{e(line)}</div>' for line in worth_sum["leak_lines"])
        promise_cta = (
            f"""<form action="/promises/from-leak" method="post" style="margin-top:10px;">
              <input type="hidden" name="text" value="{e(worth_sum['suggested_promise'])}">
              <div class="micro" style="margin-bottom:6px;color:var(--tx-2);">Suggested promise: <strong>“{e(worth_sum['suggested_promise'])}”</strong></div>
              <button type="submit" class="btn-chip primary">Set as next week’s promise</button>
            </form>"""
            if worth_sum["suggested_promise"]
            else ""
        )
        leak_lines_html = f"""
        <div class="leak-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong style="font-family:var(--font-display);font-size:19px;font-weight:500;line-height:1.25;color:var(--orange-900);">{e(format_inr(worth_sum['not_worth_total_paise']))} rated low</strong>
            <span class="pill warn" style="white-space:nowrap;">{worth_sum['not_worth_count']} of {worth_sum['not_worth_count'] + worth_sum['worth_count']} low</span>
          </div>
          {items_li}
          {promise_cta}
        </div>"""

    check_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'
    cross_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>'

    star_svg = '<svg width="17" height="17" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2.5l2.9 5.9 6.5.9-4.7 4.6 1.1 6.5L12 17.3l-5.8 3.1 1.1-6.5-4.7-4.6 6.5-.9L12 2.5z"/></svg>'

    def _worth_row(t: Any, *, is_rated: bool = False) -> str:
        raw_r = t["worth_it_rating"] if "worth_it_rating" in t.keys() else None
        if raw_r is None:
            rating = 5 if t["worth_it"] == "yes" else (1 if t["worth_it"] == "no" else 0)
        else:
            rating = int(raw_r)
        note_val = str(t["worth_it_note"] or "") if "worth_it_note" in t.keys() else ""
        acct_name = accounts_map.get(str(t["account_id"] or ""), "")
        avatar = upi_row_avatar(str(t["payee"]), str(t["category"]), kind=str(t["kind"]), direction=str(t["direction"]), account_label=acct_name)
        stars_html = "".join(
            f'<form class="inline" action="/transactions/{e(t["id"])}/worth" method="post">'
            f'<input type="hidden" name="rating" value="{n}">'
            f'<button type="submit" class="star-btn{" on" if n <= rating else ""}" aria-label="Rate {n} out of 5">{star_svg}</button>'
            f'</form>'
            for n in range(1, 6)
        )
        if not is_rated:
            return f"""
            <div class="worth-item worth-item-stack">
              <a href="/transactions/{e(t['id'])}/edit" class="worth-head-link">
                {avatar}
                <div class="worth-head-mid">
                  <div class="worth-title">{e(t['payee'])}</div>
                  <div class="ledger-meta">{e(format_inr(int(t['amount_paise'])))}, {e(friendly_date(str(t['date_iso'])))}</div>
                </div>
              </a>
              <div class="star-row worth-stars-indent" role="group" aria-label="Satisfaction rating">{stars_html}</div>
            </div>"""
        chips = (
            ("Impulse", "Late night", "Not needed", "Quality issue")
            if rating <= 3
            else ("Needed it", "Good value", "Planned buy")
        )
        chip_btns = "".join(
            f'<button type="button" class="btn-chip worth-chip" data-tx="{e(t["id"])}" data-chip="{e(ch)}">{e(ch)}</button>'
            for ch in chips
        )
        star_text = "★" * rating + "☆" * max(0, 5 - rating)
        note_preview = f" · {note_val}" if note_val else ""
        return f"""
        <details class="worth-item worth-rated-item">
          <summary class="worth-rated-sum">
            {avatar}
            <div class="worth-head-mid">
              <div class="worth-title">{e(t['payee'])}</div>
              <div class="ledger-meta">{e(format_inr(int(t['amount_paise'])))}, {e(friendly_date(str(t['date_iso'])))}{e(note_preview)}</div>
            </div>
            <span class="worth-star-pill" aria-label="{rating} out of 5 stars">{star_text}</span>
          </summary>
          <div class="worth-rated-body">
            <div class="star-row" role="group" aria-label="Change rating" style="margin-bottom:8px;">{stars_html}</div>
            <form class="worth-note-form" style="padding:0;" action="/transactions/{e(t["id"])}/worth-note" method="post">
              <div class="chip-row" style="margin-bottom:8px;">{chip_btns}</div>
              <div style="display:flex;gap:6px;">
                <input id="wn-{e(t["id"])}" name="note" type="text" maxlength="120" value="{e(note_val)}" placeholder="Why? (optional)" style="height:36px;font-size:13px;">
                <button type="submit" class="btn-chip" style="height:36px;flex-shrink:0;">Save</button>
              </div>
            </form>
          </div>
        </details>"""

    worth_parts: list[str] = [leak_lines_html]
    if unrated:
        worth_parts.append(f'<div class="sub-group-label" style="padding-top:8px;"><span>To rate</span><span>{len(unrated)}</span></div>')
        worth_parts.extend(_worth_row(t, is_rated=False) for t in unrated)
    if rated:
        worth_parts.append(f'<div class="sub-group-label"><span>Rated</span><span>{len(rated)}</span></div>')
        worth_parts.extend(_worth_row(t, is_rated=True) for t in rated)
    worth_html = "".join(worth_parts) or '<div class="empty">No expenses to rate yet.</div>'

    consistency = compute_rolling_consistency(
        facts,
        snapshots=snap_rows,
        today_date_iso=today_iso(),
        window_days=7,
    )
    one_off_note = (
        f" · {consistency['one_offs_month_count']} one-off{'s' if consistency['one_offs_month_count'] != 1 else ''} ({format_inr(int(consistency['one_offs_month_paise']))}) this month"
        if int(consistency["one_offs_month_count"]) > 0
        else ""
    )
    consistency_card = f"""
      <div class="group-card pad" style="margin-bottom:10px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
          <span class="mono-label">Last 7 days</span>
          <span class="pill ok">{e(consistency['label'])}</span>
        </div>
        <div class="micro" style="margin-top:4px;">One rough day never resets you to zero{e(one_off_note)}.</div>
      </div>"""

    if active_promise:
        p_eval = evaluate_structured_promise(
            dict(active_promise),
            facts,
            today_date_iso=today_iso(),
            cycle_start_iso=str(snap["cycle_start_iso"]),
            saved_period_paise=int(monthly_savings["total_saved_month_paise"]),
            cap_active=bool(snap["cap_active"]),
            is_good_cycle=snap["is_good_cycle"],
            remaining_today_paise=int(snap["view"].remaining_today_paise),
        )
        p_progress = str(p_eval["summary"]) or compute_promise_progress(str(active_promise["text"]), str(active_promise["week_start_iso"]), facts)
        checkin_btn = (
            f'<form class="inline" action="/promises/{e(active_promise["id"])}/checkin" method="post" style="margin-top:8px;">'
            f'<button type="submit" class="btn-chip primary">{"Done today ✓" if p_eval["done_today"] else "Mark done today"}</button></form>'
            if p_eval["rule_type"] == "custom_habit"
            else ""
        )
        taper_html = ""
        if p_eval["taper_mode"] == "step_down":
            taper_html = (
                f'<form class="inline" action="/promises/{e(active_promise["id"])}/taper" method="post" style="margin-top:8px;">'
                f'<input type="hidden" name="action" value="step_down">'
                f'<button type="submit" class="btn-chip primary">Step down to {p_eval["next_period_target"]}</button></form>'
            )
        elif p_eval["taper_mode"] == "retry_first":
            taper_html = (
                f'<form class="inline" action="/promises/{e(active_promise["id"])}/taper" method="post" style="margin-top:8px;">'
                f'<input type="hidden" name="action" value="retry">'
                f'<button type="submit" class="btn-chip">Retry week at {p_eval["max_count"]}</button></form>'
            )
        elif p_eval["taper_mode"] == "allow_ease":
            taper_html = (
                f'<form class="inline" action="/promises/{e(active_promise["id"])}/taper" method="post" style="margin-top:8px;">'
                f'<input type="hidden" name="action" value="ease">'
                f'<button type="submit" class="btn-chip">Ease to {int(p_eval["max_count"]) + 1}</button></form>'
            )
        promise_block = f"""
        {consistency_card}
        <div class="twilight-card">
          <div class="hero-label" style="display:flex;justify-content:space-between;align-items:center;"><span>{e(ui['this_week_promise'])}</span><span class="pill">{e(str(p_eval['status']).replace('_', ' ').capitalize())}</span></div>
          <div style="font-family:var(--font-display);font-size:22px;font-weight:500;margin:2px 0 6px;line-height:1.25;color:var(--tx);">{e(active_promise['text'])}</div>
          <div style="font-size:12.5px;color:var(--tx-2);">{e(p_progress)}</div>
          <div class="cmp-track" style="margin-top:8px;height:6px;"><div class="cmp-bar {'warn' if p_eval['status'] in {'near','crossed'} else 'pos'}" style="width:{min(100, int(p_eval['pct']))}%"></div></div>
          {checkin_btn}{taper_html}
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
        mp = str(profile["main_problem"] or "").strip()
        starter_map = {
            "Small daily spends": ("Keep Food under ₹500 this week", "category_cap", "Food", "500", "", ""),
            "Running short early": ("Stay inside my cycle budget", "budget_adherence", "", "", "", ""),
            "Impulse buys": ("Max 4 late-night orders this week (next: 2)", "count_cap", "late_night", "", "4", "2"),
            "Missing cash and UPI": ("Log every cash spend before sleeping", "custom_habit", "", "", "", ""),
        }
        st_txt, st_rt, st_cat, st_lim, st_max, st_nxt = starter_map.get(
            mp, ("Skip food orders after 10 PM", "count_cap", "late_night", "", "2", "1")
        )
        promise_block = f"""
        {consistency_card}
        <div class="group-card pad" style="margin-bottom:10px;">
          <div class="mono-label" style="margin-bottom:4px;">Suggested from your focus ({e(mp or 'Saving')})</div>
          <div style="font-size:14px;font-weight:600;margin-bottom:8px;">“{e(st_txt)}”</div>
          <form action="/promises" method="post">
            <input type="hidden" name="text" value="{e(st_txt)}">
            <input type="hidden" name="rule_type" value="{e(st_rt)}">
            <input type="hidden" name="category" value="{e(st_cat)}">
            <input type="hidden" name="limit" value="{e(st_lim)}">
            <input type="hidden" name="max_count" value="{e(st_max)}">
            <input type="hidden" name="next_period_target" value="{e(st_nxt)}">
            <button type="submit" class="btn-chip primary">Use this promise</button>
          </form>
        </div>
        <form action="/promises" method="post" class="clean-subform" id="promiseForm" style="margin-top:12px;">
          <div class="field-label" style="margin-bottom:8px;">New promise</div>
          <div class="field" style="margin-top:0;">
            <label for="promise_type">Type</label>
            <select id="promise_type" name="rule_type">
              <option value="custom_habit">Daily habit (1-tap check-in)</option>
              <option value="category_cap">Category limit (₹)</option>
              <option value="count_cap">Limit times (e.g., 4 → 2)</option>
              <option value="budget_adherence">Stay under budget</option>
              <option value="savings_target">Savings target (₹)</option>
            </select>
          </div>
          <div class="field">
            <label for="promise_text">Promise</label>
            <input id="promise_text" name="text" type="text" placeholder="Max 4 late-night orders this week" required>
          </div>
          <div class="grid-2 field" id="pCatRow" hidden>
            <div>
              <label for="p_cat">Category or tag</label>
              <input id="p_cat" name="category" type="text" placeholder="Food">
            </div>
            <div>
              <label for="p_period">Period</label>
              <select id="p_period" name="period">
                <option value="week">Week</option>
                <option value="cycle">Cycle</option>
                <option value="month">Month</option>
              </select>
            </div>
          </div>
          <div class="field" id="pLimitRow" hidden>
            <label for="p_limit">Amount (₹)</label>
            <input id="p_limit" name="limit" type="text" inputmode="decimal" placeholder="1,000">
          </div>
          <div class="grid-2 field" id="pCountRow" hidden>
            <div>
              <label for="p_max">Max times</label>
              <input id="p_max" name="max_count" type="number" min="0" max="100" placeholder="4">
            </div>
            <div>
              <label for="p_next">Next week (optional)</label>
              <input id="p_next" name="next_period_target" type="number" min="0" max="100" placeholder="2">
            </div>
          </div>
          <button type="submit" class="btn-primary" style="margin-top:14px;">Set promise</button>
        </form>"""

    past_html = ""
    if past_promises:
        rows = "".join(
            f'<div class="hist-row"><div class="hist-left"><span class="hist-dot {e(p["outcome"])}"></span>'
            f'<span class="hist-txt">{e(p["text"])}</span></div>'
            f'<span class="micro" style="flex-shrink:0;">{e(str(p["outcome"]).capitalize())}</span></div>'
            for p in past_promises
        )
        past_html = f'<div class="section-head"><h2 class="section-title">History</h2></div><div class="group-card">{rows}</div>'

    review_js = f"""
    <script>
    (function() {{
      const pType = document.getElementById('promise_type');
      const pCatRow = document.getElementById('pCatRow');
      const pLimitRow = document.getElementById('pLimitRow');
      const pCountRow = document.getElementById('pCountRow');
      function syncPromiseFields() {{
        if (!pType) return;
        const v = pType.value;
        if (pCatRow) pCatRow.hidden = !(v === 'category_cap' || v === 'count_cap');
        if (pLimitRow) pLimitRow.hidden = !(v === 'category_cap' || v === 'savings_target');
        if (pCountRow) pCountRow.hidden = (v !== 'count_cap');
      }}
      if (pType) {{ pType.addEventListener('change', syncPromiseFields); syncPromiseFields(); }}

      const unassignedP = {unassigned_delta};
      const inputs = document.querySelectorAll('.bal-live');
      const sumEl = document.getElementById('poolSumVal');
      function updateSum() {{
        let total = unassignedP;
        inputs.forEach(i => {{
          const n = parseFloat((i.value || '0').replace(/,/g, '').replace('−', '-'));
          if (!isNaN(n)) total += Math.round(n * 100);
        }});
        const sign = total < 0 ? '−' : '';
        const absT = Math.abs(total);
        const r = Math.floor(absT / 100), rem = absT % 100;
        if (sumEl) sumEl.textContent = sign + '₹' + r.toLocaleString('en-IN') + (rem ? '.' + String(rem).padStart(2, '0') : '');
      }}
      inputs.forEach(i => i.addEventListener('input', updateSum));
      document.querySelectorAll('.worth-chip').forEach(btn => {{
        btn.addEventListener('click', () => {{
          const inp = document.getElementById('wn-' + btn.dataset.tx);
          if (inp) {{ inp.value = btn.dataset.chip || ''; inp.form?.submit(); }}
        }});
      }});
    }})();
    </script>"""

    needs_check_html = ""
    if reviews_section_html:
        check_chev = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>'
        tx_check_cnt = len(review_txs)
        bulk_btn_html = (
            f'<form action="/review/checks/resolve-all" method="post" style="margin-bottom:10px;" '
            f'onsubmit="return confirm(\'Keep all {tx_check_cnt} flagged entries as logged and clear these checks?\');">'
            f'<button type="submit" class="btn-secondary" style="min-height:40px;font-size:13px;">Keep all {tx_check_cnt} entries &amp; mark resolved</button>'
            f'</form>'
            if tx_check_cnt > 0
            else ""
        )
        needs_check_html = f"""
      <details id="needsCheckSection" class="opt-extras add-toggle" style="margin-top:16px;">
        <summary><span>{e(ui['needs_review'])} · {open_review_count} open</span>{check_chev}</summary>
        <div style="margin-top:10px;">{bulk_btn_html}{reviews_section_html}</div>
      </details>"""

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/review")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>{e(ui['review_title'])}</h1>
    </div>
    {notice}

    <div class="tabs-shell">
      <div class="underline-tabs" role="tablist">
        {_utab("balances", ui["tab_balances"], open_review_count)}
        {_utab("insights", ui["tab_insights"])}
        {_utab("worth", ui["tab_worth"], len(unrated))}
      </div>
    </div>

    <div id="pane-balances" class="{_pane('balances')}">
      <div class="rev-check-bar">
        {render_mini_ring(accounted['percent'], size=40, on_dark=False, show_value=False)}
        <div style="min-width:0;flex:1;">
          <div class="rev-check-title">{e(acct_title)}</div>
          <div class="rev-check-sub">{e(acct_sub)}{f' · <a href="#needsCheckSection" class="link-subtle">{open_review_count} to check</a>' if open_review_count > 0 else ''}</div>
        </div>
      </div>
      <div class="guide-line">{e(ui['balances_guide'])}</div>
      <form action="/review/balances" method="post">
        <div class="flat-list">{acc_rows}</div>
        <div class="pool-sum">
          <span>Pooled total</span>
          <strong id="poolSumVal">{e(format_inr(snap['spending_balance_paise']))}</strong>
        </div>
        <button type="submit" class="btn-primary" style="margin-top:10px;">Save balances</button>
      </form>
      {needs_check_html}
    </div>

    <div id="pane-insights" class="{_pane('insights')}">
      {pattern_card_html}
      <div class="section-head" style="margin-top:{'16px' if pattern_card_html else '0'};"><h2 class="section-title">{e(ui['pacing_title'])}</h2><span class="pill ok">{e(pacing['status'])}</span></div>
      <div class="pacing-card">
        {render_pacing_svg(pacing)}
        <div class="pacing-legend">
          <span><span class="legend-dot" style="background:#393cc1;"></span>Actual spend</span>
          <span><span class="legend-dot" style="border-top:2px dashed #9ca3af;background:transparent;height:0;"></span>Even pace</span>
          <span>Weekday <strong>{e(format_inr(int(pacing.get('weekday_paise') or 0)))}</strong></span>
          <span>Weekend <strong>{e(format_inr(int(pacing.get('weekend_paise') or 0)))}</strong></span>
        </div>
      </div>

      <div class="section-head"><h2 class="section-title">By category</h2></div>
      <div class="flat-list" style="padding:4px 0;">{cat_bars}</div>

      <div class="section-head"><h2 class="section-title">Repeat spends</h2></div>
      <div class="flat-list">{rec_html}</div>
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


@router.get("/review/balances")
async def review_balances_redirect() -> RedirectResponse:
    return RedirectResponse(url="/review?tab=balances", status_code=303)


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
            paise = parse_inr_to_paise(str(val), allow_negative=True)
            if paise is None:
                return RedirectResponse(url="/review?tab=balances&msg=Enter+valid+balance+amounts", status_code=303)
            submitted.append((acc_id, paise))
            typed_total += paise
        if not submitted:
            return RedirectResponse(url="/review?tab=balances&msg=No+accounts+to+update", status_code=303)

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
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/review?tab=balances&msg=Balances+saved", status_code=303)


@router.post("/review/bills")
async def add_bill(request: Request, name: str = Form(...), amount: str = Form(...), due_date_iso: str = Form(...)) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/plan?tab=recurring&msg=Invalid+amount", status_code=303)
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
    return RedirectResponse(url="/plan?tab=recurring&msg=Recurring+added", status_code=303)


@router.post("/review/bills/{bill_id}/pay")
async def pay_bill(request: Request, bill_id: str) -> RedirectResponse:
    """Pay a reserved bill atomically: marks paid and logs bill_payment (lowers balance, never hits spent_today)."""
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        bill = conn.execute(
            "SELECT * FROM recurring_bills WHERE id = ? AND profile_id = ?",
            (bill_id, profile["id"]),
        ).fetchone()
        if bill is None:
            raise HTTPException(status_code=404, detail="Bill not found")
        cur = conn.execute(
            "UPDATE recurring_bills SET is_paid = 1 WHERE id = ? AND profile_id = ? AND is_paid = 0",
            (bill_id, profile["id"]),
        )
        if cur.rowcount == 0:
            return RedirectResponse(url="/review?tab=bills&msg=Bill+already+paid", status_code=303)
        res = record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=int(bill["amount_paise"]),
            direction="debit",
            payee=str(bill["name"]),
            category="Bills",
            account_id=None,
            source="bill",
            explicit_kind="bill_payment",
            linked_bill_id=bill_id,
        )
        conn.commit()
    return RedirectResponse(
        url=f"/?msg=saved&undo_tx={res['tx_id']}&logged_amt={format_inr(int(bill['amount_paise']))}",
        status_code=303,
    )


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
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/plan?tab=recurring", status_code=303)


@router.post("/review/bills/{bill_id}/delete")
async def delete_bill(request: Request, bill_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute("DELETE FROM recurring_bills WHERE id = ? AND profile_id = ?", (bill_id, profile["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Bill not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/plan?tab=recurring&msg=Removed", status_code=303)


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
    return RedirectResponse(url="/plan?tab=goals&msg=Goal+updated", status_code=303)


@router.post("/review/budget-style")
async def save_budget_style(
    request: Request,
    saving_style: str = Form(default="save_first"),
    cycle_cap: str = Form(default="0"),
    cycle_cap_buffer_pct: int = Form(default=10),
    save_first_target: str = Form(default="0"),
    save_first_pct: int = Form(default=0),
) -> RedirectResponse:
    style = normalize_saving_style(saving_style)
    cap_paise = parse_inr_to_paise(cycle_cap) or 0
    buf_pct = max(0, min(50, int(cycle_cap_buffer_pct or 10)))
    sf_target = parse_inr_to_paise(save_first_target) or 0
    sf_pct = max(0, min(90, int(save_first_pct or 0)))
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            UPDATE profiles
            SET saving_style = ?,
                cycle_cap_paise = ?,
                cycle_cap_buffer_pct = ?,
                save_first_target_paise = ?,
                save_first_pct = ?
            WHERE id = ?
            """,
            (style, cap_paise, buf_pct, sf_target, sf_pct, profile["id"]),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/review?tab=bills&msg=Saving+method+updated", status_code=303)


@router.post("/review/goals")
async def add_goal_route(
    request: Request,
    name: str = Form(...),
    target: str = Form(...),
    kind: str = Form(default="save_goal"),
    priority: str = Form(default="want"),
    target_date_iso: str = Form(default=""),
) -> RedirectResponse:
    t_paise = parse_inr_to_paise(target)
    if not t_paise or t_paise <= 0:
        return RedirectResponse(url="/plan?tab=goals&msg=Enter+a+valid+goal+amount", status_code=303)
    k_val = kind if kind in {"save_goal", "planned_buy"} else "save_goal"
    p_val = priority if priority in {"must", "want", "someday"} else "want"
    dt_val = target_date_iso.strip() or None
    if dt_val:
        try:
            date.fromisoformat(dt_val)
        except ValueError:
            dt_val = None
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO goals(id, profile_id, name, kind, priority, target_paise, saved_paise, target_date_iso, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, 'active', ?)
            """,
            ("g-" + uuid.uuid4().hex[:8], profile["id"], name.strip()[:80], k_val, p_val, t_paise, dt_val, _now_iso()),
        )
        conn.commit()
    return RedirectResponse(url="/plan?tab=goals&msg=Goal+added", status_code=303)


@router.post("/review/goals/{goal_id}/fund")
async def fund_goal_route(request: Request, goal_id: str, amount_paise: int = Form(...)) -> RedirectResponse:
    req = max(0, int(amount_paise or 0))
    if req <= 0:
        return RedirectResponse(url="/plan?tab=goals&msg=Nothing+to+allocate", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        snap = get_or_lock_today_snapshot(conn, profile)
        unalloc = int(snap["goals_plan"]["unallocated_set_aside_paise"])
        goal = conn.execute("SELECT * FROM goals WHERE id = ? AND profile_id = ?", (goal_id, profile["id"])).fetchone()
        if goal is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        rem = max(0, int(goal["target_paise"]) - int(goal["saved_paise"]))
        add = min(req, unalloc, rem)
        if add <= 0:
            return RedirectResponse(url="/review?tab=bills&msg=No+unallocated+Set+aside+available", status_code=303)
        new_saved = int(goal["saved_paise"]) + add
        new_status = "funded" if new_saved >= int(goal["target_paise"]) else str(goal["status"])
        conn.execute(
            "UPDATE goals SET saved_paise = ?, status = ? WHERE id = ? AND profile_id = ?",
            (new_saved, new_status, goal_id, profile["id"]),
        )
        conn.commit()
    return RedirectResponse(url=f"/plan?tab=goals&msg=Allocated+{format_inr(add)}", status_code=303)


@router.post("/review/goals/{goal_id}/buy")
async def mark_goal_bought_route(request: Request, goal_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        goal = conn.execute("SELECT * FROM goals WHERE id = ? AND profile_id = ?", (goal_id, profile["id"])).fetchone()
        if goal is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        saved = int(goal["saved_paise"])
        target = int(goal["target_paise"])
        cur = conn.execute(
            "UPDATE goals SET status = 'bought', saved_paise = 0 WHERE id = ? AND profile_id = ? AND status != 'bought'",
            (goal_id, profile["id"]),
        )
        if cur.rowcount == 0:
            return RedirectResponse(url="/plan?tab=goals&msg=Already+marked+bought", status_code=303)
        # Release the goal's funded portion from Set aside and log the real purchase once.
        conn.execute(
            "UPDATE profiles SET set_aside_paise = MAX(0, set_aside_paise - ?) WHERE id = ?",
            (saved, profile["id"]),
        )
        record_transaction(
            conn,
            profile,
            date_iso=today_iso(),
            amount_paise=target,
            direction="debit",
            payee=str(goal["name"]),
            category="Shopping",
            source="goal_buy",
            explicit_kind="expense",
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/plan?tab=goals&msg=Marked+bought+and+logged", status_code=303)


@router.post("/review/goals/{goal_id}/status")
async def update_goal_status_route(request: Request, goal_id: str, action: str = Form(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        goal = conn.execute("SELECT * FROM goals WHERE id = ? AND profile_id = ?", (goal_id, profile["id"])).fetchone()
        if goal is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        if action == "pause":
            conn.execute("UPDATE goals SET status = 'paused' WHERE id = ? AND profile_id = ?", (goal_id, profile["id"]))
        elif action == "resume":
            new_st = "funded" if int(goal["saved_paise"]) >= int(goal["target_paise"]) else "active"
            conn.execute("UPDATE goals SET status = ? WHERE id = ? AND profile_id = ?", (new_st, goal_id, profile["id"]))
        elif action == "skip":
            # Return funded money to unallocated Set aside (saved_paise -> 0, profile.set_aside_paise unchanged).
            conn.execute("UPDATE goals SET status = 'skipped', saved_paise = 0 WHERE id = ? AND profile_id = ?", (goal_id, profile["id"]))
        else:
            raise HTTPException(status_code=400, detail="Invalid goal action")
        conn.commit()
    return RedirectResponse(url="/plan?tab=goals&msg=Goal+updated", status_code=303)


@router.post("/review/set-aside/unlock")
async def unlock_set_aside_route(request: Request, amount: str = Form(...)) -> RedirectResponse:
    amt = parse_inr_to_paise(amount)
    if not amt or amt <= 0:
        return RedirectResponse(url="/plan?tab=goals&msg=Enter+a+valid+amount+to+unlock", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        snap = get_or_lock_today_snapshot(conn, profile)
        unalloc = int(snap["goals_plan"]["unallocated_set_aside_paise"])
        take = min(amt, unalloc)
        if take <= 0:
            return RedirectResponse(url="/plan?tab=goals&msg=No+unallocated+Set+aside+to+unlock", status_code=303)
        conn.execute(
            "UPDATE profiles SET set_aside_paise = MAX(0, set_aside_paise - ?) WHERE id = ?",
            (take, profile["id"]),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url=f"/plan?tab=goals&msg=Unlocked+{format_inr(take)}", status_code=303)


@router.post("/transactions/{tx_id}/worth")
async def tag_worth_it(
    request: Request,
    tx_id: str,
    worth_it: str = Form(default=""),
    rating: int = Form(default=0),
) -> RedirectResponse:
    safe_rating = int(rating or 0)
    if 1 <= safe_rating <= 5:
        legacy_val = "no" if safe_rating <= 2 else ("yes" if safe_rating >= 4 else "meh")
    elif worth_it in {"yes", "no"}:
        legacy_val = worth_it
        safe_rating = 5 if worth_it == "yes" else 1
    else:
        raise HTTPException(status_code=400, detail="Invalid value")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE transactions SET worth_it = ?, worth_it_rating = ? WHERE id = ? AND profile_id = ?",
            (legacy_val, safe_rating, tx_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=worth", status_code=303)


@router.post("/transactions/{tx_id}/worth-note")
async def save_worth_it_note(request: Request, tx_id: str, note: str = Form(default="")) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE transactions SET worth_it_note = ? WHERE id = ? AND profile_id = ?",
            (note.strip()[:120] or None, tx_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        conn.commit()
    return RedirectResponse(url="/review?tab=worth", status_code=303)


@router.post("/promises")
async def create_promise(
    request: Request,
    text: str = Form(...),
    rule_type: str = Form(default="custom_habit"),
    category: str = Form(default=""),
    limit: str = Form(default=""),
    max_count: str = Form(default=""),
    next_period_target: str = Form(default=""),
    period: str = Form(default="week"),
) -> RedirectResponse:
    valid_rt = {"category_cap", "count_cap", "budget_adherence", "savings_target", "custom_habit"}
    rt = rule_type if rule_type in valid_rt else "custom_habit"
    per = period if period in {"week", "cycle", "month"} else "week"
    lim_paise = parse_inr_to_paise(limit) if limit.strip() else None
    max_c = int(max_count) if max_count.strip().isdigit() else None
    nxt_t = int(next_period_target) if next_period_target.strip().isdigit() else None
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            "UPDATE promises SET outcome = 'partial' WHERE profile_id = ? AND outcome = 'active'",
            (profile["id"],),
        )
        conn.execute(
            """
            INSERT INTO promises(id, profile_id, week_start_iso, text, outcome, created_at,
                                 rule_type, category, limit_paise, max_count, next_period_target, period, retry_count, check_ins_json)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, 0, '[]')
            """,
            (
                "p-" + uuid.uuid4().hex[:8],
                profile["id"],
                get_week_start_iso(),
                text.strip()[:160],
                _now_iso(),
                rt,
                category.strip()[:40] or None,
                lim_paise,
                max_c,
                nxt_t,
                per,
            ),
        )
        conn.commit()
    return RedirectResponse(url="/plan?tab=promises&msg=Promise+saved", status_code=303)


@router.post("/promises/{promise_id}/checkin")
async def checkin_promise(request: Request, promise_id: str) -> RedirectResponse:
    today = today_iso()
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT id, check_ins_json FROM promises WHERE id = ? AND profile_id = ?",
            (promise_id, profile["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Promise not found")
        try:
            items = list(json.loads(str(row["check_ins_json"] or "[]")))
        except ValueError:
            items = []
        if today not in items:
            items.append(today)
        conn.execute(
            "UPDATE promises SET check_ins_json = ? WHERE id = ? AND profile_id = ?",
            (json.dumps(items), promise_id, profile["id"]),
        )
        conn.commit()
    return RedirectResponse(url="/plan?tab=promises&msg=Checked+in+for+today", status_code=303)


@router.post("/promises/{promise_id}/taper")
async def taper_promise(request: Request, promise_id: str, action: str = Form(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT * FROM promises WHERE id = ? AND profile_id = ?",
            (promise_id, profile["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Promise not found")
        cur_max = int(row["max_count"] or 0)
        nxt = row["next_period_target"]
        if action == "step_down" and nxt is not None:
            new_max = max(0, int(nxt))
            new_nxt = max(0, new_max - 1) if new_max > 1 else None
            conn.execute(
                "UPDATE promises SET max_count = ?, next_period_target = ?, week_start_iso = ?, retry_count = 0 WHERE id = ? AND profile_id = ?",
                (new_max, new_nxt, get_week_start_iso(), promise_id, profile["id"]),
            )
        elif action == "retry":
            conn.execute(
                "UPDATE promises SET week_start_iso = ?, retry_count = retry_count + 1 WHERE id = ? AND profile_id = ?",
                (get_week_start_iso(), promise_id, profile["id"]),
            )
        elif action == "ease":
            conn.execute(
                "UPDATE promises SET max_count = ?, week_start_iso = ?, retry_count = 0 WHERE id = ? AND profile_id = ?",
                (cur_max + 1, get_week_start_iso(), promise_id, profile["id"]),
            )
        conn.commit()
    return RedirectResponse(url="/plan?tab=promises&msg=Promise+updated", status_code=303)


@router.post("/review/checks/resolve-all")
async def resolve_all_checks(request: Request) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            """
            UPDATE transactions
            SET needs_review_reason = NULL, review_ref_id = NULL
            WHERE profile_id = ? AND needs_review_reason IS NOT NULL
            """,
            (profile["id"],),
        )
        cleared = int(cur.rowcount or 0)
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(
        url=f"/review?tab=balances&msg=Cleared+{cleared}+{'check' if cleared == 1 else 'checks'}",
        status_code=303,
    )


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
    return RedirectResponse(url="/plan?tab=promises&msg=Promise+updated+from+leak+summary", status_code=303)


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
    return RedirectResponse(url="/plan?tab=promises&msg=Promise+updated", status_code=303)
