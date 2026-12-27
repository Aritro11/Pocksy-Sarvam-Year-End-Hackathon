"""Unit tests for Pocksy's pure deterministic domain layer, i18n routing, and Sarvam helpers."""

from __future__ import annotations

from app.domain import format_inr, parse_inr_to_paise
from app.domain.daily_budget import (
    compute_daily_budget_view,
    compute_opening_allowed_paise,
    compute_spendable_pool_paise,
    format_before_you_buy,
)
from app.domain.insights import (
    TxFact,
    build_spoken_daily_brief,
    check_statement_reconciliation,
    compute_category_totals,
    compute_pacing_series,
    compute_promise_progress,
    compute_worth_it_summary,
    detect_recurring_spends,
)
from app.domain.parsing import (
    extract_time_hhmm,
    extract_utr,
    infer_account_type_hint,
    normalize_account_key,
    normalize_status,
    parse_receipt_datetime,
)
from app.domain.rules import (
    TxCandidate,
    check_duplicate,
    compute_money_accounted_for,
    find_matching_self_transfer,
    name_matches_user,
)
from app.i18n import SUPPORTED_LANGUAGES, choose_translation_model, get_lang_spec
from app.sarvam_client import extract_field_confidences, normalize_audio_mime, parse_friendly_error


def test_parse_inr_to_paise_handles_real_app_formats() -> None:
    assert parse_inr_to_paise("385") == 38500
    assert parse_inr_to_paise("991.76") == 99176
    assert parse_inr_to_paise("1,110") == 111000
    assert parse_inr_to_paise("₹2,000.5") == 200050
    assert parse_inr_to_paise("-50") is None
    assert parse_inr_to_paise("") is None


def test_format_inr_indian_grouping() -> None:
    assert format_inr(111000) == "₹1,110"
    assert format_inr(99176) == "₹991.76"
    assert format_inr(12345600) == "₹1,23,456"
    assert format_inr(-30000) == "-₹300"


def test_normalize_real_upi_accounts_dates_and_times() -> None:
    assert normalize_account_key("State Bank Of India - 1969") == "sbi-1969"
    assert normalize_account_key("State Bank of India 1969") == "sbi-1969"
    assert normalize_account_key("slice CC xx3171") == "slice-cc-3171"
    assert infer_account_type_hint("slice CC xx3171") == "credit_card"
    assert infer_account_type_hint("UPI Lite wallet") == "upi_lite_pocket"

    assert parse_receipt_datetime("02:28 PM, 25 Jul 2026", fallback_date_iso="2026-12-25") == "2026-07-25"
    assert parse_receipt_datetime("19 Dec '26, 10:20 pm", fallback_date_iso="2026-12-25") == "2026-12-19"
    assert parse_receipt_datetime("06:25 pm on 12 Dec 2026", fallback_date_iso="2026-12-25") == "2026-12-12"
    assert parse_receipt_datetime("24 Dec 2026, 5:04 PM", fallback_date_iso="2026-12-25") == "2026-12-24"
    assert extract_time_hhmm("19 Dec '26, 10:20 pm") == "22:20"
    assert extract_time_hhmm("02:28 PM, 25 Jul 2026") == "14:28"
    assert normalize_status("Paid Successfully") == "completed"
    assert normalize_status("SUCCESSFUL") == "completed"
    assert normalize_status("Failed") == "failed"
    assert extract_utr("UPI/DR/635882243575/LIFESTYLE/HDFC") == "635882243575"


def test_morning_locked_daily_budget_with_committed_bills() -> None:
    pool = compute_spendable_pool_paise(
        spending_accounts_balance_paise=950000,
        set_aside_paise=350000,
        unbilled_credit_card_paise=0,
        committed_bills_paise=50000,
    )
    assert pool == 550000
    opening = compute_opening_allowed_paise(pool, days_remaining=11)
    assert opening == 50000

    view = compute_daily_budget_view(
        opening_allowed_paise=opening,
        pool_start_of_day_paise=pool,
        spent_today_paise=80000,
        days_remaining=11,
    )
    assert view.is_over is True
    assert view.remaining_today_paise == -30000
    assert view.tomorrow_preview_paise == 47000


def test_before_you_buy_is_pure_arithmetic_with_ledger_impact() -> None:
    out = format_before_you_buy(
        purchase_paise=200000,
        days_until_next_inflow=11,
        cycle_days=30,
        remaining_today_paise=28000,
        opening_allowed_paise=50000,
        pool_end_paise=528000,
        set_aside_paise=350000,
        committed_bills_paise=50000,
        split_days=3,
    )
    assert out["per_day_now_paise"] == 18200
    assert out["per_day_after_paise"] == 6700
    assert out["today_after_paise"] == -172000
    assert out["tomorrow_after_paise"] == 32800
    assert out["allowance_days_equiv_tenths"] == 40
    assert out["dips_into_set_aside"] is False
    assert "₹2,000 now costs ₹182 a day for 11 days; after payday, about ₹67 a day over 30." == out["sentence"]
    assert "This is 4 days of spending money. Buy it and ₹500 a day becomes ₹318." == out["plain_sentence"]

    big = format_before_you_buy(
        purchase_paise=600000,
        days_until_next_inflow=10,
        pool_end_paise=500000,
        set_aside_paise=350000,
        committed_bills_paise=50000,
    )
    assert big["dips_into_set_aside"] is True


def test_dedupe_auto_merges_only_on_utr_match() -> None:
    existing = [
        TxCandidate(id="1", date_iso="2026-12-25", amount_paise=2000, direction="debit", payee="Chai", utr="111122223333"),
    ]
    same_utr = TxCandidate(id="2", date_iso="2026-12-25", amount_paise=2000, direction="debit", payee="Chai stall", utr="111122223333")
    assert check_duplicate(same_utr, existing) == ("auto_merge", "1")
    two_chais = TxCandidate(id="3", date_iso="2026-12-25", amount_paise=2000, direction="debit", payee="Chai", utr=None)
    assert check_duplicate(two_chais, existing) == ("ask", "1")


def test_self_transfer_and_own_name_detection() -> None:
    assert name_matches_user("ARITRO HALDER", "Aritro Halder") is True
    assert name_matches_user("LIFE STYLE INTERNATIONAL PVT LTD", "Aritro Halder") is False

    existing = [TxCandidate(id="a", date_iso="2026-12-25", amount_paise=500000, direction="debit", payee="Own Bank")]
    incoming = TxCandidate(id="b", date_iso="2026-12-25", amount_paise=500000, direction="credit", payee="Own Bank")
    assert find_matching_self_transfer(incoming, existing) == "a"


def test_money_accounted_for_shows_pending_before_check() -> None:
    assert compute_money_accounted_for(has_balance_check=False, tracked_change_paise=0, actual_change_paise=0)["label"] == "Pending check"
    verified = compute_money_accounted_for(has_balance_check=True, tracked_change_paise=90000, actual_change_paise=100000)
    assert verified["percent"] == 90
    assert "₹100 unlogged" in str(verified["label"])


def test_insights_leaks_recurring_pacing_and_reconciliation() -> None:
    facts = [
        TxFact("1", "2026-12-25", 31800, "debit", "expense", "Swiggy late order", "Food", "no", "23:15"),
        TxFact("2", "2026-12-23", 26000, "debit", "expense", "Zomato late order", "Food", "no", "22:50"),
        TxFact("3", "2026-12-24", 19900, "debit", "expense", "StreamBox OTT", "Bills", "yes", "09:00"),
        TxFact("4", "2026-11-24", 19900, "debit", "expense", "StreamBox OTT", "Bills", "yes", "09:00"),
        TxFact("5", "2026-12-26", 2000, "debit", "expense", "Chai stall", "Food", None, "10:00"),
        TxFact("6", "2026-12-26", 2000, "debit", "expense", "Chai stall", "Food", None, "16:00"),
    ]
    cats = compute_category_totals(facts)
    assert cats[0]["category"] == "Food"

    worth = compute_worth_it_summary(facts)
    assert worth["not_worth_total_paise"] == 57800
    assert worth["late_night_count"] == 2
    assert "Skip late-night food orders" in str(worth["suggested_promise"])

    rec = detect_recurring_spends(facts)
    assert len(rec) == 1
    assert rec[0]["payee"] == "StreamBox OTT"
    assert rec[0]["cadence"] == "Monthly"

    pacing = compute_pacing_series(
        facts,
        cycle_start_iso="2026-12-20",
        today_iso="2026-12-26",
        next_inflow_iso="2026-12-30",
        pool_at_cycle_start_paise=500000,
    )
    assert len(pacing["points"]) == 7

    prog = compute_promise_progress("Skip late-night food orders after 10 PM", "2026-12-21", facts)
    assert "2 matching" in prog

    ok_rec = check_statement_reconciliation(
        opening_balance_paise=100000, closing_balance_paise=150000, total_debits_paise=30000, total_credits_paise=80000
    )
    assert ok_rec["balanced"] is True
    bad_rec = check_statement_reconciliation(
        opening_balance_paise=100000, closing_balance_paise=140000, total_debits_paise=30000, total_credits_paise=80000
    )
    assert bad_rec["balanced"] is False

    brief = build_spoken_daily_brief(
        opening_allowed_paise=50000,
        remaining_today_paise=28000,
        is_over=False,
        tomorrow_preview_paise=47000,
        days_remaining=11,
        unpaid_bills_paise=50000,
        not_worth_total_paise=57800,
        accounted_label="94% accounted for · ₹92 unlogged",
    )
    assert "₹280" in brief and "₹500" in brief


def test_eleven_languages_routing_and_urdu_support() -> None:
    expected = {"en-IN", "hi-IN", "bn-IN", "mr-IN", "ta-IN", "te-IN", "od-IN", "kn-IN", "ml-IN", "ur-IN", "pa-IN"}
    assert set(SUPPORTED_LANGUAGES.keys()) == expected
    assert get_lang_spec("ur-IN").rtl is True
    assert get_lang_spec("ur-IN").bulbul_supported is False
    assert choose_translation_model("en-IN", "hi-IN", "Safe today") == "mayura:v1"
    assert choose_translation_model("en-IN", "ur-IN", "Safe today") == "sarvam-translate:v1"
    assert choose_translation_model("en-IN", "bn-IN", "x" * 1000) == "sarvam-translate:v1"


def test_sarvam_helpers_mime_errors_and_confidences() -> None:
    assert normalize_audio_mime("audio/webm;codecs=opus") == "audio/webm"
    assert normalize_audio_mime("audio/mp4; codecs=mp4a.40.2") == "audio/mp4"
    assert normalize_audio_mime("audio/ogg;codecs=opus") == "audio/ogg"
    assert normalize_audio_mime("unknown/type") == "audio/webm"

    raw_err = '{"error":{"code":"invalid_request_error","message":"Invalid file type: audio/webm;codecs=opus"}}'
    assert parse_friendly_error(raw_err) == "Invalid file type: audio/webm;codecs=opus"

    confs = extract_field_confidences({"annotations": {"amount_inr": {"confidence": 0.96}, "utr_or_ref": 0.42}})
    assert confs["amount_inr"] == 0.96
    assert confs["utr_or_ref"] == 0.42


def test_is_tx_after_checkpoint_cuts_off_by_date_then_timestamp() -> None:
    from app.db import _days_until_with_status, is_tx_after_checkpoint

    chk = "2026-12-26T10:30:00.000000"
    assert is_tx_after_checkpoint("2026-12-27", "2026-12-27T08:00:00.000000", chk) is True
    assert is_tx_after_checkpoint("2026-12-25", "2026-12-26T11:00:00.000000", chk) is False  # old statement imported later
    assert is_tx_after_checkpoint("2026-12-26", "2026-12-26T10:29:59.000000", chk) is False  # same-day before check
    assert is_tx_after_checkpoint("2026-12-26", "2026-12-26T10:30:01.000000", chk) is True   # same-day after check
    assert is_tx_after_checkpoint("2026-12-26", "2026-12-26T10:35:00.000000", None) is True  # no checkpoint yet
    assert is_tx_after_checkpoint("2026-12-26", "2026-12-26T10:35:00.000000", "2026-12-26") is False

    # Day before payday still divides by 1; today or earlier falls back to cycle_days
    assert _days_until_with_status("2026-12-27", "2026-12-26", 30) == (1, False)
    assert _days_until_with_status("2026-12-26", "2026-12-26", 30) == (30, True)
    assert _days_until_with_status("2026-12-20", "2026-12-26", 30) == (30, True)


def test_name_match_level_supports_exact_partial_and_none() -> None:
    from app.domain.rules import name_match_level

    assert name_match_level("ARITRO HALDER", "Aritro Halder") == "exact"
    assert name_match_level("A HALDER", "Aritro Halder") == "partial"
    assert name_match_level("SWIGGY", "Aritro Halder") == "none"
    assert name_match_level("LIFE STYLE INTERNATIONAL PVT LTD", "Aritro Halder") == "none"


def test_phase1_two_axis_helpers_and_goal_feasibility() -> None:
    from app.domain.daily_budget import (
        cadence_to_days,
        compute_goal_feasibility,
        compute_runway_days,
        compute_suggested_cap_paise,
    )

    assert cadence_to_days("weekly") == 7
    assert cadence_to_days("biweekly") == 14
    assert cadence_to_days("monthly") == 30

    # Bills ₹3,000 + estimated ₹7,000 + 15% buffer = ₹11,500
    assert compute_suggested_cap_paise(bills_paise=300000, estimated_discretionary_paise=700000, buffer_pct=15) == 1150000
    assert compute_runway_days(pool_paise=1500000, daily_burn_paise=50000) == 30
    assert compute_runway_days(pool_paise=0, daily_burn_paise=50000) == 0
    assert compute_runway_days(pool_paise=500000, daily_burn_paise=0) is None

    gp = compute_goal_feasibility(
        saved_paise=200000,
        target_paise=500000,
        target_date_iso="2027-01-26",
        today_date_iso="2026-12-27",
    )
    assert gp["has_goal"] is True
    assert gp["remaining_paise"] == 300000
    assert gp["days_left"] == 30
    assert gp["required_per_day_paise"] == 10000  # ₹100/day
    assert gp["required_per_week_paise"] == 70000
    assert gp["status"] == "active"

    done = compute_goal_feasibility(saved_paise=500000, target_paise=500000, target_date_iso="2027-01-26", today_date_iso="2026-12-27")
    assert done["status"] == "achieved" and done["remaining_paise"] == 0

    over = compute_goal_feasibility(saved_paise=100000, target_paise=500000, target_date_iso="2026-12-20", today_date_iso="2026-12-27")
    assert over["status"] == "overdue" and over["days_left"] == 0


def test_phase3a_cap_buffer_and_multi_goals_plan() -> None:
    from app.domain.daily_budget import (
        advance_inflow_date,
        compute_cap_buffer_status,
        compute_goals_plan,
        suggest_goal_waterfall,
    )

    # Cap ₹11,000 with 10% buffer -> base ₹10,000, buffer ₹1,000
    ok_b = compute_cap_buffer_status(total_cap_paise=1100000, committed_paise=950000, buffer_pct=10)
    assert ok_b["zone"] == "ok" and ok_b["base_cap_paise"] == 1000000 and ok_b["buffer_total_paise"] == 100000
    in_b = compute_cap_buffer_status(total_cap_paise=1100000, committed_paise=1040000, buffer_pct=10)
    assert in_b["zone"] == "buffer" and in_b["buffer_remaining_paise"] == 60000
    ov_b = compute_cap_buffer_status(total_cap_paise=1100000, committed_paise=1150000, buffer_pct=10)
    assert ov_b["zone"] == "over" and ov_b["buffer_remaining_paise"] == 0

    assert advance_inflow_date("2026-12-20", "weekly") > "2026-12-27"

    plan = compute_goals_plan(
        [
            {"id": "g1", "name": "Laptop", "kind": "save_goal", "priority": "must", "target_paise": 500000, "saved_paise": 200000, "target_date_iso": "2027-01-26", "status": "active"},
            {"id": "g2", "name": "Card reader", "kind": "planned_buy", "priority": "want", "target_paise": 50000, "saved_paise": 0, "target_date_iso": "2027-01-03", "status": "active"},
            {"id": "g3", "name": "Trip", "kind": "save_goal", "priority": "someday", "target_paise": 1000000, "saved_paise": 0, "target_date_iso": None, "status": "active"},
        ],
        set_aside_paise=300000,
        today_date_iso="2026-12-27",
        available_daily_paise=15000,
    )
    assert plan["unallocated_set_aside_paise"] == 100000
    assert plan["allocated_paise"] == 200000
    assert plan["goals"][0]["id"] == "g1"  # Must comes before Want & Someday
    # Laptop ₹100/day + Card reader ₹72/day = ₹172/day vs ₹150/day -> ₹22/day shortfall
    assert plan["total_required_per_day_paise"] == 17143
    assert plan["shortfall_per_day_paise"] == 2143

    wf = suggest_goal_waterfall(350000, plan)
    assert wf[0] == {"goal_id": "g1", "name": "Laptop", "allocate_paise": 300000}
    assert wf[1] == {"goal_id": "g2", "name": "Card reader", "allocate_paise": 50000}


def test_phase3b_structured_promises_taper_and_consistency() -> None:
    from app.domain.insights import TxFact, compute_rolling_consistency, evaluate_structured_promise

    txs = [
        TxFact(id="1", date_iso="2026-12-26", amount_paise=40000, direction="debit", kind="expense", payee="Swiggy", category="Food", tx_time_hhmm="23:10"),
        TxFact(id="2", date_iso="2026-12-27", amount_paise=45000, direction="debit", kind="expense", payee="Zomato", category="Food", tx_time_hhmm="22:45"),
        TxFact(id="3", date_iso="2026-12-27", amount_paise=120000, direction="debit", kind="expense", payee="Hospital cab", category="Food", is_one_off=True),
    ]
    # 1) category_cap ignores is_one_off
    cat_ev = evaluate_structured_promise(
        {"rule_type": "category_cap", "category": "Food", "limit_paise": 100000, "period": "week", "week_start_iso": "2026-12-21"},
        txs,
        today_date_iso="2026-12-27",
        cycle_start_iso="2026-12-01",
    )
    assert cat_ev["used_paise"] == 85000 and cat_ev["status"] == "near"

    # 2) count_cap taper: kept -> step_down; missed first time -> retry_first; missed after retry -> allow_ease
    cnt_ok = evaluate_structured_promise(
        {"rule_type": "count_cap", "category": "late_night", "max_count": 3, "next_period_target": 2, "period": "week", "week_start_iso": "2026-12-21", "retry_count": 0},
        txs,
        today_date_iso="2026-12-27",
        cycle_start_iso="2026-12-01",
    )
    assert cnt_ok["used_count"] == 2 and cnt_ok["status"] == "near" and cnt_ok["taper_mode"] == "step_down"

    cnt_miss1 = evaluate_structured_promise(
        {"rule_type": "count_cap", "category": "late_night", "max_count": 1, "next_period_target": 0, "period": "week", "week_start_iso": "2026-12-21", "retry_count": 0},
        txs,
        today_date_iso="2026-12-27",
        cycle_start_iso="2026-12-01",
    )
    assert cnt_miss1["status"] == "crossed" and cnt_miss1["taper_mode"] == "retry_first"

    cnt_miss2 = evaluate_structured_promise(
        {"rule_type": "count_cap", "category": "late_night", "max_count": 1, "next_period_target": 0, "period": "week", "week_start_iso": "2026-12-21", "retry_count": 1},
        txs,
        today_date_iso="2026-12-27",
        cycle_start_iso="2026-12-01",
    )
    assert cnt_miss2["taper_mode"] == "allow_ease"

    # 3) savings_target
    sav_ev = evaluate_structured_promise(
        {"rule_type": "savings_target", "limit_paise": 100000, "period": "month"},
        txs,
        today_date_iso="2026-12-27",
        cycle_start_iso="2026-12-01",
        saved_period_paise=120000,
    )
    assert sav_ev["status"] == "met" and sav_ev["pct"] == 100

    # 4) Rolling consistency + transparent one-off count
    cons = compute_rolling_consistency(
        txs,
        snapshots=[
            {"date_iso": "2026-12-26", "opening_allowed_paise": 50000},
            {"date_iso": "2026-12-27", "opening_allowed_paise": 50000},
        ],
        today_date_iso="2026-12-27",
    )
    assert cons["days_in_pace"] == 1 and cons["days_tracked"] == 2
    assert cons["one_offs_month_count"] == 1 and cons["one_offs_month_paise"] == 120000


def test_phase3c_proactive_priority_guards_and_frequent_chips() -> None:
    from app.domain.daily_budget import DailyBudgetView
    from app.domain.insights import TxFact
    from app.domain.proactive import evaluate_proactive_cards, get_frequent_spend_chips

    # Day-1 (<3 txs): suppresses stale/recurring/drift, shows starter_focus
    snap_d1 = {
        "view": DailyBudgetView(opening_allowed_paise=50000, spent_today_paise=0, remaining_today_paise=50000, is_over=False, tomorrow_preview_paise=50000, days_remaining=10, pool_paise=500000),
        "cash_pool_paise": 500000,
        "cashflow_shape": "fixed_periodic",
        "cap_active": False,
        "oldest_balance_age_days": 12,
        "goals_plan": {"goals": [], "shortfall_per_day_paise": 0},
    }
    res_d1 = evaluate_proactive_cards(
        snap=snap_d1,
        txs=[TxFact(id="1", date_iso="2026-12-27", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food")],
        bills=[],
        active_promise=None,
        promise_eval=None,
        accounted={"status": "verified", "gap_paise": 25000},
        main_problem="Impulse buys",
        today_date_iso="2026-12-27",
    )
    assert res_d1["top"]["rule_key"] == "starter_focus"

    # Full ledger: overdue bill beats cap buffer & stale check; snooze suppresses top card
    txs = [
        TxFact(id="1", date_iso="2026-12-25", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food"),
        TxFact(id="2", date_iso="2026-12-26", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food"),
        TxFact(id="3", date_iso="2026-12-27", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food"),
        TxFact(id="4", date_iso="2026-12-27", amount_paise=90000, direction="debit", kind="expense", payee="Shoes", category="Shopping"),
    ]
    snap_buf = {
        **snap_d1,
        "cap_active": True,
        "cap_zone": "buffer",
        "cycle_cap_buffer_pct": 10,
        "cap_buffer_remaining_paise": 40000,
        "cycle_start_iso": "2026-12-01",
    }
    res_p = evaluate_proactive_cards(
        snap=snap_buf,
        txs=txs,
        bills=[{"id": "b1", "name": "Wi-Fi", "amount_paise": 50000, "due_date_iso": "2026-12-25", "is_paid": 0}],
        active_promise=None,
        promise_eval=None,
        accounted={"status": "verified", "gap_paise": 20000},
        main_problem="Impulse buys",
        today_date_iso="2026-12-27",
    )
    assert res_p["top"]["rule_key"] == "bill_overdue"

    res_sn = evaluate_proactive_cards(
        snap=snap_buf,
        txs=txs,
        bills=[{"id": "b1", "name": "Wi-Fi", "amount_paise": 50000, "due_date_iso": "2026-12-25", "is_paid": 0}],
        active_promise=None,
        promise_eval=None,
        accounted={"status": "verified", "gap_paise": 20000},
        main_problem="Impulse buys",
        today_date_iso="2026-12-27",
        dismissals={("bill_overdue", "b1")},
    )
    assert res_sn["top"]["rule_key"] == "cap_buffer_zone"

    chips = get_frequent_spend_chips(txs)
    assert len(chips) == 1 and chips[0]["payee"] == "Chai" and chips[0]["amount_label"] == "₹20" and chips[0]["count"] == 3
