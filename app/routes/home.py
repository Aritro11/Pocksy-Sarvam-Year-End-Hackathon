"""Home dashboard (Ruled Passbook Day-Ruler hero), daily audio brief, review resolvers, and Undo."""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from datetime import date
import json
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.db import (
    _days_until_with_status,
    _now_iso,
    consume_sarvam_quota,
    get_active_dismissals,
    get_active_display_lang,
    get_agent_settings,
    get_conn,
    get_money_accounted_for,
    get_monthly_savings_summary,
    get_or_lock_today_snapshot,
    get_skipped_total_paise,
    get_yesterday_leftover,
    load_tx_facts,
    recalculate_today_snapshot,
    record_savings_lock,
    snooze_proactive_rule,
    today_iso,
)
from app.domain import format_inr, parse_inr_to_paise
from app.domain.insights import (
    build_spoken_daily_brief,
    compute_worth_it_summary,
    evaluate_structured_promise,
    income_pattern_label_and_note,
)
from app.domain.proactive import evaluate_proactive_cards, get_frequent_spend_chips
from app.i18n import get_lang_spec, get_ui_strings
from app.routes.common import client_ip, friendly_date, get_session_profile, paise_to_input, sarvam_configured, topbar, user_avatar_link
from app.sarvam_client import synthesize_speech_bulbul
from app.services import translate_and_cache
from app.ui import MANDALA_SVG, SPARKLE_SVG, SPEAKER_SVG, e, render_allowance_ruler, render_mini_ring, render_page, upi_row_avatar

router = APIRouter()


def _count_open_reviews(accounts: list[Any], review_txs: list[Any]) -> int:
    new_accts = sum(1 for a in accounts if int(a["needs_classification"]))
    return new_accts + len(review_txs)


def _render_review_banner(accounts: list[Any], review_txs: list[Any]) -> str:
    total = _count_open_reviews(accounts, review_txs)
    if total == 0:
        return ""
    noun = "item needs" if total == 1 else "items need"
    ico = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>'
    chev = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>'
    return (
        f'<a href="/review?tab=balances#needsCheckSection" class="status-row">'
        f'<span class="status-ico" aria-hidden="true">{ico}</span>'
        f'<div class="status-row-body">'
        f'<div class="status-row-title">{total} {noun} a quick check</div>'
        f'</div>'
        f'<span class="status-row-chev">{chev}</span>'
        f'</a>'
    )


def _render_grouped_reviews(
    accounts: list[Any],
    review_txs: list[Any],
    ui: dict[str, str],
    all_txs_by_id: dict[str, Any] | None = None,
) -> str:
    peer_lookup = all_txs_by_id or {}
    new_accts = [a for a in accounts if int(a["needs_classification"])]
    dupes = [t for t in review_txs if t["needs_review_reason"] == "possible_duplicate"]
    self_txs = [t for t in review_txs if t["needs_review_reason"] == "possible_self_transfer"]
    low_cat = [t for t in review_txs if t["needs_review_reason"] == "low_confidence_category"]
    date_checks = [t for t in review_txs if t["needs_review_reason"] == "check_date"]
    inflows = [t for t in review_txs if t["needs_review_reason"] == "confirm_income_save_first"]

    total = len(new_accts) + len(dupes) + len(self_txs) + len(low_cat) + len(date_checks) + len(inflows)
    if total == 0:
        return ""

    parts: list[str] = [
        f'<div class="section-head"><h2 class="section-title">{e(ui["needs_review"])}</h2><span class="micro">{total} open</span></div>'
    ]

    if new_accts:
        parts.append(f'<div class="sub-group-label"><span>Accounts</span><span>{len(new_accts)}</span></div>')
        for a in new_accts:
            parts.append(
                f"""<div class="open-row">
                  <div class="open-row-top-stack"><strong>{e(a['display_name'])}</strong><div class="micro">Choose account type (Spending counts in daily pool)</div></div>
                  <div class="chip-row">
                    <form class="inline" action="/accounts/{e(a['id'])}/classify" method="post">
                      <input type="hidden" name="account_type" value="spending">
                      <button type="submit" class="btn-chip">Spending</button>
                    </form>
                    <form class="inline" action="/accounts/{e(a['id'])}/classify" method="post">
                      <input type="hidden" name="account_type" value="savings">
                      <button type="submit" class="btn-chip">Savings</button>
                    </form>
                    <form class="inline" action="/accounts/{e(a['id'])}/classify" method="post">
                      <input type="hidden" name="account_type" value="credit_card">
                      <button type="submit" class="btn-chip">Card</button>
                    </form>
                    <form class="inline" action="/accounts/{e(a['id'])}/classify" method="post">
                      <input type="hidden" name="account_type" value="upi_lite_pocket">
                      <button type="submit" class="btn-chip">UPI Lite</button>
                    </form>
                  </div>
                </div>"""
            )

    if inflows:
        parts.append(f'<div class="sub-group-label"><span>Inflows</span><span>{len(inflows)}</span></div>')
        for t in inflows:
            parts.append(
                f"""<div class="open-row">
                  <div class="open-row-top"><strong>{e(t['payee'])}</strong><span class="num" style="color:var(--green-700);font-weight:600;">+{e(format_inr(int(t['amount_paise'])))}</span></div>
                  <div class="micro" style="margin-bottom:8px;">New credit. Set aside any amount first.</div>
                  <form action="/transactions/{e(t['id'])}/save-first" method="post" style="display:flex;gap:8px;align-items:center;">
                    <input name="set_aside_add" type="text" inputmode="decimal" placeholder="Set aside (₹)" style="height:36px;">
                    <button type="submit" class="btn-chip primary" style="height:36px;flex-shrink:0;">Save first</button>
                  </form>
                  <form action="/transactions/{e(t['id'])}/resolve" method="post" style="margin-top:8px;">
                    <input type="hidden" name="action" value="keep_income">
                    <button type="submit" class="btn-chip">Skip</button>
                  </form>
                </div>"""
            )

    tx_checks = dupes + self_txs + low_cat + date_checks
    if tx_checks:
        parts.append(f'<div class="sub-group-label"><span>Checks</span><span>{len(tx_checks)}</span></div>')
        for t in tx_checks:
            amt = format_inr(int(t["amount_paise"]))
            reason = t["needs_review_reason"]
            if reason == "possible_duplicate":
                peer = peer_lookup.get(str(t["review_ref_id"] or ""))
                cur_meta = f"{t['payee']} ({t['source']}{', ' + t['tx_time_hhmm'] if t['tx_time_hhmm'] else ''})"
                peer_meta = (
                    f"{peer['payee']} ({peer['source']}{', ' + peer['tx_time_hhmm'] if peer['tx_time_hhmm'] else ''})"
                    if peer is not None
                    else "Earlier entry today"
                )
                hint_txt = ""
                if t["confidence_json"]:
                    try:
                        c_data = json.loads(str(t["confidence_json"]))
                        if c_data.get("prism_dup_hint"):
                            hint_txt = f' {e(str(c_data["prism_dup_hint"]))}.'
                    except json.JSONDecodeError:
                        pass
                parts.append(
                    f"""<div class="open-row">
                      <div class="open-row-top"><span><strong>{e(amt)}</strong></span><span class="micro">Duplicate?</span></div>
                      <div class="micro" style="margin-bottom:4px;">1. {e(peer_meta)}</div>
                      <div class="micro" style="margin-bottom:6px;">2. {e(cur_meta)}{hint_txt}</div>
                      <div class="chip-row">
                        <form class="inline" action="/transactions/{e(t['id'])}/resolve" method="post">
                          <input type="hidden" name="action" value="keep_both">
                          <button type="submit" class="btn-chip">Keep both</button>
                        </form>
                        <form class="inline" action="/transactions/{e(t['id'])}/resolve" method="post">
                          <input type="hidden" name="action" value="merge_drop">
                          <button type="submit" class="btn-chip">Same purchase</button>
                        </form>
                      </div>
                    </div>"""
                )
            elif reason == "check_date":
                parts.append(
                    f"""<div class="open-row">
                      <div class="open-row-top"><span><strong>{e(t['payee'])}</strong> ({e(amt)})</span><span class="micro">Check date</span></div>
                      <div class="micro" style="margin-bottom:8px;">Date could not be read; logged on {e(friendly_date(str(t['date_iso'])))}.</div>
                      <div class="chip-row">
                        <form class="inline" action="/transactions/{e(t['id'])}/resolve" method="post">
                          <input type="hidden" name="action" value="keep_date">
                          <button type="submit" class="btn-chip primary">Keep date</button>
                        </form>
                      </div>
                    </div>"""
                )
            elif reason == "low_confidence_category":
                parts.append(
                    f"""<div class="open-row">
                      <div class="open-row-top"><span><strong>{e(t['payee'])}</strong> ({e(amt)})</span><span class="micro">Choose category</span></div>
                      <div class="chip-row">
                        {"".join(f'<form class="inline" action="/transactions/{e(t["id"])}/resolve" method="post"><input type="hidden" name="action" value="cat:{c}"><button type="submit" class="btn-chip">{c}</button></form>' for c in ("Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other"))}
                      </div>
                    </div>"""
                )
            else:
                parts.append(
                    f"""<div class="open-row">
                      <div class="open-row-top-stack"><span><strong>{e(t['payee'])}</strong> ({e(amt)})</span><div class="micro">Did you send this to yourself? Own name match.</div></div>
                      <div class="chip-row">
                        <form class="inline" action="/transactions/{e(t['id'])}/resolve" method="post">
                          <input type="hidden" name="action" value="mark_transfer">
                          <button type="submit" class="btn-chip">Transfer</button>
                        </form>
                        <form class="inline" action="/transactions/{e(t['id'])}/resolve" method="post">
                          <input type="hidden" name="action" value="mark_expense">
                          <button type="submit" class="btn-chip">Spend</button>
                        </form>
                      </div>
                    </div>"""
                )

    return f'<section><div class="section-head"><h2 class="section-title">{e(ui["needs_review"])}</h2><span class="pill warn">{total} open</span></div><div class="group-card">{"".join(parts[1:])}</div></section>'


def _render_date_grouped_activity(
    txs: list[Any],
    accounts_map: dict[str, str] | None = None,
    day_totals_override: dict[str, int] | None = None,
    day_counts_override: dict[str, int] | None = None,
) -> str:
    if not txs:
        return '<div class="empty">No entries yet. Tap Speak below or Type above to add one.</div>'
    acct_lookup = accounts_map or {}
    groups: OrderedDict[str, list[Any]] = OrderedDict()
    for t in txs:
        groups.setdefault(str(t["date_iso"]), []).append(t)

    parts: list[str] = []
    for dt_iso, rows in groups.items():
        if day_totals_override and dt_iso in day_totals_override:
            day_spend = int(day_totals_override[dt_iso])
        else:
            day_spend = sum(
                int(r["amount_paise"])
                for r in rows
                if r["kind"] == "expense" and r["direction"] == "debit"
            )
        total_cnt = (day_counts_override or {}).get(dt_iso, len(rows))
        if day_spend > 0 and total_cnt > len(rows):
            day_total_txt = f"{format_inr(day_spend)} spent (showing {len(rows)} of {total_cnt})"
        elif day_spend > 0:
            day_total_txt = f"{format_inr(day_spend)} spent"
        else:
            day_total_txt = ""
        items_html = ""
        for t in rows:
            is_credit = t["direction"] == "credit"
            is_neutral = t["kind"] in {"transfer", "card_payment", "pocket_topup", "bill_payment"}
            amt_str = (
                f"+{format_inr(int(t['amount_paise']))}"
                if (is_credit and not is_neutral)
                else format_inr(int(t["amount_paise"]))
            )
            amt_cls = "ledger-amt muted" if is_neutral else ("ledger-amt credit" if is_credit else "ledger-amt")
            acct_name = acct_lookup.get(str(t["account_id"] or ""), "")
            kind_label = (
                "Transfer"
                if t["kind"] == "transfer"
                else "Card payment"
                if t["kind"] == "card_payment"
                else "Bill"
                if t["kind"] == "bill_payment"
                else "Top-up"
                if t["kind"] == "pocket_topup"
                else str(t["category"])
            )
            short_acct = acct_name.replace(" Spending", "").replace(" Pocket", "").strip()
            meta_parts = [p for p in (kind_label, short_acct) if p]
            if t["utr"]:
                meta_parts.append("Matched")
            meta_txt = ", ".join(meta_parts)

            avatar_html = upi_row_avatar(
                str(t["payee"]),
                str(t["category"]),
                kind=str(t["kind"]),
                direction=str(t["direction"]),
                account_label=acct_name,
            )
            chev_html = '<span class="ledger-chev" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg></span>'
            items_html += f"""
            <a href="/transactions/{e(t['id'])}/edit" class="ledger-row ledger-edit-link">
              <div class="ledger-left">
                {avatar_html}
                <div class="ledger-mid">
                  <div class="ledger-title">{e(t['payee'])}</div>
                  <div class="ledger-meta">{e(meta_txt)}</div>
                </div>
              </div>
              <div class="ledger-right">
                <div class="{amt_cls}">{e(amt_str)}</div>
              </div>
              {chev_html}
            </a>"""
        parts.append(
            f'<div class="ledger-group">'
            f'<div class="ledger-date-head"><span>{e(friendly_date(dt_iso))}</span><span class="num">{e(day_total_txt)}</span></div>'
            f'{items_html}'
            f'</div>'
        )
    return f'<div class="ledger-list">{"".join(parts)}</div>'


@router.get("/", response_class=HTMLResponse)
async def home(
    request: Request,
    msg: str = "",
    undo_tx: str = "",
    undo_sweep: str = "",
    logged_amt: str = "",
) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        spec = get_lang_spec(lang)
        snap = get_or_lock_today_snapshot(conn, profile)
        accounted = get_money_accounted_for(conn, profile)
        monthly_savings = get_monthly_savings_summary(conn, profile)
        yesterday_leftover = get_yesterday_leftover(conn, profile, snap)
        skipped_total = get_skipped_total_paise(conn, str(profile["id"]))
        due_waits = conn.execute(
            """
            SELECT * FROM buy_decisions
            WHERE profile_id = ? AND decision = 'wait' AND revisit_after_iso <= ?
            ORDER BY revisit_after_iso ASC, created_at ASC
            """,
            (profile["id"], today_iso()),
        ).fetchall()
        accounts = conn.execute(
            "SELECT * FROM accounts WHERE profile_id = ? ORDER BY needs_classification DESC, display_name ASC",
            (profile["id"],),
        ).fetchall()
        review_txs = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? AND needs_review_reason IS NOT NULL ORDER BY date_iso DESC, created_at DESC",
            (profile["id"],),
        ).fetchall()
        recent_txs = conn.execute(
            "SELECT * FROM transactions WHERE profile_id = ? ORDER BY date_iso DESC, created_at DESC LIMIT 3",
            (profile["id"],),
        ).fetchall()
        day_total_rows = conn.execute(
            """
            SELECT date_iso,
                   COUNT(*) AS cnt,
                   COALESCE(SUM(CASE WHEN kind = 'expense' AND direction = 'debit' THEN amount_paise ELSE 0 END), 0) AS spend_paise
            FROM transactions
            WHERE profile_id = ?
            GROUP BY date_iso
            """,
            (profile["id"],),
        ).fetchall()
        day_totals_map = {str(r["date_iso"]): int(r["spend_paise"]) for r in day_total_rows}
        day_counts_map = {str(r["date_iso"]): int(r["cnt"]) for r in day_total_rows}
        promise = conn.execute(
            "SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active' ORDER BY created_at DESC LIMIT 1",
            (profile["id"],),
        ).fetchone()
        pending_inv_count = conn.execute(
            "SELECT COUNT(*) AS c FROM pending_invoices WHERE profile_id = ? AND status = 'pending'",
            (profile["id"],),
        ).fetchone()["c"]
        bill_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM recurring_bills WHERE profile_id = ?",
                (profile["id"],),
            ).fetchall()
        ]
        pip_settings = get_agent_settings(conn, str(profile["id"]))
        dismissals = get_active_dismissals(conn, str(profile["id"]), today_iso())
        facts = load_tx_facts(conn, str(profile["id"]))

    view = snap["view"]
    pview = snap.get("period_view") or {}
    active_period = str(pview.get("period") or "daily")
    if active_period in {"weekly", "monthly"}:
        p_rem = int(pview.get("remaining_paise", view.remaining_today_paise))
        p_open = int(pview.get("opening_paise", view.opening_allowed_paise))
        p_spent = int(pview.get("spent_paise", view.spent_today_paise))
        p_over = bool(pview.get("is_over", False))
        val_txt = format_inr(abs(p_rem)) if p_over else format_inr(p_rem)
        kicker_txt = str(pview.get("kicker") or ui["safe_today"])
        hero_open_paise = p_open
        hero_spent_paise = p_spent
        hero_rem_paise = p_rem
        hero_is_over = p_over
        fixed_lbl_hero = str(pview.get("period_label") or ui["fixed_label"])
        fixed_val_hero = format_inr(p_open)
        spent_val_hero = format_inr(p_spent)
        sub_txt = f"{view.days_remaining} {'day' if view.days_remaining == 1 else 'days'} left"
        _td = date.today()
        if active_period == "monthly":
            import calendar
            _dim = calendar.monthrange(_td.year, _td.month)[1]
            hero_pace_pct: int | None = round((_td.day / max(1, _dim)) * 100)
        else:
            hero_pace_pct = round(((_td.weekday() + 1) / 7) * 100)
    else:
        val_txt = format_inr(abs(view.remaining_today_paise)) if view.is_over else format_inr(view.remaining_today_paise)
        kicker_txt = ui["over_today"] if view.is_over else ui["safe_today"]
        day_word = "day" if view.days_remaining == 1 else "days"
        if snap["cashflow_shape"] == "irregular":
            sub_txt = f"Lasts ~{snap['runway_days']}d at this pace" if snap["runway_days"] is not None else f"{view.days_remaining}-day target"
        else:
            sub_txt = f"{view.days_remaining} {day_word} left"
        hero_open_paise = view.opening_allowed_paise
        hero_spent_paise = view.spent_today_paise
        hero_rem_paise = view.remaining_today_paise
        hero_is_over = view.is_over
        fixed_lbl_hero = "Daily pace" if (snap["cashflow_shape"] == "irregular" and lang == "en-IN") else ui["fixed_label"]
        fixed_val_hero = format_inr(view.opening_allowed_paise)
        spent_val_hero = format_inr(view.spent_today_paise)
        hero_pace_pct = None
    day_word = "day" if view.days_remaining == 1 else "days"
    # Plain-English breakdown matching start-of-day math dynamically
    start_bal = snap["spending_balance_paise"] + view.spent_today_paise
    pool_start_val = view.pool_paise + view.spent_today_paise
    oldest = snap["oldest_balance_age_days"]
    oldest_txt = f"Checked {oldest}d ago" if oldest is not None else ui["pending_check"]
    spending_count = sum(
        1 for a in accounts
        if str(a["account_type"]) in {"spending", "cash_pocket", "upi_lite_pocket"} and not int(a["needs_classification"])
    )
    savings_paise = int(snap["savings_balance_paise"])
    bills_paise = int(snap["committed_bills_paise"])
    unbilled_cc = int(snap["unbilled_cc_paise"])
    target_paise = int(profile["set_aside_target_paise"] or 0) if "set_aside_target_paise" in profile.keys() else 0
    mode_info = income_pattern_label_and_note(
        str(profile["income_pattern"]),
        set_aside_paise=snap["set_aside_paise"],
        opening_allowed_paise=view.opening_allowed_paise,
        cashflow_shape=str(snap["cashflow_shape"]),
        saving_style=str(snap["saving_style"]),
        target_runway_days=int(snap["target_runway_days"]),
        cycle_cap_paise=int(snap["cycle_cap_paise"]),
        floor_amount_paise=int(snap["floor_amount_paise"]),
    )
    goal_summary = str(profile["resolution_goal_summary"] or profile["resolution_text"] or "").strip()

    worth_sum = compute_worth_it_summary(facts)
    brief_en = build_spoken_daily_brief(
        opening_allowed_paise=view.opening_allowed_paise,
        remaining_today_paise=view.remaining_today_paise,
        is_over=view.is_over,
        tomorrow_preview_paise=view.tomorrow_preview_paise,
        days_remaining=view.days_remaining,
        unpaid_bills_paise=bills_paise,
        not_worth_total_paise=worth_sum["not_worth_total_paise"],
        accounted_label=str(accounted["label"]),
    )

    notice = ""
    if msg == "demo_ready":
        notice = ""
    elif msg == "saved":
        undo_btn = (
            f'<form class="inline" action="/transactions/{e(undo_tx)}/undo" method="post">'
            f'<button type="submit" class="btn-chip">{e(ui["undo"])}</button></form>'
            if undo_tx
            else ""
        )
        delta_txt = f"Saved {e(logged_amt)}. " if logged_amt else "Saved. "
        rem_txt = f"{format_inr(abs(view.remaining_today_paise))} over" if view.is_over else f"{format_inr(view.remaining_today_paise)} left"
        notice = f'<div class="toast"><span>{delta_txt}Today {e(rem_txt)}, tomorrow ~{e(format_inr(view.tomorrow_preview_paise))}.</span>{undo_btn}</div>'
    elif msg == "undone":
        notice = '<div class="toast"><span>Entry removed.</span></div>'
    elif msg == "undone_multi":
        notice = '<div class="toast"><span>Entries removed.</span></div>'
    elif msg == "swept":
        undo_sw_btn = (
            f'<form class="inline" action="/goal/sweep/{e(undo_sweep)}/undo" method="post">'
            f'<button type="submit" class="btn-chip">{e(ui["undo"])}</button></form>'
            if undo_sweep
            else ""
        )
        notice = f'<div class="toast"><span>Moved {e(logged_amt)} from yesterday to Set aside.</span>{undo_sw_btn}</div>'
    elif msg == "sweep_undone":
        notice = '<div class="toast"><span>Set aside sweep undone.</span></div>'

    target_date_str = str(profile["set_aside_target_date"] or "").strip() if "set_aside_target_date" in profile.keys() else ""
    aside_sub_html = e(ui["set_aside_sub"])
    goal_progress_html = ""
    goal_pacing = snap["goal_pacing"]
    if target_paise > 0:
        pct_goal = int(goal_pacing["percent"])
        date_html = f'<span class="goal-date-chip" style="white-space:nowrap;">by {e(friendly_date(target_date_str))}</span>' if target_date_str else ""
        aside_sub_html = f"<span>{e(format_inr(snap['set_aside_paise']))} of {e(format_inr(target_paise))}</span> {date_html}"
        pace_line = ""
        if goal_pacing["status"] == "active" and goal_pacing["required_per_day_paise"]:
            day_rounded = round(int(goal_pacing["required_per_day_paise"]) / 100) * 100
            pace_line = f'<div class="micro" style="margin-top:4px;">Need {e(format_inr(day_rounded))}/day</div>'
        elif goal_pacing["status"] == "achieved":
            pace_line = '<div class="micro" style="margin-top:4px;color:var(--green-700);">Goal reached</div>'
        goal_progress_html = (
            f'<div class="cmp-track" style="margin-top:6px;height:5px;"><div class="cmp-bar pos" style="width:{pct_goal}%"></div></div>'
            f'{pace_line}'
        )

    pool_bits = [f"{spending_count} spending accounts"]
    if bills_paise > 0:
        pool_bits.append(f"{format_inr(bills_paise)} bills")
    if unbilled_cc > 0:
        pool_bits.append(f"{format_inr(unbilled_cc)} card dues")
    pool_sub = " · ".join(pool_bits)

    pool_spent_hint = (
        f'<div class="micro" style="margin-top:3px;font-size:10.5px;opacity:0.86;">After {e(format_inr(view.spent_today_paise))} spent today</div>'
        if view.spent_today_paise > 0
        else ""
    )

    savings_note = (
        f'<span>{e(format_inr(savings_paise))} {e(ui["savings_kept_separate"])}</span>'
        if savings_paise > 0
        else ""
    )
    inv_word = "invoice" if pending_inv_count == 1 else "invoices"
    inv_note = (
        f' <a href="/capture?tab=income" class="link-subtle">{pending_inv_count} pending {inv_word} excluded</a>'
        if pending_inv_count
        else ""
    )

    promise_sub = ui["this_week_promise"]
    pe = None
    if promise:
        pe = evaluate_structured_promise(
            dict(promise),
            facts,
            today_date_iso=today_iso(),
            cycle_start_iso=str(snap["cycle_start_iso"]),
            saved_period_paise=int(monthly_savings["total_saved_month_paise"]),
            cap_active=bool(snap["cap_active"]),
            is_good_cycle=snap["is_good_cycle"],
            remaining_today_paise=int(view.remaining_today_paise),
        )
        if pe["summary"]:
            promise_sub = str(pe["summary"])

    bal_rem_days = int(profile["balance_check_interval_days"] if "balance_check_interval_days" in profile.keys() and profile["balance_check_interval_days"] else 30)
    proactive = evaluate_proactive_cards(
        snap=snap,
        txs=facts,
        bills=bill_rows,
        active_promise=dict(promise) if promise else None,
        promise_eval=pe,
        accounted=accounted,
        main_problem=str(profile["main_problem"] or ""),
        today_date_iso=today_iso(),
        dismissals=dismissals,
        enabled=bool(pip_settings.get("proactive_enabled", True)),
        balance_check_interval_days=bal_rem_days,
    )
    proactive_html = ""
    if proactive["top"]:
        tc = proactive["top"]
        more_list = list(proactive["more"])
        more_html = ""
        if more_list:
            more_items = "".join(
                f'<div style="padding-top:6px;border-top:1px solid var(--border);margin-top:6px;">'
                f'<div style="font-size:12.5px;font-weight:600;">{e(m["title"])}</div>'
                f'<div class="micro">{e(m["body"])} <a href="{e(m["cta_href"])}" class="link-subtle">{e(m["cta_label"])}</a></div>'
                f'</div>'
                for m in more_list
            )
            more_html = f'<details style="margin-top:8px;"><summary class="micro">{len(more_list)} more</summary>{more_items}</details>'
        card_cls = "warn-callout" if tc["tone"] == "warn" else "group-card pad"
        proactive_html = (
            f'<div class="{card_cls}" style="margin-top:10px;">'
            f'<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">'
            f'<div style="min-width:0;flex:1;">'
            f'<div style="font-size:13.5px;font-weight:600;color:var(--tx);">{e(tc["title"])}</div>'
            f'<div class="micro" style="margin-top:2px;">{e(tc["body"])}</div>'
            f'</div>'
            f'</div>'
            f'<div class="chip-row" style="margin-top:8px;">'
            f'<a href="{e(tc["cta_href"])}" class="btn-chip primary" style="text-decoration:none;">{e(tc["cta_label"])}</a>'
            f'<form class="inline" action="/proactive/snooze" method="post">'
            f'<input type="hidden" name="rule_key" value="{e(tc["rule_key"])}">'
            f'<input type="hidden" name="entity_id" value="{e(tc["entity_id"])}">'
            f'<button type="submit" class="btn-chip">Snooze 7d</button>'
            f'</form>'
            f'</div>'
            f'{more_html}'
            f'</div>'
        )

    freq_chips = get_frequent_spend_chips(facts, limit=4)
    freq_chips_html = ""
    if freq_chips:
        c_btns = "".join(
            f'<form class="inline" action="/capture/manual" method="post">'
            f'<input type="hidden" name="amount" value="{e(fc["amount_input"])}">'
            f'<input type="hidden" name="payee" value="{e(fc["payee"])}">'
            f'<input type="hidden" name="direction" value="debit">'
            f'<input type="hidden" name="category" value="{e(fc["category"])}">'
            f'<input type="hidden" name="date_iso" value="{e(today_iso())}">'
            f'<button type="submit" class="btn-chip">+ {e(fc["payee"])} {e(fc["amount_label"])}</button>'
            f'</form>'
            for fc in freq_chips
        )
        freq_chips_html = f'<div style="margin-top:10px;"><div class="mono-label" style="margin-bottom:6px;">Quick add</div><div class="chip-row">{c_btns}</div></div>'
    promise_chev = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>'
    ico_promise = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="9 12 11.2 14.2 15.5 9.8"/></svg>'
    p_status_key = str(pe["status"]) if pe else ""
    p_ico_cls = "status-ico warn" if p_status_key in {"near", "crossed"} else "status-ico"
    promise_row = (
        f'<a href="/plan?tab=promises" class="status-row">'
        f'<span class="{p_ico_cls}" aria-hidden="true">{ico_promise}</span>'
        f'<div class="status-row-body">'
        f'<div class="status-row-title">{e(promise["text"])}</div>'
        f'<div class="status-row-sub">{e(promise_sub)}</div>'
        f'</div>'
        f'<span class="status-row-chev">{promise_chev}</span></a>'
        if promise
        else f'<a href="/plan?tab=promises" class="status-row">'
        f'<span class="status-ico" aria-hidden="true">{ico_promise}</span>'
        f'<div class="status-row-body">'
        f'<div class="status-row-title">Set a weekly promise</div>'
        f'<div class="status-row-sub">Track one habit or spending limit</div>'
        f'</div>'
        f'<span class="status-row-chev">{promise_chev}</span></a>'
    )

    goal_bar = (
        f"""<div class="goal-anchor">
          <div class="goal-anchor-main">
            <span class="sparkle-ico" style="margin-top:2px;">{SPARKLE_SVG}</span>
            <strong>{e(goal_summary)}</strong>
          </div>
          <span class="pill" style="flex-shrink:0;">{e(mode_info['label'])}</span>
        </div>"""
        if goal_summary
        else ""
    )

    audio_btn_html = (
        f'<button type="button" id="listenBtn" class="hero-audio-btn" aria-label="{e(ui["listen_brief"])}" title="{e(ui["listen_brief"])}">{SPEAKER_SVG}</button>'
        if spec.bulbul_supported
        else ""
    )
    audio_player_html = (
        '<div id="audioStatus" class="micro" style="margin-bottom:4px;"></div>'
        '<audio id="briefAudio" style="display:none;width:100%;margin-bottom:10px;" controls></audio>'
        if spec.bulbul_supported
        else f'<div class="micro" style="margin-bottom:8px;">{e(ui["brief_urdu_note"])}</div>'
    )

    accounts_map = {str(a["id"]): str(a["display_name"]) for a in accounts}
    tx_lookup = {str(t["id"]): t for t in recent_txs}
    audio_js = """
    <script>
    (function() {
      try { sessionStorage.removeItem('pocksy_onb_draft_v1'); } catch (_e) {}
      const calcBtn = document.getElementById('calcToggleBtn');
      const calcSheet = document.getElementById('calcSheet');
      if (calcBtn && calcSheet) {
        calcBtn.addEventListener('click', () => {
          const open = calcSheet.hasAttribute('hidden');
          if (open) calcSheet.removeAttribute('hidden');
          else calcSheet.setAttribute('hidden', '');
          calcBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        });
      }
      const btn = document.getElementById('listenBtn');
      const st = document.getElementById('audioStatus');
      const player = document.getElementById('briefAudio');
      if (!btn || !player) return;
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        st.textContent = 'Generating audio brief...';
        try {
          const resp = await fetch('/brief/audio', { method: 'POST' });
          const data = await resp.json();
          if (!resp.ok || !data.ok) {
            st.textContent = data.error || 'Audio brief unavailable.';
            btn.disabled = false;
            return;
          }
          player.src = 'data:' + (data.mime || 'audio/wav') + ';base64,' + data.audio_base64;
          player.style.display = 'block';
          player.play().catch(() => {});
          st.textContent = '';
        } catch (err) {
          st.textContent = 'Could not reach the server. Try again.';
        }
        btn.disabled = false;
      });
    })();
    </script>"""

    overdue_banner = ""
    if snap.get("is_inflow_overdue"):
        cyc = int(snap.get("cycle_days") or 30)
        overdue_banner = f"""
        <div class="warn-callout" style="margin-bottom:12px;">
          <div style="font-weight:600;margin-bottom:8px;">Has your money arrived? Until you tell me, I'm spreading this over {cyc} days.</div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
            <a href="/capture?tab=income" class="btn-chip primary" style="text-decoration:none;">Log income</a>
            <form action="/profile/inflow-date" method="post" style="display:flex;gap:6px;align-items:center;">
              <input name="next_inflow_date" type="date" value="{e(str(profile['next_inflow_date']))}" aria-label="Change date" style="height:32px;padding:0 8px;width:auto;" required>
              <button type="submit" class="btn-chip">Change date</button>
            </form>
          </div>
        </div>"""

    sweep_card_html = ""
    if yesterday_leftover:
        amt_s = format_inr(yesterday_leftover["amount_paise"])
        before_p = int(yesterday_leftover["before_daily_paise"])
        after_p = int(yesterday_leftover["after_daily_paise"])
        sweep_sub_txt = f"Unspent · {friendly_date(str(yesterday_leftover['for_date_iso']))}"
        if abs(before_p - after_p) >= 100:
            sweep_sub_txt += f" · Daily {format_inr(before_p)} to {format_inr(after_p)}"
        sweep_card_html = f"""
        <div class="sweep-card">
          <div class="sweep-card-body">
            <div class="sweep-card-title">Set aside {e(amt_s)}?</div>
            <div class="micro">{e(sweep_sub_txt)}</div>
          </div>
          <form action="/goal/sweep" method="post" class="inline">
            <input type="hidden" name="for_date_iso" value="{e(yesterday_leftover['for_date_iso'])}">
            <button type="submit" class="sweep-card-btn">Set aside</button>
          </form>
        </div>"""

    due_waits_html = ""
    if due_waits:
        wait_cards = []
        for w in due_waits:
            w_amt_rupees = paise_to_input(int(w["amount_paise"]))
            buy_url = f"/buy/confirm?amount={quote(w_amt_rupees)}&item={quote(str(w['item_name']))}&wait_id={quote(str(w['id']))}"
            wait_cards.append(
                f"""<div class="open-row">
                  <div class="open-row-top">
                    <span><strong>{e(w['item_name'])}</strong> ({e(format_inr(int(w['amount_paise'])))})</span>
                    <span class="micro">Asked 2 days ago</span>
                  </div>
                  <div class="chip-row">
                    <a href="{buy_url}" class="btn-chip primary" style="text-decoration:none;">Buy</a>
                    <form class="inline" action="/buy/skip" method="post">
                      <input type="hidden" name="item_name" value="{e(w['item_name'])}">
                      <input type="hidden" name="amount" value="{e(w_amt_rupees)}">
                      <input type="hidden" name="wait_id" value="{e(w['id'])}">
                      <button type="submit" class="btn-chip">Skip</button>
                    </form>
                  </div>
                </div>"""
            )
        due_waits_html = f'<section><div class="section-head"><h2 class="section-title">Waiting purchases</h2></div><div class="group-card">{"".join(wait_cards)}</div></section>'

    skipped_note = (
        f'<a href="/buy" class="link-subtle">{e(format_inr(skipped_total))} you chose not to spend</a>'
        if skipped_total > 0
        else ""
    )
    meta_strip_html = (
        f'<div class="meta-strip" style="margin:8px 0;padding:8px 12px;background:var(--sf-white);border:1px solid var(--st);border-radius:12px;">{savings_note}{skipped_note}</div>'
        if (savings_note or skipped_note)
        else ""
    )

    sw_m = int(monthly_savings["swept_month_paise"])
    lk_m = int(monthly_savings["locked_month_paise"])
    tot_m = int(monthly_savings["total_saved_month_paise"])
    sa_m = int(monthly_savings["set_aside_paise"])
    av_m = int(monthly_savings["skipped_month_paise"])
    saved_sub_parts = []
    if lk_m > 0:
        saved_sub_parts.append(f"{format_inr(lk_m)} set aside")
    if sw_m > 0:
        saved_sub_parts.append(f"{format_inr(sw_m)} leftover")
    saved_sub_parts.append(f"{format_inr(sa_m)} total saved")
    if av_m > 0:
        saved_sub_parts.append(f"{format_inr(av_m)} skipped in Buy?")
    saved_month_row = (
        f'<a href="/review?tab=bills" class="strip-link">'
        f'<span class="saved-dot-ico" aria-hidden="true">₹</span>'
        f'<div class="strip-body">'
        f'<div class="strip-title">Saved in {e(monthly_savings["month_label"])}: {e(format_inr(tot_m))}</div>'
        f'<div class="strip-sub">{e(" · ".join(saved_sub_parts))}</div>'
        f'</div>'
        f'<span class="strip-action">Goals</span></a>'
    )

    ico_limit = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>'
    cap_strip_html = ""
    if snap["cap_active"]:
        cap_zone = str(snap["cap_zone"])
        if cap_zone == "over":
            cap_status = f"{format_inr(abs(int(snap['cap_remaining_paise'])))} over limit"
            cap_cls = "warn"
            cap_ico_cls = "status-ico warn"
        elif cap_zone == "buffer":
            cap_status = f"In buffer · {format_inr(int(snap['cap_buffer_remaining_paise']))} left"
            cap_cls = "warn"
            cap_ico_cls = "status-ico warn"
        else:
            cap_status = "On track"
            cap_cls = "pos"
            cap_ico_cls = "status-ico"
        cap_strip_html = (
            f'<a href="/plan?tab=goals" class="status-row status-row-meter">'
            f'<span class="{cap_ico_cls}" aria-hidden="true">{ico_limit}</span>'
            f'<div class="status-row-body">'
            f'<div class="status-row-top">'
            f'<span class="status-row-title">Spending limit</span>'
            f'<span class="status-row-val num">{e(format_inr(int(snap["cap_committed_total_paise"])))} <span class="muted">/ {e(format_inr(int(snap["cycle_cap_paise"])))}</span></span>'
            f'</div>'
            f'<div class="status-meter"><div class="status-meter-fill {cap_cls}" style="width:{max(2, min(100, int(snap["cap_used_pct"])))}%"></div></div>'
            f'<div class="status-row-sub">{e(cap_status)}</div>'
            f'</div>'
            f'<span class="status-row-chev">{promise_chev}</span>'
            f'</a>'
        )
    elif snap["saving_style"] == "balance_floor" and int(snap.get("balance_floor_paise") or 0) > 0:
        fl_p = int(snap.get("balance_floor_paise") or 0)
        bal_now = int(snap["spending_balance_paise"])
        cushion = bal_now - fl_p
        fl_ico_cls = "status-ico warn" if cushion < 0 else "status-ico"
        fl_txt = f"{format_inr(abs(cushion))} below floor" if cushion < 0 else f"{format_inr(cushion)} above floor"
        cap_strip_html = (
            f'<a href="/review?tab=balances" class="status-row">'
            f'<span class="{fl_ico_cls}" aria-hidden="true">{ico_limit}</span>'
            f'<div class="status-row-body">'
            f'<div class="status-row-top">'
            f'<span class="status-row-title">Balance floor</span>'
            f'<span class="status-row-val num">{e(format_inr(fl_p))}</span>'
            f'</div>'
            f'<div class="status-row-sub">{e(fl_txt)}</div>'
            f'</div>'
            f'<span class="status-row-chev">{promise_chev}</span>'
            f'</a>'
        )
    elif snap["save_first_target_paise"] > 0:
        lk_cyc = int(snap["locked_this_cycle_paise"])
        sf_t = int(snap["save_first_target_paise"])
        sf_rem = max(0, sf_t - lk_cyc)
        sf_pct_done = min(100, round((lk_cyc * 100) / sf_t))
        lock_amt = min(sf_rem, max(0, int(snap["cash_pool_paise"])))
        lock_cta = (
            f'<form class="inline" action="/goal/lock-target" method="post" style="margin-top:8px;">'
            f'<input type="hidden" name="amount_paise" value="{lock_amt}">'
            f'<button type="submit" class="btn-chip primary">Lock {e(format_inr(lock_amt))} now</button></form>'
            if sf_rem > 0 and lock_amt > 0
            else ""
        )
        cap_strip_html = (
            f'<div class="status-row status-row-meter">'
            f'<span class="status-ico" aria-hidden="true">{ico_limit}</span>'
            f'<div class="status-row-body">'
            f'<div class="status-row-top">'
            f'<span class="status-row-title">Set aside this cycle</span>'
            f'<span class="status-row-val num">{e(format_inr(lk_cyc))} <span class="muted">/ {e(format_inr(sf_t))}</span></span>'
            f'</div>'
            f'<div class="status-meter"><div class="status-meter-fill pos" style="width:{sf_pct_done}%"></div></div>'
            f'{lock_cta}'
            f'</div>'
            f'</div>'
        )

    goals_plan = snap["goals_plan"]
    goals_strip_html = ""
    if int(goals_plan["active_count"]) > 0:
        g_short = int(goals_plan["shortfall_per_day_paise"])
        g_sub = (
            f"Need {format_inr(int(goals_plan['total_required_per_day_paise']))}/day ({format_inr(g_short)}/day short)"
            if g_short > 0
            else f"Need {format_inr(int(goals_plan['total_required_per_day_paise']))}/day"
        )
        goals_strip_html = (
            f'<a href="/review?tab=bills" class="strip-link">'
            f'<span class="saved-dot-ico" aria-hidden="true">◎</span>'
            f'<div class="strip-body">'
            f'<div class="strip-title">{goals_plan["active_count"]} active goal{"s" if int(goals_plan["active_count"]) != 1 else ""}</div>'
            f'<div class="strip-sub">{e(g_sub)}</div>'
            f'</div>'
            f'<span class="strip-action">Open</span></a>'
        )

    calc_rows_html = [
        f'<div class="calc-row"><span>Balance at start</span><strong>{e(format_inr(start_bal))}</strong></div>'
    ]
    if snap["set_aside_paise"] > 0:
        calc_rows_html.append(
            f'<div class="calc-row is-deduct"><span>Set aside</span><span class="num">−{e(format_inr(snap["set_aside_paise"]))}</span></div>'
        )
    if snap["committed_bills_paise"] > 0:
        calc_rows_html.append(
            f'<div class="calc-row is-deduct"><span>Upcoming bills</span><span class="num">−{e(format_inr(snap["committed_bills_paise"]))}</span></div>'
        )
    if snap["unbilled_cc_paise"] > 0:
        calc_rows_html.append(
            f'<div class="calc-row is-deduct"><span>Card dues</span><span class="num">−{e(format_inr(snap["unbilled_cc_paise"]))}</span></div>'
        )
    if snap["cap_active"]:
        cap_start_paise = int(snap["cap_remaining_paise"]) + int(view.spent_today_paise)
        calc_rows_html.append(
            f'<div class="calc-row is-deduct"><span>Limit cap (start)</span><span class="num">{e(format_inr(cap_start_paise))}</span></div>'
        )
    calc_rows_html.append(
        f'<div class="calc-row is-subtotal"><span>Available to spend</span><strong>{e(format_inr(pool_start_val))}</strong></div>'
    )
    calc_rows_html.append(
        f'<div class="calc-row"><span>÷ {view.days_remaining} {day_word}</span><strong>{e(format_inr(view.opening_allowed_paise))}/day</strong></div>'
    )
    if snap["cap_active"] and active_period == "monthly":
        calc_rows_html = [
            f'<div class="calc-row"><span>Monthly spending limit</span><strong>{e(format_inr(int(snap["cycle_cap_paise"])))}</strong></div>',
        ]
        if int(snap["cycle_spent_paise"]) > 0:
            calc_rows_html.append(
                f'<div class="calc-row is-deduct"><span>Spent this cycle</span><span class="num">−{e(format_inr(int(snap["cycle_spent_paise"])))}</span></div>'
            )
        if snap["committed_bills_paise"] > 0:
            calc_rows_html.append(
                f'<div class="calc-row is-deduct"><span>Upcoming bills</span><span class="num">−{e(format_inr(snap["committed_bills_paise"]))}</span></div>'
            )
        final_cls = "calc-row is-final is-over" if hero_is_over else "calc-row is-final"
        final_lbl = "Over this month" if hero_is_over else "Left this month"
        final_val = f"−{format_inr(abs(hero_rem_paise))}" if hero_is_over else format_inr(hero_rem_paise)
        calc_rows_html.append(
            f'<div class="{final_cls}"><span>{final_lbl}</span><strong>{e(final_val)}</strong></div>'
        )
    elif active_period in {"weekly", "monthly"}:
        period_lbl = "month" if active_period == "monthly" else "week"
        if hero_spent_paise > 0:
            calc_rows_html.append(
                f'<div class="calc-row is-deduct"><span>Spent this {period_lbl}</span><span class="num">−{e(format_inr(hero_spent_paise))}</span></div>'
            )
        final_cls = "calc-row is-final is-over" if hero_is_over else "calc-row is-final"
        final_lbl = f"Over this {period_lbl}" if hero_is_over else f"Left this {period_lbl}"
        final_val = f"−{format_inr(abs(hero_rem_paise))}" if hero_is_over else format_inr(hero_rem_paise)
        calc_rows_html.append(
            f'<div class="{final_cls}"><span>{final_lbl}</span><strong>{e(final_val)}</strong></div>'
        )
    else:
        if view.spent_today_paise > 0:
            calc_rows_html.append(
                f'<div class="calc-row is-deduct"><span>Spent today</span><span class="num">−{e(format_inr(view.spent_today_paise))}</span></div>'
            )
        final_cls = "calc-row is-final is-over" if view.is_over else "calc-row is-final"
        final_lbl = "Over today" if view.is_over else "Left today"
        final_val = f"−{format_inr(abs(view.remaining_today_paise))}" if view.is_over else format_inr(view.remaining_today_paise)
        calc_rows_html.append(
            f'<div class="{final_cls}"><span>{final_lbl}</span><strong>{e(final_val)}</strong></div>'
        )
    acct_cnt_lbl = f"{len([a for a in accounts if str(a['account_type']) in {'spending', 'cash_pocket', 'upi_lite_pocket'}])} spending accounts"
    calc_foot_html = f'{e(acct_cnt_lbl)} · Set each morning'
    if target_paise > 0 and aside_sub_html:
        calc_foot_html += f' · {aside_sub_html}'
    calc_panel_html = f"""
      <div id="calcSheet" class="calc-sheet" hidden>
        {"".join(calc_rows_html)}
        <div class="calc-foot-note">{calc_foot_html}{inv_note}</div>
      </div>"""
    chevron_svg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>'

    glance_bits: list[str] = []
    if accounted["percent"] is not None:
        glance_bits.append(f"{accounted['percent']}% checked")
    if yesterday_leftover:
        glance_bits.append(f"Sweep {format_inr(yesterday_leftover['amount_paise'])}")
    elif tot_m > 0:
        glance_bits.append(f"{format_inr(tot_m)} saved")
    glance_summary = " · ".join(glance_bits) if glance_bits else "More"

    glance_html = f"""
      <details class="opt-extras" style="margin-top:12px;">
        <summary><span>At a glance · {e(glance_summary)}</span>{chevron_svg}</summary>
        <div style="margin-top:10px;">
          {sweep_card_html}
          {proactive_html}
          {cap_strip_html}
          {freq_chips_html}
          {goals_strip_html}
          {saved_month_row}
          {meta_strip_html}
          {goal_bar}
          <a href="/review?tab=balances" class="strip-link">
            {render_mini_ring(accounted['percent'])}
            <div class="strip-body">
              <div class="strip-title">{e(accounted['label'])}</div>
              <div class="strip-sub">{e(oldest_txt)}</div>
            </div>
            <span class="strip-action">{e(ui['check_balances_cta'])}</span>
          </a>
          {promise_row}
        </div>
      </details>"""

    top_proactive = proactive["top"]
    reconcile_card = proactive.get("reconcile_card")
    if top_proactive and int(top_proactive.get("priority") or 99) <= 40:
        contextual_prompt_html = proactive_html
    else:
        contextual_prompt_html = sweep_card_html or (proactive_html if (not reconcile_card or top_proactive != reconcile_card) else "")

    reconcile_notice_html = ""
    if reconcile_card and not (top_proactive and top_proactive.get("rule_key") == "stale_balance_check" and int(top_proactive.get("priority") or 99) <= 40):
        rc_ico = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/></svg>'
        reconcile_notice_html = (
            f'<div class="reconcile-notice" role="status">'
            f'<div class="reconcile-notice-main">'
            f'<span class="reconcile-notice-ico" aria-hidden="true">{rc_ico}</span>'
            f'<div style="min-width:0;flex:1;">'
            f'<div class="reconcile-notice-title">{e(reconcile_card["title"])}</div>'
            f'<div class="micro">{e(reconcile_card["body"])}</div>'
            f'</div>'
            f'</div>'
            f'<div class="chip-row" style="margin-top:8px;">'
            f'<a href="{e(reconcile_card["cta_href"])}" class="btn-chip primary" style="text-decoration:none;">{e(reconcile_card["cta_label"])}</a>'
            f'<form class="inline" action="/proactive/snooze" method="post">'
            f'<input type="hidden" name="rule_key" value="stale_balance_check">'
            f'<input type="hidden" name="entity_id" value="balances">'
            f'<button type="submit" class="btn-chip">Snooze 7d</button>'
            f'</form>'
            f'</div>'
            f'</div>'
        )
    review_banner_html = _render_review_banner(accounts, review_txs)

    ico_scan = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2"/><line x1="7" y1="12" x2="17" y2="12"/></svg>'
    ico_type = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/></svg>'
    ico_inc = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/></svg>'
    ico_buy_lg = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h12M6 8h12M6 13h3a4 4 0 0 0 0-8M14 21l-5-8"/></svg>'
    ico_logs = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>'
    ico_dues = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/></svg>'
    ico_acct = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/></svg>'
    ico_ins = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>'

    capture_row_html = f"""
    <section class="home-cap-grid" aria-label="Quick capture">
      <a href="/capture?tab=shot" class="home-cap-tile"><span class="home-cap-ico">{ico_scan}</span><span class="home-cap-lbl">Receipt</span></a>
      <a href="/capture?tab=type" class="home-cap-tile"><span class="home-cap-ico">{ico_type}</span><span class="home-cap-lbl">Type</span></a>
      <a href="/capture?tab=income" class="home-cap-tile"><span class="home-cap-ico">{ico_inc}</span><span class="home-cap-lbl">Income</span></a>
      <a href="/buy" class="home-cap-tile"><span class="home-cap-ico">{ico_buy_lg}</span><span class="home-cap-lbl">Buy?</span></a>
    </section>"""

    quick_pills_html = f"""
    <nav class="home-util-grid" aria-label="Quick links">
      <a href="/logs" class="home-util-tile"><span class="home-util-ico">{ico_logs}</span><span class="home-util-lbl">Transactions</span></a>
      <a href="/dues" class="home-util-tile"><span class="home-util-ico">{ico_dues}</span><span class="home-util-lbl">Dues</span></a>
      <a href="/review?tab=balances" class="home-util-tile"><span class="home-util-ico">{ico_acct}</span><span class="home-util-lbl">Balances</span></a>
      <a href="/review?tab=insights" class="home-util-tile"><span class="home-util-ico">{ico_ins}</span><span class="home-util-lbl">Insights</span></a>
    </nav>"""

    status_sheet_html = f'<section class="home-status-sheet" aria-label="Progress">{cap_strip_html}{promise_row}{review_banner_html}</section>'

    how_btn_html = f'<button type="button" id="calcToggleBtn" class="calc-toggle-link" aria-expanded="false" aria-controls="calcSheet"><span>How this works</span>{chevron_svg}</button>'
    first_step_html = ""
    if not recent_txs and not bool(profile["is_demo"]):
        first_step_html = (
            '<div class="sweep-card" style="margin-top:10px;">'
            '<div class="sweep-card-body">'
            '<div class="sweep-card-title">Log your first spend</div>'
            '<div class="micro">Try typing "₹40 chai" or importing a bank statement.</div>'
            '</div>'
            '<a href="/capture?tab=type" class="sweep-card-btn" style="text-decoration:none;">Add entry</a>'
            '</div>'
        )

    urdu_brief_txt = ""
    if not spec.bulbul_supported:
        try:
            with get_conn() as ur_conn:
                urdu_brief_txt = await translate_and_cache(ur_conn, brief_en, target_lang=lang, source_lang="en-IN", has_key=sarvam_configured())
        except Exception:  # noqa: BLE001
            urdu_brief_txt = brief_en

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/")}
    {notice}
    {overdue_banner}
    {first_step_html}

    <section>
      {render_allowance_ruler(
          opening_paise=hero_open_paise,
          spent_paise=hero_spent_paise,
          remaining_paise=hero_rem_paise,
          is_over=hero_is_over,
          kicker=kicker_txt,
          value_text=val_txt,
          sub_text=sub_txt,
          fixed_label=fixed_lbl_hero,
          spent_label=ui['spent_label'],
          fixed_value=fixed_val_hero,
          spent_value=spent_val_hero,
          action_html=audio_btn_html,
          footer_action_html=how_btn_html,
          pace_pct=hero_pace_pct,
      )}
      {calc_panel_html}
      {audio_player_html}
    </section>

    {capture_row_html}
    {quick_pills_html}

    {status_sheet_html}
    {contextual_prompt_html}
    {reconcile_notice_html}
    {due_waits_html}

    <section style="margin-top:8px;">
      <div class="section-head">
        <h2 class="section-title">Recent</h2>
        <a class="link-subtle" href="/logs">See all</a>
      </div>
      {_render_date_grouped_activity(recent_txs, accounts_map, day_totals_map, day_counts_map)}
    </section>
    {f'<div class="group-card pad" style="margin-top:14px;font-size:12.5px;color:var(--tx-2);">{e(urdu_brief_txt or brief_en)}</div>' if not spec.bulbul_supported else ''}
    """
    return render_page(
        "Pocksy",
        body,
        active_tab="home",
        page_class="home",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=audio_js,
    )


@router.post("/brief/audio")
async def brief_audio(request: Request) -> JSONResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Complete setup first."}, status_code=400)
        lang = get_active_display_lang(conn, profile, session_token=token)
        spec = get_lang_spec(lang)
        if not spec.bulbul_supported:
            return JSONResponse({"ok": False, "error": f"Audio brief is unavailable for {spec.name}."}, status_code=400)
        if not sarvam_configured():
            return JSONResponse({"ok": False, "error": "Add SARVAM_API_KEY in .env.local to generate audio."}, status_code=400)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return JSONResponse({"ok": False, "error": quota_err}, status_code=429)
        snap = get_or_lock_today_snapshot(conn, profile)
        accounted = get_money_accounted_for(conn, profile)
        facts = load_tx_facts(conn, str(profile["id"]))
        worth_sum = compute_worth_it_summary(facts)
        brief_en = build_spoken_daily_brief(
            opening_allowed_paise=snap["view"].opening_allowed_paise,
            remaining_today_paise=snap["view"].remaining_today_paise,
            is_over=snap["view"].is_over,
            tomorrow_preview_paise=snap["view"].tomorrow_preview_paise,
            days_remaining=snap["view"].days_remaining,
            unpaid_bills_paise=snap["committed_bills_paise"],
            not_worth_total_paise=worth_sum["not_worth_total_paise"],
            accounted_label=str(accounted["label"]),
        )
        spoken_text = await translate_and_cache(conn, brief_en, target_lang=lang, source_lang="en-IN", has_key=True)
    res = await synthesize_speech_bulbul(spoken_text, language_code=lang)
    if not res.get("ok"):
        return JSONResponse(res, status_code=502)
    return JSONResponse({**res, "text_preview": spoken_text})


@router.post("/accounts/{account_id}/classify")
async def classify_account(request: Request, account_id: str, account_type: str = Form(...)) -> RedirectResponse:
    if account_type not in {"spending", "savings", "credit_card", "cash_pocket", "upi_lite_pocket"}:
        raise HTTPException(status_code=400, detail="Invalid account type")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        cur = conn.execute(
            "UPDATE accounts SET account_type = ?, needs_classification = 0 WHERE id = ? AND profile_id = ?",
            (account_type, account_id, profile["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


@router.post("/transactions/{tx_id}/resolve")
async def resolve_transaction(request: Request, tx_id: str, action: str = Form(...)) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        owned = conn.execute(
            "SELECT id FROM transactions WHERE id = ? AND profile_id = ?",
            (tx_id, profile["id"]),
        ).fetchone()
        if not owned:
            raise HTTPException(status_code=404, detail="Transaction not found")
        if action in {"keep_both", "keep_date"}:
            conn.execute("UPDATE transactions SET needs_review_reason = NULL WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
        elif action in {"merge_drop", "same_purchase"}:
            dup_row = conn.execute(
                "SELECT * FROM transactions WHERE id = ? AND profile_id = ?",
                (tx_id, profile["id"]),
            ).fetchone()
            keep_id = str(dup_row["review_ref_id"]) if dup_row and dup_row["review_ref_id"] else ""
            keep_row = (
                conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND profile_id = ?",
                    (keep_id, profile["id"]),
                ).fetchone()
                if keep_id
                else None
            )
            if dup_row is not None and keep_row is not None:
                # Copy over UTR, account, receipt, time, and confidence from the screenshot onto the kept row.
                conn.execute(
                    """
                    UPDATE transactions
                    SET utr = COALESCE(NULLIF(utr, ''), ?),
                        account_id = COALESCE(account_id, ?),
                        receipt_file_path = COALESCE(NULLIF(receipt_file_path, ''), ?),
                        tx_time_hhmm = COALESCE(NULLIF(tx_time_hhmm, ''), ?),
                        confidence_json = COALESCE(NULLIF(confidence_json, ''), ?),
                        needs_review_reason = CASE WHEN review_ref_id = ? THEN NULL ELSE needs_review_reason END
                    WHERE id = ? AND profile_id = ?
                    """,
                    (
                        dup_row["utr"],
                        dup_row["account_id"],
                        dup_row["receipt_file_path"],
                        dup_row["tx_time_hhmm"],
                        dup_row["confidence_json"],
                        tx_id,
                        keep_id,
                        profile["id"],
                    ),
                )
                conn.execute(
                    "UPDATE capture_jobs SET linked_tx_id = ?, tx_action = 'merged' WHERE linked_tx_id = ? AND profile_id = ?",
                    (keep_id, tx_id, profile["id"]),
                )
            conn.execute("DELETE FROM transactions WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
        elif action == "mark_transfer":
            t_row = conn.execute(
                "SELECT id, review_ref_id, amount_paise, date_iso, direction FROM transactions WHERE id = ? AND profile_id = ?",
                (tx_id, profile["id"]),
            ).fetchone()
            conn.execute("UPDATE transactions SET kind = 'transfer', needs_review_reason = NULL WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
            if t_row and t_row["review_ref_id"]:
                opp = "credit" if str(t_row["direction"]) == "debit" else "debit"
                conn.execute(
                    """
                    UPDATE transactions
                    SET kind = 'transfer', needs_review_reason = NULL
                    WHERE id = ? AND profile_id = ? AND amount_paise = ? AND date_iso = ? AND direction = ?
                    """,
                    (t_row["review_ref_id"], profile["id"], t_row["amount_paise"], t_row["date_iso"], opp),
                )
            recalculate_today_snapshot(conn, str(profile["id"]))
        elif action == "mark_expense":
            conn.execute("UPDATE transactions SET kind = 'expense', needs_review_reason = NULL WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
        elif action == "keep_income":
            conn.execute("UPDATE transactions SET kind = 'income', needs_review_reason = NULL WHERE id = ? AND profile_id = ?", (tx_id, profile["id"]))
        elif action.startswith("cat:"):
            cat = action[4:]
            if cat in {"Food", "Transport", "Bills", "Shopping", "Study", "Health", "Other"}:
                conn.execute("UPDATE transactions SET category = ?, needs_review_reason = NULL WHERE id = ? AND profile_id = ?", (cat, tx_id, profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


@router.post("/profile/inflow-date")
async def update_inflow_date(request: Request, next_inflow_date: str = Form(...)) -> RedirectResponse:
    raw = next_inflow_date.strip()
    try:
        date.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter a valid date (YYYY-MM-DD).") from exc
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        conn.execute(
            "UPDATE profiles SET next_inflow_date = ? WHERE id = ?",
            (raw, profile["id"]),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


@router.post("/transactions/{tx_id}/save-first")
async def save_first_income(request: Request, tx_id: str, set_aside_add: str = Form(default="0")) -> RedirectResponse:
    add_paise = parse_inr_to_paise(set_aside_add) or 0
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        tx = conn.execute(
            "SELECT id, profile_id FROM transactions WHERE id = ? AND profile_id = ?",
            (tx_id, profile["id"]),
        ).fetchone()
        if not tx:
            raise HTTPException(status_code=404, detail="Transaction not found")
        _, was_overdue = _days_until_with_status(
            str(profile["next_inflow_date"]),
            today_iso(),
            int(profile["cycle_days"] or 30),
        )
        conn.execute(
            "UPDATE profiles SET set_aside_paise = set_aside_paise + ? WHERE id = ?",
            (add_paise, profile["id"]),
        )
        if add_paise > 0:
            record_savings_lock(conn, str(profile["id"]), add_paise, kind="inflow_lock", note="Saved from incoming credit")
        conn.execute(
            "UPDATE transactions SET kind = 'income', needs_review_reason = NULL WHERE id = ? AND profile_id = ?",
            (tx_id, profile["id"]),
        )
        if was_overdue or add_paise > 0:
            recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=saved", status_code=303)


@router.post("/transactions/{tx_id}/undo")
async def undo_transaction(request: Request, tx_id: str) -> RedirectResponse:
    ids = [part.strip() for part in tx_id.split(",") if part.strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="Invalid transaction ID")
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        placeholders = ",".join("?" for _ in ids)
        linked_rows = conn.execute(
            f"SELECT linked_bill_id, linked_buy_decision_id FROM transactions WHERE profile_id = ? AND id IN ({placeholders})",
            (profile["id"], *ids),
        ).fetchall()
        cur = conn.execute(
            f"DELETE FROM transactions WHERE profile_id = ? AND id IN ({placeholders})",
            (profile["id"], *ids),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction not found")
        for lr in linked_rows:
            if lr["linked_bill_id"]:
                conn.execute(
                    "UPDATE recurring_bills SET is_paid = 0 WHERE id = ? AND profile_id = ?",
                    (lr["linked_bill_id"], profile["id"]),
                )
            if lr["linked_buy_decision_id"]:
                conn.execute(
                    "UPDATE buy_decisions SET decision = 'wait' WHERE id = ? AND profile_id = ?",
                    (lr["linked_buy_decision_id"], profile["id"]),
                )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    flag = "undone_multi" if cur.rowcount > 1 else "undone"
    return RedirectResponse(url=f"/?msg={flag}", status_code=303)


@router.post("/proactive/snooze")
async def snooze_proactive_route(
    request: Request,
    rule_key: str = Form(...),
    entity_id: str = Form(...),
) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        snooze_proactive_rule(conn, str(profile["id"]), rule_key.strip(), entity_id.strip(), days=7)
        conn.commit()
    return RedirectResponse(url="/", status_code=303)


@router.post("/goal/lock-target")
async def lock_save_first_target(request: Request, amount_paise: int = Form(...)) -> RedirectResponse:
    safe_amt = max(0, int(amount_paise or 0))
    if safe_amt <= 0:
        return RedirectResponse(url="/", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        snap = get_or_lock_today_snapshot(conn, profile)
        allowed = min(safe_amt, max(0, int(snap["cash_pool_paise"])))
        if allowed <= 0:
            return RedirectResponse(url="/", status_code=303)
        conn.execute(
            "UPDATE profiles SET set_aside_paise = set_aside_paise + ? WHERE id = ?",
            (allowed, profile["id"]),
        )
        record_savings_lock(conn, str(profile["id"]), allowed, kind="inflow_lock", note="Locked cycle target")
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url=f"/?msg=saved&logged_amt={quote(format_inr(allowed))}", status_code=303)


@router.post("/goal/sweep")
async def sweep_yesterday_leftover(request: Request, for_date_iso: str = Form(default="")) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        snap = get_or_lock_today_snapshot(conn, profile)
        leftover = get_yesterday_leftover(conn, profile, snap)
        if not leftover or (for_date_iso and leftover["for_date_iso"] != for_date_iso):
            return RedirectResponse(url="/", status_code=303)
        sweep_id = "swp-" + uuid.uuid4().hex[:8]
        amt = int(leftover["amount_paise"])
        conn.execute(
            """
            INSERT INTO goal_sweeps(id, profile_id, for_date_iso, amount_paise, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (sweep_id, profile["id"], leftover["for_date_iso"], amt, _now_iso()),
        )
        conn.execute(
            "UPDATE profiles SET set_aside_paise = set_aside_paise + ? WHERE id = ?",
            (amt, profile["id"]),
        )
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
        try:
            from app.pip_agent import trigger_proactive_sweep_goal_suggestion

            fresh_prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile["id"],)).fetchone()
            if fresh_prof is not None:
                trigger_proactive_sweep_goal_suggestion(conn, fresh_prof, swept_paise=amt)
        except Exception:  # noqa: BLE001
            pass
    return RedirectResponse(
        url=f"/?msg=swept&undo_sweep={sweep_id}&logged_amt={quote(format_inr(amt))}",
        status_code=303,
    )


@router.post("/goal/sweep/{sweep_id}/undo")
async def undo_goal_sweep(request: Request, sweep_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        row = conn.execute(
            "SELECT id, amount_paise FROM goal_sweeps WHERE id = ? AND profile_id = ?",
            (sweep_id, profile["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Sweep not found")
        amt = int(row["amount_paise"])
        conn.execute(
            "UPDATE profiles SET set_aside_paise = MAX(0, set_aside_paise - ?) WHERE id = ?",
            (amt, profile["id"]),
        )
        conn.execute("DELETE FROM goal_sweeps WHERE id = ? AND profile_id = ?", (sweep_id, profile["id"]))
        recalculate_today_snapshot(conn, str(profile["id"]))
        conn.commit()
    return RedirectResponse(url="/?msg=sweep_undone", status_code=303)
