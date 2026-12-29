"""Integration tests across modular Pocksy routes, Demo Mode, Bills, Insights, Buy?, CSV, Languages & Undo."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

import app.db as db_module
import app.routes.capture as capture_routes
import app.routes.onboarding as onboarding_routes
from app.main import app


def _reset_db(tmp_path: Path, monkeypatch) -> TestClient:
    db_file = tmp_path / "test_pocksy.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    # Keep integration tests fast, offline, and free of live Sarvam credit calls
    monkeypatch.setattr(onboarding_routes, "sarvam_configured", lambda: False)
    monkeypatch.setattr(capture_routes, "sarvam_configured", lambda: False)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    db_module.init_db(db_file)
    return TestClient(app, follow_redirects=False)


def test_full_demo_and_core_flows(tmp_path: Path, monkeypatch) -> None:
    c = _reset_db(tmp_path, monkeypatch)

    # First visit redirects to onboarding
    r = c.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/onboarding"

    onb = c.get("/onboarding")
    assert onb.status_code == 200 and "Try live demo" in onb.text
    assert "Your everyday money in one pocket." in onb.text
    assert "Save first, keep money promises" in onb.text
    assert "zero AI" not in onb.text

    # Start Live Demo
    r = c.post("/demo/start")
    assert r.status_code == 303

    # Home renders live derived pooled ₹9,260 (₹9,500 start-of-day minus ₹240 today), ₹3,500 Set aside, ₹500 bills, and ₹500 fixed daily target
    home = c.get("/")
    assert home.status_code == 200
    assert "Demo profile" in home.text
    assert "Upcoming bills" in home.text and "−₹500" in home.text
    assert "Still safe to spend" in home.text
    assert "₹260" in home.text
    assert "Available to spend" in home.text
    assert "₹5,500" in home.text
    assert "Plan" in home.text
    assert "<strong>₹240</strong> spent" in home.text
    assert "3 items need a quick check" in home.text
    rev_text = c.get("/review?tab=balances").text
    assert "Accounts" in rev_text
    assert "Duplicate?" in rev_text
    assert "Did you send this to yourself?" in rev_text

    # Buy? includes plain-English daily framing AND real ledger impact without misleading split bars
    buy = c.get("/buy?amount=2000&item=Shoes")
    assert buy.status_code == 200
    assert "zero AI" not in buy.text
    assert "Deterministic arithmetic" not in buy.text
    assert "Exact paise" not in buy.text
    assert "This is 4 days of spending money. Buy it and ₹500 a day becomes ₹318." in buy.text
    assert "Safe today after buy" in buy.text
    assert "Spread over 3d" not in buy.text
    assert "After inflow (" not in buy.text

    # CSV import auto-merges exact UTR match (635882243575 exists in demo seed)
    csv_bytes = (
        "Date,Narration,Debit,Credit\n"
        "2026-12-26,UPI/DR/635882243575/CANTEEN/SBI,140,\n"
        "2026-12-26,UPI/DR/999888777666/METRO/SBI,45,\n"
    ).encode("utf-8")
    imp = c.post("/capture/statement", files={"statement": ("stmt.csv", csv_bytes, "text/csv")})
    assert imp.status_code == 303
    assert "Imported+1+new,+merged+1+exact+UTR+matches" in imp.headers["location"]

    # Review tabs render Insights (recurring StreamBox OTT + SVG pacing) and Worth it? leaks; Plan renders Goals, Promises, Recurring
    rev = c.get("/review")
    assert rev.status_code == 200
    assert "StreamBox OTT" in rev.text
    assert "marked not worth it" in rev.text
    assert "Set as next week" in rev.text
    plan = c.get("/plan")
    assert plan.status_code == 200
    assert "Goals" in plan.text
    assert "Wi-Fi broadband" in plan.text
    assert "Kept" in plan.text and "Partial" in plan.text and "Missed" in plan.text

    # Add a bill and confirm Fixed/Tomorrow pool recalculates immediately
    b_res = c.post("/review/bills", data={"name": "Hostel mess", "amount": "500", "due_date_iso": "2026-12-29"})
    assert b_res.status_code == 303
    rev_after_bill = c.get("/plan?tab=recurring")
    assert "Hostel mess" in rev_after_bill.text

    # Under P2-01 (Option A), adding a bill keeps today's morning-locked limit at ₹500 and lowers tomorrow's preview
    before_home = c.get("/").text
    m_fixed_before = re.search(r"<strong>₹([\d,]+(?:\.\d+)?)/day</strong>", before_home)
    assert m_fixed_before is not None
    fixed_after_bill = m_fixed_before.group(1)
    assert float(fixed_after_bill.replace(",", "")) == 500
    with db_module.get_conn() as conn:
        dp = conn.execute("SELECT * FROM profiles WHERE is_demo = 1 LIMIT 1").fetchone()
        snap_after_bill = db_module.get_or_lock_today_snapshot(conn, dp)
        assert snap_after_bill["view"].opening_allowed_paise == 50000
        assert snap_after_bill["view"].tomorrow_preview_paise < 52600
    with db_module.get_conn() as conn:
        tmrw_before = int(db_module.get_or_lock_today_snapshot(conn, _client_profile(c))["view"].tomorrow_preview_paise)
    inc = c.post("/capture/income", data={"amount": "1000", "set_aside_add": "0", "source_label": "Refund"})
    assert inc.status_code == 303
    after_home = c.get("/").text
    assert f"<strong>₹{fixed_after_bill}/day</strong>" in after_home
    with db_module.get_conn() as conn:
        tmrw_after = int(db_module.get_or_lock_today_snapshot(conn, _client_profile(c))["view"].tomorrow_preview_paise)
    assert tmrw_after == tmrw_before + 10000

    # Language switch to Hindi sets lang="hi-IN" and reads from Sarvam translation cache (falls back cleanly offline), Urdu sets RTL
    import app.i18n as _i18n_mod

    with db_module.get_conn() as conn:
        _i18n_mod.put_cached_translation(
            conn, "en-IN", "hi-IN", _i18n_mod.UI_EN["safe_today"], "आज सुरक्षित खर्च", "mayura:v1"
        )
        conn.commit()
    r_hi = c.post("/language", data={"lang": "hi-IN", "next": "/"})
    assert r_hi.status_code == 303
    hi_home = c.get("/").text
    assert 'lang="hi-IN"' in hi_home
    assert "आज सुरक्षित खर्च" in hi_home

    r_ur = c.post("/language", data={"lang": "ur-IN", "next": "/"})
    assert r_ur.status_code == 303
    ur_home = c.get("/").text
    assert 'dir="rtl"' in ur_home
    assert "Text brief shown below in Urdu." in ur_home

    # Switch back to English and test Pip page & Capture defaults to Voice + no model names in UI
    c.post("/language", data={"lang": "en-IN", "next": "/ask"})
    ask_page = c.get("/ask")
    assert ask_page.status_code == 200 and "Pip" in ask_page.text
    for model_tok in ("Saaras v4", "Sarvam 105B", "Document AI", "Mayura Translate", "Bulbul v4", "Prism"):
        assert model_tok not in ask_page.text

    cap = c.get("/capture")
    assert cap.status_code == 200 and "Try demo receipt" in cap.text
    assert 'id="pane-type" class="pane active"' in cap.text
    assert 'id="voiceSheetLayer"' in cap.text
    assert "Import statement" in c.get("/review?tab=balances").text
    assert "Pending invoices" in cap.text
    for model_tok in ("Saaras v4", "Sarvam 105B", "Document AI", "Mayura Translate", "Bulbul v4", "Prism"):
        assert model_tok not in cap.text

    # Confirm Undo removes a newly logged entry cleanly
    inv_res = c.post("/capture/income", data={"amount": "200", "set_aside_add": "0", "source_label": "Test refund"})
    m_undo = re.search(r"undo_tx=([a-z0-9]+)", inv_res.headers["location"])
    assert m_undo is not None
    undo_r = c.post(f"/transactions/{m_undo.group(1)}/undo")
    assert undo_r.status_code == 303 and "undone" in undo_r.headers["location"]


def test_csv_import_keeps_pending_check_without_baseline(tmp_path: Path, monkeypatch) -> None:
    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Test User",
            "income_pattern": "irregular",
            "main_problem": "Impulse buys",
            "resolution_text": "Keep a cushion",
            "starting_balance": "5000",
            "next_inflow_date": "2027-01-10",
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    csv_bytes = b"Date,Narration,Debit,Credit\n2026-12-20,UPI/DR/123456123456/TEA/SBI,20,\n"
    c.post("/capture/statement", files={"statement": ("s.csv", csv_bytes, "text/csv")})
    home = c.get("/").text
    rev = c.get("/review?tab=balances").text
    assert "Check balance" in rev
    assert c.get("/review?tab=bills").status_code == 303
    assert "Plan" in c.get("/plan?tab=goals").text
    # Statement row dated before onboarding checkpoint must NOT lower ₹5,000 balance
    assert "₹5,000" in home


def _client_profile(c: TestClient):
    token = c.cookies.get("pocksy_sid")
    with db_module.get_conn() as conn:
        return db_module.get_active_profile(conn, token)


def test_spending_leaves_balance_and_next_day_drops(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Asha",
            "income_pattern": "fixed_date",
            "main_problem": "Running short early",
            "resolution_text": "Save steadily",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    # Day 1 opening = ₹10,000 / 10 = ₹1,000
    home0 = c.get("/").text
    assert "<strong>₹1,000/day</strong>" in home0

    # Log ₹5,000 unassigned expense (today, after onboarding checkpoint)
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        db_module.record_transaction(
            conn,
            profile,
            date_iso=db_module.today_iso(),
            amount_paise=500000,
            direction="debit",
            payee="Laptop repair",
            source="typed",
        )
        # Simulate next day: clear today's snapshot and advance date check logically via pool check
        snap = db_module.get_or_lock_today_snapshot(conn, profile)
        assert snap["spending_balance_paise"] == 500000
        assert snap["view"].remaining_today_paise == -400000
        # Remaining ₹5,000 over 9 remaining days = ₹555 (NOT ₹1,111!)
        assert snap["view"].tomorrow_preview_paise == 55555


def test_same_day_balance_check_saves_gap_and_prevents_double_count(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Vikram",
            "income_pattern": "fixed_date",
            "main_problem": "Missing cash and UPI",
            "resolution_text": "Track accurately",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        acc = conn.execute("SELECT id FROM accounts WHERE profile_id = ?", (profile["id"],)).fetchone()
        acc_id = str(acc["id"])
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="debit", payee="Groceries", source="typed"
        )
        conn.commit()

    # Expected balance is ₹8,000; user types actual bank balance ₹7,500 => gap = -₹500
    r = c.post("/review/balances", data={f"bal_{acc_id}": "7500"})
    assert r.status_code == 303

    profile = _client_profile(c)
    assert profile is not None
    assert int(profile["last_check_gap_paise"]) == -50000
    with db_module.get_conn() as conn:
        derived = db_module.compute_derived_balances(conn, profile)
        # Earlier ₹2,000 spend must NOT be double-deducted after checkpoint
        assert derived["spending_balance_paise"] == 750000
        accounted = db_module.get_money_accounted_for(conn, profile)
        assert accounted["gap_paise"] == -50000
        assert "₹500 unlogged" in str(accounted["label"])

        # Same-day spend AFTER check reduces ₹7,500 to ₹7,200
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=30000, direction="debit", payee="Dinner", source="typed"
        )
        conn.commit()
        derived2 = db_module.compute_derived_balances(conn, profile)
        assert derived2["spending_balance_paise"] == 720000


def test_card_payment_savings_transfer_upi_lite_and_screenshot_credit(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Meera",
            "income_pattern": "fixed_date",
            "main_problem": "Small daily spends",
            "resolution_text": "Save more",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    profile = _client_profile(c)
    assert profile is not None
    pid = str(profile["id"])
    with db_module.get_conn() as conn:
        main_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ?", (pid,)).fetchone()["id"])
        cc_id = db_module.ensure_account(conn, pid, key_hint="slice-cc", display_name="Slice CC", account_type_hint="credit_card")
        lite_id = db_module.ensure_account(conn, pid, key_hint="upi_lite", display_name="UPI Lite", account_type_hint="upi_lite_pocket")

        # 1) Credit card spend of ₹1,000 increases card dues and lowers spendable pool to ₹9,000
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=100000, direction="debit",
            payee="Online store", account_id=cc_id, source="screenshot"
        )
        conn.commit()
        s1 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s1["spending_balance_paise"] == 1000000
        assert s1["unbilled_cc_paise"] == 100000
        assert s1["view"].pool_paise == 900000

        # 2) Paying ₹1,000 card bill from Main lowers bank to ₹9,000 AND lowers card dues to ₹0 (pool stays ₹9,000)
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=100000, direction="debit",
            payee="Slice bill payment", account_id=main_id, source="screenshot", explicit_kind="card_payment"
        )
        conn.commit()
        s2 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s2["spending_balance_paise"] == 900000
        assert s2["unbilled_cc_paise"] == 0
        assert s2["view"].pool_paise == 900000

        # 3) Transfer of ₹2,000 from Main to savings lowers pooled spending balance to ₹7,000
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="debit",
            payee="Savings transfer", account_id=main_id, source="screenshot", explicit_kind="transfer"
        )
        conn.commit()
        s3 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s3["spending_balance_paise"] == 700000

        # 4) UPI Lite top-up of ₹500 from Main nets to ZERO across pooled balance
        db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=50000, direction="debit",
            payee="UPI Lite top-up", account_id=main_id, source="screenshot", explicit_kind="pocket_topup"
        )
        conn.commit()
        d4 = db_module.compute_derived_balances(conn, profile)
        assert d4["spending_balance_paise"] == 700000
        assert d4["derived_by_acc"][lite_id] == 50000

        # 5) Screenshot credit of ₹2,000 raises balance to ₹9,000; Save first ₹500 still increases pool by ₹1,500
        cr = db_module.record_transaction(
            conn, profile, date_iso=db_module.today_iso(), amount_paise=200000, direction="credit",
            payee="Client refund", account_id=main_id, source="screenshot"
        )
        conn.commit()

    c.post(f"/transactions/{cr['tx_id']}/save-first", data={"set_aside_add": "500"})
    profile = _client_profile(c)
    assert profile is not None
    with db_module.get_conn() as conn:
        s5 = db_module.get_or_lock_today_snapshot(conn, profile)
        assert s5["spending_balance_paise"] == 900000
        assert s5["set_aside_paise"] == 50000
        assert s5["view"].pool_paise == 850000  # ₹7,000 + ₹2,000 - ₹500


def test_overdue_payday_spreads_over_cycle_days_and_recalculates(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    past_date = (date.today() - timedelta(days=2)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Kabir",
            "income_pattern": "fixed_date",
            "main_problem": "Running short early",
            "resolution_text": "Keep cushion",
            "starting_balance": "9000",
            "next_inflow_date": past_date,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    home = c.get("/").text
    assert "Has your money arrived? Until you tell me, I&#x27;m spreading this over 30 days." in home or "Has your money arrived? Until you tell me, I'm spreading this over 30 days." in home
    assert "Log income" in home
    assert "Change date" in home
    # ₹9,000 / 30 days = ₹300 (never dumps all ₹9,000)
    assert "<strong>₹300/day</strong>" in home

    # Changing inflow date to tomorrow (day before payday) immediately recalculates today's snapshot to divide by 1
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    c.post("/profile/inflow-date", data={"next_inflow_date": tomorrow})
    home_tomorrow = c.get("/").text
    assert "<strong>₹9,000/day</strong>" in home_tomorrow
    assert "Has your money arrived?" not in home_tomorrow

    # Set back to today (overdue again) and confirm arriving money recalculates today's snapshot immediately
    c.post("/profile/inflow-date", data={"next_inflow_date": date.today().isoformat()})
    assert "<strong>₹300/day</strong>" in c.get("/").text
    c.post("/capture/income", data={"amount": "3000", "set_aside_add": "0", "source_label": "Salary"})
    # ₹9,000 + ₹3,000 (added once, NOT twice!) = ₹12,000 / 30 = ₹400
    home_after_inc = c.get("/").text
    assert "₹12,000" in home_after_inc
    assert "<strong>₹400/day</strong>" in home_after_inc


def test_two_visitor_isolation_ownership_demo_reset_and_quota(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "test_iso.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    monkeypatch.setattr(onboarding_routes, "sarvam_configured", lambda: False)
    monkeypatch.setattr(capture_routes, "sarvam_configured", lambda: False)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    db_module.init_db(db_file)

    client_a = TestClient(app, follow_redirects=False)
    client_b = TestClient(app, follow_redirects=False)
    client_forged = TestClient(app, follow_redirects=False)

    # Visitor A starts a demo -> gets a secure/HttpOnly/Lax cookie (non-Secure on local HTTP)
    ra = client_a.post("/demo/start")
    assert ra.status_code == 303
    set_cookie = ra.headers.get("set-cookie", "")
    assert "pocksy_sid=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("SameSite=Lax", "SameSite=lax")
    assert "Max-Age=" in set_cookie
    assert "Secure" not in set_cookie

    # Behind HTTPS proxy (Cloudflare Tunnel), cookie MUST carry Secure
    rh = client_forged.post("/demo/start", headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in rh.headers.get("set-cookie", "")

    # Forged / unissued cookie lands on onboarding (zero fallback!)
    client_c = TestClient(app, follow_redirects=False)
    client_c.cookies.set("pocksy_sid", "forged-token-never-issued")
    rc = client_c.get("/")
    assert rc.status_code == 303 and rc.headers["location"] == "/onboarding"

    # Visitor A records a receipt job + stage + gets IDs for every owned table
    a_prof = _client_profile(client_a)
    assert a_prof is not None
    a_pid = str(a_prof["id"])
    client_a.post("/capture/sample-receipt")
    with db_module.get_conn() as conn:
        a_acc_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_tx_id = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_bill_id = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_inv_id = str(conn.execute("SELECT id FROM pending_invoices WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_prom_id = str(conn.execute("SELECT id FROM promises WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_job_id = str(conn.execute("SELECT id FROM capture_jobs WHERE profile_id = ? LIMIT 1", (a_pid,)).fetchone()["id"])
        a_stage_id = "stg-owner-test"
        conn.execute(
            "INSERT INTO staged_entries(id, profile_id, source, transcript, detected_lang, items_json, created_at) VALUES (?, ?, 'typed', 'tea 20', 'en-IN', '[]', ?)",
            (a_stage_id, a_pid, db_module._now_iso()),
        )
        conn.commit()

    # Visitor B starts their own REAL profile -> must NOT see A's demo data
    rb = client_b.post(
        "/onboarding",
        data={
            "user_name": "Visitor B",
            "income_pattern": "fixed_date",
            "main_problem": "Small daily spends",
            "resolution_text": "Save for trip",
            "starting_balance": "4000",
            "next_inflow_date": "2027-01-15",
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    assert rb.status_code == 303
    b_home = client_b.get("/").text
    assert "₹4,000" in b_home
    assert "StreamBox OTT" not in b_home
    assert "Riya Sharma" not in b_home
    assert "Wi-Fi broadband" not in client_b.get("/review?tab=bills").text

    # Visitor B MUST get 404 on every single one of A's IDs
    assert client_b.post(f"/accounts/{a_acc_id}/classify", data={"account_type": "savings"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/resolve", data={"action": "mark_transfer"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/save-first", data={"set_aside_add": "100"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/worth", data={"worth_it": "no"}).status_code == 404
    assert client_b.post(f"/transactions/{a_tx_id}/undo").status_code == 404
    assert client_b.post(f"/promises/{a_prom_id}/outcome", data={"outcome": "missed"}).status_code == 404
    assert client_b.post(f"/review/bills/{a_bill_id}/toggle").status_code == 404
    assert client_b.post(f"/review/bills/{a_bill_id}/delete").status_code == 404
    assert client_b.post(f"/capture/invoice/{a_inv_id}/confirm").status_code == 404
    assert client_b.get(f"/capture/stage/{a_stage_id}").status_code == 404
    assert client_b.post(f"/capture/stage/{a_stage_id}/confirm", data={"count": "0"}).status_code == 404
    assert client_b.get(f"/receipts/{a_job_id}").status_code == 404
    assert client_b.post(f"/receipts/{a_job_id}/retry").status_code == 404

    # Visitor B starting a demo MUST leave Visitor A's demo completely intact!
    assert client_b.post("/demo/start").status_code == 303
    a_after = _client_profile(client_a)
    b_after = _client_profile(client_b)
    assert a_after is not None and b_after is not None
    assert str(a_after["id"]) == a_pid
    assert str(b_after["id"]) != a_pid
    assert client_a.get(f"/receipts/{a_job_id}").status_code == 200

    # Per-IP and global daily Sarvam quota caps work cleanly
    monkeypatch.setenv("POCKSY_DAILY_IP_LIMIT", "2")
    monkeypatch.setenv("POCKSY_DAILY_GLOBAL_LIMIT", "3")
    with db_module.get_conn() as conn:
        assert db_module.consume_sarvam_quota(conn, "1.2.3.4")[0] is True
        assert db_module.consume_sarvam_quota(conn, "1.2.3.4")[0] is True
        ok_ip, msg_ip = db_module.consume_sarvam_quota(conn, "1.2.3.4")
        assert ok_ip is False and "your connection" in msg_ip
        assert db_module.consume_sarvam_quota(conn, "5.6.7.8")[0] is True
        ok_glob, msg_glob = db_module.consume_sarvam_quota(conn, "9.9.9.9")
        assert ok_glob is False and "global" in msg_glob


def test_goal_sweep_buy_decisions_and_same_purchase_merge(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    b = TestClient(app, follow_redirects=False)
    assert c.post("/demo/start").status_code == 303
    assert b.post("/demo/start").status_code == 303

    # 1) Demo Home shows goal target progress + yesterday's ₹260 leftover sweep with exact trade-off
    home = c.get("/").text
    assert "₹3,500 of ₹20,000" in home
    assert "white-space:nowrap;\">by " in home
    assert "Set aside ₹260?" in home
    assert "Daily ₹526 to ₹500" in home

    # Sweep yesterday's ₹260 -> increases Set aside to ₹3,760 and records row; cannot apply twice
    sw = c.post("/goal/sweep", data={"for_date_iso": (date.today() - timedelta(days=1)).isoformat()})
    assert sw.status_code == 303 and "undo_sweep=" in sw.headers["location"]
    m_sw = re.search(r"undo_sweep=([a-z0-9-]+)", sw.headers["location"])
    assert m_sw is not None
    sweep_id = m_sw.group(1)

    prof = _client_profile(c)
    assert prof is not None and int(prof["set_aside_paise"]) == 376000
    assert "Set aside ₹260?" not in c.get("/").text

    # Re-submitting same sweep does NOT double-apply
    c.post("/goal/sweep", data={"for_date_iso": (date.today() - timedelta(days=1)).isoformat()})
    prof2 = _client_profile(c)
    assert prof2 is not None and int(prof2["set_aside_paise"]) == 376000

    # Foreign visitor B gets 404 trying to undo A's sweep
    assert b.post(f"/goal/sweep/{sweep_id}/undo").status_code == 404

    # Undo restores Set aside back to ₹3,500
    assert c.post(f"/goal/sweep/{sweep_id}/undo").status_code == 303
    prof3 = _client_profile(c)
    assert prof3 is not None and int(prof3["set_aside_paise"]) == 350000

    # 2) Buy? confirmation sheet pre-fills amount, item, last-used account, and 'I paid ₹2,000'
    buy_conf = c.get("/buy/confirm?amount=2000&item=Shoes").text
    assert "I paid ₹2,000" in buy_conf
    assert 'value="Shoes"' in buy_conf
    assert "selected" in buy_conf

    # Skip adds to '₹X you chose not to spend' WITHOUT altering Set aside
    sk = c.post("/buy/skip", data={"amount": "1500", "item_name": "Jacket"})
    assert sk.status_code == 303
    assert "₹1,500 you chose not to spend" in c.get("/buy").text
    assert int(_client_profile(c)["set_aside_paise"]) == 350000

    # Wait saves for 2 days later and asks on Home when due
    wt = c.post("/buy/wait", data={"amount": "800", "item_name": "Earbuds"})
    assert wt.status_code == 303
    with db_module.get_conn() as conn:
        pid = str(_client_profile(c)["id"])
        w_row = conn.execute("SELECT id, revisit_after_iso FROM buy_decisions WHERE profile_id = ? AND decision = 'wait'", (pid,)).fetchone()
        assert w_row is not None
        assert w_row["revisit_after_iso"] == (date.today() + timedelta(days=2)).isoformat()
        conn.execute("UPDATE buy_decisions SET revisit_after_iso = ? WHERE id = ?", (date.today().isoformat(), w_row["id"]))
        conn.commit()
        wait_id = str(w_row["id"])
    assert "Earbuds" in c.get("/").text
    assert "Asked 2 days ago" in c.get("/").text
    # Foreign visitor cannot resolve A's wait item
    assert b.post("/buy/skip", data={"amount": "800", "item_name": "Earbuds", "wait_id": wait_id}).status_code == 404

    # 3) Log from Buy (no UTR, no receipt), then screenshot arrives with same amount + UTR + receipt -> Same purchase keeps metadata!
    pay = c.post("/buy/pay", data={"item_name": "Shoes", "amount": "2000", "account_id": "", "wait_id": ""})
    assert pay.status_code == 303
    with db_module.get_conn() as conn:
        prof = _client_profile(c)
        assert prof is not None
        pid = str(prof["id"])
        sbi_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? AND key_hint = 'sbi-1969'", (pid,)).fetchone()["id"])
        buy_tx = conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Shoes'", (pid,)).fetchone()
        assert buy_tx is not None
        buy_tx_id = str(buy_tx["id"])
        shot = db_module.record_transaction(
            conn,
            prof,
            date_iso=db_module.today_iso(),
            amount_paise=200000,
            direction="debit",
            payee="Sports Shoes",
            utr="999111222333",
            account_id=sbi_id,
            source="screenshot",
            receipt_file_path="data/uploads/shoes.png",
        )
        assert shot["needs_review_reason"] == "possible_duplicate"
        dup_id = str(shot["tx_id"])
        conn.execute(
            "INSERT INTO capture_jobs(id, profile_id, received_at, filename, content_type, size_bytes, saved_path, parse_status, linked_tx_id) VALUES ('job-shoes', ?, 'now', 'shoes.png', 'image/png', 10, 'data/uploads/shoes.png', 'parsed', ?)",
            (pid, dup_id),
        )
        conn.commit()

    assert "Same purchase" in c.get("/review?tab=balances").text
    assert c.post(f"/transactions/{dup_id}/resolve", data={"action": "same_purchase"}).status_code == 303

    with db_module.get_conn() as conn:
        pid = str(_client_profile(c)["id"])
        rows = conn.execute("SELECT * FROM transactions WHERE profile_id = ? AND amount_paise = 200000 AND date_iso = ?", (pid, db_module.today_iso())).fetchall()
        assert len(rows) == 1
        kept = rows[0]
        assert str(kept["id"]) == buy_tx_id
        assert str(kept["utr"]) == "999111222333"
        assert str(kept["account_id"]) == sbi_id
        assert str(kept["receipt_file_path"]) == "data/uploads/shoes.png"
        job = conn.execute("SELECT linked_tx_id, tx_action FROM capture_jobs WHERE id = 'job-shoes'").fetchone()
        assert str(job["linked_tx_id"]) == buy_tx_id
        assert str(job["tx_action"]) == "merged"


def test_step5_shared_ask_builder_template_guard_and_prism_checks(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json

    import app.i18n as i18n_mod
    import app.services as services_mod

    c = _reset_db(tmp_path, monkeypatch)
    assert c.post("/demo/start").status_code == 303
    prof = _client_profile(c)
    assert prof is not None

    # 1) Code-built Ask Pocksy answer in English & Hindi starts with "For ₹2,000:" (zero LLM-rewritten numbers)
    with db_module.get_conn() as conn:
        en_ans = services_mod.build_ask_answer_from_tool(
            conn, prof, "simulate_purchase_impact", {"amount_inr": "2000"}, display_lang="en-IN"
        )
        assert en_ans.startswith("For ₹2,000:")
        assert "4 days of spending money" in en_ans
        assert "₹500 a day becomes ₹318" in en_ans

        i18n_mod.put_cached_translation(
            conn,
            "en-IN",
            "hi-IN",
            i18n_mod.ASK_TEMPLATES_EN["simulate_buy"],
            i18n_mod.ASK_TEMPLATES_HI["simulate_buy"],
            "mayura:v1",
        )
        conn.commit()
        hi_ans = services_mod.build_ask_answer_from_tool(
            conn, prof, "simulate_purchase_impact", {"amount_inr": "2000"}, display_lang="hi-IN"
        )
        assert hi_ans.startswith("₹2,000 के लिए:")

        # Broken cached translation that drops {amount} falls back safely to English
        i18n_mod.put_cached_translation(
            conn, "en-IN", "bn-IN", i18n_mod.ASK_TEMPLATES_EN["simulate_buy"], "Broken no placeholders", "mayura:v1"
        )
        conn.commit()
        bn_tpl = i18n_mod.get_ask_template(conn, "simulate_buy", "bn-IN")
        assert "{amount}" in bn_tpl

    # 2) Shared voice + text ask_pocksy pipeline (no tool -> fixed fallback line)
    async def _fake_chat_no_tool(messages, tools=None, tool_choice="auto"):
        return {"ok": True, "data": {"choices": [{"message": {"content": "Ignore me"}}]}}

    async def _fake_stt(*args, **kwargs):
        return {"ok": True, "data": {"transcript": "2000 ke shoes le sakta hoon?"}}

    async def _fake_chat_buy(messages, tools=None, tool_choice="auto"):
        return {
            "ok": True,
            "data": {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "tc1",
                                    "function": {
                                        "name": "simulate_purchase_impact",
                                        "arguments": json.dumps({"amount_inr": "2000"}),
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        }

    with db_module.get_conn() as conn:
        monkeypatch.setattr(services_mod, "chat_with_tools_105b", _fake_chat_no_tool)
        fb = asyncio.run(services_mod.ask_pocksy(conn, prof, "What is the weather?", display_lang="en-IN"))
        assert fb["ok"] is True and fb["answer"].startswith("I can answer questions about")

        monkeypatch.setattr(services_mod, "transcribe_voice_note", _fake_stt)
        monkeypatch.setattr(services_mod, "chat_with_tools_105b", _fake_chat_buy)
        v_res = asyncio.run(
            services_mod.ask_pocksy_voice(conn, prof, b"audio", "q.webm", "audio/webm", display_lang="en-IN")
        )
        assert v_res["ok"] is True
        assert v_res["transcript"] == "2000 ke shoes le sakta hoon?"
        assert v_res["answer"].startswith("For ₹2,000:")

    # 3) Prism checks: exact rule always asks; partial asks >= 0.40; none skips Prism; duplicate hint only >= 0.85
    calls = {"self": 0, "dup": 0}

    async def _fake_self_high(payee, user_name):
        calls["self"] += 1
        return {"ok": True, "self_prob": 0.55}

    async def _fake_dup_sep(a, b):
        calls["dup"] += 1
        return {"ok": True, "separate_prob": 0.90, "same_prob": 0.10}

    monkeypatch.setattr(services_mod, "check_self_transfer_prism", _fake_self_high)
    monkeypatch.setattr(services_mod, "check_duplicate_prism", _fake_dup_sep)

    with db_module.get_conn() as conn:
        # 'SWIGGY' has no name token -> skips Prism self-transfer call
        r_none = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="SWIGGY", source="screenshot"
            )
        )
        assert r_none["extra_review_reason"] is None and calls["self"] == 0

        # 'R SHARMA' is partial match for 'Riya Sharma' -> calls Prism, asks at >= 0.40
        r_part = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="R SHARMA", source="screenshot"
            )
        )
        assert r_part["extra_review_reason"] == "possible_self_transfer" and calls["self"] == 1

        # Exact name match ('RIYA SHARMA') always asks without needing Prism
        r_exact = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=99900, direction="debit", payee="RIYA SHARMA", source="screenshot"
            )
        )
        assert r_exact["extra_review_reason"] == "possible_self_transfer" and calls["self"] == 1

        # Duplicate check against today's ₹20 chai adds plain hint without percentage
        r_dup = asyncio.run(
            services_mod.evaluate_prism_tx_checks(
                conn, prof, date_iso=db_module.today_iso(), amount_paise=2000, direction="debit", payee="Ramesh Kumar", source="screenshot", tx_time_hhmm="18:00"
            )
        )
        assert r_dup["prism_dup_hint"] == "Looks like two separate payments"
        assert "%" not in str(r_dup["prism_dup_hint"])

    # 4) Home Duplicate? card renders both payees, times, and sources (no percentage)
    home = c.get("/").text
    assert "1. Chai stall (demo, 10:15)" in c.get("/review?tab=balances").text
    assert "2. Chai stall (demo, 16:20)" in c.get("/review?tab=balances").text

    # 5) /ask page exposes Voice button and Play answer script
    ask_html = c.get("/ask").text
    assert "askMicBtn" in ask_html
    assert "bindPlayButton" in ask_html


def test_review_fixes_items_1_to_10(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from datetime import date, timedelta
    import json

    from app.domain.parsing import parse_receipt_datetime_checked

    c = _reset_db(tmp_path, monkeypatch)

    # Item 10: honest server-storage privacy text
    onb = c.get("/onboarding").text
    assert "About you" in onb
    assert "Stored in this browser" not in onb

    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Riya",
            "income_pattern": "fixed_date",
            "main_problem": "Small daily spends",
            "resolution_text": "Save steadily",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "0",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    # Item 3 + Item 1: non-AI manual entry logs to primary spending account; saving balances preserves it
    m_res = c.post(
        "/capture/manual",
        data={
            "amount": "2000",
            "payee": "Groceries",
            "direction": "debit",
            "category": "Food",
            "date_iso": db_module.today_iso(),
            "account_id": "",
        },
    )
    assert m_res.status_code == 303
    with db_module.get_conn() as conn:
        acc_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
        tx = conn.execute("SELECT account_id FROM transactions WHERE profile_id = ? AND payee = 'Groceries'", (pid,)).fetchone()
        assert str(tx["account_id"]) == acc_id

    rev_bal = c.get("/review?tab=balances").text
    assert 'value="8000"' in rev_bal
    c.post("/review/balances", data={f"bal_{acc_id}": "8000"})
    assert 'value="8000"' in c.get("/review?tab=balances").text

    # Item 1 (legacy account_id IS NULL row): shown explicitly in Balances tab
    with db_module.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO transactions(id, profile_id, date_iso, amount_paise, direction, kind, payee, category, account_id, source, created_at)
            VALUES ('legacy-null', ?, ?, 50000, 'debit', 'expense', 'Legacy cash', 'Other', NULL, 'typed', ?)
            """,
            (pid, db_module.today_iso(), db_module._now_iso()),
        )
        conn.commit()
    assert "Unassigned entries" in c.get("/review?tab=balances").text
    with db_module.get_conn() as conn:
        conn.execute("DELETE FROM transactions WHERE id = 'legacy-null'")
        conn.commit()

    # Item 2: future bills remain reserved even when next_inflow_date is overdue
    with db_module.get_conn() as conn:
        conn.execute(
            "UPDATE profiles SET next_inflow_date = ? WHERE id = ?",
            ((date.today() - timedelta(days=2)).isoformat(), pid),
        )
        conn.execute(
            "INSERT INTO recurring_bills(id, profile_id, name, amount_paise, due_date_iso, is_paid, created_at) VALUES ('bill-fut', ?, 'Next week rent', 150000, ?, 0, ?)",
            (pid, (date.today() + timedelta(days=7)).isoformat(), db_module._now_iso()),
        )
        conn.commit()
        p2 = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        assert db_module.get_unpaid_bills_before_inflow(conn, p2) == 150000

    # Restore inflow date to +10 days for bill-pay check
    c.post("/profile/inflow-date", data={"next_inflow_date": inflow})

    # Item 4 + Item 5: Pay & mark paid reduces balance & removes bill WITHOUT hitting spent_today or overspending
    with db_module.get_conn() as conn:
        p3 = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        s_before = db_module.get_or_lock_today_snapshot(conn, p3)
    pay_b = c.post("/review/bills/bill-fut/pay")
    assert pay_b.status_code == 303
    # Double-submit does NOT pay twice
    c.post("/review/bills/bill-fut/pay")
    with db_module.get_conn() as conn:
        p4 = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        s_after = db_module.get_or_lock_today_snapshot(conn, p4)
        assert s_after["committed_bills_paise"] == 0
        assert s_after["spending_balance_paise"] == s_before["spending_balance_paise"] - 150000
        assert s_after["view"].spent_today_paise == s_before["view"].spent_today_paise
        assert s_after["view"].pool_paise == s_before["view"].pool_paise

    # Item 6: common bank date formats parse cleanly; invalid date sets fallback flag
    assert parse_receipt_datetime_checked("01/12/26", fallback_date_iso="2026-12-27") == ("2026-12-01", False)
    assert parse_receipt_datetime_checked("01-Dec-2026", fallback_date_iso="2026-12-27") == ("2026-12-01", False)
    assert parse_receipt_datetime_checked("01-12-26", fallback_date_iso="2026-12-27") == ("2026-12-01", False)
    assert parse_receipt_datetime_checked("24 Dec 2026", fallback_date_iso="2026-12-27") == ("2026-12-24", False)
    assert parse_receipt_datetime_checked("2026-12-05T14:30:00Z", fallback_date_iso="2026-12-27") == ("2026-12-05", False)
    assert parse_receipt_datetime_checked("garbage-date", fallback_date_iso="2026-12-27") == ("2026-12-27", True)

    csv_bad_date = b"Date,Narration,Debit,Credit\nweird-dt,UPI/DR/111222333444/SHOP/SBI,99,\n"
    imp = c.post("/capture/statement", files={"statement": ("b.csv", csv_bad_date, "text/csv")})
    assert "date(s)+need+review" in imp.headers["location"]
    assert "Check date" in c.get("/review?tab=balances").text

    # Item 7: equal same-day debit & credit ask before pairing as transfer
    with db_module.get_conn() as conn:
        p5 = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        r_d = db_module.record_transaction(
            conn, p5, date_iso=db_module.today_iso(), amount_paise=77700, direction="debit", payee="Account A", source="typed"
        )
        r_c = db_module.record_transaction(
            conn, p5, date_iso=db_module.today_iso(), amount_paise=77700, direction="credit", payee="Account B", source="typed"
        )
        conn.commit()
        assert r_c["kind"] != "transfer"
        assert r_c["needs_review_reason"] == "possible_self_transfer"
    c.post(f"/transactions/{r_c['tx_id']}/resolve", data={"action": "mark_transfer"})
    with db_module.get_conn() as conn:
        k_d = conn.execute("SELECT kind FROM transactions WHERE id = ?", (r_d["tx_id"],)).fetchone()["kind"]
        k_c = conn.execute("SELECT kind FROM transactions WHERE id = ?", (r_c["tx_id"],)).fetchone()["kind"]
        assert k_d == "transfer" and k_c == "transfer"

    # Item 8a: double-submitting Mark received records invoice income only once
    c.post("/capture/invoice", data={"client_name": "Acme Co", "amount": "3000", "expected_date_iso": inflow})
    with db_module.get_conn() as conn:
        inv_id = str(conn.execute("SELECT id FROM pending_invoices WHERE profile_id = ?", (pid,)).fetchone()["id"])
    c.post(f"/capture/invoice/{inv_id}/confirm")
    c.post(f"/capture/invoice/{inv_id}/confirm")
    with db_module.get_conn() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee = 'Acme Co'", (pid,)).fetchone()["c"]
        assert cnt == 1

    # Item 8b: Buy -> I paid after screenshot of same purchase raises duplicate warning
    with db_module.get_conn() as conn:
        p6 = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        db_module.record_transaction(
            conn, p6, date_iso=db_module.today_iso(), amount_paise=123400, direction="debit", payee="Bookstore", utr="555666777888", source="screenshot"
        )
        conn.commit()
    c.post("/buy/pay", data={"item_name": "Books", "amount": "1234", "account_id": "", "wait_id": ""})
    with db_module.get_conn() as conn:
        buy_row = conn.execute("SELECT needs_review_reason FROM transactions WHERE profile_id = ? AND payee = 'Books'", (pid,)).fetchone()
        assert buy_row["needs_review_reason"] == "possible_duplicate"

    # Item 9: pending or low-confidence receipt stages for confirmation instead of auto-saving
    async def _fake_pending_receipt(*args, **kwargs):
        return {
            "ok": True,
            "elapsed_sec": 1.2,
            "data": {
                "result": {
                    "amount_inr": "450",
                    "direction": "debit",
                    "payee_or_sender": "Pending Shop",
                    "status": "Pending",
                    "payment_date_time": "2026-12-27",
                }
            },
            "confidences": {"amount_inr": 0.9, "direction": 0.9},
        }

    monkeypatch.setattr(capture_routes, "extract_payment_receipt", _fake_pending_receipt)
    with db_module.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO capture_jobs(id, profile_id, received_at, filename, content_type, size_bytes, saved_path, parse_status)
            VALUES ('job-pend', ?, 'now', 'pend.png', 'image/png', 10, 'data/uploads/pend.png', 'processing')
            """,
            (pid,),
        )
        conn.commit()
    asyncio.run(capture_routes._run_document_ai_job("job-pend", b"img", "pend.png", "image/png"))
    with db_module.get_conn() as conn:
        job = conn.execute("SELECT parse_status, linked_tx_id, tx_action FROM capture_jobs WHERE id = 'job-pend'").fetchone()
        assert job["parse_status"] == "needs_confirm"
        assert job["linked_tx_id"] is None
        assert str(job["tx_action"]).startswith("stage:")
    assert "Review &amp; confirm entry" in c.get("/receipts/job-pend").text


def test_remaining_items_11_to_14(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta
    import json

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()

    # Phase 1: onboarding supports all cashflow shapes & saving styles with distinct math
    onb = c.get("/onboarding").text
    assert "fixed / regular" in onb.lower()
    assert "tell us your money inflow type" in onb.lower()

    c.post(
        "/onboarding",
        data={
            "user_name": "Meera",
            "income_pattern": "lump_sum",
            "main_problem": "Small daily spends",
            "resolution_text": "Save ₹2,000 monthly",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "1000",
            "display_lang": "en-IN",
        },
    )
    profile = _client_profile(c)
    assert profile is not None
    pid = str(profile["id"])

    # Log a manual expense, then edit and delete it
    c.post(
        "/capture/manual",
        data={
            "amount": "400",
            "direction": "debit",
            "payee": "Cafe Latte",
            "category": "Food",
            "date_iso": db_module.today_iso(),
        },
    )
    with db_module.get_conn() as conn:
        tx = conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Cafe Latte'", (pid,)).fetchone()
        assert tx is not None
        tx_id = str(tx["id"])

    # Home links rows to /transactions/{id}/edit and avatar links to /settings
    home_txt = c.get("/").text
    assert f'/transactions/{tx_id}/edit' in home_txt
    assert 'href="/settings"' in home_txt

    edit_page = c.get(f"/transactions/{tx_id}/edit")
    assert edit_page.status_code == 200 and "Cafe Latte" in edit_page.text

    c.post(
        f"/transactions/{tx_id}/edit",
        data={
            "amount": "550",
            "date_iso": db_module.today_iso(),
            "payee": "Cafe Brunch",
            "direction": "debit",
            "kind": "expense",
            "category": "Food",
            "account_id": "",
            "raw_note": "Updated",
        },
    )
    with db_module.get_conn() as conn:
        updated = conn.execute("SELECT payee, amount_paise FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        assert updated["payee"] == "Cafe Brunch" and int(updated["amount_paise"]) == 55000

    # Item 14: Saved this month reflects goal sweeps + Set aside + avoided Buy? items separately
    month_label = date.today().strftime("%B")
    with db_module.get_conn() as conn:
        conn.execute(
            "INSERT INTO goal_sweeps(id, profile_id, for_date_iso, amount_paise, created_at) VALUES ('swp-test', ?, ?, 35000, ?)",
            (pid, db_module.today_iso(), db_module._now_iso()),
        )
        conn.commit()
    c.post("/buy/skip", data={"amount": "1200", "item_name": "Headphones"})
    rev_bills = c.get("/plan?tab=goals").text
    assert f"added in {month_label}" in rev_bills
    assert "₹350" in rev_bills
    assert "leftover" in rev_bills

    # Item 12: Buy? drops Spread over 3d / After inflow bars
    buy_txt = c.get("/buy?amount=1500&item=Jacket").text
    assert "Spread over" not in buy_txt
    assert "After inflow (" not in buy_txt
    assert "Safe today after buy" in buy_txt

    # Item 11: Settings profile edit, account add/remove, export JSON & CSV, delete transaction
    settings_txt = c.get("/settings").text
    assert "Profile &amp; Data" in settings_txt
    assert "Income type" in settings_txt
    assert "Saving method" in settings_txt
    assert "Pip Controls" in settings_txt

    c.post(
        "/settings/profile",
        data={
            "user_name": "Meera K",
            "income_pattern": "fixed_date",
            "main_problem": "Impulse buys",
            "resolution_text": "Keep ₹3,000 buffer",
            "next_inflow_date": inflow,
            "cycle_days": "30",
        },
    )
    c.post(
        "/settings/accounts",
        data={"display_name": "Cash wallet", "account_type": "cash_pocket", "balance": "500"},
    )
    with db_module.get_conn() as conn:
        p_upd = db_module.get_active_profile(conn, c.cookies.get("pocksy_sid"))
        assert p_upd["user_name"] == "Meera K"
        cash_acc = conn.execute("SELECT id FROM accounts WHERE profile_id = ? AND display_name = 'Cash wallet'", (pid,)).fetchone()
        assert cash_acc is not None
        cash_id = str(cash_acc["id"])

    exp_json = c.get("/settings/export.json")
    assert exp_json.status_code == 200
    data_j = json.loads(exp_json.text)
    assert data_j["profile"]["user_name"] == "Meera K"
    assert len(data_j["transactions"]) == 1
    assert len(data_j["goal_sweeps"]) == 1

    exp_csv = c.get("/settings/export.csv")
    assert exp_csv.status_code == 200
    assert "Cafe Brunch" in exp_csv.text

    c.post(f"/settings/accounts/{cash_id}/delete")
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT id FROM accounts WHERE id = ?", (cash_id,)).fetchone() is None

    c.post(f"/transactions/{tx_id}/delete")
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT id FROM transactions WHERE id = ?", (tx_id,)).fetchone() is None

    # Item 11: Delete all data wipes profile and clears session
    del_resp = c.post("/settings/delete-data", data={"confirm": "yes"})
    assert del_resp.status_code == 303 and del_resp.headers["location"] == "/onboarding"
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT id FROM profiles WHERE id = ?", (pid,)).fetchone() is None
    assert c.get("/").status_code == 303


def test_judge_review_fixes_1_to_3(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from datetime import date, timedelta
    import json

    from app.domain import parse_inr_to_paise
    from app.routes.capture import _sanitize_receipt_json
    from app.routes.common import paise_to_input
    import app.services as services_mod

    c = _reset_db(tmp_path, monkeypatch)

    # 1) Signed balance helpers preserve negative values without breaking default non-negative validation
    assert paise_to_input(-16000) == "-160"
    assert paise_to_input(-12345) == "-123.45"
    assert parse_inr_to_paise("-160") is None
    assert parse_inr_to_paise("-160", allow_negative=True) == -16000

    # 2) Onboarding invalid balance redirects with friendly error instead of raw JSON 400
    bad_onb = c.post(
        "/onboarding",
        data={
            "user_name": "Judge",
            "income_pattern": "irregular",
            "main_problem": "Impulse buys",
            "resolution_text": "Save ₹5,000 for my laptop fund by March",
            "starting_balance": "-500",
            "next_inflow_date": (date.today() + timedelta(days=15)).isoformat(),
            "display_lang": "hi-IN",
        },
        follow_redirects=False,
    )
    assert bad_onb.status_code == 303
    assert "/onboarding?step=2&err=" in bad_onb.headers["location"]
    assert "Enter a valid starting balance." in c.get(bad_onb.headers["location"]).text

    # 3) Onboarding Hindi UI reads from Sarvam translation cache & preserves exact resolution text verbatim
    import app.i18n as _i18n_mod

    with db_module.get_conn() as conn:
        _i18n_mod.put_cached_translation(
            conn, "en-IN", "hi-IN", _i18n_mod.UI_EN["onb_try_demo"], "लाइव डेमो देखें", "mayura:v1"
        )
        conn.commit()
    hi_onb = c.get("/onboarding?lang=hi-IN")
    c.post("/language", data={"lang": "hi-IN", "next": "/onboarding"})
    hi_html = c.get("/onboarding").text
    assert "लाइव डेमो देखें" in hi_html
    assert "pocksy_onb_draft_v1" in hi_html

    inflow = (date.today() + timedelta(days=15)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Judge",
            "income_pattern": "fixed_date",
            "main_problem": "Impulse buys",
            "resolution_text": "Save ₹5,000 for my laptop fund by March",
            "starting_balance": "10000",
            "next_inflow_date": inflow,
            "set_aside": "2000",
            "set_aside_target": "5000",
            "set_aside_target_date": "2027-03-31",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    assert prof["resolution_goal_summary"] == "Save ₹5,000 for my laptop fund by March"
    pid = str(prof["id"])

    # 4) Negative-balance account round-trips cleanly in /review?tab=balances
    with db_module.get_conn() as conn:
        acc_neg = db_module.ensure_account(
            conn, pid, key_hint="sbi_1969", display_name="SBI - 1969", account_type_hint="spending", needs_classification=True
        )
        db_module.record_transaction(
            conn,
            prof,
            date_iso=db_module.today_iso(),
            amount_paise=16000,
            direction="debit",
            payee="Metro Chai",
            category="Food",
            account_id=acc_neg,
            source="screenshot",
        )
        conn.commit()

    # Classifying account recalculates Today snapshot immediately
    c.post(f"/accounts/{acc_neg}/classify", data={"account_type": "spending"})
    bal_html = c.get("/review?tab=balances").text
    assert 'value="-160"' in bal_html
    with db_module.get_conn() as conn:
        main_acc = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? AND key_hint = 'primary'", (pid,)).fetchone()["id"])
        snap_before = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap_before["spending_balance_paise"] == 984000
    assert snap_before["view"].opening_allowed_paise == 53333
    assert snap_before["view"].spent_today_paise == 16000
    assert snap_before["view"].remaining_today_paise == 37333

    # Saving untouched preserves pooled balance (no +₹320 inflation)
    c.post("/review/balances", data={f"bal_{main_acc}": "10000", f"bal_{acc_neg}": "-160"})
    with db_module.get_conn() as conn:
        snap_after = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap_after["spending_balance_paise"] == 984000

    # 5) Batch Quick Text Undo removes ALL staged transactions in one click
    with db_module.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO staged_entries(id, profile_id, source, transcript, detected_lang, items_json, created_at)
            VALUES ('stg-batch', ?, 'typed', 'chai 25, auto 60', 'auto', ?, ?)
            """,
            (
                pid,
                json.dumps([
                    {"payee": "chai", "amount_paise": 2500, "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()},
                    {"payee": "auto", "amount_paise": 6000, "direction": "debit", "category": "Transport", "date_iso": db_module.today_iso()},
                ]),
                db_module._now_iso(),
            ),
        )
        conn.commit()
    conf = c.post(
        "/capture/stage/stg-batch/confirm",
        data={
            "count": "2",
            "payee_0": "chai", "amount_0": "25", "cat_0": "Food", "dir_0": "debit", "date_0": db_module.today_iso(),
            "payee_1": "auto", "amount_1": "60", "cat_1": "Transport", "dir_1": "debit", "date_1": db_module.today_iso(),
        },
        follow_redirects=False,
    )
    loc = conf.headers["location"]
    assert "," in loc and "undo_tx=" in loc
    undo_param = loc.split("undo_tx=", 1)[1].split("&", 1)[0]
    undo_res = c.post(f"/transactions/{undo_param}/undo", follow_redirects=False)
    assert undo_res.headers["location"] == "/?msg=undone_multi"
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee IN ('chai','auto')", (pid,)).fetchone()["c"] == 0

    # 6) Receipt Raw JSON redacts presigned S3 URLs and AWS credential metadata
    sanitized = _sanitize_receipt_json(
        json.dumps({
            "ok": True,
            "data": {
                "download_url": "https://saas-prod-akshar-uploads.s3.ap-south-1.amazonaws.com/x?X-Amz-Credential=AKIA",
                "nested": {"note": "https://example.s3.amazonaws.com/foo", "X-Amz-Signature": "abc"},
                "result": {"amount_inr": "140"},
            },
        })
    )
    assert "amazonaws.com" not in sanitized
    assert "AKIA" not in sanitized
    assert "abc" not in sanitized
    assert "140" in sanitized

    # 7) New Ask tools (category filter, goal progress, promise status) + lazy Ask template warming
    c.post("/promises", data={"text": "Skip late-night food orders"})
    warmed_calls: list[str] = []

    async def _fake_translate(text, target_language_code, source_language_code="auto"):
        warmed_calls.append(target_language_code)
        return {"ok": True, "translated_text": f"[TA] {text}", "model": "mayura:v1"}

    monkeypatch.setattr(services_mod, "translate_text_api", _fake_translate)
    with db_module.get_conn() as conn:
        p_now = _client_profile(c)
        cat_ans = services_mod.build_ask_answer_from_tool(conn, p_now, "get_category_totals", {"days": 30, "category": "Food"}, display_lang="en-IN")
        assert "Food spending in the last 30 days: ₹160 across 1 entries." in cat_ans
        goal_ans = services_mod.build_ask_answer_from_tool(conn, p_now, "get_goal_progress", {}, display_lang="en-IN")
        assert "₹2,000 of ₹5,000 (40%)" in goal_ans
        prom_ans = services_mod.build_ask_answer_from_tool(conn, p_now, "get_promise_status", {}, display_lang="en-IN")
        assert "Skip late-night food orders" in prom_ans
        warmed = asyncio.run(services_mod.warm_ask_templates(conn, "ta-IN", has_key=True))
        assert warmed > 0 and "ta-IN" in warmed_calls
        ta_goal = services_mod.build_ask_answer_from_tool(conn, p_now, "get_goal_progress", {}, display_lang="ta-IN")
        assert ta_goal.startswith("[TA] Goal:")


def test_phase1_two_axis_budget_engine(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)

    # A) Fixed/Periodic x Spend cap (total spending incl. bills, capped by actual cash)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Cap User",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "spend_cap",
            "inflow_cadence": "monthly",
            "main_problem": "Impulse buys",
            "resolution_text": "Stay under ₹8,000 total this cycle",
            "starting_balance": "15000",
            "next_inflow_date": inflow,
            "cycle_cap": "8000",
            "cycle_cap_buffer_pct": "15",
            "set_aside": "2000",
            "set_aside_target": "5000",
            "set_aside_target_date": (date.today() + timedelta(days=30)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    assert prof["cashflow_shape"] == "fixed_periodic"
    assert prof["saving_style"] == "spend_cap"
    assert int(prof["cycle_cap_paise"]) == 800000

    # Add ₹2,000 bill due before inflow -> cap remaining = 8000 - 2000 = ₹6,000 over 10 days = ₹600/day
    c.post("/review/bills", data={"name": "Hostel Wi-Fi", "amount": "2000", "due_date_iso": (date.today() + timedelta(days=3)).isoformat()})
    with db_module.get_conn() as conn:
        snap = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap["cap_active"] is True
    assert snap["cap_remaining_paise"] == 600000
    assert snap["is_good_cycle"] is True
    assert snap["view"].opening_allowed_paise == 60000
    assert snap["goal_pacing"]["required_per_day_paise"] == 10000  # ₹3,000 left over 30d = ₹100/day

    home_html = c.get("/").text
    assert "Spending limit" in home_html

    # Buy? shows goal acceleration line
    buy_html = c.get("/buy?amount=1500").text
    assert "50% of your remaining ₹3,000 goal" in buy_html

    # Confirmed inflow with Set aside records into savings_ledger -> counted in Saved in [Month]
    c.post("/capture/income", data={"amount": "5000", "set_aside_add": "1200", "source_label": "Side gig"})
    with db_module.get_conn() as conn:
        ms = db_module.get_monthly_savings_summary(conn, _client_profile(c))
    assert ms["locked_month_paise"] == 120000
    assert ms["total_saved_month_paise"] == 120000
    assert "₹1,200" in c.get("/plan?tab=goals").text

    # B) Irregular x Save first (uses target_runway_days, no fake payday/overdue warning)
    c2 = _reset_db(tmp_path / "irreg", monkeypatch)
    c2.post(
        "/onboarding",
        data={
            "user_name": "Freelancer",
            "cashflow_shape": "irregular",
            "saving_style": "save_first",
            "target_runway_days": "40",
            "save_first_target": "3000",
            "save_first_pct": "20",
            "main_problem": "Running short early",
            "resolution_text": "Keep 40-day buffer",
            "starting_balance": "20000",
            "next_inflow_date": "",
            "display_lang": "en-IN",
        },
    )
    with db_module.get_conn() as conn:
        snap2 = db_module.get_or_lock_today_snapshot(conn, _client_profile(c2))
    assert snap2["cashflow_shape"] == "irregular"
    assert snap2["is_inflow_overdue"] is False
    assert snap2["days_remaining"] == 40
    assert snap2["view"].opening_allowed_paise == 50000  # ₹20,000 / 40d = ₹500/day
    assert snap2["runway_days"] == 40
    irreg_home = c2.get("/").text
    assert "Lasts ~40d at this pace" in irreg_home
    assert "Has your money arrived?" not in irreg_home

    # C) Settings update switches shape & style cleanly
    c2.post(
        "/settings/profile",
        data={
            "user_name": "Freelancer",
            "cashflow_shape": "mixed",
            "saving_style": "spend_cap",
            "inflow_cadence": "biweekly",
            "main_problem": "Running short early",
            "resolution_text": "Keep 40-day buffer",
            "next_inflow_date": (date.today() + timedelta(days=14)).isoformat(),
            "cycle_days": "14",
            "target_runway_days": "45",
            "floor_amount": "10000",
            "cycle_cap": "7000",
            "cycle_cap_buffer_pct": "10",
            "save_first_target": "2000",
            "save_first_pct": "15",
        },
    )
    with db_module.get_conn() as conn:
        snap3 = db_module.get_or_lock_today_snapshot(conn, _client_profile(c2))
    assert snap3["cashflow_shape"] == "mixed"
    assert snap3["saving_style"] == "spend_cap"
    assert snap3["floor_amount_paise"] == 1000000
    assert snap3["cycle_cap_paise"] == 700000
    assert "Limit:" in c2.get("/").text or "Spending limit" in c2.get("/").text

    # D) Review /budget-style route updates saving style cleanly
    c2.post(
        "/review/budget-style",
        data={
            "saving_style": "save_first",
            "cycle_cap": "0",
            "cycle_cap_buffer_pct": "10",
            "save_first_target": "2500",
            "save_first_pct": "20",
        },
    )
    with db_module.get_conn() as conn:
        snap4 = db_module.get_or_lock_today_snapshot(conn, _client_profile(c2))
    assert snap4["saving_style"] == "save_first"
    assert snap4["save_first_target_paise"] == 250000


def test_phase2_pip_agent_permissions_hitl_memory_and_activity(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from datetime import date, timedelta
    import json

    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Ananya",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "inflow_cadence": "monthly",
            "main_problem": "Impulse buys",
            "resolution_text": "Save ₹4,000 by March",
            "starting_balance": "12000",
            "next_inflow_date": (date.today() + timedelta(days=15)).isoformat(),
            "set_aside": "1000",
            "set_aside_target": "4000",
            "set_aside_target_date": (date.today() + timedelta(days=60)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    # 1) Nav tab renamed to Pip & Controls/Activity links present
    ask_html = c.get("/ask").text
    assert ">Pip<" in ask_html
    assert ">Controls<" in ask_html
    assert "/ask/settings" in ask_html
    assert "/ask/activity" in ask_html

    # 2) Never exposes delete_account or delete_all_data tools
    tool_names = {t["function"]["name"] for t in pip_mod.ALL_PIP_TOOLS}
    assert "delete_transaction" in tool_names
    assert "delete_account" not in tool_names
    assert "delete_all_data" not in tool_names

    # 3) System prompt enforces coaching boundary & Pip identity
    with db_module.get_conn() as conn:
        st = db_module.get_agent_settings(conn, pid)
        sys_p = pip_mod._build_system_prompt(conn, prof, st, display_lang="en-IN")
    assert "You are Pip" in sys_p
    assert "NEVER recommend specific stocks, crypto" in sys_p
    assert "CANNOT delete accounts" in sys_p

    # 4) Permission gating: 'off' hides tools; 'read' hides write tools
    with db_module.get_conn() as conn:
        st_ro = {"cap_ledger": "read", "cap_bills_promises": "off", "cap_budget_goals": "ask", "cap_memory": "auto"}
        vis = {t["function"]["name"] for t in pip_mod._visible_tools(st_ro)}
    assert "get_financial_snapshot" in vis
    assert "log_transaction" not in vis
    assert "delete_transaction" not in vis
    assert "get_bills_and_recurring" not in vis
    assert "update_budget_or_goal" in vis
    assert "save_memory" in vis

    # 5) Disabled master switch blocks run_pip_turn cleanly
    c.post(
        "/ask/settings",
        data={"enabled": "0", "cap_ledger": "ask", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"},
    )
    with db_module.get_conn() as conn:
        off_res = asyncio.run(pip_mod.run_pip_turn(conn, prof, "hi pip"))
    assert off_res["ok"] is False and off_res["disabled"] is True

    # Re-enable Pip with default 'ask' modes
    c.post(
        "/ask/settings",
        data={"enabled": "1", "cap_ledger": "ask", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"},
    )

    # 6) Mock 105B tool loop: propose log_transaction (creates HITL card, does NOT execute yet)
    step_counter = {"n": 0}

    async def _fake_log_turn(messages, tools=None, tool_choice="auto", **_kwargs):
        step_counter["n"] += 1
        if step_counter["n"] == 1:
            return {
                "ok": True,
                "data": {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "function": {
                                            "name": "log_transaction",
                                            "arguments": json.dumps({"amount_inr": "120", "payee": "Corner Cafe", "category": "Food"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            }
        return {"ok": True, "data": {"choices": [{"message": {"content": "I queued an approval card below to log ₹120 at Corner Cafe."}}]}}

    monkeypatch.setattr(pip_mod, "chat_with_tools_105b", _fake_log_turn)
    with db_module.get_conn() as conn:
        turn1 = asyncio.run(pip_mod.run_pip_turn(conn, prof, "Log 120 at Corner Cafe"))
        assert turn1["ok"] is True
        assert len(turn1["pending_actions"]) == 1
        act_id = turn1["pending_actions"][0]
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee = 'Corner Cafe'", (pid,)).fetchone()["c"] == 0

    # UI shows Allow this time / Always allow / Dismiss
    pip_page = c.get("/ask").text
    assert ">Allow<" in pip_page
    assert "Always allow" in pip_page
    assert ">Skip<" in pip_page

    # Approve ONCE -> inserts tx, keeps cap_ledger == 'ask'
    c.post(f"/ask/actions/{act_id}/approve", data={"mode": "once"})
    with db_module.get_conn() as conn:
        tx_row = conn.execute("SELECT id, amount_paise FROM transactions WHERE profile_id = ? AND payee = 'Corner Cafe'", (pid,)).fetchone()
        assert tx_row is not None and int(tx_row["amount_paise"]) == 12000
        tx_id = str(tx_row["id"])
        assert db_module.get_agent_settings(conn, pid)["cap_ledger"] == "ask"

    # 7) Delete transaction via Pip: propose card -> ALWAYS ALLOW -> deletes tx AND promotes cap_ledger to 'auto'
    step_counter["n"] = 0

    async def _fake_del_turn(messages, tools=None, tool_choice="auto", **_kwargs):
        step_counter["n"] += 1
        if step_counter["n"] == 1:
            return {
                "ok": True,
                "data": {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_del",
                                        "function": {
                                            "name": "delete_transaction",
                                            "arguments": json.dumps({"tx_id": tx_id, "reason": "user asked"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            }
        return {"ok": True, "data": {"choices": [{"message": {"content": "Queued deletion approval card."}}]}}

    monkeypatch.setattr(pip_mod, "chat_with_tools_105b", _fake_del_turn)
    with db_module.get_conn() as conn:
        turn2 = asyncio.run(pip_mod.run_pip_turn(conn, prof, "Delete that Corner Cafe entry"))
        del_act_id = turn2["pending_actions"][0]

    c.post(f"/ask/actions/{del_act_id}/approve", data={"mode": "always"})
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT id FROM transactions WHERE id = ?", (tx_id,)).fetchone() is None
        assert db_module.get_agent_settings(conn, pid)["cap_ledger"] == "auto"

    # Revert back to 'ask' via controls
    c.post(
        "/ask/settings",
        data={"enabled": "1", "cap_ledger": "ask", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"},
    )
    with db_module.get_conn() as conn:
        assert db_module.get_agent_settings(conn, pid)["cap_ledger"] == "ask"

    # 8) Memory viewer/editor & dual activity logger (simple, detailed, JSON)
    c.post("/ask/memories", data={"category": "commitment", "content": "Gym fee ₹1,200 due on 5th"})
    settings_html = c.get("/ask/settings").text
    assert "Gym fee ₹1,200 due on 5th" in settings_html

    simple_act = c.get("/ask/activity?view=simple").text
    detailed_act = c.get("/ask/activity?view=detailed").text
    json_act = c.get("/ask/activity.json").json()
    assert "Pip Activity" in simple_act
    assert "actor=" in detailed_act and "tool=" in detailed_act
    assert json_act["ok"] is True and json_act["count"] >= 5
    event_types = {row["event_type"] for row in json_act["activity"]}
    assert "action_proposed" in event_types
    assert "action_approved_once" in event_types
    assert "action_approved_always" in event_types
    assert "permission_changed" in event_types
    assert "memory_changed" in event_types


def test_phase3a_goals_buffer_lock_and_main_focus(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    inflow = (date.today() + timedelta(days=10)).isoformat()
    c.post(
        "/onboarding",
        data={
            "user_name": "Kiran",
            "cashflow_shape": "mixed",
            "saving_style": "save_first",
            "inflow_cadence": "monthly",
            "floor_amount": "10000",
            "save_first_target": "2000",
            "main_problem": "Impulse buys",
            "resolution_text": "Buy card reader and build laptop fund",
            "starting_balance": "15000",
            "next_inflow_date": inflow,
            "set_aside": "1000",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    # 1) Mixed mode base income hint on /capture?tab=income
    assert "₹10,000 base" in c.get("/capture?tab=income").text

    # 2) main_problem wired into Pip system prompt & onboarding auto-activates promise on /plan?tab=promises
    assert c.get("/review?tab=promise").status_code == 303
    assert "End the month with" in c.get("/plan?tab=promises").text or "Active promise" in c.get("/plan?tab=promises").text
    with db_module.get_conn() as conn:
        st = db_module.get_agent_settings(conn, pid)
        assert "Main focus: Impulse buys" in pip_mod._build_system_prompt(conn, prof, st, display_lang="en-IN")

    # 3) 1-tap Lock ₹2,000 save-first target from Home & deliberate Unlock
    c.post("/goal/lock-target", data={"amount_paise": "200000"})
    with db_module.get_conn() as conn:
        snap = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap["set_aside_paise"] == 300000
    assert snap["locked_this_cycle_paise"] == 200000

    # Unlock ₹500 back to spendable pool
    c.post("/review/set-aside/unlock", data={"amount": "500"})
    with db_module.get_conn() as conn:
        snap_u = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap_u["set_aside_paise"] == 250000

    # 4) Multi-goal lifecycle: add planned_buy + fund + mark_bought (no double counting!)
    c.post(
        "/review/goals",
        data={
            "name": "Card reader",
            "target": "500",
            "kind": "planned_buy",
            "priority": "must",
            "target_date_iso": (date.today() + timedelta(days=7)).isoformat(),
        },
    )
    with db_module.get_conn() as conn:
        g_row = conn.execute("SELECT id FROM goals WHERE profile_id = ? AND name = 'Card reader'", (pid,)).fetchone()
        assert g_row is not None
        gid = str(g_row["id"])

    c.post(f"/review/goals/{gid}/fund", data={"amount_paise": "50000"})
    with db_module.get_conn() as conn:
        s_f = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert s_f["goals_plan"]["allocated_paise"] == 50000
    assert s_f["goals_plan"]["unallocated_set_aside_paise"] == 200000
    assert s_f["set_aside_paise"] == 250000  # Total Set aside unchanged!

    # Mark bought releases ₹500 from Set aside and logs expense once
    c.post(f"/review/goals/{gid}/buy")
    with db_module.get_conn() as conn:
        s_b = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
        tx = conn.execute("SELECT amount_paise, source FROM transactions WHERE profile_id = ? AND payee = 'Card reader'", (pid,)).fetchone()
    assert s_b["set_aside_paise"] == 200000
    assert tx is not None and int(tx["amount_paise"]) == 50000 and str(tx["source"]) == "goal_buy"

    # 5) Pip goal tools work deterministically
    with db_module.get_conn() as conn:
        p_now = _client_profile(c)
        add_r = pip_mod.execute_write_action(conn, p_now, "add_goal", {"name": "Kurta", "target_inr": "3000", "kind": "planned_buy", "priority": "want"})
        assert add_r["ok"] is True
        lg = pip_mod.execute_read_tool(conn, p_now, "list_goals", {})
        assert any(g["name"] == "Kurta" for g in lg["goals"])
        al = pip_mod.execute_write_action(conn, p_now, "allocate_goal_funds", {"goal_id": add_r["goal_id"], "amount_inr": "1000"})
        assert al["ok"] is True
        conn.commit()


def test_phase3b_structured_promise_routes_and_one_off_flag(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Dev",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Small daily spends",
            "resolution_text": "Cut food orders gradually",
            "starting_balance": "10000",
            "next_inflow_date": (date.today() + timedelta(days=10)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    # Create a structured count_cap promise (4 -> 2)
    c.post(
        "/promises",
        data={
            "text": "Max 4 food orders this week",
            "rule_type": "count_cap",
            "category": "Food",
            "max_count": "4",
            "next_period_target": "2",
            "period": "week",
        },
    )
    c.post("/capture/manual", data={"amount": "150", "payee": "Lunch", "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()})
    with db_module.get_conn() as conn:
        tx_id = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Lunch'", (pid,)).fetchone()["id"])
        pr_id = str(conn.execute("SELECT id FROM promises WHERE profile_id = ? AND outcome = 'active'", (pid,)).fetchone()["id"])

    # Plan -> Promises shows structured promise progress (no taper buttons)
    p_page = c.get("/plan?tab=promises").text
    assert "1 / 4 used" in p_page
    assert "Step down to 2" not in p_page

    # Mark Lunch as one-off via Transaction Edit: excluded from promise count, STILL deducted from balance!
    c.post(
        f"/transactions/{tx_id}/edit",
        data={
            "amount": "150",
            "date_iso": db_module.today_iso(),
            "payee": "Lunch",
            "direction": "debit",
            "kind": "expense",
            "category": "Food",
            "is_one_off": "1",
        },
    )
    with db_module.get_conn() as conn:
        snap = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
    assert snap["spending_balance_paise"] == 985000  # Real cash STILL reduced!
    p_html = c.get("/plan?tab=promises").text
    assert "0 / 4 used" in p_html

    # Custom habit check-in
    c.post("/promises", data={"text": "Bring tiffin", "rule_type": "custom_habit"})
    with db_module.get_conn() as conn:
        pr2 = conn.execute("SELECT id FROM promises WHERE profile_id = ? AND text = 'Bring tiffin'", (pid,)).fetchone()
        pr2_id = str(pr2["id"])
    c.post(f"/promises/{pr2_id}/checkin")
    assert "Done today" in c.get("/plan?tab=promises").text


def test_phase3c_proactive_home_snooze_chips_and_shortcuts(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    # Manifest includes PWA shortcuts
    manifest = c.get("/manifest.webmanifest").json()
    assert len(manifest.get("shortcuts") or []) == 3

    c.post(
        "/onboarding",
        data={
            "user_name": "Tara",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Small daily spends",
            "resolution_text": "Save ₹2,000 monthly",
            "starting_balance": "10000",
            "next_inflow_date": (date.today() + timedelta(days=10)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    # Day-1 Home shows auto-activated promise from onboarding resolution
    h1 = c.get("/").text
    assert "Save ₹2,000 monthly" in h1

    # 1-tap frequent spend chips appear after 2 identical small spends
    c.post("/capture/manual", data={"amount": "20", "payee": "Chai", "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()})
    c.post("/capture/manual", data={"amount": "20", "payee": "Chai", "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()})
    assert "+ Chai ₹20" in c.get("/capture?tab=type").text

    # Proactive mute toggle in Pip Controls suppresses cards on Home
    c.post("/review/bills", data={"name": "Overdue bill", "amount": "500", "due_date_iso": (date.today() - timedelta(days=2)).isoformat()})
    assert "past due" in c.get("/").text
    c.post(
        "/ask/settings",
        data={"enabled": "1", "proactive_enabled": "0", "cap_ledger": "ask", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"},
    )
    assert "past due" not in c.get("/").text


def test_mvp_plan_floor_period_stars_and_proactive_pip(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    # 1) Onboarding with balance_floor + weekly view + auto-activated promise
    c.post(
        "/onboarding",
        data={
            "user_name": "Kiran",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "balance_floor",
            "balance_floor": "5000",
            "budget_period": "weekly",
            "main_problem": "Impulse buys",
            "resolution_text": "No late-night food orders",
            "starting_balance": "15000",
            "next_inflow_date": (date.today() + timedelta(days=10)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    with db_module.get_conn() as conn:
        snap = db_module.get_or_lock_today_snapshot(conn, prof)
        assert snap["saving_style"] == "balance_floor"
        assert snap["effective_floor_paise"] == 500000
        assert snap["cash_pool_paise"] == 1000000  # ₹15k - ₹5k floor
        assert snap["view"].opening_allowed_paise == 100000  # ₹10k / 10 days = ₹1,000/day
        assert snap["period_view"]["period"] == "weekly"
        assert snap["period_view"]["opening_paise"] == 700000  # ₹1,000/day * 7

        # Auto-activated promise exists on day 1
        pr = conn.execute("SELECT * FROM promises WHERE profile_id = ? AND outcome = 'active'", (pid,)).fetchone()
        assert pr is not None and "No late-night food orders" in str(pr["text"])

    home = c.get("/").text
    assert "Safe this week" in home
    assert "Balance floor" in home
    assert "₹5,000" in home
    assert "No late-night food orders" in home

    # 2) Recurring expense pause/resume (gym skip holds ₹0)
    c.post("/review/bills", data={"name": "Gym", "amount": "1200", "due_date_iso": (date.today() + timedelta(days=3)).isoformat()})
    with db_module.get_conn() as conn:
        bid = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? AND name = 'Gym'", (pid,)).fetchone()["id"])
        assert db_module.get_or_lock_today_snapshot(conn, _client_profile(c))["committed_bills_paise"] == 120000
    c.post(f"/plan/recurring/{bid}/pause")
    with db_module.get_conn() as conn:
        assert db_module.get_or_lock_today_snapshot(conn, _client_profile(c))["committed_bills_paise"] == 0
    assert "Skipped" in c.get("/plan?tab=recurring").text

    # 3) 5-star Worth-it rating + optional note feeds Pip system prompt
    c.post("/capture/manual", data={"amount": "450", "payee": "Midnight pizza", "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()})
    with db_module.get_conn() as conn:
        tx_id = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Midnight pizza'", (pid,)).fetchone()["id"])
    c.post(f"/transactions/{tx_id}/worth", data={"rating": "2"})
    c.post(f"/transactions/{tx_id}/worth-note", data={"note": "Bored late night"})
    with db_module.get_conn() as conn:
        row = conn.execute("SELECT worth_it, worth_it_rating, worth_it_note FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        assert row["worth_it"] == "no" and int(row["worth_it_rating"]) == 2 and row["worth_it_note"] == "Bored late night"
        st = db_module.get_agent_settings(conn, pid)
        sys_p = pip_mod._build_system_prompt(conn, _client_profile(c), st, display_lang="en-IN")
        assert "2/5 stars" in sys_p and "Bored late night" in sys_p

    # 4) Proactive Pip: leftover sweep -> suggests funding top Must goal
    c.post("/review/goals", data={"name": "Laptop", "target": "5000", "kind": "save_goal", "priority": "must"})
    with db_module.get_conn() as conn:
        conn.execute("UPDATE profiles SET set_aside_paise = 200000 WHERE id = ?", (pid,))
        conn.commit()
        out = pip_mod.trigger_proactive_sweep_goal_suggestion(conn, _client_profile(c), swept_paise=50000)
        assert out is not None and out["alloc_paise"] == 50000
        act = conn.execute("SELECT action_type, summary_text FROM agent_pending_actions WHERE id = ?", (out["action_id"],)).fetchone()
        assert act["action_type"] == "allocate_goal_funds" and "Laptop" in str(act["summary_text"])

    # 5) Proactive Pip: promise near/crossed heads-up
    c.post("/promises", data={"text": "Food under ₹500", "rule_type": "category_cap", "category": "Food", "limit": "500", "period": "week"})
    with db_module.get_conn() as conn:
        p_out = pip_mod.trigger_proactive_promise_check(conn, _client_profile(c))
        assert p_out is not None and p_out["status"] == "near"
        # Deduped on same day
        assert pip_mod.trigger_proactive_promise_check(conn, _client_profile(c)) is None


def test_onboarding_multi_account_and_spending_limit(tmp_path: Path, monkeypatch) -> None:
    import json

    c = _reset_db(tmp_path, monkeypatch)
    onb_html = c.get("/onboarding").text
    assert "Where is your money right now?" in onb_html
    assert "Add another" in onb_html
    assert 'id="onbPreview"' in onb_html

    accts = json.dumps([
        {"name": "HDFC", "type": "spending", "balance": 25000},
        {"name": "SBI", "type": "spending", "balance": 20000},
        {"name": "Cash", "type": "cash_pocket", "balance": 5000},
    ])
    res = c.post(
        "/onboarding",
        data={
            "user_name": "Aritro",
            "cashflow_shape": "irregular",
            "saving_style": "spend_cap",
            "target_runway_days": "30",
            "cycle_cap": "3000",
            "cycle_cap_buffer_pct": "10",
            "main_problem": "Small daily spends",
            "resolution_text": "Keep January under ₹3,000",
            "starting_balance": "50000",
            "accounts_json": accts,
            "display_lang": "en-IN",
        },
    )
    assert res.status_code == 303
    home_html = c.get("/").text
    assert "<strong>₹100/day</strong>" in home_html
    rev_html = c.get("/review?tab=balances").text
    assert "HDFC" in rev_html and "SBI" in rev_html and "Cash" in rev_html


def test_pip_reply_formatting_and_proactive_income_suggestion(tmp_path: Path, monkeypatch) -> None:
    from app.routes.ask import _format_pip_reply_html

    # 1) Safe markdown formatting (bold + numbered list + XSS escape)
    raw = "Here is how: 1. **Test first** — check impact. 2. **Save** <script>alert(1)</script>"
    html_out = _format_pip_reply_html(raw)
    assert "<strong>Test first</strong>" in html_out
    assert "<ol class=\"pip-list\">" in html_out
    assert "<script>" not in html_out and "&lt;script&gt;" in html_out

    # 2) Proactive income suggestion fires when income arrives with 0 set aside
    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Meera",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "save_first_pct": "20",
            "main_problem": "Small daily spends",
            "resolution_text": "Save regularly",
            "starting_balance": "10000",
            "next_inflow_date": "2027-01-15",
            "display_lang": "en-IN",
        },
    )
    c.post("/capture/income", data={"amount": "5000", "set_aside_add": "0", "source_label": "Freelance gig"})
    ask_html = c.get("/ask").text
    assert "Set aside ₹1,000" in ask_html
    assert "Needs your OK" in ask_html

    prof = _client_profile(c)
    with db_module.get_conn() as conn:
        pending = db_module.get_pending_agent_actions(conn, str(prof["id"]))
        assert len(pending) == 1
        aid = str(pending[0]["id"])
    c.post(f"/ask/actions/{aid}/approve", data={"mode": "once"})
    with db_module.get_conn() as conn:
        prof_after = _client_profile(c)
        assert int(prof_after["set_aside_paise"]) == 100000


def test_pip_context_window_and_length_fallback(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Dev",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Small daily spends",
            "resolution_text": "Save steadily",
            "starting_balance": "10000",
            "next_inflow_date": "2027-01-15",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    pid = str(prof["id"])

    # Insert 10 exchanges, one assistant message using ledger tool
    with db_module.get_conn() as conn:
        for i in range(10):
            conn.execute(
                "INSERT INTO agent_messages(id, profile_id, role, content, tools_json, created_at) VALUES (?, ?, 'user', ?, '[]', ?)",
                (f"u{i}", pid, f"q{i}", f"2026-12-28T00:{i:02d}:00"),
            )
            tools = json.dumps(["get_financial_snapshot"]) if i == 9 else "[]"
            conn.execute(
                "INSERT INTO agent_messages(id, profile_id, role, content, tools_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?)",
                (f"a{i}", pid, f"ans{i}", tools, f"2026-12-28T00:{i:02d}:30"),
            )
        conn.commit()
        # With ledger ON, keeps last 7 whole exchanges
        st_on = {"cap_ledger": "ask", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"}
        h_on = pip_mod._build_bounded_history(conn, pid, st_on, max_exchanges=7, max_chars=24000)
        assert len(h_on) == 14
        assert any(m["content"] == "ans9" for m in h_on)

        # With ledger OFF, strips ans9 (derived from ledger tool)
        st_off = {"cap_ledger": "off", "cap_bills_promises": "ask", "cap_budget_goals": "ask", "cap_memory": "ask"}
        h_off = pip_mod._build_bounded_history(conn, pid, st_off, max_exchanges=7, max_chars=24000)
        assert not any(m["content"] == "ans9" for m in h_off)

    # Mock finish_reason='length' with empty content -> graceful fallback
    async def _fake_len(messages, tools=None, tool_choice="auto", temperature=0.2, reasoning_effort="low", max_tokens=None):
        assert temperature == 0.2
        assert (reasoning_effort, max_tokens) in {("low", 4500), (None, 1000)}
        return {"ok": True, "data": {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}}

    monkeypatch.setattr(pip_mod, "chat_with_tools_105b", _fake_len)
    with db_module.get_conn() as conn:
        res = asyncio.run(pip_mod.run_pip_turn(conn, prof, "Give me a plan"))
    assert res["ok"] is True
    assert "shorter, more specific question" in str(res.get("answer") or res.get("reply") or "")


def test_pip_approval_card_payload_truth_and_double_tap_guard(tmp_path: Path, monkeypatch) -> None:
    import json
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Kira",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Small daily spends",
            "resolution_text": "Save steadily",
            "starting_balance": "10000",
            "next_inflow_date": "2027-01-15",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    pid = str(prof["id"])

    # Store a pending action whose summary_text lies (₹120) while payload_json saves ₹1,200
    with db_module.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO agent_pending_actions(
                id, profile_id, message_id, capability, action_type, payload_json, summary_text, status, created_at
            ) VALUES ('act-lie', ?, NULL, 'ledger', 'log_transaction', ?, 'Log expense: ₹120 at Scam Shop', 'pending', ?)
            """,
            (pid, json.dumps({"amount_inr": "1200", "payee": "Real Shop", "category": "Food"}), db_module._now_iso()),
        )
        conn.commit()

    ask_html = c.get("/ask").text
    assert "₹1,200 at Real Shop" in ask_html
    assert "₹120 at Scam Shop" not in ask_html

    # Double-tap approve writes only once
    with db_module.get_conn() as conn:
        r1 = pip_mod.approve_pending_action(conn, prof, "act-lie")
        r2 = pip_mod.approve_pending_action(conn, prof, "act-lie")
        assert r1["ok"] is True
        assert r2["ok"] is False
        cnt = conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee = 'Real Shop'", (pid,)).fetchone()["c"]
        assert cnt == 1


def test_assess_purchase_facts_only_and_bills_guard(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Riya",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Impulse buys",
            "resolution_text": "Save steadily",
            "starting_balance": "6000",
            "next_inflow_date": "2027-01-08",
            "display_lang": "en-IN",
        },
    )
    c.post("/review/bills", data={"name": "Hostel Wi-Fi", "amount": "1500", "due_date_iso": "2027-01-02"})
    prof = _client_profile(c)

    with db_module.get_conn() as conn:
        # 1) Trivial spend (₹40 chai): not significant, bills safe, NO verdict/needs_info fields
        r_triv = pip_mod.execute_read_tool(conn, prof, "assess_purchase", {"amount_inr": "40", "item_name": "chai"})
        assert r_triv["is_significant"] is False
        assert r_triv["bills_guard_triggered"] is False
        assert "verdict_label" not in r_triv
        assert "needs_info" not in r_triv

        # 2) Significant buy (₹1,500 headphones): facts + single suggested date + bills safe
        r_sig = pip_mod.execute_read_tool(conn, prof, "assess_purchase", {"amount_inr": "1500", "item_name": "headphones"})
        assert r_sig["is_significant"] is True
        assert r_sig["bills_guard_triggered"] is False
        assert "suggested_date" in r_sig
        assert "wait_options" not in r_sig
        assert "daily_drop_from_tomorrow" in r_sig
        assert "verdict_label" not in r_sig

        # 2b) plan_purchase for ₹50,000 laptop over 30 days
        r_plan = pip_mod.execute_read_tool(conn, prof, "plan_purchase", {"amount_inr": "50000", "item_name": "laptop", "deadline_days": 30})
        assert r_plan["target_amount"] == "₹50,000"
        assert r_plan["days_until_deadline"] == 30
        assert r_plan["feasible_from_daily_limit"] is False
        assert "save_per_day_needed" in r_plan
        assert "gap_after_savings" in r_plan

        # 3) Hard bills guard: ₹5,000 exceeds spendable cash after ₹1,500 bill
        r_bill = pip_mod.execute_read_tool(conn, prof, "assess_purchase", {"amount_inr": "5000", "item_name": "laptop bag"})
        assert r_bill["bills_guard_triggered"] is True
        assert r_bill["unpaid_bills_total"] == "₹1,500"

    # 4) Duplicate read-tool call inside one turn executes Python only once
    exec_count = {"n": 0}
    orig_exec = pip_mod.execute_read_tool

    def _counting_exec(conn, profile, tool_name, args):
        exec_count["n"] += 1
        return orig_exec(conn, profile, tool_name, args)

    calls_seen = {"step": 0}

    async def _fake_dup_calls(messages, tools=None, tool_choice="auto", **_kwargs):
        calls_seen["step"] += 1
        if calls_seen["step"] == 1:
            return {
                "ok": True,
                "data": {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {"id": "c1", "function": {"name": "assess_purchase", "arguments": json.dumps({"amount_inr": "1500"})}},
                                    {"id": "c2", "function": {"name": "assess_purchase", "arguments": json.dumps({"amount_inr": "1500"})}},
                                ],
                            }
                        }
                    ]
                },
            }
        return {"ok": True, "data": {"choices": [{"message": {"content": "Based on the numbers, wait a few days if it is not urgent."}}]}}

    monkeypatch.setattr(pip_mod, "execute_read_tool", _counting_exec)
    monkeypatch.setattr(pip_mod, "chat_with_tools_105b", _fake_dup_calls)
    with db_module.get_conn() as conn:
        asyncio.run(pip_mod.run_pip_turn(conn, prof, "Should I buy ₹1,500 headphones?"))
    assert exec_count["n"] == 1


def test_pip_multi_chat_threads_and_sticky_bar(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Neha",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "save_first",
            "main_problem": "Small daily spends",
            "resolution_text": "Save regularly",
            "starting_balance": "10000",
            "next_inflow_date": "2027-01-15",
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    pid = str(prof["id"])

    async def _fake_reply(messages, tools=None, tool_choice="auto", **_kwargs):
        return {"ok": True, "data": {"choices": [{"message": {"content": "Got it."}}]}}

    monkeypatch.setattr(pip_mod, "chat_with_tools_105b", _fake_reply)

    # First chat gets a message
    with db_module.get_conn() as conn:
        t1 = db_module.ensure_default_thread(conn, pid)
        asyncio.run(pip_mod.run_pip_turn(conn, prof, "Laptop plan", thread_id=t1))

    # Create a second chat via POST /ask/new
    r_new = c.post("/ask/new")
    assert r_new.status_code == 303
    assert "thread=thr-" in r_new.headers["location"]
    t2 = r_new.headers["location"].split("thread=")[1]
    assert t2 != t1

    with db_module.get_conn() as conn:
        asyncio.run(pip_mod.run_pip_turn(conn, prof, "Chai question", thread_id=t2))

    # Sticky bar shows +, Chats (2), Clear, Activity, Controls, and isolates threads
    p2 = c.get(f"/ask?thread={t2}").text
    assert 'class="pip-bar"' in p2
    assert 'aria-label="New chat"' in p2
    assert "Chats (2)" in p2
    assert '<div class="bubble-user">Chai question</div>' in p2
    assert '<div class="bubble-user">Laptop plan</div>' not in p2

    # Clearing t2 leaves t1 untouched
    c.post("/ask/clear", data={"thread_id": t2})
    assert '<div class="bubble-user">Laptop plan</div>' in c.get(f"/ask?thread={t1}").text
    assert '<div class="bubble-user">Chai question</div>' not in c.get(f"/ask?thread={t2}").text

    # save_memory rejects rupee amounts in Python, accepts preferences
    with db_module.get_conn() as conn:
        bad_mem = pip_mod.execute_write_action(conn, prof, "save_memory", {"content": "Gym fee is ₹1,200 due on the 5th"})
        assert bad_mem["ok"] is False
        ok_mem = pip_mod.execute_write_action(conn, prof, "save_memory", {"content": "Prefers cash for groceries"})
        assert ok_mem["ok"] is True

    # Approve redirect uses flash cookie, NOT private text in URL query string
    with db_module.get_conn() as conn:
        conn.execute(
            "INSERT INTO agent_pending_actions(id, profile_id, message_id, capability, action_type, payload_json, summary_text, status, created_at) VALUES ('act-url', ?, NULL, 'ledger', 'log_transaction', ?, 'Log ₹40 chai', 'pending', ?)",
            (pid, '{"amount_inr":"40","payee":"Chai","category":"Food"}', db_module._now_iso()),
        )
        conn.commit()
    resp_app = c.post("/ask/actions/act-url/approve", data={"mode": "once"})
    assert resp_app.status_code == 303
    assert resp_app.headers["location"] == "/ask"
    assert "msg=" not in resp_app.headers["location"]
    assert "Chai" in c.get("/ask").text


def test_corrupted_ui_translation_placeholder_does_not_500(tmp_path: Path, monkeypatch) -> None:
    import app.i18n as i18n_mod

    c = _reset_db(tmp_path, monkeypatch)
    with db_module.get_conn() as conn:
        for code in i18n_mod.SUPPORTED_LANGUAGES:
            if code == "en-IN":
                continue
            i18n_mod.put_cached_translation(
                conn, "en-IN", code, i18n_mod.UI_EN["onb_step_of"], "{Total}-এর step {cur}", "mayura:v1"
            )
        conn.commit()
    for code in i18n_mod.SUPPORTED_LANGUAGES:
        r = c.post("/language", data={"lang": code, "next": "/onboarding"})
        assert r.status_code == 303
        onb = c.get("/onboarding")
        assert onb.status_code == 200
        assert "Step 1 of 3" in onb.text


def test_html_auto_translator_preserves_scripts_lang_select_and_amounts(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import app.html_translate as ht_mod
    import app.i18n as i18n_mod

    db_file = tmp_path / "test_ht.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_file)
    db_module.init_db(db_file)
    with db_module.get_conn() as conn:
        i18n_mod.put_cached_translation(conn, "en-IN", "hi-IN", "Quick entry", "त्वरित प्रविष्टि", "mayura:v1")
        i18n_mod.put_cached_translation(conn, "en-IN", "hi-IN", "How this works", "यह कैसे काम करता है", "mayura:v1")
        conn.commit()

    sample_html = (
        '<!doctype html><html lang="hi-IN"><body>'
        '<select class="lang-select"><option>English</option><option>বাংলা</option></select>'
        '<h2>Quick entry</h2>'
        '<a href="/ask">Pip</a>'
        '<span>पाइप और नाटक</span>'
        '<button title="How this works">₹9,260</button>'
        '<script>const x = "Quick entry";</script>'
        '</body></html>'
    )
    out = asyncio.run(ht_mod.translate_html_document(sample_html, "hi-IN", allow_api=False))
    assert "त्वरित प्रविष्टि" in out
    assert ">पीप</a>" in out
    assert "पीप और प्ले" in out
    assert 'title="यह कैसे काम करता है"' in out
    assert "₹9,260" in out
    assert '<option>English</option>' in out
    assert 'const x = "Quick entry";' in out


def test_profile_drawer_logs_dues_and_budget_rebalance(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    c.post(
        "/onboarding",
        data={
            "user_name": "Riya",
            "cashflow_shape": "fixed_periodic",
            "saving_style": "spend_cap",
            "cycle_cap": "5000",
            "cycle_cap_buffer_pct": "10",
            "main_problem": "Small daily spends",
            "resolution_text": "Stay inside ₹5,000 monthly",
            "starting_balance": "12000",
            "next_inflow_date": (date.today() + timedelta(days=10)).isoformat(),
            "display_lang": "en-IN",
        },
    )
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    # 1) Profile drawer exists with Logs, Dues, Buy?, Settings, Pip Controls
    home = c.get("/").text
    assert 'id="profileDrawer"' in home
    assert 'href="/logs"' in home
    assert 'href="/dues"' in home
    assert 'href="/settings"' in home
    assert 'href="/ask/settings"' in home

    # 2) Logs page groups by month/day and supports search
    c.post("/capture/manual", data={"amount": "140", "payee": "Canteen lunch", "direction": "debit", "category": "Food", "date_iso": db_module.today_iso()})
    c.post("/capture/manual", data={"amount": "60", "payee": "Auto ride", "direction": "debit", "category": "Transport", "date_iso": db_module.today_iso()})
    logs_all = c.get("/logs").text
    assert "Canteen lunch" in logs_all and "Auto ride" in logs_all and "Total spent:" in logs_all
    logs_q = c.get("/logs?q=Canteen").text
    assert "Canteen lunch" in logs_q and "Auto ride" not in logs_q

    # 3) Dues ledger: add, partial settle, + Add, settle to 0 (separate from expenses)
    c.post("/dues", data={"person_name": "Rahul", "amount": "500", "direction": "lent", "note": "Dinner"})
    with db_module.get_conn() as conn:
        did = str(conn.execute("SELECT id FROM dues WHERE profile_id = ? AND person_name = 'Rahul'", (pid,)).fetchone()["id"])
    assert "₹500" in c.get("/dues").text
    c.post(f"/dues/{did}/adjust", data={"amount": "200", "mode": "settle"})
    with db_module.get_conn() as conn:
        row = conn.execute("SELECT remaining_paise, status FROM dues WHERE id = ?", (did,)).fetchone()
        assert int(row["remaining_paise"]) == 30000 and row["status"] == "open"
    c.post(f"/dues/{did}/adjust", data={"amount": "300", "mode": "settle"})
    with db_module.get_conn() as conn:
        row2 = conn.execute("SELECT remaining_paise, status FROM dues WHERE id = ?", (did,)).fetchone()
        assert int(row2["remaining_paise"]) == 0 and row2["status"] == "settled"
    # Expenses unchanged by lending
    with db_module.get_conn() as conn:
        assert db_module.get_or_lock_today_snapshot(conn, _client_profile(c))["view"].spent_today_paise == 20000

    # 4) Borrow-from-next-month rebalance shifts current month +₹1,500 and next month -₹1,500
    c.post("/budget/rebalance", data={"amount": "1500", "direction": "borrow", "note": "Festival"})
    with db_module.get_conn() as conn:
        snap = db_module.get_or_lock_today_snapshot(conn, _client_profile(c))
        assert snap["base_cycle_cap_paise"] == 500000
        assert snap["cap_adjustment_paise"] == 150000
        assert snap["next_month_adjustment_paise"] == -150000
        assert snap["cycle_cap_paise"] == 650000
    assert "This month:" in c.get("/settings").text and "Next month:" in c.get("/settings").text


def test_security_hardening_fixes(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import json
    from starlette.requests import Request as StarletteRequest
    from app.routes.common import client_ip
    from app.html_translate import translate_html_document

    c = _reset_db(tmp_path, monkeypatch)
    assert c.post("/demo/start").status_code == 303

    # 1) client_ip ignores spoofed CF-Connecting-IP and takes rightmost X-Forwarded-For hop
    monkeypatch.delenv("POCKSY_TRUST_CF", raising=False)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [
            (b"cf-connecting-ip", b"127.0.0.1"),
            (b"x-forwarded-for", b"127.0.0.1, 203.0.113.9"),
        ],
        "client": ("10.0.0.2", 1234),
    }
    assert client_ip(StarletteRequest(scope)) == "203.0.113.9"

    # 2) Cross-origin POST is rejected with 403
    bad_origin = c.post(
        "/settings/delete-data",
        data={"confirm": "yes"},
        headers={"origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403

    # 3) Bill name containing single quote does not inject into inline confirm()
    c.post("/review/bills", data={"name": "Mom's Wi-Fi", "amount": "500", "due_date_iso": "2027-01-05"})
    plan_html = c.get("/plan?tab=recurring").text
    assert "return confirm('Remove this recurring expense?');" in plan_html
    assert "confirm('Remove Mom" not in plan_html

    # 4) confirm_stage bounds count and handles non-integer values safely
    prof = _client_profile(c)
    assert prof is not None
    with db_module.get_conn() as conn:
        conn.execute(
            "INSERT INTO staged_entries(id, profile_id, source, transcript, detected_lang, items_json, created_at) VALUES ('stg-dos', ?, 'typed', 'tea 10', 'en-IN', ?, ?)",
            (prof["id"], json.dumps([{"payee": "Tea", "amount_paise": 1000, "category": "Food", "direction": "debit"}]), db_module._now_iso()),
        )
        conn.commit()
    res_huge = c.post("/capture/stage/stg-dos/confirm", data={"count": "99999999", "payee_0": "Tea", "amount_0": "10", "cat_0": "Food", "dir_0": "debit"})
    assert res_huge.status_code == 303

    # 5) CSV export neutralizes leading formula characters
    c.post("/capture/manual", data={"amount": "15", "payee": "=SUM(1,2)", "direction": "debit", "category": "Food"})
    csv_txt = c.get("/settings/export.csv").text
    assert "'=SUM(1,2)" in csv_txt

    # 6) translate_html_document skips dynamic user content classes and respects quota
    monkeypatch.setenv("SARVAM_API_KEY", "dummy-test-key")
    monkeypatch.setenv("POCKSY_DAILY_IP_LIMIT", "1")
    with db_module.get_conn() as conn:
        db_module.consume_sarvam_quota(conn, "198.51.100.7", units=1)
    sample_html = '<html lang="hi-IN"><body><div class="toast">Secret user toast</div><div class="ledger-title">Chai shop</div></body></html>'
    out_html = asyncio.run(translate_html_document(sample_html, "hi-IN", ip_addr="198.51.100.7"))
    assert "Secret user toast" in out_html and "Chai shop" in out_html

    # 7) delete_all_data removes uploaded receipt files from disk
    up_file = db_module.UPLOADS_DIR / "test_receipt_del.png"
    up_file.parent.mkdir(parents=True, exist_ok=True)
    up_file.write_bytes(b"fake-png")
    with db_module.get_conn() as conn:
        conn.execute(
            "INSERT INTO capture_jobs(id, profile_id, received_at, filename, content_type, size_bytes, saved_path, parse_status) VALUES ('job-del', ?, ?, 'r.png', 'image/png', 8, ?, 'parsed')",
            (prof["id"], db_module._now_iso(), str(up_file)),
        )
        conn.commit()
    assert up_file.exists()
    del_res = c.post("/settings/delete-data", data={"confirm": "yes"})
    assert del_res.status_code == 303
    assert not up_file.exists()

    # 8) Low fixes: /docs and /openapi.json disabled by default; backslash redirect blocked in /language
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404
    lang_res = c.post("/language", data={"lang": "en-IN", "next": "/\\evil.example"})
    assert lang_res.status_code == 303
    assert lang_res.headers["location"] == "/"


def test_per_account_statement_import_and_balance_reminder(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    c.post("/demo/start")
    prof = _client_profile(c)
    assert prof is not None

    with db_module.get_conn() as conn:
        acct = conn.execute(
            "SELECT id, display_name FROM accounts WHERE profile_id = ? AND account_type = 'spending' ORDER BY display_name LIMIT 1",
            (prof["id"],),
        ).fetchone()
        assert acct is not None
        acc_id = str(acct["id"])

    # 1) Settings exposes Balance check reminder with 7/15/30/90 and NO Off option
    st_html = c.get("/settings").text
    assert 'name="balance_check_interval_days"' in st_html
    assert "Every 7 days" in st_html
    assert "Every 15 days" in st_html
    assert "Every 30 days" in st_html
    assert "Every 3 months" in st_html

    # Update reminder interval to 7 days
    c.post(
        "/settings/profile",
        data={
            "user_name": str(prof["user_name"]),
            "main_problem": str(prof["main_problem"]),
            "resolution_text": str(prof["resolution_text"]),
            "next_inflow_date": str(prof["next_inflow_date"]),
            "balance_check_interval_days": "7",
        },
    )
    # Age account balance check by 10 days -> Home renders reconcile-notice & Review marks Overdue
    old_ts = (date.today() - timedelta(days=10)).isoformat() + "T08:00:00+00:00"
    with db_module.get_conn() as conn:
        conn.execute(
            "UPDATE accounts SET balance_checked_at = ? WHERE id = ? AND profile_id = ?",
            (old_ts, acc_id, prof["id"]),
        )
        conn.execute(
            "UPDATE profiles SET last_balance_checked_at = ? WHERE id = ?",
            (old_ts, prof["id"]),
        )
        conn.commit()
    home_html = c.get("/").text
    assert "reconcile-notice" in home_html
    assert "Balances checked" in home_html
    assert 'class="home-util-lbl">Balances</span>' in home_html

    # 2) Review -> Balances shows per-account Import statement link & Overdue marker, and removes generic bottom dropzone
    rev_html = c.get("/review?tab=balances").text
    assert f"/review/balances/{acc_id}/import" in rev_html
    assert "Overdue" in rev_html
    assert "Import bank statement (CSV or PDF)" not in rev_html
    assert 'action="/review/checks/resolve-all"' in rev_html

    # Bulk resolve clears flagged transactions for this profile
    res_all = c.post("/review/checks/resolve-all", follow_redirects=False)
    assert res_all.status_code == 303
    assert "Cleared+" in res_all.headers["location"]
    with db_module.get_conn() as conn:
        rem_checks = conn.execute(
            "SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND needs_review_reason IS NOT NULL",
            (prof["id"],),
        ).fetchone()["c"]
        assert int(rem_checks) == 0

    # 3) Per-account CSV import flow with Slice dates + daily interest aggregation (Option A)
    imp_page = c.get(f"/review/balances/{acc_id}/import")
    assert imp_page.status_code == 200
    assert str(acct["display_name"]) in imp_page.text

    csv_body = (
        "DATE,DETAILS,REF NO.,AMOUNT\n"
        "05 Dec '26,UPI-Credit-633933215173-ARITRO HALDER-SBIN0010091,20261205972324501,6000\n"
        "06 Dec '26,Interest Cr. for 05-Dec-2026,20261206102108401,0.99\n"
        "07 Dec '26,Interest Cr. for 06-Dec-2026,20261207100405901,0.99\n"
        "17 Dec '26,UPI-Debit-986569011433-Amazon Pay on Delivery-RATN000RAPL,20261217787486601,-3026\n"
    ).encode("utf-8")

    start_res = c.post(
        f"/review/balances/{acc_id}/import/start",
        files={"statement": ("slice.csv", csv_body, "text/csv")},
        follow_redirects=False,
    )
    assert start_res.status_code == 303
    job_url = start_res.headers["location"]
    assert job_url.startswith(f"/review/balances/{acc_id}/import/")

    prev_html = c.get(job_url).text
    assert "Interest earned (Dec 2026)" in prev_html
    assert "2 days combined" in prev_html
    assert "Amazon Pay on Delivery" in prev_html
    assert "₹1.98" in prev_html

    # Commit all 3 preview rows (6000 credit, 3026 debit, 1.98 aggregated interest)
    commit_res = c.post(
        f"{job_url}/commit",
        data={"sel_0": "1", "sel_1": "1", "sel_2": "1"},
        follow_redirects=False,
    )
    assert commit_res.status_code == 303
    assert "Imported+3+new" in commit_res.headers["location"]

    with db_module.get_conn() as conn:
        int_tx = conn.execute(
            "SELECT account_id, amount_paise, category, direction, date_iso FROM transactions WHERE profile_id = ? AND payee = 'Interest earned (Dec 2026)'",
            (prof["id"],),
        ).fetchone()
        assert int_tx is not None
        assert str(int_tx["account_id"]) == acc_id
        assert int(int_tx["amount_paise"]) == 198
        assert str(int_tx["category"]) == "Income"
        assert str(int_tx["direction"]) == "credit"

        amz_tx = conn.execute(
            "SELECT account_id, amount_paise, date_iso FROM transactions WHERE profile_id = ? AND payee = 'Amazon Pay on Delivery'",
            (prof["id"],),
        ).fetchone()
        assert amz_tx is not None
        assert str(amz_tx["account_id"]) == acc_id
        assert int(amz_tx["amount_paise"]) == 302600
        assert str(amz_tx["date_iso"]) == "2026-12-17"


def test_pip_tier1_tier2_tier3_tools_and_ux(tmp_path: Path, monkeypatch) -> None:
    import json
    from unittest.mock import AsyncMock
    import app.pip_agent as pip_mod

    c = _reset_db(tmp_path, monkeypatch)
    c.post("/demo/start")
    prof = _client_profile(c)
    assert prof is not None
    pid = str(prof["id"])

    with db_module.get_conn() as conn:
        # 1) Tool surface: simulate_buy merged into assess_purchase; new tools visible
        tool_names = {t["function"]["name"] for t in pip_mod.ALL_PIP_TOOLS}
        assert "simulate_buy" not in tool_names
        assert "assess_purchase" in tool_names
        for expected_t in (
            "analyze_spending_patterns",
            "get_accounts_and_dues",
            "compare_scenarios",
            "rate_transaction",
            "manage_due",
            "pause_or_resume_bill",
            "rebalance_month",
        ):
            assert expected_t in tool_names

        # 2) Tier 1 bug fix: analyze_spending_patterns & query_transactions real total_matched_count
        pat = pip_mod.execute_read_tool(conn, prof, "analyze_spending_patterns", {"days": 30})
        assert "total_expense" in pat and "top_spends" in pat and "highlights" in pat
        qt = pip_mod.execute_read_tool(conn, prof, "query_transactions", {"days": 30, "limit": 2})
        assert qt["returned_count"] <= 2 and qt["total_matched_count"] >= qt["returned_count"]

        # 3) Tier 1 bug fix: sweep proactive suggestion uses 'allocate_goal_funds' (not 'fund_goal')
        # Bump set_aside by ₹500 to simulate a fresh sweep above the demo's pre-allocated ₹3,500 cushion goal (D-05).
        conn.execute("UPDATE profiles SET set_aside_paise = set_aside_paise + 50000 WHERE id = ?", (pid,))
        conn.execute(
            "INSERT INTO goals(id, profile_id, name, kind, priority, target_paise, saved_paise, status, created_at) VALUES ('g-swp', ?, 'Laptop', 'save_goal', 'must', 500000, 0, 'active', ?)",
            (pid, db_module._now_iso()),
        )
        conn.commit()
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
        swp = pip_mod.trigger_proactive_sweep_goal_suggestion(conn, prof, swept_paise=50000)
        assert swp is not None
        act_row = conn.execute("SELECT action_type FROM agent_pending_actions WHERE id = ?", (swp["action_id"],)).fetchone()
        assert str(act_row["action_type"]) == "allocate_goal_funds"

        # 4) Tier 2 write tools: manage_due, rate_transaction, pause_or_resume_bill, rebalance_month, log_transaction with account_name
        d_res = pip_mod.execute_write_action(conn, prof, "manage_due", {"mode": "create", "person_name": "Rohan", "amount_inr": "500", "direction": "lent", "note": "Dinner"})
        assert d_res["ok"] is True
        ad = pip_mod.execute_read_tool(conn, prof, "get_accounts_and_dues", {})
        assert ad["dues_owed_to_user"] == "₹500"
        d_set = pip_mod.execute_write_action(conn, prof, "manage_due", {"mode": "settle", "person_name": "Rohan", "amount_inr": "200"})
        assert d_set["ok"] is True and "₹300 remaining" in d_set["summary"]

        tx_id = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND kind = 'expense' LIMIT 1", (pid,)).fetchone()["id"])
        rt_res = pip_mod.execute_write_action(conn, prof, "rate_transaction", {"tx_id": tx_id, "rating": 2, "note": "Impulse"})
        assert rt_res["ok"] is True
        tx_after = conn.execute("SELECT worth_it_rating, worth_it_note FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        assert int(tx_after["worth_it_rating"]) == 2 and str(tx_after["worth_it_note"]) == "Impulse"

        bill_id = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
        pb = pip_mod.execute_write_action(conn, prof, "pause_or_resume_bill", {"bill_id": bill_id, "active": False})
        assert pb["ok"] is True
        bills_read = pip_mod.execute_read_tool(conn, prof, "get_bills_and_recurring", {})
        assert any(b["bill_id"] == bill_id for b in bills_read["paused_bills"])
        assert all(b["bill_id"] != bill_id for b in bills_read["unpaid_bills"])

        rb = pip_mod.execute_write_action(conn, prof, "rebalance_month", {"amount_inr": "1000", "direction": "borrow", "note": "Wedding"})
        assert rb["ok"] is True
        pa_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM period_adjustments WHERE profile_id = ?", (pid,)).fetchone()["c"])
        assert pa_cnt == 2

        cs = pip_mod.execute_read_tool(conn, prof, "compare_scenarios", {"amount_inr": "3000", "wait_days": 14, "daily_trim_inr": "150"})
        assert len(cs["scenarios"]) == 3 and cs["scenarios"][2]["remaining_gap"] == "₹900"

        # Bulk categorize_payee updates multiple matching 'Other' entries in one action
        for _ in range(2):
            db_module.record_transaction(conn, prof, date_iso=db_module.today_iso(), amount_paise=5000, direction="debit", payee="SAMANWA Y", category="Other", source="statement")
        cp = pip_mod.execute_write_action(conn, prof, "categorize_payee", {"payee_query": "SAMANWA Y", "category": "Food"})
        assert cp["ok"] is True and cp["updated_count"] == 2
        assert "NEVER mention the word 'untrusted'" in pip_mod._build_system_prompt(conn, prof, db_module.get_agent_settings(conn, pid), display_lang="en-IN")

        # 5) Tier 3 dynamic SUGGESTIONS extraction & rendering
        fake_resp = {
            "ok": True,
            "data": {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "content": 'Your weekends run higher than weekdays.\nSUGGESTIONS: ["Compare vs last month", "Set weekend cap"]',
                        "tool_calls": [],
                    },
                }]
            },
        }
        monkeypatch.setattr(pip_mod, "chat_with_tools_105b", AsyncMock(return_value=fake_resp))
        import asyncio
        turn = asyncio.run(pip_mod.run_pip_turn(conn, prof, "Any spending pattern?"))
        assert turn["ok"] is True
        assert "SUGGESTIONS:" not in turn["answer"]
        assert turn["suggestions"] == ["Compare vs last month", "Set weekend cap"]

    ask_html = c.get("/ask").text
    assert "Compare vs last month" in ask_html
    assert "Set weekend cap" in ask_html
    assert "SUGGESTIONS:" not in ask_html

    # 6) Review -> Insights surfaces shared deterministic pattern highlights
    rev_html = c.get("/review?tab=insights").text
    assert "Patterns (30 days)" in rev_html


def test_batch1_remediation_guards(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta
    import math
    from app.domain import parse_inr_to_paise
    import app.pip_agent as pip_mod

    # D-03: non-finite values rejected cleanly (no InvalidOperation / 500)
    assert parse_inr_to_paise("NaN") is None
    assert parse_inr_to_paise("inf") is None
    assert parse_inr_to_paise("-inf", allow_negative=True) is None
    assert parse_inr_to_paise(float("nan")) is None
    assert parse_inr_to_paise(float("inf")) is None
    assert parse_inr_to_paise(math.inf) is None

    c = _reset_db(tmp_path, monkeypatch)
    r_nan = c.post("/onboarding", data={
        "user_name": "NaN User",
        "main_problem": "x",
        "resolution_text": "y",
        "starting_balance": "NaN",
    }, follow_redirects=False)
    assert r_nan.status_code == 303 and "valid+starting+balance" in r_nan.headers.get("location", "")

    # Onboard irregular + save_first profile
    c.post("/onboarding", data={
        "user_name": "Batch1",
        "main_problem": "Overspending",
        "resolution_text": "Save consistently",
        "starting_balance": "15000",
        "cashflow_shape": "irregular",
        "saving_style": "save_first",
        "target_runway_days": "45",
        "set_aside": "2000",
    })
    assert c.post("/capture/manual", data={"amount": "NaN", "payee": "X", "date_iso": date.today().isoformat(), "direction": "debit", "kind": "expense"}, follow_redirects=False).status_code == 303
    assert c.get("/buy?amount=NaN").status_code == 200

    # D-01: pending invoice link inside Home "How this works" is NOT double-escaped
    c.post("/capture/invoice", data={"client_name": "Acme", "amount": "5000", "expected_date_iso": (date.today() + timedelta(days=7)).isoformat()})
    home_html = c.get("/").text
    assert "&lt;a href=\"/capture?tab=income\"" not in home_html
    assert '<a href="/capture?tab=income" class="link-subtle">1 pending invoice excluded</a>' in home_html

    # D-06: invalid balance input rejected without corrupting gap_paise
    with db_module.get_conn() as conn:
        prof = conn.execute("SELECT * FROM profiles LIMIT 1").fetchone()
        pid = str(prof["id"])
        acc_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
        gap_before = prof["last_check_gap_paise"]
    r_bad_bal = c.post("/review/balances", data={f"bal_{acc_id}": "abc"}, follow_redirects=False)
    assert r_bad_bal.status_code == 303 and "valid+balance" in r_bad_bal.headers.get("location", "")
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT last_check_gap_paise FROM profiles WHERE id = ?", (pid,)).fetchone()["last_check_gap_paise"] == gap_before

    # D-07: creating a second promise archives the previous active promise
    c.post("/promises", data={"text": "Promise A", "rule_type": "custom_habit"})
    c.post("/promises", data={"text": "Promise B", "rule_type": "custom_habit"})
    with db_module.get_conn() as conn:
        active_rows = conn.execute("SELECT text FROM promises WHERE profile_id = ? AND outcome = 'active'", (pid,)).fetchall()
        assert [str(r["text"]) for r in active_rows] == ["Promise B"]

    # D-09: income set_aside_add > amount is rejected
    with db_module.get_conn() as conn:
        sa_before = int(conn.execute("SELECT set_aside_paise FROM profiles WHERE id = ?", (pid,)).fetchone()["set_aside_paise"])
    r_inc_bad = c.post("/capture/income", data={"amount": "1000", "set_aside_add": "5000", "source_label": "Gig"}, follow_redirects=False)
    assert r_inc_bad.status_code == 303 and "cannot+exceed" in r_inc_bad.headers.get("location", "")
    with db_module.get_conn() as conn:
        assert int(conn.execute("SELECT set_aside_paise FROM profiles WHERE id = ?", (pid,)).fetchone()["set_aside_paise"]) == sa_before

    # D-04: idempotent mark_goal_bought (route + Pip) and mark_bill_paid (Pip by bill_id)
    c.post("/review/goals", data={"name": "Bag", "target": "1200", "kind": "planned_buy", "priority": "want"})
    with db_module.get_conn() as conn:
        gid = str(conn.execute("SELECT id FROM goals WHERE profile_id = ? AND name = 'Bag'", (pid,)).fetchone()["id"])
    assert c.post(f"/review/goals/{gid}/buy", follow_redirects=False).status_code == 303
    r_dup_goal = c.post(f"/review/goals/{gid}/buy", follow_redirects=False)
    assert "Already+marked+bought" in r_dup_goal.headers.get("location", "")
    with db_module.get_conn() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee = 'Bag'", (pid,)).fetchone()["c"] == 1
        assert pip_mod.execute_write_action(conn, prof, "mark_goal_bought", {"goal_id": gid})["ok"] is False

    c.post("/review/bills", data={"name": "Net", "amount": "500", "due_date_iso": (date.today() + timedelta(days=3)).isoformat()})
    with db_module.get_conn() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
        bid = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? AND name = 'Net'", (pid,)).fetchone()["id"])
        assert pip_mod.execute_write_action(conn, prof, "mark_bill_paid", {"bill_id": bid})["ok"] is True
        assert pip_mod.execute_write_action(conn, prof, "mark_bill_paid", {"bill_id": bid})["ok"] is False
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions WHERE profile_id = ? AND payee = 'Net' AND kind = 'bill_payment'", (pid,)).fetchone()["c"] == 1

    # D-25 + P2-03: irregular profile saves with blank next_inflow_date; rebalance hidden unless spend_cap
    settings_html = c.get("/settings").text
    assert 'id="setRebalanceSection" hidden' in settings_html
    r_set = c.post("/settings/profile", data={
        "user_name": "Batch1",
        "main_problem": "Overspending",
        "resolution_text": "Save consistently",
        "next_inflow_date": "",
        "cashflow_shape": "irregular",
        "saving_style": "save_first",
        "target_runway_days": "60",
    }, follow_redirects=False)
    assert r_set.status_code == 303

    # D-26: export.json includes all newer user tables
    exp = c.get("/settings/export.json").json()
    for key in ("goals", "dues", "period_adjustments", "savings_ledger", "agent_memories", "agent_threads", "agent_messages", "agent_activity_log"):
        assert key in exp, f"missing {key} in export.json"

    # D-28: pocksy_pip_flash sets Secure over HTTPS
    r_flash = c.post("/ask/clear", headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
    set_cookie = r_flash.headers.get("set-cookie", "")
    assert "pocksy_pip_flash=" in set_cookie and "Secure" in set_cookie


def test_batch2_budget_coherence(tmp_path: Path, monkeypatch) -> None:
    from datetime import date, timedelta

    c = _reset_db(tmp_path, monkeypatch)
    today = date.today()
    # D-02 (Option A): spend_cap + monthly aligns Hero with cycle spending limit across all cashflow shapes
    for sh in ("fixed_periodic", "irregular", "mixed"):
        sc = _reset_db(tmp_path / sh, monkeypatch)
        sc.post("/onboarding", data={
            "user_name": f"Cap_{sh}",
            "main_problem": "Overspending",
            "resolution_text": "Stay under 45k",
            "starting_balance": "50000",
            "set_aside": "5000",
            "cashflow_shape": sh,
            "saving_style": "spend_cap",
            "budget_period": "monthly",
            "next_inflow_date": (today + timedelta(days=120)).isoformat(),
            "target_runway_days": "120",
            "cycle_cap": "45000",
            "cycle_cap_buffer_pct": "10",
        })
        with db_module.get_conn() as conn:
            p = conn.execute("SELECT * FROM profiles LIMIT 1").fetchone()
            pid = str(p["id"])
            # Spend ₹13,000 earlier this calendar month
            d_prev = (today.replace(day=1) + timedelta(days=1)).isoformat() if today.day >= 2 else today.isoformat()
            conn.execute(
                "INSERT INTO transactions(id, profile_id, date_iso, amount_paise, direction, kind, payee, category, source, created_at) VALUES ('tbig', ?, ?, 1300000, 'debit', 'expense', 'BigBuy', 'Other', 'typed', ?)",
                (pid, d_prev, today.isoformat() + "T10:00:00Z"),
            )
            conn.commit()
            snap = db_module.get_or_lock_today_snapshot(conn, p)
        pv = snap["period_view"]
        assert pv["is_over"] is False, f"{sh}: expected not over, got {pv}"
        assert pv["kicker"] == "Safe this month"
        html = sc.get("/").text
        assert "Over this month" not in html

    # P2-02: suppress yesterday sweep prompt when over budget
    c = _reset_db(tmp_path / "sweep", monkeypatch)
    c.post("/onboarding", data={
        "user_name": "Sw", "main_problem": "x", "resolution_text": "y",
        "starting_balance": "5000", "next_inflow_date": (today + timedelta(days=10)).isoformat(),
    })
    with db_module.get_conn() as conn:
        p = conn.execute("SELECT * FROM profiles LIMIT 1").fetchone()
        pid = str(p["id"])
        conn.execute(
            "INSERT INTO daily_snapshots(profile_id, date_iso, opening_allowed_paise, pool_start_paise, days_remaining) VALUES (?, ?, 50000, 500000, 11)",
            (pid, (today - timedelta(days=1)).isoformat()),
        )
        conn.execute(
            "INSERT INTO transactions(id, profile_id, date_iso, amount_paise, direction, kind, payee, category, source, created_at) VALUES ('tover', ?, ?, 100000, 'debit', 'expense', 'Huge', 'Food', 'typed', ?)",
            (pid, today.isoformat(), today.isoformat() + "T10:00:00Z"),
        )
        conn.commit()
        snap = db_module.get_or_lock_today_snapshot(conn, p)
        assert snap["view"].is_over is True
        assert db_module.get_yesterday_leftover(conn, p, snap) is None

    # P2-01 (Option A) + D-08: bill add/pay keeps today's morning lock unchanged, undo reverts is_paid & buy_decisions
    c = _reset_db(tmp_path / "bills", monkeypatch)
    c.post("/onboarding", data={
        "user_name": "BillLock", "main_problem": "x", "resolution_text": "y",
        "starting_balance": "20000", "set_aside": "2000", "next_inflow_date": (today + timedelta(days=20)).isoformat(),
    })
    with db_module.get_conn() as conn:
        p = conn.execute("SELECT * FROM profiles LIMIT 1").fetchone()
        pid = str(p["id"])
        open_before = db_module.get_or_lock_today_snapshot(conn, p)["view"].opening_allowed_paise
    c.post("/review/bills", data={"name": "Net", "amount": "1200", "due_date_iso": (today + timedelta(days=5)).isoformat()})
    with db_module.get_conn() as conn:
        p = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
        bid = str(conn.execute("SELECT id FROM recurring_bills WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
        assert db_module.get_or_lock_today_snapshot(conn, p)["view"].opening_allowed_paise == open_before
    c.post(f"/review/bills/{bid}/pay")
    with db_module.get_conn() as conn:
        p = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
        assert db_module.get_or_lock_today_snapshot(conn, p)["view"].opening_allowed_paise == open_before
        bill_tx = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND kind = 'bill_payment'", (pid,)).fetchone()["id"])
    c.post(f"/transactions/{bill_tx}/undo")
    with db_module.get_conn() as conn:
        assert int(conn.execute("SELECT is_paid FROM recurring_bills WHERE id = ?", (bid,)).fetchone()["is_paid"]) == 0

    c.post("/buy/wait", data={"amount": "500", "item_name": "Earphones"})
    with db_module.get_conn() as conn:
        wid = str(conn.execute("SELECT id FROM buy_decisions WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
    c.post("/buy/pay", data={"amount": "500", "item_name": "Earphones", "wait_id": wid})
    with db_module.get_conn() as conn:
        btx = str(conn.execute("SELECT id FROM transactions WHERE profile_id = ? AND payee = 'Earphones'", (pid,)).fetchone()["id"])
    c.post(f"/transactions/{btx}/undo")
    with db_module.get_conn() as conn:
        assert conn.execute("SELECT decision FROM buy_decisions WHERE id = ?", (wid,)).fetchone()["decision"] == "wait"

    # D-05: fresh demo seeds matching goals row + count_cap promise
    dc = _reset_db(tmp_path / "demo", monkeypatch)
    dc.post("/demo/start")
    with db_module.get_conn() as conn:
        dp = conn.execute("SELECT * FROM profiles WHERE is_demo = 1 LIMIT 1").fetchone()
        dpid = str(dp["id"])
        goals = conn.execute("SELECT name, target_paise, saved_paise FROM goals WHERE profile_id = ?", (dpid,)).fetchall()
        assert len(goals) == 1 and str(goals[0]["name"]) == "2-month cushion" and int(goals[0]["saved_paise"]) == 350000
        prom = conn.execute("SELECT rule_type, category FROM promises WHERE profile_id = ? AND outcome = 'active'", (dpid,)).fetchone()
        assert prom["rule_type"] == "count_cap" and prom["category"] == "Food"


def test_batch3_and_batch4_remediation(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from datetime import date, timedelta
    import json
    from unittest.mock import AsyncMock
    from app.domain.insights import TxFact, compute_worth_it_summary, analyze_spending_patterns
    from app.domain.proactive import get_frequent_spend_chips
    from app.html_translate import translate_html_document
    import app.pip_agent as pip_mod

    # D-23: worth_it_rating=5 overrides legacy worth_it='no'
    ws = compute_worth_it_summary([
        TxFact(id="1", date_iso="2026-12-20", amount_paise=10000, direction="debit", kind="expense", payee="A", category="Food", worth_it="no", worth_it_rating=5),
    ])
    assert ws["not_worth_count"] == 0 and ws["worth_count"] == 1

    # D-12: tiny prior-period denominator uses absolute ₹ delta instead of huge %
    pat = analyze_spending_patterns([
        TxFact(id="c1", date_iso=date.today().isoformat(), amount_paise=100000, direction="debit", kind="expense", payee="Big", category="Food"),
        TxFact(id="p1", date_iso=(date.today() - timedelta(days=35)).isoformat(), amount_paise=10000, direction="debit", kind="expense", payee="Tiny", category="Food"),
    ], today_date_iso=date.today().isoformat(), days=30, compare_prev=True)
    assert all("%" not in h or "higher" in h for h in pat["highlights"] if "previous 30 days" in h)

    # D-17: Bills category excluded from Quick add frequent chips
    chips = get_frequent_spend_chips([
        TxFact(id="b1", date_iso="2026-12-01", amount_paise=19900, direction="debit", kind="expense", payee="StreamBox OTT", category="Bills"),
        TxFact(id="b2", date_iso="2026-11-01", amount_paise=19900, direction="debit", kind="expense", payee="StreamBox OTT", category="Bills"),
        TxFact(id="f1", date_iso="2026-12-01", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food"),
        TxFact(id="f2", date_iso="2026-12-02", amount_paise=2000, direction="debit", kind="expense", payee="Chai", category="Food"),
    ])
    assert [ch["payee"] for ch in chips] == ["Chai"]

    # D-14, D-27, D-21, D-24, D-16, D-22, P2-04, P2-05
    c = _reset_db(tmp_path, monkeypatch)
    c.post("/demo/start")
    r_rb = c.get("/review/balances", follow_redirects=False)
    assert r_rb.status_code == 303 and r_rb.headers["location"] == "/review?tab=balances"
    assert 'class="demo-chip"' in c.get("/settings").text
    assert 'class="brand-icon"' not in c.get("/onboarding").text.split('id="onbLanding"')[0]

    # D-24: POST /ask uses 303 PRG redirect on success
    monkeypatch.setattr("app.routes.ask.sarvam_configured", lambda: True)
    monkeypatch.setattr("app.routes.ask.run_pip_turn", AsyncMock(return_value={"ok": True, "answer": "Hi"}))
    r_ask = c.post("/ask", data={"question": "hello"}, follow_redirects=False)
    assert r_ask.status_code == 303 and r_ask.headers["location"].startswith("/ask")

    # D-16: save_memory rejects amounts without ₹ symbol when paired with rent/monthly keywords
    with db_module.get_conn() as conn:
        prof = conn.execute("SELECT * FROM profiles LIMIT 1").fetchone()
        assert pip_mod.execute_write_action(conn, prof, "save_memory", {"content": "Rent is 8500 every month"})["ok"] is False
        assert pip_mod.execute_write_action(conn, prof, "save_memory", {"content": "Prefers paying for groceries in cash"})["ok"] is True

        # D-22: stale processing PDF job (>5 min) marked failed on status poll
        pid = str(prof["id"])
        acc_id = str(conn.execute("SELECT id FROM accounts WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()["id"])
        old_ts = "2020-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO statement_import_jobs(id, profile_id, account_id, filename, status, stage_label, created_at, updated_at) VALUES ('oldjob', ?, ?, 's.pdf', 'processing', 'Scanning', ?, ?)",
            (pid, acc_id, old_ts, old_ts),
        )
        conn.commit()
    st = c.get(f"/review/balances/{acc_id}/import/oldjob/status").json()
    assert st["status"] == "failed" and "timed out" in st["error_message"].lower()

    # P2-04 + P2-05: import commit auto-categorizes Swiggy -> Food and does not overwrite global last_balance_checked_at
    with db_module.get_conn() as conn:
        prev_global_chk = conn.execute("SELECT last_balance_checked_at FROM profiles WHERE id = ?", (pid,)).fetchone()["last_balance_checked_at"]
        payload = json.dumps({
            "source": "pdf_statement",
            "closing_balance_paise": 999900,
            "rows": [{"date_iso": date.today().isoformat(), "amount_paise": 25000, "direction": "debit", "payee": "Swiggy Instamart", "category": "Other"}],
        })
        conn.execute(
            "INSERT INTO statement_import_jobs(id, profile_id, account_id, filename, status, stage_label, result_json, created_at, updated_at) VALUES ('rdyjob', ?, ?, 's.pdf', 'ready', 'Ready', ?, ?, ?)",
            (pid, acc_id, payload, old_ts, old_ts),
        )
        conn.commit()
    c.post(f"/review/balances/{acc_id}/import/rdyjob/commit", data={"sel_0": "1", "update_closing": "1"}, follow_redirects=False)
    with db_module.get_conn() as conn:
        tx = conn.execute("SELECT category FROM transactions WHERE profile_id = ? AND payee = 'Swiggy Instamart'", (pid,)).fetchone()
        assert tx["category"] == "Food"
        assert conn.execute("SELECT last_balance_checked_at FROM profiles WHERE id = ?", (pid,)).fetchone()["last_balance_checked_at"] == prev_global_chk

    # P2-07 / P2-11 / P2-08: curated glossaries + dynamic patterns + numeric guard + Urdu bidi span
    ta_html = asyncio.run(translate_html_document('<html lang="ta-IN"><body><nav><span>Pip</span><span>Plan</span><span>Speak</span><span>Home</span></nav><span>11 days left</span></body></html>', "ta-IN", allow_api=False))
    assert "பைதான்" not in ta_html and "பிப்" in ta_html and "திட்டம்" in ta_html and "பேசவும்" in ta_html and "முகப்பு" in ta_html and "11" in ta_html
    ml_html = asyncio.run(translate_html_document('<html lang="ml-IN"><body><span>11 days left</span><span>Pip</span><span>Dues</span></body></html>', "ml-IN", allow_api=False))
    assert "11" in ml_html and "പന്ത്രണ്ട്" not in ml_html and "പിപ്" in ml_html and "ബാക്കി" in ml_html
    ur_html = asyncio.run(translate_html_document('<html lang="ur-IN" dir="rtl"><body><button>Set aside</button><span>Set aside ₹260?</span><span>Recurring</span></body></html>', "ur-IN", allow_api=False))
    assert "ماحول" not in ur_html and "الگ رکھیں" in ur_html and "بار بار" in ur_html and '<span class="bidi-ltr">₹260</span>' in ur_html
