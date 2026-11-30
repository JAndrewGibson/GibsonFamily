from datetime import date, timedelta
import pytest
from backend.app import create_app


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "test_gifts.db"
    return create_app({"TESTING": True, "DATABASE_PATH": str(db_file)})


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as c:
        yield c


def _setup_two_partners(client):
    res = client.post(
        "/api/auth/partners",
        json={
            "household_name": "Gibson Family",
            "starting_budget_month": date.today().strftime("%Y-%m"),
            "partners": [
                {"name": "Alex", "password": "Password123!", "avatar_color": "#6366f1", "monthly_fun_allowance": 200},
                {"name": "Sam", "password": "Password456!", "avatar_color": "#ec4899", "monthly_fun_allowance": 200},
            ],
        },
    )
    assert res.status_code in (200, 201)
    data = res.get_json()
    alex_id = data["partners"][0]["id"]
    sam_id = data["partners"][1]["id"]

    alex_login = client.post("/api/auth/login", json={"partner_id": alex_id, "password": "Password123!"}).get_json()
    sam_login = client.post("/api/auth/login", json={"partner_id": sam_id, "password": "Password456!"}).get_json()
    return (
        alex_id,
        {"Authorization": f"Bearer {alex_login['token']}"},
        sam_id,
        {"Authorization": f"Bearer {sam_login['token']}"},
    )


def test_gift_addon_toggle_notifications_and_category(client):
    alex_id, alex_hdr, sam_id, sam_hdr = _setup_two_partners(client)
    month = date.today().strftime("%Y-%m")

    # 1. Defaults to disabled, and "Gifts" is NOT auto-flagged as an untracked category
    summary = client.get(f"/api/finance/summary?month={month}", headers=alex_hdr).get_json()
    assert summary["gift_addon_enabled"] is False
    assert not any(c["name"] == "Gifts" for c in summary["untracked_categories"])

    # 2. Cannot mark a transaction as a gift while add-on is disabled
    tx = client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Secret Necklace", "amount": 120.0, "date": date.today().isoformat(), "category": "Shopping & Tech"},
    ).get_json()
    reveal_str = (date.today() + timedelta(days=10)).isoformat()
    blocked = client.put(
        f"/api/finance/transactions/{tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": reveal_str},
    )
    assert blocked.status_code == 400

    # 3. Toggle gift add-on ON -> sends notification to ALL partners
    tog_on = client.put("/api/finance/gift-addon", headers=alex_hdr, json={"enabled": True})
    assert tog_on.status_code == 200
    assert tog_on.get_json()["gift_addon_enabled"] is True

    alex_notifs = client.get("/api/notifications", headers=alex_hdr).get_json()["notifications"]
    sam_notifs = client.get("/api/notifications", headers=sam_hdr).get_json()["notifications"]
    assert any(n["notif_type"] == "gift_addon_enabled" for n in alex_notifs)
    assert any(n["notif_type"] == "gift_addon_enabled" for n in sam_notifs)


def test_gift_90_day_limit_ledger_hiding_and_budget_sums(client):
    alex_id, alex_hdr, sam_id, sam_hdr = _setup_two_partners(client)
    today = date.today()
    month = today.strftime("%Y-%m")
    purchase_str = today.isoformat()

    # Enable Gift Surprises add-on & set Gifts budget to $300
    assert client.put("/api/finance/gift-addon", headers=alex_hdr, json={"enabled": True}).status_code == 200
    assert client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Gifts", "monthly_limit": 300.0, "budget_month": month, "apply_scope": "this_and_future"},
    ).status_code == 201

    # Create a normal transaction and a gift transaction (bought by Alex)
    normal_tx = client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Coffee", "amount": 10.0, "date": purchase_str, "category": "Groceries & Dining"},
    ).get_json()
    gift_tx = client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Surprise Watch", "amount": 150.0, "date": purchase_str, "category": "Shopping & Tech"},
    ).get_json()

    # 1. Reveal date > 90 days from purchase date must be rejected
    too_far = (today + timedelta(days=91)).isoformat()
    res_91 = client.put(
        f"/api/finance/transactions/{gift_tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": too_far},
    )
    assert res_91.status_code == 400
    assert "90 days" in res_91.get_json()["error"]

    # 2. Reveal date before purchase date must be rejected
    before_purchase = (today - timedelta(days=1)).isoformat()
    res_before = client.put(
        f"/api/finance/transactions/{gift_tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": before_purchase},
    )
    assert res_before.status_code == 400

    # 3. Valid reveal date (exactly 90 days from purchase) succeeds and moves category to "Gifts"
    max_90 = (today + timedelta(days=90)).isoformat()
    res_ok = client.put(
        f"/api/finance/transactions/{gift_tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": max_90},
    )
    assert res_ok.status_code == 200
    updated_tx = res_ok.get_json()
    assert updated_tx["is_gift"] is True
    assert updated_tx["category"] == "Gifts"
    assert updated_tx["gift_reveal_date"] == max_90

    # 4. Alex (buyer) sees BOTH transactions and full totals ($160 total, $150 in Gifts)
    alex_sum = client.get(f"/api/finance/summary?month={month}", headers=alex_hdr).get_json()
    assert alex_sum["total_monthly_spent"] == 160.0
    assert len(alex_sum["transactions"]) == 2
    alex_gifts_budget = next(b for b in alex_sum["budgets"] if b["category"] == "Gifts")
    assert alex_gifts_budget["spent"] == 150.0
    assert alex_gifts_budget["remaining"] == 150.0

    # 5. Sam (other user) does NOT see the gift on the ledger, BUT all sums still include it!
    sam_sum = client.get(f"/api/finance/summary?month={month}", headers=sam_hdr).get_json()
    assert sam_sum["total_monthly_spent"] == 160.0
    assert sam_sum["total_gross_spent"] == 160.0
    sam_gifts_budget = next(b for b in sam_sum["budgets"] if b["category"] == "Gifts")
    assert sam_gifts_budget["spent"] == 150.0
    assert sam_gifts_budget["remaining"] == 150.0
    sam_tx_ids = [t["id"] for t in sam_sum["transactions"]]
    assert normal_tx["id"] in sam_tx_ids
    assert gift_tx["id"] not in sam_tx_ids

    # 6. Once reveal date arrives (reveal date == today), Sam CAN see it on the ledger
    res_reveal_today = client.put(
        f"/api/finance/transactions/{gift_tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": purchase_str},
    )
    assert res_reveal_today.status_code == 200
    sam_sum_revealed = client.get(f"/api/finance/summary?month={month}", headers=sam_hdr).get_json()
    assert gift_tx["id"] in [t["id"] for t in sam_sum_revealed["transactions"]]

    # 7. Also verify unmarking gift removes gift status cleanly
    res_unmark = client.put(
        f"/api/finance/transactions/{gift_tx['id']}",
        headers=alex_hdr,
        json={"is_gift": False},
    )
    assert res_unmark.status_code == 200
    assert res_unmark.get_json()["is_gift"] is False


def test_month_close_excess_income_above_projected(client):
    alex_id, alex_hdr, sam_id, sam_hdr = _setup_two_partners(client)

    # Prior month (2026-10) earned $4,000 -> sets projected income for 2026-11 to $4,000
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary", "amount": 4000.0, "income_type": "payroll", "budget_month": "2026-10", "date": "2026-10-01"},
    )
    # Current month (2026-11) earned $5,200 ($1,200 excess above projected!)
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary + Bonus", "amount": 5200.0, "income_type": "payroll", "budget_month": "2026-11", "date": "2026-11-01"},
    )
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Groceries & Dining", "monthly_limit": 500.0, "budget_month": "2026-11", "allow_rollover": 0},
    )
    # Also add a "Savings" budget ($2000 limit, $2500 contributed -> exceeded goal!)
    # and a "Rent & Utilities" fixed_bill budget ($2200 rent on the 1st)
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Savings", "monthly_limit": 2000.0, "budget_month": "2026-11", "allow_rollover": 0, "category_type": "savings"},
    )
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Housing & Utilities", "monthly_limit": 2500.0, "budget_month": "2026-11", "allow_rollover": 0, "category_type": "fixed_bill"},
    )
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Monthly Rent", "amount": 2200.0, "date": "2026-11-01", "budget_month": "2026-11", "category": "Housing & Utilities"},
    )
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Transfer to Savings Vault", "amount": 2500.0, "date": "2026-11-02", "budget_month": "2026-11", "category": "Savings"},
    )
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Market", "amount": 350.0, "date": "2026-11-05", "budget_month": "2026-11", "category": "Groceries & Dining"},
    )

    # Verify Savings going OVER its $2000 target is NOT treated as debt/over-budget, and IS flagged as goal exceeded!
    sum_nov = client.get("/api/finance/summary?month=2026-11", headers=alex_hdr).get_json()
    sav_b = next(b for b in sum_nov["budgets"] if b["category"] == "Savings")
    assert sav_b["is_savings_category"] is True
    assert sav_b["is_in_debt"] is False
    assert sav_b["is_savings_goal_exceeded"] is True

    mc = client.get("/api/finance/month-close-status?month=2026-11", headers=alex_hdr).get_json()
    assert mc["projected_income"] == 4000.0
    assert mc["total_income"] == 5200.0
    assert mc["income_vs_projected"] == 1200.0
    assert mc["excess_income"] == 1200.0
    assert mc["exceeded_income_projection"] is True
    # Savings category is excluded from leftover_categories!
    assert not any(c["category"] == "Savings" for c in mc["leftover_categories"])
    assert any(c["category"] == "Savings" and c["is_exceeded"] is True for c in mc["savings_goal_categories"])
    recap = mc["recap"]
    assert recap["overview"]["projected_income"] == 4000.0
    assert recap["overview"]["total_income"] == 5200.0
    assert not any("saving" in c["category"].lower() for c in recap["top_categories"])
    # Fixed bill ("Housing & Utilities") IS in top_categories, but EXCLUDED from biggest_purchase and peak_spending_day!
    assert any(c["category"] == "Housing & Utilities" for c in recap["top_categories"])
    assert recap["biggest_purchase"]["name"] == "Market"
    assert recap["peak_spending_day"]["date"] == "2026-11-05"
    assert "fun_facts" in recap
    assert "badge_showroom" in recap
    assert len(recap["badge_showroom"]) == 69
    # Before closing the month, ZERO badges are unlocked, but earned ones are flagged pending_unlock!
    assert all(not b["unlocked"] for b in recap["badge_showroom"])
    # $2,500 allocated to Savings out of $5,200 income = 48.1% -> unlocks saver_rate_35, not saver_rate_50!
    assert any(b["id"] == "saver_rate_35" and b["pending_unlock"] is True for b in recap["badge_showroom"])
    assert any(b["id"] == "saver_rate_50" and b["pending_unlock"] is False for b in recap["badge_showroom"])

    # Once the month is officially closed, earned badges unlock!
    close_res = client.post(
        "/api/finance/close-month",
        headers=alex_hdr,
        json={"month": "2026-11", "transferred_to_savings": False},
    )
    assert close_res.status_code == 201
    closed_recap = close_res.get_json()["recap"]
    assert any(b["id"] == "saver_rate_35" and b["unlocked"] for b in closed_recap["badge_showroom"])
    assert any(b["id"] == "clean_sheet_1" and b["unlocked"] and not b.get("is_shame") for b in closed_recap["badge_showroom"])
    assert any(b["id"] == "record_highest_savings" and b["is_repeatable"] and b["unlocked"] and b["times_earned"] == 1 for b in closed_recap["badge_showroom"])
    assert closed_recap["shame_badges"] == []
    assert any(b["unlocked"] for b in closed_recap["badge_showroom"])
    assert any(not b["unlocked"] for b in closed_recap["badge_showroom"])


def test_wall_of_shame_badges_and_streak_reset(client):
    _alex_id, alex_hdr, _sam_id, _sam_hdr = _setup_two_partners(client)
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary", "amount": 2000.0, "income_type": "payroll", "budget_month": "2026-11", "date": "2026-11-01"},
    )
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Groceries & Dining", "monthly_limit": 200.0, "budget_month": "2026-11", "allow_rollover": 0},
    )
    # Blow past the $200 category limit, total monthly budget, and $2000 income
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Big Feast", "amount": 5000.0, "date": "2026-11-05", "budget_month": "2026-11", "category": "Groceries & Dining"},
    )
    close_res = client.post(
        "/api/finance/close-month",
        headers=alex_hdr,
        json={"month": "2026-11", "transferred_to_savings": False},
    )
    assert close_res.status_code == 201
    recap = close_res.get_json()["recap"]
    shame_ids = {b["id"] for b in recap["shame_badges"]}
    assert "shame_category_blowout" in shame_ids
    assert "shame_over_budget_1" in shame_ids
    # Milestones list excludes shame badges, and Clean Sheet does NOT unlock when shame triggers
    assert all(not b.get("is_shame") for b in recap["milestones"])
    assert not any(b["id"] == "clean_sheet_1" and b["unlocked"] for b in recap["badge_showroom"])


def test_exact_rollover_match_does_not_trigger_shame(client):
    _alex_id, alex_hdr, _sam_id, _sam_hdr = _setup_two_partners(client)
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary", "amount": 3000.0, "income_type": "payroll", "budget_month": "2026-11", "date": "2026-11-01"},
    )
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Subscriptions", "monthly_limit": 100.0, "budget_month": "2026-11", "allow_rollover": 1},
    )
    # Spend to the exact penny ($100.00 of $100.00 -> rollover_out == 0.0)
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Monthly Plan", "amount": 100.0, "date": "2026-11-03", "budget_month": "2026-11", "category": "Subscriptions"},
    )
    close_res = client.post(
        "/api/finance/close-month",
        headers=alex_hdr,
        json={"month": "2026-11", "transferred_to_savings": False},
    )
    assert close_res.status_code == 201
    recap = close_res.get_json()["recap"]
    shame_ids = {b["id"] for b in recap["shame_badges"]}
    assert "shame_rollover_burnout" not in shame_ids
    assert "shame_rollover_drought_1" not in shame_ids
    assert any(b["id"] == "clean_sheet_1" and b["unlocked"] for b in recap["badge_showroom"])


def test_gift_and_spent_from_savings_work_together_across_shifted_months(client):
    alex_id, alex_hdr, sam_id, sam_hdr = _setup_two_partners(client)
    today = date.today()
    month = today.strftime("%Y-%m")
    next_month = (
        f"{today.year + 1}-01" if today.month == 12 else f"{today.year}-{today.month + 1:02d}"
    )
    purchase_str = today.isoformat()
    reveal_str = (today + timedelta(days=20)).isoformat()

    assert client.put("/api/finance/gift-addon", headers=alex_hdr, json={"enabled": True}).status_code == 200

    # Create a transaction, shift it to next month, mark it as a gift, then mark it as Spent from Savings
    tx = client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Secret Diamond Ring", "amount": 450.0, "date": purchase_str, "category": "Shopping & Tech"},
    ).get_json()

    # 1. Allocate to next month
    res_shift = client.put(
        f"/api/finance/transactions/{tx['id']}",
        headers=alex_hdr,
        json={"budget_month": next_month},
    )
    assert res_shift.status_code == 200
    assert res_shift.get_json()["budget_month"] == next_month

    # 2. Mark as gift
    res_gift = client.put(
        f"/api/finance/transactions/{tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Gifts", "gift_reveal_date": reveal_str},
    )
    assert res_gift.status_code == 200
    assert res_gift.get_json()["is_gift"] is True
    assert res_gift.get_json()["budget_month"] == next_month

    # 3. Mark as Spent from Savings -> MUST preserve is_gift, gift_reveal_date, and budget_month!
    res_sav = client.put(
        f"/api/finance/transactions/{tx['id']}",
        headers=alex_hdr,
        json={"is_savings_spend": True, "fallback_category": "Gifts"},
    )
    assert res_sav.status_code == 200
    updated = res_sav.get_json()
    assert updated["is_savings_spend"] is True
    assert updated["category"] == "Spent from Savings"
    assert updated["is_gift"] is True
    assert updated["gift_reveal_date"] == reveal_str
    assert updated["budget_month"] == next_month

    # 4. Buyer (Alex) sees it in both summary (next_month) and savings analytics; excluded from monthly living spend
    alex_sum = client.get(f"/api/finance/summary?month={next_month}", headers=alex_hdr).get_json()
    assert alex_sum["total_monthly_spent"] == 0.0
    assert alex_sum["total_savings_spent"] == 450.0
    assert tx["id"] in [t["id"] for t in alex_sum["transactions"]]
    assert tx["id"] in [t["id"] for t in alex_sum["savings_transactions"]]

    alex_sav = client.get(f"/api/finance/savings?month={next_month}", headers=alex_hdr).get_json()
    assert tx["id"] in [t["id"] for t in alex_sav["savings_spends"]]
    assert alex_sav["kpis"]["all_time_savings_spent"] == 450.0

    # 5. Partner (Sam) must NOT see the unrevealed gift on summary OR savings analytics, while totals remain accurate
    sam_sum = client.get(f"/api/finance/summary?month={next_month}", headers=sam_hdr).get_json()
    assert sam_sum["total_savings_spent"] == 450.0
    assert tx["id"] not in [t["id"] for t in sam_sum["transactions"]]
    assert tx["id"] not in [t["id"] for t in sam_sum["savings_transactions"]]

    sam_sav = client.get(f"/api/finance/savings?month={next_month}", headers=sam_hdr).get_json()
    assert sam_sav["kpis"]["all_time_savings_spent"] == 450.0
    assert tx["id"] not in [t["id"] for t in sam_sav["savings_spends"]]

    # 6. Once revealed (reveal date == today), Sam sees it in both places
    res_rev = client.put(
        f"/api/finance/transactions/{tx['id']}",
        headers=alex_hdr,
        json={"is_gift": True, "category": "Spent from Savings", "is_savings_spend": True, "gift_reveal_date": purchase_str},
    )
    assert res_rev.status_code == 200
    assert res_rev.get_json()["is_gift"] is True
    assert res_rev.get_json()["is_savings_spend"] is True

    sam_sav_revealed = client.get(f"/api/finance/savings?month={next_month}", headers=sam_hdr).get_json()
    assert tx["id"] in [t["id"] for t in sam_sav_revealed["savings_spends"]]


def test_extra_month_end_savings_transfers_do_not_trigger_dipping_into_savings(client):
    _alex_id, alex_hdr, _sam_id, _sam_hdr = _setup_two_partners(client)

    # Set projected income for 2026-11 to $4,000 via prior month income
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary", "amount": 4000.0, "income_type": "payroll", "budget_month": "2026-10", "date": "2026-10-01"},
    )
    client.post(
        "/api/finance/income",
        headers=alex_hdr,
        json={"source_name": "Salary", "amount": 4000.0, "income_type": "payroll", "budget_month": "2026-11", "date": "2026-11-01"},
    )
    # Expense budget = $2,000 ($1,600 Groceries & Dining + $400 partner spending money); Savings goal = $2,000 -> savings_zone_start = $2,000
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Groceries & Dining", "monthly_limit": 1600.0, "budget_month": "2026-11", "allow_rollover": 0},
    )
    client.post(
        "/api/finance/budgets",
        headers=alex_hdr,
        json={"category": "Savings", "monthly_limit": 2000.0, "budget_month": "2026-11", "allow_rollover": 0, "category_type": "savings"},
    )
    # Spend $1,600 on living expenses (under $2,000 ceiling -> $400 leftover!)
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Monthly Groceries", "amount": 1600.0, "date": "2026-11-10", "budget_month": "2026-11", "category": "Groceries & Dining"},
    )
    # Transfer $2,400 into Savings (month-end leftover transfer -> $400 over the $2,000 savings goal!)
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Month-End Transfer to Savings", "amount": 2400.0, "date": "2026-11-28", "budget_month": "2026-11", "category": "Savings"},
    )

    summary = client.get("/api/finance/summary?month=2026-11", headers=alex_hdr).get_json()
    assert summary["total_monthly_spent"] == 1600.0
    assert summary["savings_category_contributed"] == 2400.0
    assert summary["savings_goal_exceeded"] is True
    assert summary["savings_goal_exceeded_amount"] == 400.0
    assert summary["spent_dipping_into_savings"] is False
    assert summary["spent_dipping_into_savings_amount"] == 0.0
    assert summary["spent_exceeds_projected_income"] is False
    assert summary["is_balanced_budget"] is True

    # Now if actual living expenses genuinely cross $2,000 (add $600 -> $2,200 total), dipping warning MUST trigger!
    client.post(
        "/api/finance/transactions",
        headers=alex_hdr,
        json={"name": "Extra Dining", "amount": 600.0, "date": "2026-11-29", "budget_month": "2026-11", "category": "Groceries & Dining"},
    )
    summary_over = client.get("/api/finance/summary?month=2026-11", headers=alex_hdr).get_json()
    assert summary_over["total_monthly_spent"] == 2200.0
    assert summary_over["spent_dipping_into_savings"] is True
    assert summary_over["spent_dipping_into_savings_amount"] == 200.0
