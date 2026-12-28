"""Plan tab: Goals (where money goes), Promises (how you behave), Recurring (fixed costs with skip/resume)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import (
    get_active_display_lang,
    get_conn,
    get_monthly_savings_summary,
    get_or_lock_today_snapshot,
    load_tx_facts,
    recalculate_today_snapshot,
    today_iso,
)
from app.domain import format_inr
from app.domain.insights import (
    compute_promise_progress,
    compute_rolling_consistency,
    evaluate_structured_promise,
)
from app.i18n import get_ui_strings
from app.routes.common import friendly_date, get_session_profile, topbar, user_avatar_link
from app.ui import e, render_page

router = APIRouter()


@router.get("/plan", response_class=HTMLResponse)
async def plan_page(request: Request, tab: str = "goals", msg: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        snap = get_or_lock_today_snapshot(conn, profile)
        monthly_savings = get_monthly_savings_summary(conn, profile)
        bills = conn.execute(
            "SELECT * FROM recurring_bills WHERE profile_id = ? ORDER BY is_active DESC, is_paid ASC, due_date_iso ASC",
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
        snap_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT date_iso, opening_allowed_paise FROM daily_snapshots WHERE profile_id = ? ORDER BY date_iso DESC LIMIT 14",
                (profile["id"],),
            ).fetchall()
        ]
        facts = load_tx_facts(conn, str(profile["id"]))

    tab_map = {"bills": "recurring", "promise": "promises"}
    norm_tab = tab_map.get(tab, tab)
    active = norm_tab if norm_tab in {"goals", "promises", "recurring"} else "goals"
    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""

    def _utab(key: str, label: str, badge_count: int = 0) -> str:
        cls = "utab active" if active == key else "utab"
        badge = f'<span class="tab-badge">{badge_count}</span>' if badge_count else ""
        return f'<button type="button" class="{cls}" data-tab="{key}">{e(label)}{badge}</button>'

    def _pane(key: str) -> str:
        return "pane active" if active == key else "pane"

    chev_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>'

    # --- GOALS PANE ---
    goal_plan = snap["goals_plan"]
    unalloc_aside = int(goal_plan["unallocated_set_aside_paise"])
    goal_items_html: list[str] = []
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
                <form class="inline" action="/review/goals/{e(gid)}/status" method="post" onsubmit="return confirm('Skip this goal and return its saved money to free Set aside?');">
                  <input type="hidden" name="action" value="skip">
                  <button type="submit" class="btn-chip">Skip</button>
                </form>
              </div>
            </div>"""
        )

    tot_m = int(monthly_savings["total_saved_month_paise"])
    lk_m = int(monthly_savings["locked_month_paise"])
    sw_m = int(monthly_savings["swept_month_paise"])
    goal_saved_card = f"""
      <div class="group-card pad" style="margin-bottom:10px;">
        <div class="mono-label">Saved in {e(monthly_savings['month_label'])}</div>
        <div style="display:flex;justify-content:space-between;align-items:baseline;gap:10px;margin-top:4px;">
          <strong style="font-family:var(--font-display);font-size:24px;font-weight:500;color:var(--tx);">{e(format_inr(tot_m))}</strong>
          <span class="micro">{e(format_inr(snap['set_aside_paise']))} total set aside</span>
        </div>
        <div class="micro" style="margin-top:4px;">{e(format_inr(lk_m))} locked · {e(format_inr(sw_m))} from leftover · {e(format_inr(unalloc_aside))} free to assign</div>
      </div>"""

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
    add_goal_toggle = f"""
      <details class="opt-extras add-toggle" style="margin-top:12px;">
        <summary><span>+ Add goal or planned buy</span>{chev_svg}</summary>
        <form action="/review/goals" method="post" class="clean-subform" style="margin-top:10px;">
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
          <button type="submit" class="btn-primary" style="margin-top:12px;">Add goal</button>
        </form>
      </details>"""

    # --- PROMISES PANE ---
    consistency = compute_rolling_consistency(
        facts,
        snapshots=snap_rows,
        today_date_iso=today_iso(),
        window_days=7,
    )
    consistency_card = f"""
      <div class="group-card pad" style="margin-bottom:10px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
          <span class="mono-label">Last 7 days</span>
          <span class="pill ok">{e(consistency['label'])}</span>
        </div>
        <div class="micro" style="margin-top:4px;">Promises track how you spend. One rough day never resets you to zero.</div>
      </div>"""

    add_promise_form = f"""
      <details class="opt-extras add-toggle" style="margin-top:12px;">
        <summary><span>+ New promise</span>{chev_svg}</summary>
        <form action="/promises" method="post" class="clean-subform" id="promiseForm" style="margin-top:10px;">
          <div class="field" style="margin-top:0;">
            <label for="promise_type">Type</label>
            <select id="promise_type" name="rule_type">
              <option value="custom_habit">Daily habit (1-tap check-in)</option>
              <option value="category_cap">Category limit (₹)</option>
              <option value="count_cap">Limit times per week</option>
              <option value="budget_adherence">Stay under budget</option>
              <option value="savings_target">Savings target (₹)</option>
            </select>
          </div>
          <div class="field">
            <label for="promise_text">Promise</label>
            <input id="promise_text" name="text" type="text" placeholder="Max 3 late-night orders this week" required>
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
          <div class="field" id="pCountRow" hidden>
            <label for="p_max">Max times</label>
            <input id="p_max" name="max_count" type="number" min="0" max="100" placeholder="3">
          </div>
          <button type="submit" class="btn-primary" style="margin-top:14px;">Set promise</button>
        </form>
      </details>"""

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
        p_progress = str(p_eval["summary"]) or compute_promise_progress(
            str(active_promise["text"]), str(active_promise["week_start_iso"]), facts
        )
        status_cls = "warn" if p_eval["status"] in {"near", "crossed"} else "ok"
        checkin_btn = (
            f'<form class="inline" action="/promises/{e(active_promise["id"])}/checkin" method="post" style="margin-top:8px;">'
            f'<button type="submit" class="btn-chip primary">{"Done today" if p_eval["done_today"] else "Mark done today"}</button></form>'
            if p_eval["rule_type"] == "custom_habit"
            else ""
        )
        promise_block = f"""
        {consistency_card}
        <div class="twilight-card">
          <div class="hero-label" style="display:flex;justify-content:space-between;align-items:center;"><span>Active promise</span><span class="pill {status_cls}">{e(str(p_eval['status']).replace('_', ' ').capitalize())}</span></div>
          <div style="font-family:var(--font-display);font-size:22px;font-weight:500;margin:2px 0 6px;line-height:1.25;color:var(--tx);">{e(active_promise['text'])}</div>
          <div style="font-size:12.5px;color:var(--tx-2);">{e(p_progress)}</div>
          <div class="cmp-track" style="margin-top:8px;height:6px;"><div class="cmp-bar {'warn' if p_eval['status'] in {'near','crossed'} else 'pos'}" style="width:{min(100, int(p_eval['pct']))}%"></div></div>
          {checkin_btn}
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
        </div>
        {add_promise_form}"""
    else:
        mp = str(profile["main_problem"] or "").strip()
        starter_map = {
            "Small daily spends": ("Keep Food under ₹500 this week", "category_cap", "Food", "500", ""),
            "Running short early": ("Stay inside my cycle budget", "budget_adherence", "", "", ""),
            "Impulse buys": ("Max 3 late-night orders this week", "count_cap", "late_night", "", "3"),
            "Missing cash and UPI": ("Log every cash spend before sleeping", "custom_habit", "", "", ""),
        }
        st_txt, st_rt, st_cat, st_lim, st_max = starter_map.get(
            mp, ("Skip food orders after 10 PM", "count_cap", "late_night", "", "2")
        )
        promise_block = f"""
        {consistency_card}
        <div class="group-card pad" style="margin-bottom:10px;">
          <div class="mono-label" style="margin-bottom:4px;">Suggested from your focus</div>
          <div style="font-size:14px;font-weight:600;margin-bottom:8px;">“{e(st_txt)}”</div>
          <form action="/promises" method="post">
            <input type="hidden" name="text" value="{e(st_txt)}">
            <input type="hidden" name="rule_type" value="{e(st_rt)}">
            <input type="hidden" name="category" value="{e(st_cat)}">
            <input type="hidden" name="limit" value="{e(st_lim)}">
            <input type="hidden" name="max_count" value="{e(st_max)}">
            <button type="submit" class="btn-chip primary">Use this promise</button>
          </form>
        </div>
        {add_promise_form}"""

    past_html = ""
    if past_promises:
        rows = "".join(
            f'<div class="hist-row"><div class="hist-left"><span class="hist-dot {e(p["outcome"])}"></span>'
            f'<span class="hist-txt">{e(p["text"])}</span></div>'
            f'<span class="micro" style="flex-shrink:0;">{e(str(p["outcome"]).capitalize())}</span></div>'
            for p in past_promises
        )
        past_html = f'<div class="section-head"><h2 class="section-title">History</h2></div><div class="group-card">{rows}</div>'

    # --- RECURRING PANE ---
    default_bill_due = (date.today() + timedelta(days=5)).isoformat()
    bills_html = "".join(
        _render_recurring_row(b) for b in bills
    ) or '<div class="empty">No recurring expenses yet. Add rent, gym, Wi-Fi, or mess fees below to hold them out of your spendable money.</div>'

    add_bill_toggle = f"""
      <details class="opt-extras add-toggle" style="margin-top:12px;">
        <summary><span>+ Add recurring expense</span>{chev_svg}</summary>
        <form action="/review/bills" method="post" class="clean-subform" style="margin-top:10px;">
          <div class="grid-2">
            <div>
              <label for="b_name">Name</label>
              <input id="b_name" name="name" type="text" placeholder="Rent, Gym, or Wi-Fi" autocomplete="off" required>
            </div>
            <div>
              <label for="b_amt">Amount (₹)</label>
              <input id="b_amt" name="amount" type="text" inputmode="decimal" placeholder="1,200" autocomplete="off" required>
            </div>
          </div>
          <div class="field">
            <label for="b_due">Next due date</label>
            <input id="b_due" name="due_date_iso" type="date" value="{e(default_bill_due)}" required>
          </div>
          <button type="submit" class="btn-primary" style="margin-top:12px;">Add recurring</button>
        </form>
      </details>"""

    plan_js = """
    <script>
    (function() {
      const pType = document.getElementById('promise_type');
      const pCatRow = document.getElementById('pCatRow');
      const pLimitRow = document.getElementById('pLimitRow');
      const pCountRow = document.getElementById('pCountRow');
      function syncPromiseFields() {
        if (!pType) return;
        const v = pType.value;
        if (pCatRow) pCatRow.hidden = !(v === 'category_cap' || v === 'count_cap');
        if (pLimitRow) pLimitRow.hidden = !(v === 'category_cap' || v === 'savings_target');
        if (pCountRow) pCountRow.hidden = (v !== 'count_cap');
      }
      if (pType) { pType.addEventListener('change', syncPromiseFields); syncPromiseFields(); }
    })();
    </script>"""

    active_goal_cnt = int(goal_plan["active_count"])
    active_bill_cnt = sum(
        1
        for b in bills
        if int(b["is_paid"] or 0) == 0 and (int(b["is_active"]) if "is_active" in b.keys() and b["is_active"] is not None else 1) == 1
    )

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/plan")}
    <div class="page-head" style="margin-bottom:10px;">
      <h1>Plan</h1>
    </div>
    {notice}

    <div class="tabs-shell">
      <div class="underline-tabs" role="tablist">
        {_utab("goals", "Goals", active_goal_cnt)}
        {_utab("promises", "Promises", 1 if active_promise else 0)}
        {_utab("recurring", "Recurring", active_bill_cnt)}
      </div>
    </div>

    <div id="pane-goals" class="{_pane('goals')}">
      {goal_saved_card}
      {shortfall_note}
      <div class="flat-list">{''.join(goal_items_html) or '<div class="empty">No goals yet. Add what your saved money is for.</div>'}{unlock_form}</div>
      {add_goal_toggle}
    </div>

    <div id="pane-promises" class="{_pane('promises')}">
      {promise_block}
      {past_html}
    </div>

    <div id="pane-recurring" class="{_pane('recurring')}">
      <div class="section-head" style="margin-top:0;">
        <h2 class="section-title">This cycle</h2>
        <span class="micro">{e(format_inr(snap['committed_bills_paise']))} held</span>
      </div>
      <div class="flat-list">{bills_html}</div>
      {add_bill_toggle}
    </div>

    <div class="plan-util-strip">
      <a href="/buy" class="btn-secondary plan-util-btn">Buy? calculator</a>
      <a href="/ask" class="btn-secondary plan-util-btn">Ask Pip</a>
    </div>
    """
    return render_page(
        "Pocksy: Plan",
        body,
        active_tab="plan",
        page_class="plan",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=plan_js,
    )


def _render_recurring_row(b: Any) -> str:
    is_paid = int(b["is_paid"] or 0) == 1
    is_active = (int(b["is_active"]) if "is_active" in b.keys() and b["is_active"] is not None else 1) == 1
    title_style = "text-decoration:line-through;color:var(--tx-3);" if (is_paid or not is_active) else ""
    badge = '<span class="pill">Skipped</span>' if not is_active else ('<span class="pill ok">Paid</span>' if is_paid else "")
    skip_lbl = "Skip this cycle" if is_active else "Resume"
    pay_btn = (
        f'<form class="inline" action="/review/bills/{e(b["id"])}/pay" method="post">'
        f'<button type="submit" class="btn-chip primary">Pay &amp; mark paid</button></form>'
        if (is_active and not is_paid)
        else ""
    )
    paid_btn = (
        f'<form class="inline" action="/review/bills/{e(b["id"])}/toggle" method="post">'
        f'<button type="submit" class="btn-chip">{"Undo paid" if is_paid else "Mark paid"}</button></form>'
        if is_active
        else ""
    )
    return f"""<div class="open-row">
      <div class="open-row-top">
        <span style="{title_style}"><strong>{e(b['name'])}</strong> <span class="micro" style="white-space:nowrap;">due {e(friendly_date(str(b['due_date_iso'])))}</span> {badge}</span>
        <span class="num" style="font-weight:600;{'color:var(--tx-3);' if not is_active else ''}">{e(format_inr(int(b['amount_paise'])))}</span>
      </div>
      <div class="chip-row">
        {pay_btn}
        {paid_btn}
        <form class="inline" action="/plan/recurring/{e(b['id'])}/pause" method="post">
          <button type="submit" class="btn-chip">{skip_lbl}</button>
        </form>
        <form class="inline" action="/review/bills/{e(b['id'])}/delete" method="post">
          <button type="submit" class="btn-chip">Remove</button>
        </form>
      </div>
    </div>"""


@router.post("/plan/recurring/{bill_id}/pause")
async def toggle_recurring_active(request: Request, bill_id: str) -> RedirectResponse:
    """Pause/skip a recurring expense for this cycle (holds ₹0) or resume it."""
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            """
            UPDATE recurring_bills
            SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END
            WHERE id = ? AND profile_id = ?
            """,
            (bill_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Recurring item not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/plan?tab=recurring&msg=Recurring+updated", status_code=303)
