"""Pure deterministic daily budget & 'Before you buy' arithmetic.

Zero AI is ever used here.
"""

from __future__ import annotations

from dataclasses import dataclass

from datetime import date

from app.domain import format_inr

SPENDING_ACCOUNT_TYPES = {"spending", "cash_pocket", "upi_lite_pocket"}
CASHFLOW_SHAPES = {"fixed_periodic", "irregular", "mixed"}
SAVING_STYLES = {"spend_cap", "save_first", "balance_floor"}
BUDGET_PERIODS = {"daily", "weekly", "monthly"}
INFLOW_CADENCES = {"weekly": 7, "biweekly": 14, "monthly": 30}


def normalize_budget_period(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    return val if val in BUDGET_PERIODS else "daily"


def normalize_cashflow_shape(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in CASHFLOW_SHAPES:
        return val
    if val == "irregular":
        return "irregular"
    if val == "mixed":
        return "mixed"
    return "fixed_periodic"


def normalize_saving_style(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    return val if val in SAVING_STYLES else "save_first"


def cadence_to_days(cadence: str | None, fallback_days: int = 30) -> int:
    val = (cadence or "").strip().lower()
    if val in INFLOW_CADENCES:
        return INFLOW_CADENCES[val]
    return max(1, min(365, int(fallback_days or 30)))


def compute_suggested_cap_paise(
    *,
    bills_paise: int,
    estimated_discretionary_paise: int,
    buffer_pct: int = 10,
) -> int:
    """Compute a total spending cap = bills + estimated regular spends + buffer%."""
    base = max(0, int(bills_paise)) + max(0, int(estimated_discretionary_paise))
    safe_buf = max(0, min(50, int(buffer_pct or 0)))
    return (base * (100 + safe_buf) + 50) // 100


def compute_cap_buffer_status(
    *,
    total_cap_paise: int,
    committed_paise: int,
    buffer_pct: int = 10,
) -> dict[str, object]:
    """Split a total spending cap into base spend + optional cushion buffer zone.

    Example: total_cap=₹11,000, buffer=10% -> base=₹10,000, buffer=₹1,000.
    """
    if total_cap_paise <= 0:
        return {
            "base_cap_paise": 0,
            "buffer_total_paise": 0,
            "buffer_remaining_paise": 0,
            "zone": "none",
        }
    safe_buf = max(0, min(50, int(buffer_pct or 0)))
    if safe_buf == 0:
        zone = "over" if committed_paise > total_cap_paise else "ok"
        return {
            "base_cap_paise": total_cap_paise,
            "buffer_total_paise": 0,
            "buffer_remaining_paise": 0,
            "zone": zone,
        }
    base_cap = (total_cap_paise * 100) // (100 + safe_buf)
    buffer_total = max(0, total_cap_paise - base_cap)
    if committed_paise > total_cap_paise:
        zone = "over"
        buf_rem = 0
    elif committed_paise > base_cap:
        zone = "buffer"
        buf_rem = max(0, total_cap_paise - committed_paise)
    else:
        zone = "ok"
        buf_rem = buffer_total
    return {
        "base_cap_paise": base_cap,
        "buffer_total_paise": buffer_total,
        "buffer_remaining_paise": buf_rem,
        "zone": zone,
    }


def advance_inflow_date(current_iso: str, cadence: str, cycle_days: int = 30) -> str:
    """Roll next_inflow_date forward by one cadence step."""
    from datetime import timedelta

    step = cadence_to_days(cadence, cycle_days)
    try:
        base = date.fromisoformat(str(current_iso)[:10])
    except ValueError:
        base = date.today()
    today_d = date.today()
    while base <= today_d:
        base = base + timedelta(days=step)
    return base.isoformat()


_PRIORITY_RANK = {"must": 0, "want": 1, "someday": 2}


def compute_goals_plan(
    goals: list[dict[str, object]],
    *,
    set_aside_paise: int,
    today_date_iso: str,
    available_daily_paise: int = 0,
) -> dict[str, object]:
    """Compute per-goal pacing, priority ordering, and combined feasibility without double-counting Set aside."""
    allocated_total = 0
    enriched: list[dict[str, object]] = []
    for g in goals:
        status = str(g.get("status") or "active")
        saved = max(0, int(g.get("saved_paise") or 0))
        target = max(0, int(g.get("target_paise") or 0))
        prio = str(g.get("priority") or "want").lower()
        if prio not in _PRIORITY_RANK:
            prio = "want"
        if status in {"active", "funded", "paused"}:
            allocated_total += saved
        gp = compute_goal_feasibility(
            saved_paise=saved,
            target_paise=target,
            target_date_iso=str(g.get("target_date_iso") or "") or None,
            today_date_iso=today_date_iso,
        )
        enriched.append(
            {
                **g,
                "priority": prio,
                "saved_paise": saved,
                "target_paise": target,
                "remaining_paise": int(gp["remaining_paise"]),
                "percent": int(gp["percent"]),
                "days_left": gp["days_left"],
                "required_per_day_paise": gp["required_per_day_paise"],
                "required_per_week_paise": gp["required_per_week_paise"],
                "pace_status": str(gp["status"]),
            }
        )

    # Sort active goals by priority (must -> want -> someday), then earliest target date.
    enriched.sort(
        key=lambda x: (
            0 if x.get("status") in {"active", "funded"} else (1 if x.get("status") == "paused" else 2),
            _PRIORITY_RANK.get(str(x.get("priority")), 1),
            str(x.get("target_date_iso") or "9999-12-31"),
        )
    )

    active_committed = [g for g in enriched if g.get("status") == "active" and g.get("priority") != "someday"]
    total_req_day = sum(int(g["required_per_day_paise"] or 0) for g in active_committed)
    must_req_day = sum(
        int(g["required_per_day_paise"] or 0) for g in active_committed if g.get("priority") == "must"
    )
    unallocated_set_aside = max(0, max(0, int(set_aside_paise)) - allocated_total)
    shortfall_day = max(0, total_req_day - max(0, int(available_daily_paise))) if active_committed else 0

    return {
        "goals": enriched,
        "active_count": sum(1 for g in enriched if g.get("status") in {"active", "funded"}),
        "allocated_paise": allocated_total,
        "unallocated_set_aside_paise": unallocated_set_aside,
        "total_required_per_day_paise": total_req_day,
        "must_required_per_day_paise": must_req_day,
        "shortfall_per_day_paise": shortfall_day,
    }


def suggest_goal_waterfall(amount_paise: int, goals_plan: dict[str, object]) -> list[dict[str, object]]:
    """Suggest allocating available savings to Must/earliest-deadline active goals first."""
    left = max(0, int(amount_paise))
    suggestions: list[dict[str, object]] = []
    if left <= 0:
        return suggestions
    for g in list(goals_plan.get("goals") or []):
        if left <= 0:
            break
        if g.get("status") != "active" or g.get("priority") == "someday":
            continue
        rem = int(g.get("remaining_paise") or 0)
        if rem <= 0:
            continue
        alloc = min(left, rem)
        suggestions.append({"goal_id": str(g["id"]), "name": str(g["name"]), "allocate_paise": alloc})
        left -= alloc
    return suggestions


def compute_runway_days(*, pool_paise: int, daily_burn_paise: int) -> int | None:
    """How many days the spendable pool lasts at the given daily burn rate."""
    if daily_burn_paise <= 0:
        return None
    if pool_paise <= 0:
        return 0
    return pool_paise // daily_burn_paise


def compute_goal_feasibility(
    *,
    saved_paise: int,
    target_paise: int,
    target_date_iso: str | None,
    today_date_iso: str,
) -> dict[str, object]:
    """Pure arithmetic pacing for hitting a savings goal target on time."""
    if target_paise <= 0:
        return {
            "has_goal": False,
            "remaining_paise": 0,
            "percent": 0,
            "days_left": None,
            "required_per_day_paise": None,
            "required_per_week_paise": None,
            "status": "none",
        }
    remaining = max(0, target_paise - max(0, saved_paise))
    pct = min(100, round((max(0, saved_paise) * 100) / target_paise))
    if remaining == 0:
        return {
            "has_goal": True,
            "remaining_paise": 0,
            "percent": 100,
            "days_left": 0,
            "required_per_day_paise": 0,
            "required_per_week_paise": 0,
            "status": "achieved",
        }
    if not target_date_iso:
        return {
            "has_goal": True,
            "remaining_paise": remaining,
            "percent": pct,
            "days_left": None,
            "required_per_day_paise": None,
            "required_per_week_paise": None,
            "status": "no_date",
        }
    try:
        t_date = date.fromisoformat(str(target_date_iso)[:10])
        today_d = date.fromisoformat(str(today_date_iso)[:10])
    except ValueError:
        return {
            "has_goal": True,
            "remaining_paise": remaining,
            "percent": pct,
            "days_left": None,
            "required_per_day_paise": None,
            "required_per_week_paise": None,
            "status": "no_date",
        }
    days_left = (t_date - today_d).days
    if days_left <= 0:
        return {
            "has_goal": True,
            "remaining_paise": remaining,
            "percent": pct,
            "days_left": 0,
            "required_per_day_paise": remaining,
            "required_per_week_paise": remaining,
            "status": "overdue",
        }
    # Ceiling division so following the daily target actually hits the goal by target_date.
    req_day = (remaining + days_left - 1) // days_left
    req_week = min(remaining, req_day * 7)
    return {
        "has_goal": True,
        "remaining_paise": remaining,
        "percent": pct,
        "days_left": days_left,
        "required_per_day_paise": req_day,
        "required_per_week_paise": req_week,
        "status": "active",
    }


@dataclass(frozen=True)
class DailyBudgetView:
    opening_allowed_paise: int
    spent_today_paise: int
    remaining_today_paise: int  # negative means "over"
    is_over: bool
    tomorrow_preview_paise: int
    days_remaining: int
    pool_paise: int


def compute_spendable_pool_paise(
    *,
    spending_accounts_balance_paise: int,
    set_aside_paise: int,
    unbilled_credit_card_paise: int = 0,
    committed_bills_paise: int = 0,
    balance_floor_paise: int = 0,
) -> int:
    """Pool all spending accounts, exclude user-chosen 'Set aside', upcoming unpaid bills, card dues, and optional balance floor."""
    return (
        spending_accounts_balance_paise
        - set_aside_paise
        - unbilled_credit_card_paise
        - committed_bills_paise
        - max(0, int(balance_floor_paise or 0))
    )


def compute_period_budget_view(
    *,
    budget_period: str,
    opening_daily_paise: int,
    spent_today_paise: int,
    spent_week_paise: int,
    spent_month_paise: int,
    pool_end_paise: int,
    days_remaining: int,
) -> dict[str, object]:
    """Compute the primary safe-limit view for daily / weekly / monthly display using exact paise math."""
    period = normalize_budget_period(budget_period)
    pool_start = pool_end_paise + spent_today_paise
    if period == "weekly":
        span = min(7, max(1, days_remaining))
        pool_period_start = max(0, pool_end_paise + spent_week_paise)
        opening = min(pool_period_start, opening_daily_paise * span) if days_remaining >= 7 else pool_period_start
        spent = spent_week_paise
        label = "Safe this week"
        over_label = "Over this week"
        unit_label = "this week"
        period_lbl = "Weekly limit"
    elif period == "monthly":
        span = min(30, max(1, days_remaining))
        pool_period_start = max(0, pool_end_paise + spent_month_paise)
        opening = min(pool_period_start, opening_daily_paise * span) if days_remaining >= 30 else pool_period_start
        spent = spent_month_paise
        label = "Safe this month"
        over_label = "Over this month"
        unit_label = "this month"
        period_lbl = "Monthly limit"
    else:
        opening = max(0, opening_daily_paise)
        spent = spent_today_paise
        label = "Safe today"
        over_label = "Over today"
        unit_label = "today"
        period_lbl = "Daily limit"
    remaining = opening - spent
    return {
        "period": period,
        "opening_paise": opening,
        "spent_paise": spent,
        "remaining_paise": remaining,
        "is_over": remaining < 0,
        "kicker": over_label if remaining < 0 else label,
        "unit_label": unit_label,
        "period_label": period_lbl,
        "pool_start_paise": max(0, pool_start),
    }


def compute_opening_allowed_paise(pool_paise: int, days_remaining: int) -> int:
    """Integer floor division for the morning-locked daily amount (never floats)."""
    safe_days = max(1, days_remaining)
    if pool_paise <= 0:
        return 0
    return pool_paise // safe_days


def compute_daily_budget_view(
    *,
    opening_allowed_paise: int,
    pool_start_of_day_paise: int,
    spent_today_paise: int,
    days_remaining: int,
) -> DailyBudgetView:
    """Compute today's fixed-morning view and tomorrow's preview.

    Example: pool_start = ₹5,500, days = 11 -> opening = ₹500.
    Spend ₹800 today -> remaining = -₹300 ('₹300 over'), tomorrow = (5500 - 800) / 10 = ₹470.
    """
    remaining_today = opening_allowed_paise - spent_today_paise
    pool_end_of_day = pool_start_of_day_paise - spent_today_paise
    tomorrow_days = max(1, days_remaining - 1)
    tomorrow_preview = max(0, pool_end_of_day // tomorrow_days)
    return DailyBudgetView(
        opening_allowed_paise=opening_allowed_paise,
        spent_today_paise=spent_today_paise,
        remaining_today_paise=remaining_today,
        is_over=remaining_today < 0,
        tomorrow_preview_paise=tomorrow_preview,
        days_remaining=max(1, days_remaining),
        pool_paise=pool_end_of_day,
    )


def format_before_you_buy(
    *,
    purchase_paise: int,
    days_until_next_inflow: int,
    cycle_days: int = 30,
    remaining_today_paise: int | None = None,
    tomorrow_preview_paise: int | None = None,
    opening_allowed_paise: int | None = None,
    pool_end_paise: int | None = None,
    set_aside_paise: int = 0,
    committed_bills_paise: int = 0,
    split_days: int = 3,
) -> dict[str, object]:
    """Pure arithmetic daily-cost framing and ledger impact — never advice, never probabilities.

    Example output:
    "₹2,000 now costs ₹182 a day for 11 days; after payday, about ₹67 a day over 30."
    """
    safe_days = max(1, days_until_next_inflow)
    safe_cycle = max(1, cycle_days)
    safe_split = max(2, min(30, split_days))

    # Round to nearest rupee (HALF_UP) for crisp human readability
    per_day_now_rupees = (purchase_paise + (safe_days * 100) // 2) // (safe_days * 100)
    per_day_after_rupees = (purchase_paise + (safe_cycle * 100) // 2) // (safe_cycle * 100)
    per_day_split_rupees = (purchase_paise + (safe_split * 100) // 2) // (safe_split * 100)

    per_day_now_paise = per_day_now_rupees * 100
    per_day_after_paise = per_day_after_rupees * 100
    per_day_split_paise = per_day_split_rupees * 100

    day_word = "day" if safe_days == 1 else "days"
    sentence = (
        f"{format_inr(purchase_paise)} now costs {format_inr(per_day_now_paise)} a day "
        f"for {safe_days} {day_word}; after payday, about {format_inr(per_day_after_paise)} "
        f"a day over {safe_cycle}."
    )

    result: dict[str, object] = {
        "purchase_paise": purchase_paise,
        "days_now": safe_days,
        "cycle_days": safe_cycle,
        "split_days": safe_split,
        "per_day_now_paise": per_day_now_paise,
        "per_day_after_paise": per_day_after_paise,
        "per_day_split_paise": per_day_split_paise,
        "sentence": sentence,
        "plain_sentence": sentence,
        "today_after_paise": None,
        "tomorrow_after_paise": None,
        "allowance_days_equiv_tenths": None,
        "dips_into_set_aside": False,
        "dips_into_bills": False,
        "pool_after_purchase_paise": None,
    }

    if remaining_today_paise is not None:
        result["today_after_paise"] = remaining_today_paise - purchase_paise

    if pool_end_paise is not None:
        pool_after = pool_end_paise - purchase_paise
        result["pool_after_purchase_paise"] = pool_after
        tomorrow_days = max(1, safe_days - 1)
        result["tomorrow_after_paise"] = max(0, pool_after // tomorrow_days)
        if pool_after < 0:
            shortfall = abs(pool_after)
            if committed_bills_paise > 0 and shortfall > set_aside_paise:
                result["dips_into_bills"] = True
            if set_aside_paise > 0:
                result["dips_into_set_aside"] = True
    elif tomorrow_preview_paise is not None:
        tomorrow_days = max(1, safe_days - 1)
        drop = (purchase_paise + tomorrow_days // 2) // tomorrow_days
        result["tomorrow_after_paise"] = max(0, tomorrow_preview_paise - drop)

    if opening_allowed_paise and opening_allowed_paise > 0:
        # Store tenths of a day as exact integer (e.g. 40 => 4.0 days)
        tenths = (purchase_paise * 10 + opening_allowed_paise // 2) // opening_allowed_paise
        result["allowance_days_equiv_tenths"] = tenths
        days_str = str(tenths // 10) if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}"
        days_unit = "day" if days_str == "1" else "days"
        new_daily_paise = max(0, opening_allowed_paise - per_day_now_paise)
        result["plain_sentence"] = (
            f"This is {days_str} {days_unit} of spending money. "
            f"Buy it and {format_inr(opening_allowed_paise)} a day becomes {format_inr(new_daily_paise)}."
        )

    return result
