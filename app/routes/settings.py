"""Settings, profile editing, account management, JSON/CSV export, delete data, and transaction edit/delete."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import io
import json
import uuid

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.db import (
    _now_iso,
    compute_derived_balances,
    get_active_display_lang,
    get_conn,
    recalculate_today_snapshot,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import (
    cadence_to_days,
    normalize_budget_period,
    normalize_cashflow_shape,
    normalize_saving_style,
)
from app.i18n import get_ui_strings
from app.routes.common import (
    SESSION_COOKIE_NAME,
    back_topbar,
    get_session_profile,
    paise_to_input,
    topbar,
)
from app.ui import e, render_page

router = APIRouter()

_CATEGORIES = ("Food", "Transport", "Bills", "Shopping", "Study", "Health", "Income", "Other")
_ACCOUNT_TYPES = (
    ("spending", "Bank (spending)"),
    ("upi_lite_pocket", "UPI Lite pocket"),
    ("cash_pocket", "Cash pocket"),
    ("savings", "Savings (separate)"),
    ("credit_card", "Credit card"),
)
_ACCOUNT_TYPE_LABELS = dict(_ACCOUNT_TYPES)
_CASHFLOW_SHAPES = (
    ("fixed_periodic", "Fixed / Regular (salary, allowance)"),
    ("irregular", "Irregular (stretch current cash)"),
    ("mixed", "Mixed (base + extra)"),
)
_SAVING_STYLES = (
    ("save_first", "Save first"),
    ("spend_cap", "Spending limit (incl. bills)"),
    ("balance_floor", "Balance floor (keep min ₹)"),
)
_BUDGET_PERIODS = (
    ("daily", "Daily"),
    ("weekly", "Weekly"),
    ("monthly", "Monthly"),
)
_BALANCE_REMINDER_OPTIONS = (
    (7, "Every 7 days"),
    (15, "Every 15 days"),
    (30, "Every 30 days"),
    (90, "Every 3 months"),
)
_CADENCES = (
    ("monthly", "Monthly (30d)"),
    ("biweekly", "Every 2 weeks (14d)"),
    ("weekly", "Weekly (7d)"),
    ("custom", "Custom days"),
)
_INCOME_PATTERNS = (
    ("fixed_date", "Fixed payday"),
    ("lump_sum", "Allowance / lump sum"),
    ("irregular", "Irregular"),
    ("mixed", "Mixed"),
)
_MAIN_PROBLEMS = (
    "Small daily spends",
    "Running short early",
    "Impulse buys",
    "Missing cash and UPI",
)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, msg: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        accounts = conn.execute(
            """
            SELECT a.*, COUNT(t.id) AS tx_count
            FROM accounts a
            LEFT JOIN transactions t ON t.account_id = a.id AND t.profile_id = a.profile_id
            WHERE a.profile_id = ?
            GROUP BY a.id
            ORDER BY a.account_type ASC, a.display_name ASC
            """,
            (profile["id"],),
        ).fetchall()
        _td = date.today()
        _cur_mk = f"{_td.year:04d}-{_td.month:02d}"
        _ny, _nm = (_td.year + 1, 1) if _td.month == 12 else (_td.year, _td.month + 1)
        _nxt_mk = f"{_ny:04d}-{_nm:02d}"
        _ca_r = conn.execute(
            "SELECT COALESCE(SUM(delta_paise), 0) AS s FROM period_adjustments WHERE profile_id = ? AND period_key = ?",
            (profile["id"], _cur_mk),
        ).fetchone()
        _na_r = conn.execute(
            "SELECT COALESCE(SUM(delta_paise), 0) AS s FROM period_adjustments WHERE profile_id = ? AND period_key = ?",
            (profile["id"], _nxt_mk),
        ).fetchone()
        cur_month_adj = int(_ca_r["s"]) if _ca_r else 0
        next_month_adj = int(_na_r["s"]) if _na_r else 0
        derived_by_acc = compute_derived_balances(conn, profile)["derived_by_acc"]

    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""
    cur_shape = normalize_cashflow_shape(
        str(profile["cashflow_shape"] if "cashflow_shape" in profile.keys() and profile["cashflow_shape"] else profile["income_pattern"])
    )
    cur_style = normalize_saving_style(str(profile["saving_style"] if "saving_style" in profile.keys() else "save_first"))
    cur_period = normalize_budget_period(str(profile["budget_period"] if "budget_period" in profile.keys() else "daily"))
    raw_rem = int(profile["balance_check_interval_days"] if "balance_check_interval_days" in profile.keys() and profile["balance_check_interval_days"] else 30)
    cur_bal_rem = raw_rem if raw_rem in {7, 15, 30, 90} else 30
    cur_bal_floor = int(profile["balance_floor_paise"] if "balance_floor_paise" in profile.keys() else 0)
    cur_cadence = str(profile["inflow_cadence"] if "inflow_cadence" in profile.keys() else "monthly")
    cur_runway = int(profile["target_runway_days"] if "target_runway_days" in profile.keys() and profile["target_runway_days"] else 45)
    cur_floor = int(profile["floor_amount_paise"] if "floor_amount_paise" in profile.keys() else 0)
    cur_cap = int(profile["cycle_cap_paise"] if "cycle_cap_paise" in profile.keys() else 0)
    cur_buf = int(profile["cycle_cap_buffer_pct"] if "cycle_cap_buffer_pct" in profile.keys() else 10)
    cur_sft = int(profile["save_first_target_paise"] if "save_first_target_paise" in profile.keys() else 0)
    cur_sfp = int(profile["save_first_pct"] if "save_first_pct" in profile.keys() else 0)

    shape_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_shape else ""}>{e(lbl)}</option>'
        for val, lbl in _CASHFLOW_SHAPES
    )
    style_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_style else ""}>{e(lbl)}</option>'
        for val, lbl in _SAVING_STYLES
    )
    period_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_period else ""}>{e(lbl)}</option>'
        for val, lbl in _BUDGET_PERIODS
    )
    bal_rem_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_bal_rem else ""}>{e(lbl)}</option>'
        for val, lbl in _BALANCE_REMINDER_OPTIONS
    )
    cadence_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_cadence else ""}>{e(lbl)}</option>'
        for val, lbl in _CADENCES
    )
    cur_problem = str(profile["main_problem"])
    problem_opts = "".join(
        f'<option value="{e(p)}"{" selected" if p == cur_problem else ""}>{e(p)}</option>'
        for p in _MAIN_PROBLEMS
    )
    if cur_problem and cur_problem not in _MAIN_PROBLEMS:
        problem_opts = f'<option value="{e(cur_problem)}" selected>{e(cur_problem)}</option>' + problem_opts

    type_opts = "".join(f'<option value="{val}">{e(lbl)}</option>' for val, lbl in _ACCOUNT_TYPES)
    can_delete_any = len(accounts) > 1
    acc_rows = "".join(
        f"""<div class="open-row">
          <div class="open-row-top">
            <div style="min-width:0;">
              <strong>{e(a['display_name'])}</strong>
              <div class="micro">{e(_ACCOUNT_TYPE_LABELS.get(str(a['account_type']), str(a['account_type'])))} · {e(format_inr(int(derived_by_acc.get(str(a['id']), a['balance_paise']))))}</div>
            </div>
            {f'''<form class="inline" action="/settings/accounts/{e(a['id'])}/delete" method="post" onsubmit="return confirm('Remove this account? Existing entries will become unassigned.');">
              <button type="submit" class="btn-chip danger-text">Remove</button>
            </form>''' if can_delete_any else '<span class="micro">Primary</span>'}
          </div>
        </div>"""
        for a in accounts
    )

    settings_js = """
    <script>
    (function() {
      const shape = document.getElementById('s_shape');
      const style = document.getElementById('s_style');
      const fixedGrp = document.getElementById('setFixedFields');
      const irregGrp = document.getElementById('setIrregFields');
      const mixedGrp = document.getElementById('setMixedFields');
      const capGrp = document.getElementById('setCapFields');
      const sfGrp = document.getElementById('setSfFields');
      const bfGrp = document.getElementById('setBfFields');
      const rbGrp = document.getElementById('setRebalanceSection');
      const inflowInp = document.getElementById('s_inflow');
      function sync() {
        const sh = shape ? shape.value : 'fixed_periodic';
        const st = style ? style.value : 'save_first';
        if (fixedGrp) fixedGrp.hidden = (sh === 'irregular');
        if (inflowInp) inflowInp.required = (sh !== 'irregular');
        if (irregGrp) irregGrp.hidden = (sh !== 'irregular');
        if (mixedGrp) mixedGrp.hidden = (sh !== 'mixed');
        if (capGrp) capGrp.hidden = (st !== 'spend_cap');
        if (rbGrp) rbGrp.hidden = (st !== 'spend_cap');
        if (sfGrp) sfGrp.hidden = (st !== 'save_first');
        if (bfGrp) bfGrp.hidden = (st !== 'balance_floor');
      }
      if (shape) shape.addEventListener('change', sync);
      if (style) style.addEventListener('change', sync);
      sync();
    })();
    </script>"""

    body = f"""
    {back_topbar("/", "Home", display_lang=lang, next_url="/settings")}
    <div class="page-head">
      <h1>Profile &amp; Data</h1>
      <a href="/ask/settings" class="btn-chip" style="text-decoration:none;">Pip Controls</a>
    </div>
    {notice}

    <div class="section-head" style="margin-top:20px;"><h2 class="section-title">Profile</h2></div>
    <form action="/settings/profile" method="post" class="group-card pad">
      <div class="field" style="margin-top:0;">
        <label for="s_name">Name</label>
        <input id="s_name" name="user_name" type="text" value="{e(profile['user_name'])}" required>
      </div>
      <div class="field">
        <label for="s_shape">Income type</label>
        <select id="s_shape" name="cashflow_shape">{shape_opts}</select>
      </div>
      <div class="field">
        <label for="s_style">Saving method</label>
        <select id="s_style" name="saving_style">{style_opts}</select>
      </div>
      <div class="field">
        <label for="s_period">Show safe limit as</label>
        <select id="s_period" name="budget_period">{period_opts}</select>
      </div>
      <div class="field">
        <label for="s_bal_rem">Balance check reminder</label>
        <select id="s_bal_rem" name="balance_check_interval_days">{bal_rem_opts}</select>
      </div>
      <div id="setBfFields" hidden>
        <div class="field">
          <label for="s_bal_floor">Balance floor (₹)</label>
          <input id="s_bal_floor" name="balance_floor" type="text" inputmode="decimal" value="{e(paise_to_input(cur_bal_floor) if cur_bal_floor else '')}" placeholder="5000">
        </div>
      </div>
      <div class="field">
        <label for="s_problem">Main focus</label>
        <select id="s_problem" name="main_problem">{problem_opts}</select>
      </div>
      <div class="field">
        <label for="s_res">Your goal</label>
        <textarea id="s_res" name="resolution_text" rows="2" required>{e(profile['resolution_text'])}</textarea>
      </div>
      <div id="setFixedFields">
        <div class="grid-2 field">
          <div>
            <label for="s_cadence">How often?</label>
            <select id="s_cadence" name="inflow_cadence">{cadence_opts}</select>
          </div>
          <div>
            <label for="s_cycle">Cycle days</label>
            <input id="s_cycle" name="cycle_days" type="number" min="1" max="365" value="{e(profile['cycle_days'])}" required>
          </div>
        </div>
        <div class="field">
          <label for="s_inflow">Next income date</label>
          <input id="s_inflow" name="next_inflow_date" type="date" value="{e(profile['next_inflow_date'])}">
        </div>
      </div>
      <div id="setIrregFields" hidden>
        <div class="field">
          <label for="s_runway">Days to make cash last</label>
          <input id="s_runway" name="target_runway_days" type="number" min="7" max="365" value="{cur_runway}">
        </div>
      </div>
      <div id="setMixedFields" hidden>
        <div class="field">
          <label for="s_floor">Base income (₹)</label>
          <input id="s_floor" name="floor_amount" type="text" inputmode="decimal" value="{e(paise_to_input(cur_floor) if cur_floor else '')}" placeholder="0">
        </div>
      </div>
      <div id="setCapFields" hidden>
        <div class="grid-2 field">
          <div>
            <label for="s_cap">Spending limit (₹, incl. bills)</label>
            <input id="s_cap" name="cycle_cap" type="text" inputmode="decimal" value="{e(paise_to_input(cur_cap) if cur_cap else '')}" placeholder="0">
          </div>
          <div>
            <label for="s_buf">Extra cushion %</label>
            <input id="s_buf" name="cycle_cap_buffer_pct" type="number" min="0" max="50" value="{cur_buf}">
          </div>
        </div>
      </div>
      <div id="setSfFields">
        <div class="grid-2 field">
          <div>
            <label for="s_sft">Save each cycle (₹)</label>
            <input id="s_sft" name="save_first_target" type="text" inputmode="decimal" value="{e(paise_to_input(cur_sft) if cur_sft else '')}" placeholder="0">
          </div>
          <div>
            <label for="s_sfp">Auto-save % of income</label>
            <input id="s_sfp" name="save_first_pct" type="number" min="0" max="90" value="{cur_sfp}">
          </div>
        </div>
      </div>
      <button type="submit" class="btn-primary" style="margin-top:14px;">Save profile</button>
    </form>

    <div id="setRebalanceSection"{' hidden' if cur_style != 'spend_cap' else ''}>
    <div class="section-head"><h2 class="section-title">Month budget rebalance</h2></div>
    <form action="/budget/rebalance" method="post" class="group-card pad">
      <div class="micro" style="margin-bottom:10px;">
        Borrow extra from next month for events/festivals — or trim this month to give next month more. Total stays balanced.
        {f'<br><strong>This month:</strong> {"+" if cur_month_adj > 0 else "−"}{e(format_inr(abs(cur_month_adj)))} · <strong>Next month:</strong> {"+" if next_month_adj > 0 else "−"}{e(format_inr(abs(next_month_adj)))}' if (cur_month_adj != 0 or next_month_adj != 0) else ''}
      </div>
      <div class="field" style="margin-top:0;">
        <label for="rb_amt">Amount (₹)</label>
        <input id="rb_amt" name="amount" type="text" inputmode="decimal" placeholder="1,500" required>
      </div>
      <div class="field">
        <label for="rb_dir">Action</label>
        <select id="rb_dir" name="direction">
          <option value="borrow">Borrow from next month</option>
          <option value="save">Carry forward to next month</option>
        </select>
      </div>
      <div class="field">
        <label for="rb_note">Reason (optional)</label>
        <input id="rb_note" name="note" type="text" placeholder="Wedding, Diwali, Travel" maxlength="80">
      </div>
      <button type="submit" class="btn-secondary" style="margin-top:12px;">Apply rebalance</button>
    </form>
    </div>

    <div class="section-head"><h2 class="section-title">Accounts</h2><span class="micro">{len(accounts)} total</span></div>
    <div class="group-card">{acc_rows}</div>
    <form action="/settings/accounts" method="post" class="group-card pad" style="margin-top:10px;">
      <div class="field" style="margin-top:0;">
        <label for="a_name">Add account</label>
        <input id="a_name" name="display_name" type="text" placeholder="HDFC xx1234, Cash wallet" required>
      </div>
      <div class="grid-2 field">
        <div>
          <label for="a_type">Type</label>
          <select id="a_type" name="account_type">{type_opts}</select>
        </div>
        <div>
          <label for="a_bal">Current balance (₹)</label>
          <input id="a_bal" name="balance" type="text" inputmode="decimal" placeholder="0" value="0">
        </div>
      </div>
      <button type="submit" class="btn-secondary" style="margin-top:12px;">Add account</button>
    </form>

    <div class="section-head"><h2 class="section-title">Download data</h2></div>
    <div class="group-card pad">
      <div class="micro" style="margin-bottom:10px;">Saved to this browser session. Clearing cookies loses access.</div>
      <div class="grid-2">
        <a href="/settings/export.json" class="btn-secondary" style="text-decoration:none;min-height:44px;font-size:14px;">Export JSON</a>
        <a href="/settings/export.csv" class="btn-secondary" style="text-decoration:none;min-height:44px;font-size:14px;">Export CSV</a>
      </div>
    </div>

    <div class="section-head"><h2 class="section-title">Danger zone</h2></div>
    <div class="group-card pad">
      <div class="micro" style="margin-bottom:10px;">Permanently removes your profile, accounts, and all logged entries from this session.</div>
      <form action="/settings/delete-data" method="post" onsubmit="return confirm('Delete your profile, accounts, and all logged entries permanently?');">
        <input type="hidden" name="confirm" value="yes">
        <button type="submit" class="btn-danger">Delete all data</button>
      </form>
    </div>

    <div style="text-align:center;margin-top:16px;">
      <a href="/onboarding" class="link-subtle">Try demo or start over</a>
    </div>
    """
    return render_page(
        "Pocksy: Profile & Data",
        body,
        active_tab="",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=settings_js,
    )


@router.post("/settings/profile")
async def update_profile(
    request: Request,
    user_name: str = Form(...),
    main_problem: str = Form(...),
    resolution_text: str = Form(...),
    next_inflow_date: str = Form(default=""),
    income_pattern: str = Form(default=""),
    cashflow_shape: str = Form(default=""),
    saving_style: str = Form(default="save_first"),
    inflow_cadence: str = Form(default="monthly"),
    cycle_days: int = Form(default=30),
    target_runway_days: int = Form(default=45),
    floor_amount: str = Form(default="0"),
    cycle_cap: str = Form(default="0"),
    cycle_cap_buffer_pct: int = Form(default=10),
    save_first_target: str = Form(default="0"),
    save_first_pct: int = Form(default=0),
    balance_floor: str = Form(default="0"),
    budget_period: str = Form(default="daily"),
    balance_check_interval_days: int = Form(default=30),
) -> RedirectResponse:
    shape = normalize_cashflow_shape(cashflow_shape or income_pattern or "fixed_periodic")
    norm_pattern = income_pattern if income_pattern in {k for k, _ in _INCOME_PATTERNS} else (
        "irregular" if shape == "irregular" else ("mixed" if shape == "mixed" else "fixed_date")
    )
    style = normalize_saving_style(saving_style)
    cadence = inflow_cadence if inflow_cadence in {k for k, _ in _CADENCES} else "monthly"
    safe_cycle = cadence_to_days(cadence, cycle_days) if cadence != "custom" else max(1, min(365, int(cycle_days or 30)))
    safe_runway = max(7, min(365, int(target_runway_days or 45)))
    safe_date = next_inflow_date.strip()
    if not safe_date and shape == "irregular":
        safe_date = (date.today() + timedelta(days=safe_runway)).isoformat()
    else:
        try:
            date.fromisoformat(safe_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Enter a valid inflow date (YYYY-MM-DD).") from exc
    floor_paise = parse_inr_to_paise(floor_amount) or 0
    cap_paise = parse_inr_to_paise(cycle_cap) or 0
    buf_pct = max(0, min(50, int(cycle_cap_buffer_pct or 10)))
    sf_target = parse_inr_to_paise(save_first_target) or 0
    sf_pct = max(0, min(90, int(save_first_pct or 0)))
    bal_floor_paise = parse_inr_to_paise(balance_floor) or 0
    norm_period = normalize_budget_period(budget_period)
    safe_bal_rem = balance_check_interval_days if balance_check_interval_days in {7, 15, 30, 90} else 30
    clean_res = resolution_text.strip()[:200]
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            UPDATE profiles
            SET user_name = ?,
                income_pattern = ?,
                cashflow_shape = ?,
                saving_style = ?,
                inflow_cadence = ?,
                main_problem = ?,
                resolution_text = ?,
                resolution_goal_summary = ?,
                next_inflow_date = ?,
                cycle_days = ?,
                target_runway_days = ?,
                floor_amount_paise = ?,
                cycle_cap_paise = ?,
                cycle_cap_buffer_pct = ?,
                save_first_target_paise = ?,
                save_first_pct = ?,
                balance_floor_paise = ?,
                budget_period = ?,
                balance_check_interval_days = ?
            WHERE id = ?
            """,
            (
                user_name.strip()[:80],
                norm_pattern,
                shape,
                style,
                cadence,
                main_problem.strip()[:120],
                clean_res,
                clean_res,
                safe_date,
                safe_cycle,
                safe_runway,
                floor_paise,
                cap_paise,
                buf_pct,
                sf_target,
                sf_pct,
                bal_floor_paise,
                norm_period,
                safe_bal_rem,
                profile["id"],
            ),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/settings?msg=Profile+updated", status_code=303)


@router.post("/settings/accounts")
async def add_account(
    request: Request,
    display_name: str = Form(...),
    account_type: str = Form(...),
    balance: str = Form(default="0"),
) -> RedirectResponse:
    if account_type not in _ACCOUNT_TYPE_LABELS:
        raise HTTPException(status_code=400, detail="Invalid account type")
    name = display_name.strip()[:60]
    if not name:
        return RedirectResponse(url="/settings?msg=Enter+an+account+name", status_code=303)
    bal_paise = parse_inr_to_paise(balance) or 0
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO accounts(id, profile_id, key_hint, display_name, account_type, balance_paise, balance_checked_at, needs_classification)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            ("acc-" + uuid.uuid4().hex[:8], profile["id"], name.lower()[:24], name, account_type, bal_paise, _now_iso()),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/settings?msg=Account+added", status_code=303)


@router.post("/settings/accounts/{account_id}/delete")
async def delete_account(request: Request, account_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        total = conn.execute("SELECT COUNT(*) AS c FROM accounts WHERE profile_id = ?", (profile["id"],)).fetchone()["c"]
        if int(total) <= 1:
            return RedirectResponse(url="/settings?msg=Keep+at+least+one+account", status_code=303)
        conn.execute(
            "UPDATE transactions SET account_id = NULL WHERE profile_id = ? AND account_id = ?",
            (profile["id"], account_id),
        )
        cur = conn.execute("DELETE FROM accounts WHERE id = ? AND profile_id = ?", (account_id, profile["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/settings?msg=Account+removed", status_code=303)


@router.get("/settings/export.json")
async def export_json(request: Request) -> Response:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        payload = {
            "exported_at": _now_iso(),
            "profile": dict(profile),
            "accounts": [dict(r) for r in conn.execute("SELECT * FROM accounts WHERE profile_id = ?", (pid,)).fetchall()],
            "transactions": [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE profile_id = ? ORDER BY date_iso DESC, created_at DESC", (pid,)).fetchall()],
            "recurring_bills": [dict(r) for r in conn.execute("SELECT * FROM recurring_bills WHERE profile_id = ?", (pid,)).fetchall()],
            "pending_invoices": [dict(r) for r in conn.execute("SELECT * FROM pending_invoices WHERE profile_id = ?", (pid,)).fetchall()],
            "promises": [dict(r) for r in conn.execute("SELECT * FROM promises WHERE profile_id = ?", (pid,)).fetchall()],
            "goal_sweeps": [dict(r) for r in conn.execute("SELECT * FROM goal_sweeps WHERE profile_id = ?", (pid,)).fetchall()],
            "buy_decisions": [dict(r) for r in conn.execute("SELECT * FROM buy_decisions WHERE profile_id = ?", (pid,)).fetchall()],
            "goals": [dict(r) for r in conn.execute("SELECT * FROM goals WHERE profile_id = ?", (pid,)).fetchall()],
            "dues": [dict(r) for r in conn.execute("SELECT * FROM dues WHERE profile_id = ?", (pid,)).fetchall()],
            "period_adjustments": [dict(r) for r in conn.execute("SELECT * FROM period_adjustments WHERE profile_id = ?", (pid,)).fetchall()],
            "savings_ledger": [dict(r) for r in conn.execute("SELECT * FROM savings_ledger WHERE profile_id = ?", (pid,)).fetchall()],
            "agent_memories": [dict(r) for r in conn.execute("SELECT * FROM agent_memories WHERE profile_id = ?", (pid,)).fetchall()],
            "agent_threads": [dict(r) for r in conn.execute("SELECT * FROM agent_threads WHERE profile_id = ?", (pid,)).fetchall()],
            "agent_messages": [dict(r) for r in conn.execute("SELECT * FROM agent_messages WHERE profile_id = ?", (pid,)).fetchall()],
            "agent_activity_log": [dict(r) for r in conn.execute("SELECT * FROM agent_activity_log WHERE profile_id = ?", (pid,)).fetchall()],
        }
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": f'attachment; filename="pocksy-export-{today_iso()}.json"'},
    )


def _csv_safe(val: object) -> str:
    """Neutralize spreadsheet formula prefixes (CWE-1236) in exported CSV cells."""
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@router.get("/settings/export.csv")
async def export_csv(request: Request) -> Response:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        acc_map = {
            str(a["id"]): str(a["display_name"])
            for a in conn.execute("SELECT id, display_name FROM accounts WHERE profile_id = ?", (pid,)).fetchall()
        }
        rows = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? ORDER BY date_iso DESC, created_at DESC",
            (pid,),
        ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "payee", "amount_inr", "direction", "kind", "category", "account", "utr", "source", "worth_it", "note"])
    for r in rows:
        amt_inr = paise_to_input(int(r["amount_paise"]))
        writer.writerow([
            _csv_safe(r["date_iso"]),
            _csv_safe(r["payee"]),
            amt_inr,
            _csv_safe(r["direction"]),
            _csv_safe(r["kind"]),
            _csv_safe(r["category"]),
            _csv_safe(acc_map.get(str(r["account_id"] or ""), "")),
            _csv_safe(r["utr"] or ""),
            _csv_safe(r["source"]),
            _csv_safe(r["worth_it"] or ""),
            _csv_safe(r["raw_note"] or ""),
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="pocksy-ledger-{today_iso()}.csv"'},
    )


@router.post("/settings/delete-data")
async def delete_all_data(request: Request, confirm: str = Form(default="")) -> RedirectResponse:
    if confirm != "yes":
        return RedirectResponse(url="/settings?msg=Confirmation+required", status_code=303)
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        from pathlib import Path as _Path
        from app.db import UPLOADS_DIR as _UPLOADS_DIR

        uploads_root = _UPLOADS_DIR.resolve()
        file_rows = conn.execute(
            "SELECT saved_path FROM capture_jobs WHERE profile_id = ? AND saved_path IS NOT NULL",
            (profile["id"],),
        ).fetchall()
        for fr in file_rows:
            raw_p = str(fr["saved_path"] or "").strip()
            if not raw_p:
                continue
            try:
                p = _Path(raw_p).resolve()
                if p.is_relative_to(uploads_root) and p.is_file():
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        conn.execute("DELETE FROM profiles WHERE id = ?", (profile["id"],))
        if token:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    resp = RedirectResponse(url="/onboarding", status_code=303)
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@router.get("/transactions/{tx_id}/edit", response_class=HTMLResponse)
async def edit_transaction_page(request: Request, tx_id: str) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        tx = conn.execute(
            "SELECT * FROM transactions WHERE id = ? AND profile_id = ?",
            (tx_id, profile["id"]),
        ).fetchone()
        if tx is None:
            raise HTTPException(status_code=404, detail="Transaction not found")
        accounts = conn.execute(
            "SELECT id, display_name FROM accounts WHERE profile_id = ? ORDER BY display_name ASC",
            (profile["id"],),
        ).fetchall()

    cur_dir = str(tx["direction"])
    cur_kind = str(tx["kind"])
    cur_cat = str(tx["category"] or "Other")
    cur_acc = str(tx["account_id"] or "")
    cat_opts = "".join(
        f'<option value="{c}"{" selected" if c == cur_cat else ""}>{c}</option>'
        for c in _CATEGORIES
    )
    if cur_cat not in _CATEGORIES:
        cat_opts = f'<option value="{e(cur_cat)}" selected>{e(cur_cat)}</option>' + cat_opts
    kind_choices = (
        ("expense", "Expense"),
        ("income", "Income"),
        ("bill_payment", "Bill"),
        ("transfer", "Transfer"),
        ("card_payment", "Card payment"),
        ("pocket_topup", "Top-up"),
    )
    kind_opts = "".join(
        f'<option value="{val}"{" selected" if val == cur_kind else ""}>{lbl}</option>'
        for val, lbl in kind_choices
    )
    acc_opts = '<option value="">Unassigned</option>' + "".join(
        f'<option value="{e(a["id"])}"{" selected" if str(a["id"]) == cur_acc else ""}>{e(a["display_name"])}</option>'
        for a in accounts
    )

    body = f"""
    {back_topbar("/", "Home", display_lang=lang, next_url="/")}
    <div class="page-head">
      <h1>Edit entry</h1>
      <span class="pill">{e(str(tx['source']).capitalize())}</span>
    </div>
    <form action="/transactions/{e(tx['id'])}/edit" method="post" class="group-card pad">
      <div class="grid-2">
        <div>
          <label for="et_amt">Amount (₹)</label>
          <input id="et_amt" name="amount" type="text" inputmode="decimal" value="{e(paise_to_input(int(tx['amount_paise'])))}" required>
        </div>
        <div>
          <label for="et_date">Date</label>
          <input id="et_date" name="date_iso" type="date" value="{e(tx['date_iso'])}" required>
        </div>
      </div>
      <div class="field">
        <label for="et_payee">Name</label>
        <input id="et_payee" name="payee" type="text" value="{e(tx['payee'])}" required>
      </div>
      <div class="grid-2 field">
        <div>
          <label for="et_dir">Spent or received</label>
          <select id="et_dir" name="direction">
            <option value="debit"{" selected" if cur_dir == "debit" else ""}>Spent</option>
            <option value="credit"{" selected" if cur_dir == "credit" else ""}>Received</option>
          </select>
        </div>
        <div>
          <label for="et_kind">Type</label>
          <select id="et_kind" name="kind">{kind_opts}</select>
        </div>
      </div>
      <div class="grid-2 field">
        <div>
          <label for="et_cat">Category</label>
          <select id="et_cat" name="category">{cat_opts}</select>
        </div>
        <div>
          <label for="et_acc">Account</label>
          <select id="et_acc" name="account_id">{acc_opts}</select>
        </div>
      </div>
      <div class="field">
        <label for="et_note">Note (optional)</label>
        <input id="et_note" name="raw_note" type="text" value="{e(tx['raw_note'] or '')}" placeholder="Optional note">
      </div>
      <label class="open-row" style="display:flex;align-items:center;gap:10px;padding:10px 0;margin-top:6px;">
        <input type="checkbox" name="is_one_off" value="1" {'checked' if ('is_one_off' in tx.keys() and int(tx['is_one_off'] or 0)) else ''} style="width:18px;height:18px;flex-shrink:0;">
        <span class="micro" style="margin:0;">One-off (skips promise rules; still updates balance)</span>
      </label>
      <button type="submit" class="btn-primary" style="margin-top:14px;">Save changes</button>
    </form>
    <form action="/transactions/{e(tx['id'])}/delete" method="post" style="margin-top:12px;" onsubmit="return confirm('Delete this entry?');">
      <button type="submit" class="btn-danger">Delete entry</button>
    </form>
    """
    return render_page(
        "Pocksy: Edit entry",
        body,
        active_tab="",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
    )


@router.post("/transactions/{tx_id}/edit")
async def save_edited_transaction(
    request: Request,
    tx_id: str,
    amount: str = Form(...),
    date_iso: str = Form(...),
    payee: str = Form(...),
    direction: str = Form(...),
    kind: str = Form(...),
    category: str = Form(default="Other"),
    account_id: str = Form(default=""),
    raw_note: str = Form(default=""),
    is_one_off: str = Form(default="0"),
) -> RedirectResponse:
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        raise HTTPException(status_code=400, detail="Enter a valid positive amount.")
    safe_date = date_iso.strip()
    try:
        date.fromisoformat(safe_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter a valid date (YYYY-MM-DD).") from exc
    if direction not in {"debit", "credit"}:
        raise HTTPException(status_code=400, detail="Invalid direction")
    if kind not in {"expense", "income", "bill_payment", "transfer", "card_payment", "pocket_topup"}:
        raise HTTPException(status_code=400, detail="Invalid entry type")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        acc_val: str | None = None
        if account_id.strip():
            owned_acc = conn.execute(
                "SELECT id FROM accounts WHERE id = ? AND profile_id = ?",
                (account_id.strip(), profile["id"]),
            ).fetchone()
            if owned_acc is None:
                raise HTTPException(status_code=404, detail="Account not found")
            acc_val = str(owned_acc["id"])
        cur = conn.execute(
            """
            UPDATE transactions
            SET amount_paise = ?,
                date_iso = ?,
                payee = ?,
                direction = ?,
                kind = ?,
                category = ?,
                account_id = ?,
                raw_note = ?,
                is_one_off = ?,
                needs_review_reason = NULL
            WHERE id = ? AND profile_id = ?
            """,
            (
                amt_paise,
                safe_date,
                payee.strip()[:120] or "Entry",
                direction,
                kind,
                category.strip()[:40] or "Other",
                acc_val,
                raw_note.strip()[:240],
                1 if is_one_off == "1" else 0,
                tx_id,
                profile["id"],
            ),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


@router.post("/transactions/{tx_id}/delete")
async def delete_transaction(request: Request, tx_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute("DELETE FROM transactions WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=undone", status_code=303)


@router.post("/budget/rebalance")
async def rebalance_month_budget(
    request: Request,
    amount: str = Form(...),
    direction: str = Form(default="borrow"),
    note: str = Form(default=""),
) -> RedirectResponse:
    """Shift ₹X between the current month and next month so multi-month totals stay honest."""
    amt_paise = parse_inr_to_paise(amount)
    if not amt_paise or amt_paise <= 0:
        return RedirectResponse(url="/settings?msg=Enter+a+valid+amount", status_code=303)
    today = date.today()
    cur_key = f"{today.year:04d}-{today.month:02d}"
    next_y, next_m = today.year, today.month + 1
    if next_m > 12:
        next_y, next_m = next_y + 1, 1
    next_key = f"{next_y:04d}-{next_m:02d}"
    delta = amt_paise if direction == "borrow" else -amt_paise
    now = _now_iso()
    clean_note = note.strip()[:80]
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            """
            INSERT INTO period_adjustments(id, profile_id, period_key, delta_paise, note, linked_period_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("pa-" + uuid.uuid4().hex[:8], profile["id"], cur_key, delta, clean_note, next_key, now),
        )
        conn.execute(
            """
            INSERT INTO period_adjustments(id, profile_id, period_key, delta_paise, note, linked_period_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("pa-" + uuid.uuid4().hex[:8], profile["id"], next_key, -delta, clean_note or "Auto-adjusted", cur_key, now),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/settings?msg=Month+budget+rebalanced", status_code=303)
