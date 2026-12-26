"""Pure deterministic daily budget & 'Before you buy' arithmetic.

Zero AI is ever used here.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain import format_inr

SPENDING_ACCOUNT_TYPES = {"spending", "cash_pocket", "upi_lite_pocket"}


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
) -> int:
    """Pool all spending accounts, exclude user-chosen 'Set aside', upcoming unpaid bills, and unbilled card claims."""
    return (
        spending_accounts_balance_paise
        - set_aside_paise
        - unbilled_credit_card_paise
        - committed_bills_paise
    )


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
