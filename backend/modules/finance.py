import base64
import calendar
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import threading
import time
import requests
from flask import Blueprint, current_app, g, jsonify, request
from backend.database import bump_state_version, create_notification, get_db
from backend.security import decrypt_plaid_token, encrypt_plaid_token

finance_bp = Blueprint("finance", __name__, url_prefix="/api/finance")


def get_starting_budget_month(db=None) -> str:
    """Returns the user-configured beginning budget month (YYYY-MM), defaulting to the current month."""
    try:
        conn = db or get_db()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'starting_budget_month'"
        ).fetchone()
        if row and row["value"] and re.match(r"^\d{4}-(0[1-9]|1[0-2])$", row["value"].strip()):
            return row["value"].strip()
    except Exception:
        pass
    return date.today().strftime("%Y-%m")

ACCOUNT_COLOR_PALETTE = [
    "#06b6d4",
    "#6366f1",
    "#10b981",
    "#f59e0b",
    "#ec4899",
    "#a855f7",
    "#3b82f6",
    "#ef4444",
    "#14b8a6",
    "#f97316",
]

DEFAULT_CATEGORIES = [
    "Groceries & Dining",
    "Housing & Utilities",
    "Entertainment & Gaming",
    "Shopping & Tech",
    "Health & Medical",
    "Travel & Experiences",
    "Future Purchase Savings",
]

# Classification of Inflows:
# Only REAL_INCOME_TYPES (Payroll / Paycheck / Commission / Bonus / Earned Income) count as Actual Monthly Income.
# Returns/Refunds are excluded from income and credited back to category budgets to maintain equilibrium.
# Credit Card Payments and Account Transfers are non-income transfers excluded from income.
REAL_INCOME_TYPES = {
    "payroll",
    "paycheck",
    "salary",
    "variable",
    "commission",
    "bonus",
    "side_income",
    "other",
    "other_income",
}
RETURN_TYPES = {"return", "refund"}
NON_INCOME_TYPES = {"cc_payment", "credit_card_payment", "transfer", "account_transfer", "savings_transfer", "transfer_to_savings"}

SAVINGS_SPEND_CATEGORY = "Spent from Savings"
SAVINGS_SPEND_ALIASES = {"spent from savings", "savings spend", "from savings", "savings withdrawal"}

CC_PAYMENT_CATEGORY = "Credit Card Payment"
CC_PAYMENT_ALIASES = {"credit card payment", "cc payment", "card payment"}

SPLIT_CATEGORY = "Split"
SPLIT_CATEGORY_ALIASES = {"split", "split category", "split transaction"}

UNTRACKED_CATEGORY = "Untracked"
UNTRACKED_CATEGORY_ALIASES = {"untracked", "uncategorized"}

# Special status pseudo-categories that must NEVER be treated as trackable budget categories
NON_BUDGET_CATEGORIES = SAVINGS_SPEND_ALIASES | CC_PAYMENT_ALIASES | SPLIT_CATEGORY_ALIASES
# Pseudo-labels that still count as unbudgeted spend in totals/alerts, but must NEVER be registered as a category in category_catalog
NON_CATALOG_CATEGORIES = NON_BUDGET_CATEGORIES | UNTRACKED_CATEGORY_ALIASES

SAVINGS_SUBTYPES = {
    "savings",
    "hysa",
    "high yield savings",
    "money market",
    "cd",
    "certificate of deposit",
    "cash management",
    "isa",
    "christmas club",
}

BROKERAGE_SUBTYPES = {
    "brokerage",
    "investment",
    "ira",
    "roth",
    "roth ira",
    "401k",
    "403b",
    "529",
    "hsa",
    "health savings",
    "pension",
    "retirement",
    "ugma",
    "utma",
    "trust",
    "mutual fund",
    "stock",
    "etf",
    "crypto",
}


def is_tx_savings_spend(tx: dict) -> bool:
    if bool(tx.get("is_savings_spend")):
        return True
    cat = (tx.get("category") or "").strip().lower()
    return cat in SAVINGS_SPEND_ALIASES


def is_tx_cc_payment(tx: dict) -> bool:
    if bool(tx.get("is_cc_payment")):
        return True
    cat = (tx.get("category") or "").strip().lower()
    return cat in CC_PAYMENT_ALIASES


VALID_CATEGORY_TYPES = {"everyday", "fixed_bill", "subscription", "savings"}


def _infer_default_category_type(name: str) -> str:
    low = (name or "").strip().lower()
    if "saving" in low:
        return "savings"
    if any(k in low for k in ("housing", "utilit", "rent", "mortgage", "bill", "insur")):
        return "fixed_bill"
    if any(k in low for k in ("subscr", "stream")):
        return "subscription"
    return "everyday"


def _is_savings_category_name(name: str, cat_type: str | None = None) -> bool:
    """Returns True if a budget category represents a savings bucket rather than an expense category."""
    if cat_type and str(cat_type).strip().lower() == "savings":
        return True
    return "saving" in (name or "").strip().lower()


def _get_category_type_map(db) -> dict[str, str]:
    type_map = {}
    try:
        for r in db.execute("SELECT name, category_type FROM category_catalog").fetchall():
            c_name = (r["name"] or "").strip()
            c_type = (r["category_type"] or "").strip().lower()
            if c_name:
                type_map[c_name] = c_type if c_type in VALID_CATEGORY_TYPES else _infer_default_category_type(c_name)
    except Exception:
        pass
    return type_map


def _resolve_category_type(cat_name: str, type_map: dict[str, str] | None = None) -> str:
    clean = (cat_name or "").strip()
    if _is_savings_category_name(clean):
        return "savings"
    if type_map and clean in type_map:
        return type_map[clean]
    return _infer_default_category_type(clean)


def _is_non_shopping_recap_category(cat_name: str, type_map: dict[str, str] | None = None) -> bool:
    """Returns True for fixed bills (rent/utilities), recurring subscriptions, and savings transfers."""
    return _resolve_category_type(cat_name, type_map) in ("fixed_bill", "subscription", "savings")


def is_gift_addon_enabled(db=None) -> bool:
    """Returns True if the optional Gift Surprises add-on is enabled in app_settings."""
    try:
        conn = db or get_db()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'gift_addon_enabled'"
        ).fetchone()
        return bool(row and str(row["value"]).strip() == "1")
    except Exception:
        return False


def _validate_gift_reveal_date(purchase_date_str: str, reveal_date_str: str) -> tuple[bool, str]:
    """Validates that a gift reveal/delivery date is within 0..90 days of the purchase date."""
    raw_reveal = (reveal_date_str or "").strip()[:10]
    raw_purchase = (purchase_date_str or date.today().isoformat()).strip()[:10]
    try:
        reveal_dt = date.fromisoformat(raw_reveal)
    except ValueError:
        return False, "Please choose a valid gift delivery date (YYYY-MM-DD)."
    try:
        purchase_dt = date.fromisoformat(raw_purchase)
    except ValueError:
        purchase_dt = date.today()

    if reveal_dt < purchase_dt:
        return False, "Gift delivery date cannot be before the purchase date."
    if (reveal_dt - purchase_dt).days > 90:
        return False, "Gift reveal date cannot be more than 90 days from the purchase date."
    return True, reveal_dt.isoformat()


def _is_gift_hidden_for_partner(
    tx: dict, actor_partner_id: int | None, today_iso: str | None = None
) -> bool:
    """Returns True when a gift transaction should be hidden from the viewing partner's ledger."""
    if not bool(tx.get("is_gift")):
        return False
    reveal_date = (tx.get("gift_reveal_date") or "").strip()[:10]
    if not reveal_date:
        return False
    today_str = today_iso or date.today().isoformat()
    if today_str >= reveal_date:
        return False
    buyer_id = tx.get("gift_buyer_partner_id")
    if actor_partner_id is None or buyer_id is None:
        return False
    return int(actor_partner_id) != int(buyer_id)


def classify_savings_account(acc: dict) -> dict:
    acc_type = (acc.get("type") or "").strip().lower()
    acc_subtype = (acc.get("subtype") or "").strip().lower()
    combined_name = f"{acc.get('name') or ''} {acc.get('official_name') or ''} {acc_subtype}".lower()

    is_brokerage_like = (
        acc_type in ("investment", "brokerage")
        or acc_subtype in BROKERAGE_SUBTYPES
        or any(
            k in combined_name
            for k in (
                "brokerage",
                "invest",
                "401k",
                "403b",
                "ira",
                "roth",
                "529",
                "fidelity",
                "vanguard",
                "schwab",
                "wealthfront",
                "betterment",
                "robinhood",
            )
        )
    )
    is_savings_like = (
        acc_subtype in SAVINGS_SUBTYPES
        or any(
            k in combined_name
            for k in ("saving", "hysa", "money market", "emergency fund", "reserve", "vault", "high yield")
        )
    )

    explicit_flag = acc.get("is_savings_account")
    if explicit_flag is not None and str(explicit_flag).strip() != "":
        is_tracked = bool(int(explicit_flag))
    else:
        if acc_type in ("credit", "loan"):
            is_tracked = False
        elif is_brokerage_like or (is_savings_like and acc_subtype != "checking"):
            is_tracked = True
        else:
            is_tracked = False

    if is_brokerage_like:
        bucket = "brokerage"
    elif is_tracked or is_savings_like:
        bucket = "savings"
    else:
        bucket = "other"

    return {
        "is_savings_or_brokerage": is_tracked,
        "savings_bucket": bucket,
    }


def _upsert_account_balance_snapshot(
    db, account_id: int | None, balance: float, ym: str | None = None, notes: str | None = None
) -> None:
    if not account_id:
        return
    target_ym = (ym or max(date.today().strftime("%Y-%m"), get_starting_budget_month(db))).strip()[:7]
    if len(target_ym) != 7:
        return
    db.execute(
        """
        INSERT INTO account_balance_snapshots (account_id, snapshot_month, balance, notes, updated_at)
        VALUES (?, ?, ?, COALESCE(?, 'Auto-recorded balance'), datetime('now'))
        ON CONFLICT(account_id, snapshot_month) DO UPDATE SET
            balance = excluded.balance,
            notes = COALESCE(?, account_balance_snapshots.notes),
            updated_at = datetime('now')
        """,
        (int(account_id), target_ym, round(float(balance or 0.0), 2), notes, notes),
    )


def is_real_earned_income(itype: str) -> bool:
    return (itype or "").strip().lower() in REAL_INCOME_TYPES


def is_return_refund(itype: str) -> bool:
    return (itype or "").strip().lower() in RETURN_TYPES


def is_transfer_or_cc_payment(itype: str) -> bool:
    return (itype or "").strip().lower() in NON_INCOME_TYPES


def _shift_year_month(ym: str, delta_months: int) -> str:
    """Shifts a YYYY-MM string by delta_months (e.g., -1 for previous month, +1 for next month)."""
    try:
        year, month = int(ym[:4]), int(ym[5:7])
        total_months = (year * 12 + (month - 1)) + delta_months
        new_year = total_months // 12
        new_month = (total_months % 12) + 1
        return f"{new_year:04d}-{new_month:02d}"
    except Exception:
        return date.today().strftime("%Y-%m")


def _generate_month_range(start_ym: str, end_ym: str) -> list[str]:
    """Generates a chronological list of YYYY-MM strings from start_ym to end_ym inclusive."""
    if not start_ym or not end_ym:
        return [end_ym or start_ym or date.today().strftime("%Y-%m")]
    if start_ym > end_ym:
        return [end_ym]
    result = []
    curr = start_ym
    safety = 0
    while curr <= end_ym and safety < 240:
        result.append(curr)
        curr = _shift_year_month(curr, 1)
        safety += 1
    return result


def is_spending_money_category(name: str) -> bool:
    clean = (name or "").replace("’", "'").replace("‘", "'").strip().lower()
    return "spending money" in clean


def resolve_partner_spending_money_category(
    db, partner_name: str, existing_names: list[str] | None = None
) -> str:
    """
    Resolves the partner's dedicated '{user}'s Spending Money' category name.
    If the user has already manually created a matching category (e.g. "Andrew's Spending Money"),
    reuses that exact category name; otherwise defaults to "{FirstName}'s Spending Money".
    """
    full_name = (partner_name or "").strip()
    first_name = full_name.split()[0] if full_name else "Partner"
    if existing_names is None:
        rows = db.execute(
            """
            SELECT DISTINCT category AS name FROM budgets
            UNION
            SELECT DISTINCT category AS name FROM monthly_budgets
            UNION
            SELECT DISTINCT name FROM category_catalog
            UNION
            SELECT DISTINCT category AS name FROM transactions WHERE is_split = 0
            UNION
            SELECT DISTINCT category AS name FROM transaction_splits
            """
        ).fetchall()
        existing_names = [(r["name"] or "").strip() for r in rows if (r["name"] or "").strip()]

    fn_lower = full_name.replace("’", "'").replace("‘", "'").lower()
    first_lower = first_name.replace("’", "'").replace("‘", "'").lower()
    candidates_exact = {
        f"{fn_lower}'s spending money",
        f"{first_lower}'s spending money",
        f"{fn_lower}s spending money",
        f"{first_lower}s spending money",
        f"{fn_lower} spending money",
        f"{first_lower} spending money",
    }
    for existing in existing_names:
        norm = existing.replace("’", "'").replace("‘", "'").strip().lower()
        if norm in candidates_exact:
            return existing
    for existing in existing_names:
        norm = existing.replace("’", "'").replace("‘", "'").strip().lower()
        if first_lower and first_lower in norm and "spending money" in norm:
            return existing
    return f"{first_name}'s Spending Money"


def sync_partner_spending_money_budget(
    db,
    partner_name: str,
    amount: float,
    avatar_color: str = "#ec4899",
    clear_if_zero: bool = False,
) -> None:
    """
    Synchronizes a partner's unified '{user}'s Spending Money' limit into `budgets`
    and active/future `monthly_budgets` so there is a single source of truth.
    """
    sm_cat = resolve_partner_spending_money_category(db, partner_name)
    val = round(float(amount or 0.0), 2)
    color = (avatar_color or "#ec4899").strip()
    current_ym = max(get_starting_budget_month(db), date.today().strftime("%Y-%m"))

    if val > 0:
        _ensure_category_in_catalog(
            db,
            sm_cat,
            is_preloaded=1,
            unarchive=True,
            allow_rollover=1,
            color=color,
        )
        db.execute(
            """
            INSERT INTO budgets (category, monthly_limit, color, allow_rollover)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(category) DO UPDATE SET
                monthly_limit = excluded.monthly_limit,
                color = excluded.color,
                allow_rollover = 1
            """,
            (sm_cat, val, color),
        )
        _ensure_monthly_budgets_for_month(db, current_ym)
        db.execute(
            """
            INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
            VALUES (?, ?, ?, ?, 1, 1)
            ON CONFLICT(budget_month, category) DO UPDATE SET
                monthly_limit = excluded.monthly_limit,
                color = excluded.color,
                is_active = 1,
                allow_rollover = 1
            """,
            (current_ym, sm_cat, val, color),
        )
        future_months = db.execute(
            "SELECT DISTINCT budget_month FROM monthly_budgets WHERE budget_month > ?",
            (current_ym,),
        ).fetchall()
        for fm in future_months:
            db.execute(
                """
                INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
                VALUES (?, ?, ?, ?, 1, 1)
                ON CONFLICT(budget_month, category) DO UPDATE SET
                    monthly_limit = excluded.monthly_limit,
                    color = excluded.color,
                    is_active = 1,
                    allow_rollover = 1
                """,
                (fm["budget_month"], sm_cat, val, color),
            )
    elif clear_if_zero:
        db.execute("DELETE FROM budgets WHERE category = ?", (sm_cat,))
        db.execute(
            "UPDATE monthly_budgets SET is_active = 0 WHERE category = ? AND budget_month >= ?",
            (sm_cat, current_ym),
        )


def rename_category_in_db(
    db,
    old_name: str,
    new_name: str,
    *,
    is_preloaded_new: int | None = None,
    allow_rollover_new: int | None = None,
    color_new: str | None = None,
    delete_old_catalog: bool = False,
) -> None:
    """Renames or merges `old_name` into `new_name` across all finance & planning tables."""
    if not old_name or not new_name or old_name == new_name:
        return

    preloaded_flag = (
        is_preloaded_new
        if is_preloaded_new is not None
        else (1 if new_name in DEFAULT_CATEGORIES else 0)
    )
    _ensure_category_in_catalog(
        db,
        new_name,
        is_preloaded=preloaded_flag,
        unarchive=True,
        allow_rollover=allow_rollover_new,
        color=color_new,
    )

    db.execute("UPDATE transactions SET category = ? WHERE category = ?", (new_name, old_name))
    db.execute("UPDATE transaction_splits SET category = ? WHERE category = ?", (new_name, old_name))
    db.execute("UPDATE purchase_requests SET category = ? WHERE category = ?", (new_name, old_name))
    db.execute("UPDATE future_purchases SET category = ? WHERE category = ?", (new_name, old_name))

    old_base = db.execute("SELECT * FROM budgets WHERE category = ?", (old_name,)).fetchone()
    new_base = db.execute("SELECT * FROM budgets WHERE category = ?", (new_name,)).fetchone()
    if old_base and not new_base:
        db.execute("UPDATE budgets SET category = ? WHERE id = ?", (new_name, old_base["id"]))
    elif old_base and new_base:
        db.execute("DELETE FROM budgets WHERE id = ?", (old_base["id"],))

    old_mbs = db.execute("SELECT * FROM monthly_budgets WHERE category = ?", (old_name,)).fetchall()
    for omb in old_mbs:
        existing_target = db.execute(
            "SELECT * FROM monthly_budgets WHERE budget_month = ? AND category = ?",
            (omb["budget_month"], new_name),
        ).fetchone()
        if not existing_target:
            db.execute("UPDATE monthly_budgets SET category = ? WHERE id = ?", (new_name, omb["id"]))
        else:
            if omb["is_active"] and not existing_target["is_active"]:
                db.execute(
                    "UPDATE monthly_budgets SET is_active = 1, monthly_limit = ? WHERE id = ?",
                    (omb["monthly_limit"], existing_target["id"]),
                )
            db.execute("DELETE FROM monthly_budgets WHERE id = ?", (omb["id"],))

    old_cat_row = db.execute("SELECT * FROM category_catalog WHERE name = ?", (old_name,)).fetchone()
    if old_cat_row and old_cat_row["is_preloaded"] and not delete_old_catalog:
        db.execute("UPDATE category_catalog SET is_archived = 1 WHERE name = ?", (old_name,))
    else:
        db.execute("DELETE FROM category_catalog WHERE name = ?", (old_name,))


def rename_partner_spending_money_category(
    db,
    old_partner_name: str,
    new_partner_name: str,
    avatar_color: str = "#ec4899",
) -> None:
    """Renames a partner's '{OldName}'s Spending Money' category when their name changes."""
    old_cat = resolve_partner_spending_money_category(db, old_partner_name)
    new_first = (new_partner_name or "").strip().split()[0] if (new_partner_name or "").strip() else "Partner"
    new_cat = f"{new_first}'s Spending Money"
    if old_cat != new_cat:
        rename_category_in_db(
            db,
            old_cat,
            new_cat,
            is_preloaded_new=1,
            allow_rollover_new=1,
            color_new=(avatar_color or "#ec4899").strip(),
            delete_old_catalog=True,
        )


def _sync_spending_money_to_partner(db, category: str, monthly_limit: float) -> None:
    """When a '{user}'s Spending Money' budget is updated, mirror the limit back onto `partners.monthly_fun_allowance`."""
    if not is_spending_money_category(category):
        return
    partners = db.execute("SELECT id, name FROM partners").fetchall()
    for p in partners:
        if resolve_partner_spending_money_category(db, p["name"]) == category:
            db.execute(
                "UPDATE partners SET monthly_fun_allowance = ? WHERE id = ?",
                (round(float(monthly_limit or 0.0), 2), p["id"]),
            )


def _ensure_category_in_catalog(
    db,
    name: str,
    is_preloaded: int = 0,
    unarchive: bool = True,
    allow_rollover: int | None = None,
    color: str | None = None,
) -> None:
    clean = (name or "").strip()
    if not clean or clean.lower() in NON_CATALOG_CATEGORIES:
        return
    default_rollover = 1 if is_spending_money_category(clean) else 0
    insert_rollover = default_rollover if allow_rollover is None else (1 if allow_rollover else 0)
    insert_color = color or ("#6366f1" if is_preloaded else "#06b6d4")
    if allow_rollover is not None:
        db.execute(
            """
            INSERT INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover)
            VALUES (?, ?, 0, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                is_archived = CASE WHEN ? THEN 0 ELSE category_catalog.is_archived END,
                allow_rollover = excluded.allow_rollover
            """,
            (
                clean,
                1 if is_preloaded else 0,
                insert_color,
                insert_rollover,
                1 if unarchive else 0,
            ),
        )
    else:
        db.execute(
            """
            INSERT INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover)
            VALUES (?, ?, 0, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                is_archived = CASE WHEN ? THEN 0 ELSE category_catalog.is_archived END
            """,
            (
                clean,
                1 if is_preloaded else 0,
                insert_color,
                insert_rollover,
                1 if unarchive else 0,
            ),
        )


def _sync_category_catalog(db) -> list[dict]:
    """
    Ensures pre-loaded DEFAULT_CATEGORIES, each partner's '{user}'s Spending Money' category,
    and any custom categories from budgets/transactions are registered in `category_catalog`
    without resurrecting categories the user archived/removed.
    Never registers status categories like 'Split', 'Credit Card Payment', or 'Spent from Savings'.
    """
    for def_cat in DEFAULT_CATEGORIES:
        db.execute(
            """
            INSERT OR IGNORE INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover)
            VALUES (?, 1, 0, '#6366f1', 0)
            """,
            (def_cat,),
        )

    discovered = db.execute(
        """
        SELECT DISTINCT category FROM budgets
        UNION
        SELECT DISTINCT category FROM monthly_budgets WHERE is_active = 1
        UNION
        SELECT DISTINCT category FROM transactions WHERE is_split = 0
        UNION
        SELECT DISTINCT category FROM transaction_splits
        """
    ).fetchall()
    discovered_names = [(r["category"] or "").strip() for r in discovered if (r["category"] or "").strip()]

    # Ensure each partner has their dedicated "{user}'s Spending Money" category (with allow_rollover=1 by default)
    partner_rows = db.execute("SELECT id, name, avatar_color FROM partners ORDER BY id").fetchall()
    existing_cat_rows = db.execute("SELECT name FROM category_catalog").fetchall()
    all_known_names = list(set(discovered_names + [r["name"] for r in existing_cat_rows]))
    partner_sm_categories = set()
    for p in partner_rows:
        sm_cat = resolve_partner_spending_money_category(db, p["name"], all_known_names)
        partner_sm_categories.add(sm_cat)
        if sm_cat not in all_known_names:
            all_known_names.append(sm_cat)
        db.execute(
            """
            INSERT OR IGNORE INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover)
            VALUES (?, 1, 0, ?, 1)
            """,
            (sm_cat, p["avatar_color"] or "#ec4899"),
        )

    for cat_name in discovered_names:
        if cat_name and cat_name.lower() not in NON_CATALOG_CATEGORIES:
            default_ro = 1 if (cat_name in partner_sm_categories or is_spending_money_category(cat_name)) else 0
            db.execute(
                """
                INSERT OR IGNORE INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover)
                VALUES (?, ?, 0, '#06b6d4', ?)
                """,
                (
                    cat_name,
                    1 if (cat_name in DEFAULT_CATEGORIES or cat_name in partner_sm_categories) else 0,
                    default_ro,
                ),
            )

    # Purge any non-budget or untracked pseudo-categories that might have previously slipped into category_catalog
    for non_b_cat in NON_CATALOG_CATEGORIES:
        db.execute("DELETE FROM category_catalog WHERE LOWER(TRIM(name)) = ?", (non_b_cat,))

    # Clean up unused auto-seeded 'Gifts' row if no budgets or transactions reference it
    auto_gift_cat = db.execute(
        "SELECT id FROM category_catalog WHERE name = 'Gifts' AND is_preloaded = 1"
    ).fetchone()
    if auto_gift_cat:
        has_usage = (
            db.execute("SELECT 1 FROM budgets WHERE category = 'Gifts' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM monthly_budgets WHERE category = 'Gifts' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM transactions WHERE category = 'Gifts' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM transaction_splits WHERE category = 'Gifts' LIMIT 1").fetchone()
        )
        if not has_usage:
            db.execute("DELETE FROM category_catalog WHERE id = ?", (auto_gift_cat["id"],))

    db.commit()
    return [
        dict(r)
        for r in db.execute(
            "SELECT * FROM category_catalog ORDER BY is_archived ASC, is_preloaded DESC, name ASC"
        ).fetchall()
        if r["name"].strip().lower() not in NON_CATALOG_CATEGORIES
    ]


def _compute_rollover_data(
    db,
    selected_month: str,
    all_transactions: list[dict],
    all_income_entries: list[dict],
    catalog_rows: list[dict] | None = None,
) -> dict:
    """
    Computes cumulative month-by-month rollover balances, amounts spent from rollover saving,
    and negative rollover debt for all rollover-enabled categories up through `selected_month`.
    """
    if catalog_rows is None:
        catalog_rows = _sync_category_catalog(db)

    allow_rollover_map = {
        r["name"]: bool(r.get("allow_rollover"))
        for r in catalog_rows
    }

    mb_all_rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM monthly_budgets ORDER BY budget_month ASC, id ASC"
        ).fetchall()
    ]
    base_budget_rows = [
        dict(r)
        for r in db.execute("SELECT * FROM budgets ORDER BY id ASC").fetchall()
    ]
    base_budgets_map = {r["category"]: r for r in base_budget_rows}

    for r in mb_all_rows:
        cat = r["category"]
        if cat not in allow_rollover_map:
            allow_rollover_map[cat] = bool(r.get("allow_rollover")) or is_spending_money_category(cat)
        elif r.get("allow_rollover"):
            allow_rollover_map[cat] = True

    for r in base_budget_rows:
        cat = r["category"]
        if cat not in allow_rollover_map:
            allow_rollover_map[cat] = bool(r.get("allow_rollover")) or is_spending_money_category(cat)
        elif r.get("allow_rollover"):
            allow_rollover_map[cat] = True

    gross_by_ym_cat: dict[tuple[str, str], float] = {}
    tx_cnt_by_ym_cat: dict[tuple[str, str], int] = {}
    for tx in all_transactions:
        if is_tx_savings_spend(tx) or is_tx_cc_payment(tx):
            continue
        ym = (tx.get("budget_month") or tx.get("effective_budget_month") or (tx.get("date") or "")[:7]).strip()[:7]
        if not ym:
            continue
        if tx.get("is_split") and tx.get("splits"):
            for sp in tx["splits"]:
                sp_cat = (sp.get("category") or "").strip()
                if sp_cat and sp_cat.lower() not in NON_BUDGET_CATEGORIES:
                    gross_by_ym_cat[(ym, sp_cat)] = gross_by_ym_cat.get((ym, sp_cat), 0.0) + float(sp.get("amount") or 0.0)
                    tx_cnt_by_ym_cat[(ym, sp_cat)] = tx_cnt_by_ym_cat.get((ym, sp_cat), 0) + 1
        elif not tx.get("is_split"):
            cat = (tx.get("category") or "").strip()
            if cat and cat.lower() not in NON_BUDGET_CATEGORIES:
                gross_by_ym_cat[(ym, cat)] = gross_by_ym_cat.get((ym, cat), 0.0) + float(tx.get("amount") or 0.0)
                tx_cnt_by_ym_cat[(ym, cat)] = tx_cnt_by_ym_cat.get((ym, cat), 0) + 1

    returns_by_ym_cat: dict[tuple[str, str], float] = {}
    for inc in all_income_entries:
        if is_return_refund(inc.get("income_type")):
            ym = (inc.get("budget_month") or inc.get("effective_budget_month") or (inc.get("date") or "")[:7]).strip()[:7]
            rc = (inc.get("category") or "").strip()
            if ym and rc:
                returns_by_ym_cat[(ym, rc)] = returns_by_ym_cat.get((ym, rc), 0.0) + float(inc.get("amount") or 0.0)

    mb_by_cat: dict[str, list[dict]] = {}
    for r in mb_all_rows:
        mb_by_cat.setdefault(r["category"], []).append(r)

    all_cat_names = set(allow_rollover_map.keys()) | set(mb_by_cat.keys()) | set(base_budgets_map.keys())
    for (_, c) in gross_by_ym_cat.keys():
        all_cat_names.add(c)

    by_category: dict[str, dict] = {}
    ledgers: dict[str, list[dict]] = {}

    for cat in all_cat_names:
        allow_ro = bool(allow_rollover_map.get(cat, False) or is_spending_money_category(cat))
        cat_mbs = mb_by_cat.get(cat, [])
        active_mb_months = [
            r["budget_month"]
            for r in cat_mbs
            if r.get("is_active", 1) and float(r.get("monthly_limit") or 0) > 0
        ]
        earliest_budget_ym = (
            min(active_mb_months)
            if active_mb_months
            else (
                selected_month
                if (cat in base_budgets_map and float(base_budgets_map[cat].get("monthly_limit") or 0) > 0)
                else None
            )
        )

        if not allow_ro:
            # Non-rollover category: compute standalone month numbers without cumulative carry
            limit_sel = 0.0
            for r in reversed(cat_mbs):
                if r["budget_month"] == selected_month:
                    limit_sel = round(float(r["monthly_limit"]), 2) if r.get("is_active", 1) else 0.0
                    break
            gross_sel = round(gross_by_ym_cat.get((selected_month, cat), 0.0), 2)
            ret_sel = round(returns_by_ym_cat.get((selected_month, cat), 0.0), 2)
            net_sel = round(max(0.0, gross_sel - ret_sel), 2)
            rem_sel = round(limit_sel - net_sel, 2)
            by_category[cat] = {
                "category": cat,
                "allow_rollover": False,
                "rollover_in": 0.0,
                "monthly_limit": limit_sel,
                "gross_spent": gross_sel,
                "returns_credited": ret_sel,
                "spent": net_sel,
                "spent_from_rollover": 0.0,
                "month_delta": rem_sel,
                "rollover_out": 0.0,
                "effective_available": limit_sel,
                "effective_remaining": rem_sel,
                "is_using_rollover": False,
                "is_in_debt": bool(net_sel > limit_sel and limit_sel > 0),
            }
            continue

        # Rollover-enabled category: compute contiguous month-by-month cumulative chain
        tx_months = [
            ym
            for (ym, c) in (set(gross_by_ym_cat.keys()) | set(returns_by_ym_cat.keys()))
            if c == cat
        ]
        candidates = [m for m in (active_mb_months + [earliest_budget_ym] + tx_months) if m]
        starting_ym = get_starting_budget_month(db)
        if selected_month >= starting_ym:
            valid_candidates = [m for m in candidates if m >= starting_ym]
            first_ym = min(valid_candidates + [selected_month]) if valid_candidates else selected_month
        else:
            first_ym = min(candidates + [selected_month]) if candidates else selected_month

        last_ym = max([selected_month] + [m for m in candidates if m >= first_ym])
        month_chain = _generate_month_range(first_ym, last_ym)

        running_rollover = 0.0
        cat_ledger = []
        selected_snapshot = None

        for ym in month_chain:
            # Resolve monthly budget limit for (cat, ym)
            limit_m = 0.0
            if earliest_budget_ym is not None and ym >= earliest_budget_ym:
                matched_row = None
                for r in cat_mbs:
                    if r["budget_month"] <= ym:
                        matched_row = r
                    else:
                        break
                if matched_row is not None:
                    limit_m = round(float(matched_row["monthly_limit"]), 2) if matched_row.get("is_active", 1) else 0.0
                elif cat in base_budgets_map:
                    limit_m = round(float(base_budgets_map[cat]["monthly_limit"]), 2)

            gross_m = round(gross_by_ym_cat.get((ym, cat), 0.0), 2)
            ret_m = round(returns_by_ym_cat.get((ym, cat), 0.0), 2)
            net_spent_m = round(max(0.0, gross_m - ret_m), 2)
            tx_cnt_m = tx_cnt_by_ym_cat.get((ym, cat), 0)

            r_in = round(running_rollover, 2)
            month_delta = round(limit_m - net_spent_m, 2)
            r_out = round(r_in + month_delta, 2)

            # Automatic allocation from positive rollover when monthly limit is exceeded
            if r_in > 0 and net_spent_m > limit_m:
                spent_from_ro = round(min(r_in, max(0.0, net_spent_m - limit_m)), 2)
            else:
                spent_from_ro = 0.0

            # Rainbow gradient state: over the month's base limit, covered by positive rollover (not in debt)
            is_using_ro = bool(net_spent_m > limit_m and r_out >= 0 and spent_from_ro > 0)
            # Debt / Red state: net balance is negative, or entered month in debt and net balance is still <= 0
            is_debt = bool(r_out < 0 or (r_in < 0 and r_out <= 0))

            eff_avail = round(limit_m + r_in, 2)
            eff_rem = r_out

            entry = {
                "month": ym,
                "budget_month": ym,
                "category": cat,
                "allow_rollover": True,
                "rollover_in": r_in,
                "monthly_limit": limit_m,
                "gross_spent": gross_m,
                "returns_credited": ret_m,
                "spent": net_spent_m,
                "net_spent": net_spent_m,
                "spent_from_rollover": spent_from_ro,
                "month_delta": month_delta,
                "rollover_out": r_out,
                "effective_available": eff_avail,
                "effective_remaining": eff_rem,
                "is_using_rollover": is_using_ro,
                "is_in_debt": is_debt,
                "tx_count": tx_cnt_m,
            }
            cat_ledger.append(entry)
            if ym == selected_month:
                selected_snapshot = entry
            running_rollover = r_out

        if selected_snapshot is None:
            selected_snapshot = cat_ledger[-1] if cat_ledger else {
                "budget_month": selected_month,
                "category": cat,
                "allow_rollover": True,
                "rollover_in": 0.0,
                "monthly_limit": 0.0,
                "gross_spent": 0.0,
                "returns_credited": 0.0,
                "spent": 0.0,
                "spent_from_rollover": 0.0,
                "month_delta": 0.0,
                "rollover_out": 0.0,
                "effective_available": 0.0,
                "effective_remaining": 0.0,
                "is_using_rollover": False,
                "is_in_debt": False,
                "tx_count": 0,
            }

        by_category[cat] = selected_snapshot
        ledgers[cat] = cat_ledger

    return {
        "by_category": by_category,
        "ledgers": ledgers,
        "allow_rollover_map": allow_rollover_map,
    }


def _build_category_management_payload(
    db,
    selected_month: str,
    month_budgets: list[dict],
    month_transactions: list[dict],
    all_transactions: list[dict],
) -> dict:
    catalog_rows = _sync_category_catalog(db)
    tracked_map = {
        b["category"]: b
        for b in month_budgets
        if b.get("is_active", 1) and float(b.get("monthly_limit") or 0) > 0
    }

    month_spend_map = {}
    month_cnt_map = {}
    for tx in month_transactions:
        if is_tx_savings_spend(tx) or is_tx_cc_payment(tx):
            continue
        if tx.get("is_split") and tx.get("splits"):
            for sp in tx["splits"]:
                sp_cat = (sp.get("category") or "").strip()
                if sp_cat and sp_cat.lower() not in NON_BUDGET_CATEGORIES:
                    month_spend_map[sp_cat] = month_spend_map.get(sp_cat, 0.0) + float(sp.get("amount") or 0.0)
                    month_cnt_map[sp_cat] = month_cnt_map.get(sp_cat, 0) + 1
        elif not tx.get("is_split"):
            cat = (tx.get("category") or "").strip()
            if cat and cat.lower() not in NON_BUDGET_CATEGORIES:
                month_spend_map[cat] = month_spend_map.get(cat, 0.0) + float(tx.get("amount") or 0.0)
                month_cnt_map[cat] = month_cnt_map.get(cat, 0) + 1

    all_spend_map = {}
    all_cnt_map = {}
    for tx in all_transactions:
        if is_tx_savings_spend(tx) or is_tx_cc_payment(tx):
            continue
        if tx.get("is_split") and tx.get("splits"):
            for sp in tx["splits"]:
                sp_cat = (sp.get("category") or "").strip()
                if sp_cat and sp_cat.lower() not in NON_BUDGET_CATEGORIES:
                    all_spend_map[sp_cat] = all_spend_map.get(sp_cat, 0.0) + float(sp.get("amount") or 0.0)
                    all_cnt_map[sp_cat] = all_cnt_map.get(sp_cat, 0) + 1
        elif not tx.get("is_split"):
            cat = (tx.get("category") or "").strip()
            if cat and cat.lower() not in NON_BUDGET_CATEGORIES:
                all_spend_map[cat] = all_spend_map.get(cat, 0.0) + float(tx.get("amount") or 0.0)
                all_cnt_map[cat] = all_cnt_map.get(cat, 0) + 1

    enriched_catalog = []
    for row in catalog_rows:
        cat_name = row["name"]
        if cat_name.strip().lower() in NON_BUDGET_CATEGORIES:
            continue
        is_tracked = cat_name in tracked_map
        b_row = tracked_map.get(cat_name)
        m_spent = round(month_spend_map.get(cat_name, 0.0), 2)
        m_cnt = month_cnt_map.get(cat_name, 0)
        tot_spent = round(all_spend_map.get(cat_name, 0.0), 2)
        tot_cnt = all_cnt_map.get(cat_name, 0)
        allow_ro = bool(row.get("allow_rollover")) or (bool(b_row.get("allow_rollover")) if b_row else False) or is_spending_money_category(cat_name)
        raw_ctype = (row.get("category_type") or (b_row.get("category_type") if b_row else "") or "").strip().lower()
        cat_type = "savings" if _is_savings_category_name(cat_name, raw_ctype) else (raw_ctype if raw_ctype in VALID_CATEGORY_TYPES else _infer_default_category_type(cat_name))
        enriched_catalog.append({
            "id": row["id"],
            "name": cat_name,
            "is_preloaded": bool(row["is_preloaded"]),
            "is_custom": not bool(row["is_preloaded"]),
            "is_archived": bool(row["is_archived"]),
            "allow_rollover": allow_ro,
            "category_type": cat_type,
            "is_savings_category": cat_type == "savings",
            "color": b_row["color"] if b_row else row["color"],
            "is_tracked": is_tracked,
            "monthly_limit": round(float(b_row["monthly_limit"]), 2) if b_row else 0.0,
            "budget_id": b_row["id"] if b_row else None,
            "month_spent": m_spent,
            "month_tx_count": m_cnt,
            "total_spent_all_time": tot_spent,
            "total_tx_count": tot_cnt,
        })

    # Active categories for dropdowns: non-archived catalog categories + any category actively budgeted this month
    active_categories = [
        c["name"]
        for c in enriched_catalog
        if (not c["is_archived"] or c["is_tracked"])
        and c["name"].strip().lower() not in NON_CATALOG_CATEGORIES
    ]

    # Untracked categories: ONLY non-archived categories that have no active budget in selected_month.
    # Archived/deleted categories (like a deleted 'Shopping & Tech') must NEVER reappear as trackable category prompts!
    untracked_categories = [
        c
        for c in enriched_catalog
        if not c["is_tracked"]
        and not c["is_archived"]
        and c["name"].strip().lower() not in NON_CATALOG_CATEGORIES
    ]
    untracked_categories.sort(
        key=lambda c: (-c["month_spent"], -c["month_tx_count"], -c["total_tx_count"], c["name"])
    )

    archived_names_lower = {
        c["name"].strip().lower()
        for c in enriched_catalog
        if c["is_archived"] and not c["is_tracked"]
    }
    tracked_names_lower = {k.strip().lower() for k in tracked_map.keys()}
    active_untracked_cat_names_lower = {c["name"].strip().lower() for c in untracked_categories}

    # Count transactions/splits in selected_month that are explicitly "Untracked" or on an archived/deleted category
    untracked_tx_count = 0
    untracked_tx_spent = 0.0
    for cat_k, sp_amt in month_spend_map.items():
        low_k = cat_k.strip().lower()
        if low_k in NON_BUDGET_CATEGORIES or low_k in tracked_names_lower:
            continue
        if low_k in UNTRACKED_CATEGORY_ALIASES or low_k in archived_names_lower or low_k not in active_untracked_cat_names_lower:
            untracked_tx_spent += float(sp_amt or 0.0)
            untracked_tx_count += int(month_cnt_map.get(cat_k, 0))

    untracked_tx_spent = round(untracked_tx_spent, 2)
    untracked_monthly_spent = round(
        sum(c["month_spent"] for c in untracked_categories) + untracked_tx_spent,
        2,
    )

    return {
        "active_categories": active_categories,
        "categories_catalog": enriched_catalog,
        "untracked_categories": untracked_categories,
        "untracked_count": len(untracked_categories),
        "untracked_with_spend_count": sum(1 for c in untracked_categories if c["month_spent"] > 0),
        "untracked_tx_count": untracked_tx_count,
        "untracked_tx_spent": untracked_tx_spent,
        "untracked_monthly_spent": untracked_monthly_spent,
    }


def _ensure_monthly_budgets_for_month(db, ym: str) -> list[dict]:
    """
    Ensures `monthly_budgets` has entries for `ym` (copying from the closest prior month or base `budgets` table if uninitialized)
    and returns active budget rows for `ym`.
    """
    existing = db.execute(
        "SELECT * FROM monthly_budgets WHERE budget_month = ? ORDER BY id",
        (ym,),
    ).fetchall()

    if not existing:
        # Check if there is a prior month in monthly_budgets to inherit from
        prior_month_row = db.execute(
            "SELECT DISTINCT budget_month FROM monthly_budgets WHERE budget_month < ? ORDER BY budget_month DESC LIMIT 1",
            (ym,),
        ).fetchone()

        if prior_month_row:
            source_rows = db.execute(
                "SELECT category, monthly_limit, color, allow_rollover FROM monthly_budgets WHERE budget_month = ? AND is_active = 1",
                (prior_month_row["budget_month"],),
            ).fetchall()
        else:
            source_rows = db.execute(
                "SELECT category, monthly_limit, color, allow_rollover FROM budgets ORDER BY id"
            ).fetchall()

        if source_rows:
            for r in source_rows:
                db.execute(
                    """
                    INSERT OR IGNORE INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (ym, r["category"], r["monthly_limit"], r["color"], int(r["allow_rollover"] or 0)),
                )
            db.commit()

    active_rows = db.execute(
        "SELECT * FROM monthly_budgets WHERE budget_month = ? AND is_active = 1 ORDER BY id",
        (ym,),
    ).fetchall()
    return [dict(r) for r in active_rows]


def get_month_close_eligibility(ym: str, ref_date: date | None = None) -> tuple[bool, int, str]:
    """
    Returns (is_eligible, days_until_eligible, notification_date_str).
    Rule: Notification to close the month appears 3 days before the 1st of the new month.
    e.g. for 2026-11, the new month starts 2026-12-01.
    3 days before is 2026-11-28.
    If today >= 2026-11-28, is_eligible is True and notification triggers.
    If today < 2026-11-28, days_until_eligible is positive.
    Any month strictly prior to the current calendar month is always eligible.
    """
    if ref_date is None:
        ref_date = date.today()
    try:
        y, m = int(ym[:4]), int(ym[5:7])
    except Exception:
        return False, 99, ""

    if m == 12:
        next_first = date(y + 1, 1, 1)
    else:
        next_first = date(y, m + 1, 1)

    notif_date = next_first - timedelta(days=3)
    days_left = (notif_date - ref_date).days
    is_eligible = (ref_date >= notif_date)
    return is_eligible, max(0, days_left), notif_date.isoformat()


def _compute_projected_income_for_month(db, ym: str, current_month_income: float = 0.0) -> float:
    """Computes projected income for `ym` using custom override, trailing 6 active prior months, or expected fallback."""
    proj_row = db.execute(
        "SELECT custom_projected_income FROM monthly_income_projections WHERE budget_month = ?",
        (ym,),
    ).fetchone()
    if proj_row and proj_row["custom_projected_income"] is not None and float(proj_row["custom_projected_income"]) > 0:
        return round(float(proj_row["custom_projected_income"]), 2)

    prior_rows = db.execute(
        """
        SELECT COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) AS bm,
               income_type,
               amount,
               expected_monthly_amount
        FROM income_entries
        """
    ).fetchall()
    income_by_m = {}
    expected_in_ym = 0.0
    for r in prior_rows:
        bm = (r["bm"] or "").strip()[:7]
        itype = (r["income_type"] or "payroll").strip().lower()
        if not is_real_earned_income(itype):
            continue
        amt = float(r["amount"] or 0.0)
        if bm < ym and amt > 0:
            income_by_m[bm] = income_by_m.get(bm, 0.0) + amt
        elif bm == ym:
            expected_in_ym += float(r["expected_monthly_amount"] or 0.0)

    prior_active = sorted(income_by_m.keys())[-6:]
    if prior_active:
        return round(sum(income_by_m[m] for m in prior_active) / len(prior_active), 2)
    if expected_in_ym > 0:
        return round(expected_in_ym, 2)
    return round(float(current_month_income or 0.0), 2)


def _compute_month_leftover_data(db, ym: str) -> dict:
    """
    Calculates specific leftover amounts for non-rollover categories (instructed to transfer to savings),
    and separates rollover categories (which carry forward instead of being transferred).
    """
    month_budgets = _ensure_monthly_budgets_for_month(db, ym)
    all_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS effective_budget_month
            FROM transactions t
            WHERE COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) = ?
            """,
            (ym,),
        ).fetchall()
    ]

    splits_by_tx = {}
    for sr in db.execute(
        """
        SELECT ts.* FROM transaction_splits ts
        JOIN transactions t ON ts.transaction_id = t.id
        WHERE COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) = ?
        """,
        (ym,),
    ).fetchall():
        splits_by_tx.setdefault(sr["transaction_id"], []).append(dict(sr))

    all_incomes = [
        dict(r)
        for r in db.execute(
            """
            SELECT i.*,
                   COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) AS effective_budget_month
            FROM income_entries i
            WHERE COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) = ?
            """,
            (ym,),
        ).fetchall()
    ]

    spend_by_cat = {}
    for tx in all_txs:
        if is_tx_savings_spend(tx) or is_tx_cc_payment(tx):
            continue
        tx_splits = splits_by_tx.get(tx["id"], [])
        if tx.get("is_split") and tx_splits:
            for sp in tx_splits:
                cat = sp.get("category") or ""
                if cat and cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                    spend_by_cat[cat] = spend_by_cat.get(cat, 0.0) + float(sp["amount"])
        else:
            cat = tx.get("category") or ""
            if cat and cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                spend_by_cat[cat] = spend_by_cat.get(cat, 0.0) + float(tx["amount"])

    returns_by_cat = {}
    total_income = 0.0
    for inc in all_incomes:
        itype = (inc.get("income_type") or "payroll").strip().lower()
        amt = float(inc.get("amount") or 0.0)
        if is_real_earned_income(itype):
            total_income += amt
        elif is_return_refund(itype):
            rcat = (inc.get("category") or "").strip()
            if rcat:
                returns_by_cat[rcat] = returns_by_cat.get(rcat, 0.0) + amt

    leftover_categories = []
    rollover_categories = []
    savings_goal_categories = []
    total_leftover = 0.0
    total_spend = 0.0
    allocated_to_savings = 0.0
    cat_type_map = _get_category_type_map(db)
    seen_budget_cats = set()

    for b in month_budgets:
        cat = b["category"]
        seen_budget_cats.add(cat)
        lim = round(float(b["monthly_limit"]), 2)
        gross = round(spend_by_cat.get(cat, 0.0), 2)
        rets = round(returns_by_cat.get(cat, 0.0), 2)
        net = round(max(0.0, gross - rets), 2)
        ctype = _resolve_category_type(cat, cat_type_map)

        # Savings category represents transfers into savings, not an expense category!
        # Going over is a win (saved more than planned); going under is never treated as "unspent expense leftover".
        if ctype == "savings":
            allocated_to_savings += net
            savings_goal_categories.append({
                "category": cat,
                "monthly_limit": lim,
                "contributed": net,
                "exceeded_by": round(max(0.0, net - lim), 2),
                "is_exceeded": bool(net > lim and lim > 0),
                "color": b.get("color", "#10b981"),
            })
            continue

        total_spend += net
        is_ro = bool(b.get("allow_rollover") or is_spending_money_category(cat))

        if is_ro:
            ro_val = round(lim - net, 2)
            rollover_categories.append({
                "category": cat,
                "monthly_limit": lim,
                "spent": net,
                "rollover_out": ro_val,
                "color": b.get("color", "#6366f1"),
            })
        else:
            cat_leftover = round(max(0.0, lim - net), 2)
            if cat_leftover > 0:
                total_leftover += cat_leftover
            leftover_categories.append({
                "category": cat,
                "monthly_limit": lim,
                "spent": net,
                "leftover": cat_leftover,
                "color": b.get("color", "#6366f1"),
            })

    # Include any unbudgeted categories with activity in `ym` (e.g. an unbudgeted "Savings" category or unbudgeted expense)
    for cat, raw_gross in spend_by_cat.items():
        if cat in seen_budget_cats:
            continue
        gross = round(raw_gross, 2)
        rets = round(returns_by_cat.get(cat, 0.0), 2)
        net = round(max(0.0, gross - rets), 2)
        ctype = _resolve_category_type(cat, cat_type_map)
        if ctype == "savings":
            allocated_to_savings += net
            savings_goal_categories.append({
                "category": cat,
                "monthly_limit": 0.0,
                "contributed": net,
                "exceeded_by": net,
                "is_exceeded": bool(net > 0),
                "color": "#10b981",
            })
        else:
            total_spend += net

    allocated_to_savings = round(allocated_to_savings, 2)
    net_cashflow = round(total_income - total_spend, 2)
    buffer_money = round(max(0.0, net_cashflow - allocated_to_savings), 2)
    allocated_savings_rate_pct = (
        round((allocated_to_savings / total_income) * 100, 1)
        if total_income > 0
        else 0.0
    )
    surplus_rate_pct = (
        round((net_cashflow / total_income) * 100, 1)
        if total_income > 0
        else 0.0
    )
    projected_income = _compute_projected_income_for_month(db, ym, total_income)
    income_vs_projected = round(total_income - projected_income, 2)
    income_vs_projected_pct = (
        round((income_vs_projected / projected_income) * 100, 1)
        if projected_income > 0
        else 0.0
    )
    excess_income = round(max(0.0, income_vs_projected), 2)
    exceeded_income_projection = bool(projected_income > 0 and income_vs_projected > 0)
    recommended_savings_transfer = round(total_leftover + excess_income, 2)
    remaining_savings_transfer = round(max(0.0, recommended_savings_transfer - allocated_to_savings), 2)
    savings_transfer_target_met = bool(
        allocated_to_savings >= recommended_savings_transfer
        and (recommended_savings_transfer > 0 or allocated_to_savings > 0)
    )
    cushion_excess_saved = (
        round(max(0.0, allocated_to_savings - recommended_savings_transfer), 2)
        if allocated_to_savings > 0
        else 0.0
    )
    buffer_swept_to_savings = cushion_excess_saved
    return {
        "budget_month": ym,
        "total_leftover": round(total_leftover, 2),
        "excess_income": excess_income,
        "recommended_savings_transfer": recommended_savings_transfer,
        "remaining_savings_transfer": remaining_savings_transfer,
        "savings_transfer_target_met": savings_transfer_target_met,
        "cushion_excess_saved": cushion_excess_saved,
        "allocated_to_savings": allocated_to_savings,
        "buffer_money": buffer_money,
        "buffer_swept_to_savings": buffer_swept_to_savings,
        "allocated_savings_rate_pct": allocated_savings_rate_pct,
        "surplus_rate_pct": surplus_rate_pct,
        "projected_income": projected_income,
        "income_vs_projected": income_vs_projected,
        "income_vs_projected_pct": income_vs_projected_pct,
        "exceeded_income_projection": exceeded_income_projection,
        "leftover_categories": leftover_categories,
        "rollover_categories": rollover_categories,
        "savings_goal_categories": savings_goal_categories,
        "total_income": round(total_income, 2),
        "total_spend": round(total_spend, 2),
        "net_cashflow": net_cashflow,
    }


def check_and_create_month_close_notifications(db, current_date: date | None = None) -> list[str]:
    """
    Checks active unclosed months where today >= 3 days before 1st of next month.
    Generates an in-app notification in notifications table for partners if not already sent.
    """
    if current_date is None:
        current_date = date.today()
    current_ym = current_date.strftime("%Y-%m")

    partners = db.execute("SELECT id, name FROM partners ORDER BY id").fetchall()
    if not partners:
        return []

    closed_rows = db.execute("SELECT budget_month FROM closed_months").fetchall()
    closed_set = {r["budget_month"] for r in closed_rows}

    mb_months = db.execute(
        "SELECT DISTINCT budget_month FROM monthly_budgets WHERE budget_month >= ? AND is_active = 1",
        (get_starting_budget_month(db),),
    ).fetchall()
    cand_months = {r["budget_month"] for r in mb_months}
    cand_months.add(current_ym)

    created_months = []
    for ym in sorted(cand_months):
        if ym in closed_set:
            continue
        is_eligible, _, notif_date_str = get_month_close_eligibility(ym, current_date)
        if not is_eligible:
            continue

        try:
            y, m = int(ym[:4]), int(ym[5:7])
            m_date = date(y, m, 1)
            month_label = m_date.strftime("%B '%y")
            next_m = 1 if m == 12 else m + 1
            next_y = y + 1 if m == 12 else y
            next_name = date(next_y, next_m, 1).strftime("%B")
        except Exception:
            month_label = ym
            next_name = "the new month"

        leftover_info = _compute_month_leftover_data(db, ym)
        leftover_amt = leftover_info["total_leftover"]
        leftover_str = f"transfer ${leftover_amt:.2f} leftover to savings" if leftover_amt > 0 else "wrap up your finances"

        for p in partners:
            existing = db.execute(
                """
                SELECT id FROM notifications
                WHERE recipient_partner_id = ? AND notif_type = 'month_close' AND title LIKE ?
                """,
                (p["id"], f"%{month_label}%"),
            ).fetchone()
            if not existing:
                create_notification(
                    db,
                    recipient_partner_id=p["id"],
                    actor_partner_id=None,
                    notif_type="month_close",
                    title=f"Time to Close {month_label}!",
                    message=f"Only 3 days until {next_name}! Review your budget, {leftover_str}, and unlock your {month_label} Recap.",
                    link_tab="finance",
                )
                created_months.append(ym)
    if created_months:
        db.commit()
    return created_months


def _evaluate_badges_for_months(
    db,
    target_months: set[str],
    ym: str,
    this_leftover: dict,
    longest_no_spend_streak: int,
    is_preview_mode: bool = False,
) -> list[dict]:
    chron_months = sorted(target_months)

    # Compute per-month metrics for streaks, repeatable record-breakers, and Wall of Shame
    cat_type_map_badges = _get_category_type_map(db)
    month_stats = []
    for m_str in chron_months:
        m_lo = this_leftover if m_str == ym else _compute_month_leftover_data(db, m_str)
        m_b_rows = _ensure_monthly_budgets_for_month(db, m_str)
        m_tot_budget = round(sum(float(b["monthly_limit"]) for b in m_b_rows), 2)
        m_exp_budget = round(
            sum(
                float(b["monthly_limit"])
                for b in m_b_rows
                if _resolve_category_type(b["category"], cat_type_map_badges) != "savings"
            ),
            2,
        )
        m_inc = float(m_lo["total_income"])
        m_sp = float(m_lo["total_spend"])
        m_net = float(m_lo["net_cashflow"])
        m_alloc_sav = float(m_lo.get("allocated_to_savings") or 0.0)
        m_buf = float(m_lo.get("buffer_money") or 0.0)
        m_rec_sav = float(m_lo.get("recommended_savings_transfer") or 0.0)
        m_buf_swept = float(
            m_lo.get("cushion_excess_saved")
            if "cushion_excess_saved" in m_lo
            else (round(max(0.0, m_alloc_sav - m_rec_sav), 2) if m_alloc_sav > 0 else 0.0)
        )
        m_rate = float(
            m_lo.get("allocated_savings_rate_pct")
            if "allocated_savings_rate_pct" in m_lo
            else (round((m_alloc_sav / m_inc) * 100, 1) if m_inc > 0 else 0.0)
        )

        # Wall of Shame monthly triggers
        over_cat_items = [
            c
            for c in m_lo["leftover_categories"]
            if float(c.get("monthly_limit") or 0.0) > 0
            and float(c.get("spent") or 0.0) > float(c.get("monthly_limit") or 0.0)
        ]
        over_ro_items = [
            r
            for r in m_lo["rollover_categories"]
            if float(r.get("monthly_limit") or 0.0) > 0 and float(r.get("rollover_out") or 0.0) < 0
        ]
        has_cat_blowout = bool(over_cat_items or over_ro_items)
        is_over_total_budget = bool(m_exp_budget > 0 and m_sp > m_exp_budget)
        is_neg_cashflow = bool(m_net < 0 and (m_sp > 0 or m_inc > 0))
        has_rollover_burnout = any(
            float(r.get("monthly_limit") or 0.0) > 0 and round(float(r.get("rollover_out") or 0.0), 2) < 0
            for r in m_lo["rollover_categories"]
        )

        # Check single-day shopping impulse spike (> 25% of monthly expense budget)
        has_impulse_spike = False
        if m_exp_budget > 0:
            m_tx_rows = db.execute(
                """
                SELECT date, amount, category, is_savings_spend, is_cc_payment
                FROM transactions
                WHERE COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) = ?
                """,
                (m_str,),
            ).fetchall()
            day_shop_totals = {}
            for tr in m_tx_rows:
                tr_d = dict(tr)
                if is_tx_savings_spend(tr_d) or is_tx_cc_payment(tr_d):
                    continue
                if _is_non_shopping_recap_category(tr_d.get("category") or "", cat_type_map_badges):
                    continue
                d_key = (tr_d.get("date") or "")[:10]
                day_shop_totals[d_key] = day_shop_totals.get(d_key, 0.0) + float(tr_d.get("amount") or 0.0)
            if day_shop_totals and max(day_shop_totals.values()) > (m_exp_budget * 0.25):
                has_impulse_spike = True

        has_any_shame = bool(
            has_cat_blowout or is_over_total_budget or is_neg_cashflow or has_rollover_burnout or has_impulse_spike
        )
        month_stats.append({
            "month": m_str,
            "income": m_inc,
            "spent": m_sp,
            "budget": m_tot_budget,
            "exp_budget": m_exp_budget,
            "net_cashflow": m_net,
            "allocated_to_savings": m_alloc_sav,
            "buffer_money": m_buf,
            "buffer_swept_to_savings": m_buf_swept,
            "leftover": float(m_lo["total_leftover"]),
            "savings_rate_pct": m_rate,
            "on_budget": bool(m_tot_budget > 0 and m_sp <= m_tot_budget and (m_sp > 0 or m_inc > 0)),
            "green_cashflow": bool(m_net > 0 and m_inc > 0),
            "rollover_categories": m_lo["rollover_categories"],
            "has_cat_blowout": has_cat_blowout,
            "is_over_total_budget": is_over_total_budget,
            "is_neg_cashflow": is_neg_cashflow,
            "has_rollover_burnout": has_rollover_burnout,
            "has_impulse_spike": has_impulse_spike,
            "shame_free": not has_any_shame and (m_sp > 0 or m_inc > 0 or m_tot_budget > 0),
        })

    # Shame & Clean-Sheet streaks
    over_budget_streak = 0
    for ms in reversed(month_stats):
        if ms["is_over_total_budget"]:
            over_budget_streak += 1
        else:
            break

    rollover_drought_streak = 0
    for ms in reversed(month_stats):
        if ms["has_rollover_burnout"]:
            rollover_drought_streak += 1
        else:
            break

    clean_sheet_streak = 0
    for ms in reversed(month_stats):
        if ms["shame_free"]:
            clean_sheet_streak += 1
        else:
            break

    cat_blowout_count = sum(1 for ms in month_stats if ms["has_cat_blowout"])
    neg_cashflow_count = sum(1 for ms in month_stats if ms["is_neg_cashflow"])
    rollover_burnout_count = sum(1 for ms in month_stats if ms["has_rollover_burnout"])
    impulse_spike_count = sum(1 for ms in month_stats if ms["has_impulse_spike"])

    # Consecutive month streaks up to `ym`
    on_budget_streak = 0
    for ms in reversed(month_stats):
        if ms["on_budget"]:
            on_budget_streak += 1
        else:
            break

    green_cashflow_streak = 0
    for ms in reversed(month_stats):
        if ms["green_cashflow"]:
            green_cashflow_streak += 1
        else:
            break

    spend_down_streak = 0
    for idx in range(len(month_stats) - 1, 0, -1):
        curr_s = month_stats[idx]["spent"]
        prev_s = month_stats[idx - 1]["spent"]
        if prev_s > 0 and curr_s < prev_s:
            spend_down_streak += 1
        else:
            break

    # Category rollover endurance streak: max consecutive months any rollover category had rollover_out > 0
    ro_streaks_by_cat = {}
    max_ro_streak_by_cat = {}
    for ms in month_stats:
        positive_cats = {
            r["category"] for r in ms["rollover_categories"] if float(r.get("rollover_out") or 0.0) > 0
        }
        all_known_ro = set(ro_streaks_by_cat.keys()) | positive_cats
        for c_name in all_known_ro:
            if c_name in positive_cats:
                ro_streaks_by_cat[c_name] = ro_streaks_by_cat.get(c_name, 0) + 1
                if ro_streaks_by_cat[c_name] > max_ro_streak_by_cat.get(c_name, 0):
                    max_ro_streak_by_cat[c_name] = ro_streaks_by_cat[c_name]
            else:
                ro_streaks_by_cat[c_name] = 0
    best_ro_cat = max(max_ro_streak_by_cat.keys(), key=lambda k: max_ro_streak_by_cat[k], default=None)
    max_rollover_streak = max_ro_streak_by_cat.get(best_ro_cat, 0) if best_ro_cat else 0

    # Repeatable Record-Breaker Badges (counted across active months)
    best_sav_amt = 0.0
    sav_amt_records = 0
    best_sav_amt_month = ""
    best_sav_rate = 0.0
    sav_rate_records = 0
    best_inc_amt = 0.0
    inc_records = 0
    lowest_spend_amt = None
    frugal_records = 0

    for ms in month_stats:
        if ms["allocated_to_savings"] > 0 and ms["allocated_to_savings"] > best_sav_amt:
            best_sav_amt = ms["allocated_to_savings"]
            best_sav_amt_month = ms["month"]
            sav_amt_records += 1
        if ms["savings_rate_pct"] > 0 and ms["savings_rate_pct"] > best_sav_rate:
            best_sav_rate = ms["savings_rate_pct"]
            sav_rate_records += 1
        if ms["income"] > 0 and ms["income"] > best_inc_amt:
            best_inc_amt = ms["income"]
            inc_records += 1
        if ms["spent"] > 0 and ms["budget"] > 0:
            if lowest_spend_amt is None or ms["spent"] < lowest_spend_amt:
                lowest_spend_amt = ms["spent"]
                frugal_records += 1

    # Cumulative all-time counts across target_months for multi-tier badges
    if target_months:
        ph = ",".join("?" for _ in target_months)
        m_params = tuple(sorted(target_months))
        total_splits_all_time = db.execute(
            f"SELECT COUNT(*) AS cnt FROM transactions WHERE is_split = 1 AND COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) IN ({ph})",
            m_params,
        ).fetchone()["cnt"]
        try:
            total_routines_all_time = db.execute(
                f"SELECT COUNT(*) AS cnt FROM recurring_task_completions WHERE completed = 1 AND substr(occurrence_date, 1, 7) IN ({ph})",
                m_params,
            ).fetchone()["cnt"]
        except Exception:
            total_routines_all_time = 0
        total_gifts_all_time = db.execute(
            f"SELECT COUNT(*) AS cnt FROM transactions WHERE is_gift = 1 AND COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) IN ({ph})",
            m_params,
        ).fetchone()["cnt"]
    else:
        total_splits_all_time = 0
        total_routines_all_time = 0
        total_gifts_all_time = 0

    closed_months_count = len(target_months)
    best_closed_savings_rate = max((ms["savings_rate_pct"] for ms in month_stats), default=0.0)
    best_closed_leftover = max((ms["leftover"] for ms in month_stats), default=0.0)
    best_closed_buffer_swept = max((ms["buffer_swept_to_savings"] for ms in month_stats), default=0.0)
    best_closed_inc_beat_pct = 0.0
    for ms in month_stats:
        m_lo = this_leftover if ms["month"] == ym else _compute_month_leftover_data(db, ms["month"])
        if m_lo.get("exceeded_income_projection"):
            best_closed_inc_beat_pct = max(best_closed_inc_beat_pct, float(m_lo.get("income_vs_projected_pct") or 0.0))

    effective_no_spend_streak = longest_no_spend_streak if (ym in target_months) else 0

    def _tier_badge(b_id, family, tier_num, tier_name, emoji, title, criteria, current_val, target_val, unit_fmt="int", unlocked_override=None):
        unlocked = bool(unlocked_override) if unlocked_override is not None else (bool(target_months) and current_val >= target_val)
        if unit_fmt == "money":
            prog_str = f"${current_val:,.2f} / ${target_val:,.2f}"
        elif unit_fmt == "pct":
            prog_str = f"{current_val:.1f}% / {target_val:.0f}%"
        else:
            prog_str = f"{int(current_val)} / {int(target_val)}"
        return {
            "id": b_id,
            "family": family,
            "tier": tier_num,
            "tier_label": f"Tier {tier_num} · {tier_name}",
            "emoji": emoji,
            "icon": "award",
            "title": title,
            "criteria": criteria,
            "unlocked": bool(unlocked),
            "pending_unlock": False,
            "is_shame": False,
            "progress_current": current_val,
            "progress_target": target_val,
            "progress_text": prog_str,
            "times_earned": 1 if unlocked else 0,
            "is_repeatable": False,
            "subtitle": f"Unlocked! ({prog_str})" if unlocked else f"Progress: {prog_str} — {criteria}",
        }

    def _shame_tier_badge(b_id, tier_num, tier_name, emoji, title, criteria, current_val, target_val):
        unlocked = bool(target_months) and current_val >= target_val
        prog_str = f"{int(current_val)} / {int(target_val)}"
        return {
            "id": b_id,
            "family": "Wall of Shame",
            "tier": tier_num,
            "tier_label": f"Shame Tier {tier_num} · {tier_name}",
            "emoji": emoji,
            "icon": "alert-triangle",
            "title": title,
            "criteria": criteria,
            "unlocked": bool(unlocked),
            "pending_unlock": False,
            "is_shame": True,
            "progress_current": current_val,
            "progress_target": target_val,
            "progress_text": prog_str,
            "times_earned": 1 if unlocked else 0,
            "is_repeatable": False,
            "subtitle": f"Triggered! ({prog_str})" if unlocked else f"Avoided ({prog_str}) — {criteria}",
        }

    return [
        # 1. Savings Rate Tiers (Top Tier = 50% — strictly based on amount allocated to Savings!)
        _tier_badge("saver_rate_15", "Savings Rate", 1, "Bronze", "🌱", "15% Steady Saver", "Allocate 15% or more of your monthly income to the Savings category in a closed month.", max(0.0, best_closed_savings_rate), 15.0, "pct"),
        _tier_badge("saver_rate_25", "Savings Rate", 2, "Silver", "🌿", "25% Power Saver", "Allocate 25% or more of your monthly income to the Savings category in a closed month.", max(0.0, best_closed_savings_rate), 25.0, "pct"),
        _tier_badge("saver_rate_35", "Savings Rate", 3, "Gold", "🌲", "35% Super Saver", "Allocate 35% or more of your monthly income to the Savings category in a closed month.", max(0.0, best_closed_savings_rate), 35.0, "pct"),
        _tier_badge("saver_rate_50", "Savings Rate", 4, "Diamond", "💎", "50% Wealth Legend", "Allocate 50% or more of your monthly income to the Savings category in a closed month.", max(0.0, best_closed_savings_rate), 50.0, "pct"),

        # 2. Repeatable Record-Breaker Badges
        {
            "id": "record_highest_savings",
            "family": "Record Breakers",
            "tier": 0,
            "tier_label": "Repeatable Record",
            "emoji": "🏆",
            "icon": "award",
            "title": "New Savings Record!",
            "criteria": "Awarded every time a closed month breaks your all-time highest dollar amount allocated to Savings.",
            "unlocked": sav_amt_records > 0,
            "pending_unlock": False,
            "progress_current": best_sav_amt,
            "progress_target": best_sav_amt,
            "progress_text": f"Record: ${best_sav_amt:,.2f}",
            "times_earned": sav_amt_records,
            "is_repeatable": True,
            "subtitle": f"Earned ×{sav_amt_records} · All-Time Record: ${best_sav_amt:,.2f} ({best_sav_amt_month})" if sav_amt_records > 0 else "Set your first positive monthly savings record",
        },
        {
            "id": "record_highest_savings_rate",
            "family": "Record Breakers",
            "tier": 0,
            "tier_label": "Repeatable Record",
            "emoji": "⚡",
            "icon": "award",
            "title": "Savings Rate Record!",
            "criteria": "Awarded every time a closed month breaks your all-time highest savings rate percentage.",
            "unlocked": sav_rate_records > 0,
            "pending_unlock": False,
            "progress_current": best_sav_rate,
            "progress_target": best_sav_rate,
            "progress_text": f"Record: {best_sav_rate:.1f}%",
            "times_earned": sav_rate_records,
            "is_repeatable": True,
            "subtitle": f"Earned ×{sav_rate_records} · All-Time High Rate: {best_sav_rate:.1f}%" if sav_rate_records > 0 else "Set your first positive savings rate record",
        },
        {
            "id": "record_highest_income",
            "family": "Record Breakers",
            "tier": 0,
            "tier_label": "Repeatable Record",
            "emoji": "👑",
            "icon": "award",
            "title": "Income High-Water Mark!",
            "criteria": "Awarded every time a closed month breaks your all-time highest monthly earned income.",
            "unlocked": inc_records > 0,
            "pending_unlock": False,
            "progress_current": best_inc_amt,
            "progress_target": best_inc_amt,
            "progress_text": f"Record: ${best_inc_amt:,.2f}",
            "times_earned": inc_records,
            "is_repeatable": True,
            "subtitle": f"Earned ×{inc_records} · Record Income: ${best_inc_amt:,.2f}" if inc_records > 0 else "Log earned income to set your first record",
        },
        {
            "id": "record_lowest_spend",
            "family": "Record Breakers",
            "tier": 0,
            "tier_label": "Repeatable Record",
            "emoji": "🪶",
            "icon": "award",
            "title": "Leanest Month Record!",
            "criteria": "Awarded each time a closed budgeted month sets a new all-time lowest total spend.",
            "unlocked": frugal_records > 0,
            "pending_unlock": False,
            "progress_current": lowest_spend_amt or 0.0,
            "progress_target": lowest_spend_amt or 0.0,
            "progress_text": f"Record Low: ${(lowest_spend_amt or 0.0):,.2f}",
            "times_earned": frugal_records,
            "is_repeatable": True,
            "subtitle": f"Earned ×{frugal_records} · Record Low Spend: ${(lowest_spend_amt or 0.0):,.2f}" if frugal_records > 0 else "Close a budgeted month to set a baseline",
        },

        # 3. On-Budget Multi-Month Endurance Streaks
        _tier_badge("on_budget_1", "On-Budget Endurance", 1, "Bronze", "🛡️", "On Budget I (1 Mo)", "Finish 1 closed month at or under your total monthly budget limit.", on_budget_streak, 1),
        _tier_badge("on_budget_3", "On-Budget Endurance", 2, "Silver", "🛡️", "On Budget II (3 Mo Streak)", "Stay under your total monthly budget for 3 consecutive closed months.", on_budget_streak, 3),
        _tier_badge("on_budget_6", "On-Budget Endurance", 3, "Gold", "🏰", "On Budget III (6 Mo Streak)", "Stay under your total monthly budget for 6 consecutive closed months.", on_budget_streak, 6),
        _tier_badge("on_budget_12", "On-Budget Endurance", 4, "Diamond", "👑", "Unbreakable Budget IV (12 Mo)", "Stay under your total monthly budget for 12 consecutive closed months.", on_budget_streak, 12),

        # 4. Rollover Category Multi-Month Endurance Streaks
        _tier_badge("rollover_streak_1", "Rollover Endurance", 1, "Bronze", "✨", "Rollover Starter (1 Mo)", "Carry forward positive unused rollover in a category for 1 closed month.", max_rollover_streak, 1),
        _tier_badge("rollover_streak_2", "Rollover Endurance", 2, "Silver", "🌟", "Rollover Keeper (2 Mo Streak)", "Carry positive rollover in the same category for 2 consecutive closed months.", max_rollover_streak, 2),
        _tier_badge("rollover_streak_3", "Rollover Endurance", 3, "Gold", "💫", "Rollover Builder (3 Mo Streak)", "Carry positive rollover in the same category for 3 consecutive closed months.", max_rollover_streak, 3),
        _tier_badge("rollover_streak_6", "Rollover Endurance", 4, "Diamond", "🏦", "Rollover Fortress (6 Mo Streak)", "Carry positive rollover in the same category for 6 consecutive closed months.", max_rollover_streak, 6),
        _tier_badge("rollover_streak_12", "Rollover Endurance", 5, "Master", "🏛️", "Rollover Dynasty (12 Mo Streak)", "Carry positive rollover in the same category for 12 consecutive closed months.", max_rollover_streak, 12),

        # 5. Positive Net Cash Flow Multi-Month Endurance Streaks
        _tier_badge("green_cashflow_1", "Cash Flow Endurance", 1, "Bronze", "💵", "In the Green I (1 Mo)", "End 1 closed month with positive net cash flow (earned more than spent).", green_cashflow_streak, 1),
        _tier_badge("green_cashflow_3", "Cash Flow Endurance", 2, "Silver", "💰", "Green Streak II (3 Mo)", "Maintain positive net cash flow for 3 consecutive closed months.", green_cashflow_streak, 3),
        _tier_badge("green_cashflow_6", "Cash Flow Endurance", 3, "Gold", "🏦", "Green Streak III (6 Mo)", "Maintain positive net cash flow for 6 consecutive closed months.", green_cashflow_streak, 6),
        _tier_badge("green_cashflow_12", "Cash Flow Endurance", 4, "Diamond", "🚀", "Cash Flow Titan IV (12 Mo)", "Maintain positive net cash flow for 12 consecutive closed months.", green_cashflow_streak, 12),

        # 6. No-Spend Freeze Day Streaks
        _tier_badge("no_spend_3", "No-Spend Freeze", 1, "Bronze", "❄️", "Freeze Spark (3 Days)", "Record 3 consecutive $0 no-spend days in a closed month.", effective_no_spend_streak, 3),
        _tier_badge("no_spend_5", "No-Spend Freeze", 2, "Silver", "🧊", "Freeze Master (5 Days)", "Record 5 consecutive $0 no-spend days in a closed month.", effective_no_spend_streak, 5),
        _tier_badge("no_spend_10", "No-Spend Freeze", 3, "Gold", "🌨️", "Deep Freeze (10 Days)", "Record 10 consecutive $0 no-spend days in a closed month.", effective_no_spend_streak, 10),
        _tier_badge("no_spend_15", "No-Spend Freeze", 4, "Diamond", "🏔️", "Absolute Zero (15 Days)", "Record 15 consecutive $0 no-spend days in a closed month.", effective_no_spend_streak, 15),

        # 7. Surplus Stasher Tiers
        _tier_badge("surplus_100", "Surplus Stasher", 1, "Bronze", "🐷", "Surplus Stasher I ($100+)", "Finish a closed month with at least $100 in unspent non-rollover budget surplus.", best_closed_leftover, 100.0, "money"),
        _tier_badge("surplus_500", "Surplus Stasher", 2, "Silver", "🐖", "Surplus Stasher II ($500+)", "Finish a closed month with at least $500 in unspent non-rollover budget surplus.", best_closed_leftover, 500.0, "money"),
        _tier_badge("surplus_1000", "Surplus Stasher", 3, "Gold", "🔐", "Surplus Stasher III ($1,000+)", "Finish a closed month with at least $1,000 in unspent non-rollover budget surplus.", best_closed_leftover, 1000.0, "money"),
        _tier_badge("surplus_2500", "Surplus Stasher", 4, "Diamond", "🏛️", "Vault Filler IV ($2,500+)", "Finish a closed month with at least $2,500 in unspent non-rollover budget surplus.", best_closed_leftover, 2500.0, "money"),

        # 7b. Change under the cushions Tiers (Allocated Savings > Total Recommended Savings Transfer)
        _tier_badge("cushion_change_any", "Change under the cushions", 1, "Bronze", "🛋️", "Change under the cushions I", "Put more into Savings than your Total Recommended Savings Transfer in a closed month.", best_closed_buffer_swept, 1.0, "money", unlocked_override=bool(target_months) and best_closed_buffer_swept > 0),
        _tier_badge("cushion_change_100", "Change under the cushions", 2, "Silver", "🪙", "Change under the cushions II ($100+)", "Put at least $100 more into Savings than your Total Recommended Savings Transfer in a closed month.", best_closed_buffer_swept, 100.0, "money"),
        _tier_badge("cushion_change_500", "Change under the cushions", 3, "Gold", "💰", "Change under the cushions III ($500+)", "Put at least $500 more into Savings than your Total Recommended Savings Transfer in a closed month.", best_closed_buffer_swept, 500.0, "money"),
        _tier_badge("cushion_change_1000", "Change under the cushions", 4, "Diamond", "💎", "Change under the cushions IV ($1,000+)", "Put at least $1,000 more into Savings than your Total Recommended Savings Transfer in a closed month.", best_closed_buffer_swept, 1000.0, "money"),
        _tier_badge("cushion_change_2500", "Change under the cushions", 5, "Master", "🏦", "Change under the cushions V ($2,500+)", "Put at least $2,500 more into Savings than your Total Recommended Savings Transfer in a closed month.", best_closed_buffer_swept, 2500.0, "money"),

        # 8. Income Outperformer Tiers
        _tier_badge("income_beat_5", "Income Outperformer", 1, "Bronze", "📈", "Income Beat I (+5%)", "Earn at least 5% more actual income than your monthly projected income in a closed month.", best_closed_inc_beat_pct, 5.0, "pct"),
        _tier_badge("income_beat_15", "Income Outperformer", 2, "Silver", "🚀", "Income Surge II (+15%)", "Earn at least 15% more actual income than your monthly projected income in a closed month.", best_closed_inc_beat_pct, 15.0, "pct"),
        _tier_badge("income_beat_30", "Income Outperformer", 3, "Gold", "☄️", "Income Windfall III (+30%)", "Earn at least 30% more actual income than your monthly projected income in a closed month.", best_closed_inc_beat_pct, 30.0, "pct"),

        # 9. Spending Slasher Multi-Month Streaks
        _tier_badge("slash_1", "Spending Slasher", 1, "Bronze", "✂️", "Spending Slasher I (1 Mo)", "Reduce total monthly spending compared to the prior closed month.", spend_down_streak, 1),
        _tier_badge("slash_2", "Spending Slasher", 2, "Silver", "🗡️", "Double Slash II (2 Mo Streak)", "Reduce total monthly spending for 2 consecutive closed months.", spend_down_streak, 2),
        _tier_badge("slash_3", "Spending Slasher", 3, "Gold", "⚔️", "Triple Slash III (3 Mo Streak)", "Reduce total monthly spending for 3 consecutive closed months.", spend_down_streak, 3),

        # 10. Receipt Strategist Tiers
        _tier_badge("split_3", "Receipt Strategist", 1, "Bronze", "🧾", "Receipt Splitter I (3 Splits)", "Split 3 multi-category transactions across 2+ budget categories.", total_splits_all_time, 3),
        _tier_badge("split_10", "Receipt Strategist", 2, "Silver", "📋", "Receipt Strategist II (10 Splits)", "Split 10 multi-category transactions across 2+ budget categories.", total_splits_all_time, 10),
        _tier_badge("split_25", "Receipt Strategist", 3, "Gold", "🧮", "Receipt Architect III (25 Splits)", "Split 25 multi-category transactions across 2+ budget categories.", total_splits_all_time, 25),
        _tier_badge("split_50", "Receipt Strategist", 4, "Diamond", "🧠", "Split Grandmaster IV (50 Splits)", "Split 50 multi-category transactions across 2+ budget categories.", total_splits_all_time, 50),

        # 11. Routine Champion Tiers
        _tier_badge("routine_10", "Routine Champion", 1, "Bronze", "✅", "Routine Starter I (10 Tasks)", "Complete 10 shared recurring household tasks.", total_routines_all_time, 10),
        _tier_badge("routine_30", "Routine Champion", 2, "Silver", "🔁", "Routine Specialist II (30 Tasks)", "Complete 30 shared recurring household tasks.", total_routines_all_time, 30),
        _tier_badge("routine_75", "Routine Champion", 3, "Gold", "🏅", "Routine Master III (75 Tasks)", "Complete 75 shared recurring household tasks.", total_routines_all_time, 75),
        _tier_badge("routine_150", "Routine Champion", 4, "Diamond", "👑", "Routine Legend IV (150 Tasks)", "Complete 150 shared recurring household tasks.", total_routines_all_time, 150),

        # 12. Surprise Giver Tiers
        _tier_badge("gift_1", "Surprise Giver", 1, "Bronze", "🎁", "Secret Giver I (1 Gift)", "Mark 1 partner surprise gift using the Gift Surprises add-on.", total_gifts_all_time, 1),
        _tier_badge("gift_5", "Surprise Giver", 2, "Silver", "💝", "Thoughtful Partner II (5 Gifts)", "Mark 5 partner surprise gifts using the Gift Surprises add-on.", total_gifts_all_time, 5),
        _tier_badge("gift_15", "Surprise Giver", 3, "Gold", "🎉", "Master of Surprises III (15 Gifts)", "Mark 15 partner surprise gifts using the Gift Surprises add-on.", total_gifts_all_time, 15),

        # 13. Month Closer Endurance Tiers
        _tier_badge("closed_1", "Month Closer", 1, "Bronze", "🏁", "First Wrap I (1 Month Closed)", "Officially review and close 1 monthly budget period.", closed_months_count, 1),
        _tier_badge("closed_3", "Month Closer", 2, "Silver", "📅", "Quarter Closer II (3 Months Closed)", "Officially review and close 3 monthly budget periods.", closed_months_count, 3),
        _tier_badge("closed_6", "Month Closer", 3, "Gold", "📚", "Half-Year Historian III (6 Months)", "Officially review and close 6 monthly budget periods.", closed_months_count, 6),
        _tier_badge("closed_12", "Month Closer", 4, "Diamond", "🏛️", "Annual Archivist IV (12 Months)", "Officially review and close 12 monthly budget periods.", closed_months_count, 12),

        # 14. Clean Sheet Streak (Positive Streak for NOT getting any Wall of Shame badges)
        _tier_badge("clean_sheet_1", "Clean Sheet Streak", 1, "Bronze", "😇", "Clean Sheet I (1 Mo)", "Finish 1 closed month with zero Wall of Shame triggers.", clean_sheet_streak, 1),
        _tier_badge("clean_sheet_3", "Clean Sheet Streak", 2, "Silver", "🕊️", "Clean Sheet II (3 Mo Streak)", "Finish 3 consecutive closed months with zero Wall of Shame triggers.", clean_sheet_streak, 3),
        _tier_badge("clean_sheet_6", "Clean Sheet Streak", 3, "Gold", "👼", "Untouchable III (6 Mo Streak)", "Finish 6 consecutive closed months with zero Wall of Shame triggers.", clean_sheet_streak, 6),
        _tier_badge("clean_sheet_12", "Clean Sheet Streak", 4, "Diamond", "🌟", "Flawless Year IV (12 Mo Streak)", "Finish 12 consecutive closed months with zero Wall of Shame triggers.", clean_sheet_streak, 12),

        # 15. Wall of Shame — Recurring Negative Badges
        {
            "id": "shame_category_blowout",
            "family": "Wall of Shame",
            "tier": 0,
            "tier_label": "Recurring Shame",
            "emoji": "🚨",
            "icon": "alert-triangle",
            "title": "Category Blowout!",
            "criteria": "Triggered each closed month where at least one expense category exceeded its monthly limit.",
            "unlocked": cat_blowout_count > 0,
            "pending_unlock": False,
            "is_shame": True,
            "progress_current": cat_blowout_count,
            "progress_target": max(1, cat_blowout_count),
            "progress_text": f"Triggered ×{cat_blowout_count}",
            "times_earned": cat_blowout_count,
            "is_repeatable": True,
            "subtitle": f"Triggered ×{cat_blowout_count} · Exceeded a category limit" if cat_blowout_count > 0 else "Stay within every category limit to avoid this!",
        },
        {
            "id": "shame_negative_cashflow",
            "family": "Wall of Shame",
            "tier": 0,
            "tier_label": "Recurring Shame",
            "emoji": "💸",
            "icon": "alert-triangle",
            "title": "In the Red!",
            "criteria": "Triggered each closed month where total spending exceeded earned income.",
            "unlocked": neg_cashflow_count > 0,
            "pending_unlock": False,
            "is_shame": True,
            "progress_current": neg_cashflow_count,
            "progress_target": max(1, neg_cashflow_count),
            "progress_text": f"Triggered ×{neg_cashflow_count}",
            "times_earned": neg_cashflow_count,
            "is_repeatable": True,
            "subtitle": f"Triggered ×{neg_cashflow_count} · Net cash flow was negative" if neg_cashflow_count > 0 else "Keep net cash flow positive to avoid this!",
        },
        {
            "id": "shame_rollover_burnout",
            "family": "Wall of Shame",
            "tier": 0,
            "tier_label": "Recurring Shame",
            "emoji": "🔥",
            "icon": "alert-triangle",
            "title": "Rollover Burnout!",
            "criteria": "Triggered each closed month where a rollover category goes over and finishes in negative rollover debt.",
            "unlocked": rollover_burnout_count > 0,
            "pending_unlock": False,
            "is_shame": True,
            "progress_current": rollover_burnout_count,
            "progress_target": max(1, rollover_burnout_count),
            "progress_text": f"Triggered ×{rollover_burnout_count}",
            "times_earned": rollover_burnout_count,
            "is_repeatable": True,
            "subtitle": f"Triggered ×{rollover_burnout_count} · Finished in negative rollover debt" if rollover_burnout_count > 0 else "Stay within your rollover balance to avoid this!",
        },
        {
            "id": "shame_impulse_spike",
            "family": "Wall of Shame",
            "tier": 0,
            "tier_label": "Recurring Shame",
            "emoji": "⚡",
            "icon": "alert-triangle",
            "title": "Impulse Spike!",
            "criteria": "Triggered each closed month with a single shopping day exceeding 25% of your expense budget.",
            "unlocked": impulse_spike_count > 0,
            "pending_unlock": False,
            "is_shame": True,
            "progress_current": impulse_spike_count,
            "progress_target": max(1, impulse_spike_count),
            "progress_text": f"Triggered ×{impulse_spike_count}",
            "times_earned": impulse_spike_count,
            "is_repeatable": True,
            "subtitle": f"Triggered ×{impulse_spike_count} · Single-day shopping spike >25%" if impulse_spike_count > 0 else "Keep daily shopping spikes under 25% of budget!",
        },

        # 16. Wall of Shame — Progressive Negative Streaks
        _shame_tier_badge("shame_over_budget_1", 1, "Slip", "😬", "Budget Slip I (1 Mo)", "Go over your total monthly expense budget in 1 closed month.", over_budget_streak, 1),
        _shame_tier_badge("shame_over_budget_2", 2, "Meltdown", "🚨", "Budget Meltdown II (2 Mo)", "Go over your total monthly expense budget for 2 consecutive closed months.", over_budget_streak, 2),
        _shame_tier_badge("shame_over_budget_3", 3, "Apocalypse", "💀", "Budget Apocalypse III (3 Mo)", "Go over your total monthly expense budget for 3 consecutive closed months.", over_budget_streak, 3),
        _shame_tier_badge("shame_rollover_drought_1", 1, "Dry", "🏜️", "Dry Wallet I (1 Mo)", "Go over in a rollover category (negative rollover debt) for 1 closed month.", rollover_drought_streak, 1),
        _shame_tier_badge("shame_rollover_drought_2", 2, "Drought", "🔥", "Rollover Drought II (2 Mo)", "Go over in a rollover category (negative rollover debt) for 2 consecutive closed months.", rollover_drought_streak, 2),
        _shame_tier_badge("shame_rollover_drought_3", 3, "Empty Vault", "🌋", "Empty Vault III (3 Mo)", "Go over in a rollover category (negative rollover debt) for 3 consecutive closed months.", rollover_drought_streak, 3),
    ]


def _build_household_badge_showroom(
    db,
    ym: str,
    month_label: str,
    this_leftover: dict,
    this_income: float,
    this_spent: float,
    total_budget: float,
    net_cashflow: float,
    total_leftover: float,
    savings_rate_pct: float,
    mom_direction: str,
    mom_spend_pct_val: float,
    mom_spend_trend: str | None,
    longest_no_spend_streak: int,
    partner_rollovers: list[dict],
) -> dict:
    """
    Builds a 50-badge multi-tier, endurance-streak, and repeatable record-breaker Badge Showroom.
    Badges ONLY unlock from officially closed months (`closed_months`).
    When previewing an unclosed month, badges that would unlock on close are flagged with `pending_unlock: True`.
    """
    closed_yms = {
        (r["budget_month"] or "").strip()[:7]
        for r in db.execute("SELECT budget_month FROM closed_months WHERE budget_month <= ?", (ym,)).fetchall()
        if r["budget_month"]
    }
    is_target_month_closed = ym in closed_yms
    badges = _evaluate_badges_for_months(db, closed_yms, ym, this_leftover, longest_no_spend_streak)

    prior_closed_yms = {m for m in closed_yms if m < ym}
    prior_badges = _evaluate_badges_for_months(db, prior_closed_yms, "", {}, 0)
    prior_map = {pb["id"]: pb for pb in prior_badges}
    for b in badges:
        pr = prior_map.get(b["id"])
        earned_in_ym = bool(
            is_target_month_closed
            and pr is not None
            and (
                (not pr["unlocked"] and b["unlocked"])
                or (b["is_repeatable"] and b["times_earned"] > pr["times_earned"])
            )
        )
        b["unlocked_this_month"] = earned_in_ym

    if not is_target_month_closed:
        preview_badges = _evaluate_badges_for_months(
            db, closed_yms | {ym}, ym, this_leftover, longest_no_spend_streak, is_preview_mode=True
        )
        preview_map = {pb["id"]: pb for pb in preview_badges}
        for b in badges:
            pb = preview_map.get(b["id"])
            if not pb:
                continue
            would_earn = (not b["unlocked"] and pb["unlocked"]) or (
                b["is_repeatable"] and pb["times_earned"] > b["times_earned"]
            )
            b["pending_unlock"] = bool(would_earn)
            if not b["unlocked"]:
                b["progress_current"] = pb["progress_current"]
                b["progress_text"] = pb["progress_text"]
                b["subtitle"] = (
                    f"Ready to unlock when you close {month_label}! ({pb['progress_text']})"
                    if would_earn
                    else f"Progress: {pb['progress_text']} — {b['criteria']}"
                )

    milestones = [b for b in badges if b["unlocked"] and not b.get("is_shame")]
    shame_badges = [b for b in badges if b["unlocked"] and b.get("is_shame")]
    month_unlocked_badges = [b for b in badges if b.get("unlocked_this_month")]
    month_pending_badges = [b for b in badges if b.get("pending_unlock")]
    return {
        "milestones": milestones,
        "shame_badges": shame_badges,
        "month_unlocked_badges": month_unlocked_badges,
        "month_pending_badges": month_pending_badges,
        "badge_showroom": badges,
    }


def _build_algorithmic_month_recap(db, ym: str) -> dict:
    """
    Generates a fun, algorithmic '{Month - 'XX) Recap' modeled after popular recaps
    (Spotify Wrapped, YouTube Rewind, Google Photos Year in Review).
    Features algorithmic persona, key financial stats, MoM & YoY trends (e.g.
    'Spending down 10% from last month!' or 'Spending up 30% from last November!'),
    top categories, top frequented merchant, biggest single purchase, budget MVPs,
    partner rollovers, and a structured slide deck.
    """
    try:
        y, m = int(ym[:4]), int(ym[5:7])
        month_obj = date(y, m, 1)
        month_name = month_obj.strftime("%B")
        year_short = month_obj.strftime("%y")
        month_label = f"{month_name} '{year_short}"
    except Exception:
        month_name = "Month"
        year_short = "26"
        month_label = ym

    recap_title = f"{month_label} Recap"

    # 1. This Month Core Financials
    this_leftover = _compute_month_leftover_data(db, ym)
    this_income = this_leftover["total_income"]
    this_spent = this_leftover["total_spend"]
    net_cashflow = this_leftover["net_cashflow"]
    total_leftover = this_leftover["total_leftover"]
    allocated_to_savings = this_leftover["allocated_to_savings"]
    buffer_money = this_leftover["buffer_money"]
    savings_rate_pct = this_leftover["allocated_savings_rate_pct"]
    surplus_rate_pct = this_leftover["surplus_rate_pct"]

    month_budgets = _ensure_monthly_budgets_for_month(db, ym)
    cat_type_map_init = _get_category_type_map(db)
    total_budget = round(sum(float(b["monthly_limit"]) for b in month_budgets), 2)
    expense_budget = round(
        sum(
            float(b["monthly_limit"])
            for b in month_budgets
            if _resolve_category_type(b["category"], cat_type_map_init) != "savings"
        ),
        2,
    )
    budget_utilization_pct = (
        round((this_spent / expense_budget) * 100, 1)
        if expense_budget > 0
        else (round((this_spent / total_budget) * 100, 1) if total_budget > 0 else 0.0)
    )

    # 2. Previous Month Comparison (MoM Trend)
    prev_ym = _shift_year_month(ym, -1)
    prev_leftover = _compute_month_leftover_data(db, prev_ym)
    prev_spent = prev_leftover["total_spend"]
    prev_income = prev_leftover["total_income"]

    mom_spend_trend = None
    mom_direction = "flat"
    mom_spend_pct_val = 0.0
    if prev_spent > 0:
        spend_diff = round(this_spent - prev_spent, 2)
        pct = round((abs(spend_diff) / prev_spent) * 100)
        mom_spend_pct_val = pct
        pct_str = f"{pct:.0f}%"
        if spend_diff < 0:
            mom_spend_trend = f"Spending down {pct_str} from last month!"
            mom_direction = "down"
        elif spend_diff > 0:
            mom_spend_trend = f"Spending up {pct_str} from last month!"
            mom_direction = "up"
        else:
            mom_spend_trend = "Spending identical to last month!"
            mom_direction = "flat"

    mom_income_trend = None
    if prev_income > 0:
        inc_diff = round(this_income - prev_income, 2)
        inc_pct = round((abs(inc_diff) / prev_income) * 100)
        inc_pct_str = f"{inc_pct:.0f}%"
        if inc_diff > 0:
            mom_income_trend = f"Income up {inc_pct_str} compared to last month!"
        elif inc_diff < 0:
            mom_income_trend = f"Income down {inc_pct_str} from last month."

    # 3. Same Month Previous Year Comparison (YoY Trend)
    year_ago_ym = _shift_year_month(ym, -12)
    year_ago_leftover = _compute_month_leftover_data(db, year_ago_ym)
    year_ago_spent = year_ago_leftover["total_spend"]

    yoy_spend_trend = None
    if year_ago_spent > 0:
        yoy_diff = round(this_spent - year_ago_spent, 2)
        yoy_pct = round((abs(yoy_diff) / year_ago_spent) * 100)
        yoy_pct_str = f"{yoy_pct:.0f}%"
        if yoy_diff < 0:
            yoy_spend_trend = f"Spending down {yoy_pct_str} from last {month_name}!"
        elif yoy_diff > 0:
            yoy_spend_trend = f"Spending up {yoy_pct_str} from last {month_name}!"
        else:
            yoy_spend_trend = f"Spending identical to last {month_name}!"

    # 4. Top Spending Categories (exclude savings categories)
    spend_by_cat = {}
    for cat_item in this_leftover["leftover_categories"] + this_leftover["rollover_categories"]:
        c_name = cat_item["category"]
        if _is_savings_category_name(c_name):
            continue
        spend_by_cat[c_name] = {
            "category": c_name,
            "spent": cat_item["spent"],
            "monthly_limit": cat_item["monthly_limit"],
            "color": cat_item.get("color", "#6366f1"),
        }

    sorted_cats = sorted(
        [c for c in spend_by_cat.values() if c["spent"] > 0] or list(spend_by_cat.values()),
        key=lambda x: x["spent"],
        reverse=True,
    )
    top_categories = []
    for idx, c in enumerate(sorted_cats[:5]):
        cat_pct = round((c["spent"] / this_spent) * 100, 1) if this_spent > 0 else 0.0
        top_categories.append({
            "rank": idx + 1,
            "category": c["category"],
            "spent": c["spent"],
            "monthly_limit": c["monthly_limit"],
            "pct": cat_pct,
            "color": c["color"],
        })

    # 5. Transactions Highlights (Most Frequent Merchant & Biggest Purchase)
    # Exclude fixed bills (rent/utilities), recurring subscriptions, and savings transfers from shopping highlights,
    # peak spending day, favorite shopping day, and no-spend day streaks!
    cat_type_map = _get_category_type_map(db)
    month_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT * FROM transactions
            WHERE COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) = ?
            ORDER BY date DESC, id DESC
            """,
            (ym,),
        ).fetchall()
    ]
    budget_txs = [
        t for t in month_txs
        if not is_tx_savings_spend(t)
        and not is_tx_cc_payment(t)
        and _resolve_category_type(t.get("category") or "", cat_type_map) != "savings"
    ]
    shopping_txs = [
        t for t in budget_txs
        if not _is_non_shopping_recap_category(t.get("category") or "", cat_type_map)
    ]
    recap_shopping_txs = shopping_txs if shopping_txs else budget_txs

    merchant_counts = {}
    merchant_totals = {}
    purchase_candidates = []

    for tx in recap_shopping_txs:
        raw_name = (tx.get("merchant_name") or tx.get("name") or "Store").strip()
        clean_name = raw_name.split("#")[0].strip() or raw_name
        merchant_counts[clean_name] = merchant_counts.get(clean_name, 0) + 1
        merchant_totals[clean_name] = merchant_totals.get(clean_name, 0.0) + float(tx["amount"])

        amt = float(tx["amount"])
        purchase_candidates.append({
            "id": tx.get("id") or 0,
            "name": clean_name,
            "amount": round(amt, 2),
            "date": tx["date"],
            "category": tx.get("category") or "General",
            "notes": (tx.get("notes") or "").strip(),
        })

    sorted_purchases = sorted(
        purchase_candidates,
        key=lambda p: (p["amount"], p["date"] or "", p["id"]),
        reverse=True,
    )
    biggest_purchase = sorted_purchases[0] if sorted_purchases else None
    biggest_purchase_runner_ups = [
        {**p, "rank": idx + 2}
        for idx, p in enumerate(sorted_purchases[1:3])
    ]

    top_merchant = None
    merchant_runner_ups = []
    if merchant_counts:
        sorted_merchants = sorted(
            merchant_counts.keys(),
            key=lambda k: (merchant_counts[k], merchant_totals[k]),
            reverse=True,
        )
        top_m_name = sorted_merchants[0]
        top_merchant = {
            "name": top_m_name,
            "count": merchant_counts[top_m_name],
            "total_spent": round(merchant_totals[top_m_name], 2),
        }
        merchant_runner_ups = [
            {
                "rank": idx + 2,
                "name": m_name,
                "count": merchant_counts[m_name],
                "total_spent": round(merchant_totals[m_name], 2),
            }
            for idx, m_name in enumerate(sorted_merchants[1:3])
        ]

    # 5b. Daily & Cumulative Spending Timeline (by purchase date, excluding rent/fixed bills/subscriptions for peak & no-spend days)
    try:
        days_in_month = calendar.monthrange(int(ym[:4]), int(ym[5:7]))[1]
    except Exception:
        days_in_month = 30
    daily_totals = {}
    daily_counts = {}
    for tx in recap_shopping_txs:
        raw_date = (tx.get("date") or "")[:10]
        if raw_date.startswith(ym) and len(raw_date) >= 10:
            try:
                day_num = max(1, min(days_in_month, int(raw_date[8:10])))
            except ValueError:
                day_num = 1
        elif raw_date and raw_date < f"{ym}-01":
            day_num = 1
        else:
            day_num = days_in_month
        daily_totals[day_num] = daily_totals.get(day_num, 0.0) + float(tx.get("amount") or 0.0)
        daily_counts[day_num] = daily_counts.get(day_num, 0) + 1

    daily_spending = []
    running_cum = 0.0
    for d_num in range(1, days_in_month + 1):
        d_spent = round(daily_totals.get(d_num, 0.0), 2)
        running_cum = round(running_cum + d_spent, 2)
        daily_spending.append({
            "day": d_num,
            "date": f"{ym}-{d_num:02d}",
            "daily_spent": d_spent,
            "cumulative_spent": running_cum,
            "tx_count": daily_counts.get(d_num, 0),
        })
    peak_spending_day = max(
        (d for d in daily_spending if d["daily_spent"] > 0),
        key=lambda d: d["daily_spent"],
        default=None,
    )

    # 6. Budget MVP Category (Non-rollover, non-savings category with highest dollar surplus) & Runner-Ups
    budget_mvp = None
    budget_mvp_runner_ups = []
    eligible_mvps = sorted(
        [
            c for c in this_leftover["leftover_categories"]
            if c["leftover"] > 0 and c["monthly_limit"] > 0 and not _is_savings_category_name(c["category"])
        ],
        key=lambda c: (c["leftover"], c["monthly_limit"]),
        reverse=True,
    )
    if eligible_mvps:
        best_mvp = eligible_mvps[0]
        util_pct = round((best_mvp["spent"] / best_mvp["monthly_limit"]) * 100, 1)
        budget_mvp = {
            "category": best_mvp["category"],
            "saved": best_mvp["leftover"],
            "monthly_limit": best_mvp["monthly_limit"],
            "spent": best_mvp["spent"],
            "utilization_pct": util_pct,
            "comment": f"{best_mvp['category']} came in ${best_mvp['leftover']:.2f} under limit ({util_pct:.0f}% utilized)!",
        }
        budget_mvp_runner_ups = [
            {
                "rank": idx + 2,
                "category": r_mvp["category"],
                "saved": r_mvp["leftover"],
                "monthly_limit": r_mvp["monthly_limit"],
                "spent": r_mvp["spent"],
                "utilization_pct": round((r_mvp["spent"] / r_mvp["monthly_limit"]) * 100, 1),
            }
            for idx, r_mvp in enumerate(eligible_mvps[1:3])
        ]

    # 7. Partner Spending Money & Cumulative Rollovers (including any remaining rollover from previous months)
    ro_all_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS budget_month
            FROM transactions t
            WHERE COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) <= ?
            """,
            (ym,),
        ).fetchall()
    ]
    ro_splits_map = {}
    for sr in db.execute("SELECT * FROM transaction_splits").fetchall():
        ro_splits_map.setdefault(sr["transaction_id"], []).append(dict(sr))
    for tx_item in ro_all_txs:
        tx_item["is_savings_spend"] = is_tx_savings_spend(tx_item)
        tx_item["is_cc_payment"] = is_tx_cc_payment(tx_item)
        tx_item["splits"] = ro_splits_map.get(tx_item["id"], [])

    ro_all_incomes = [
        dict(r)
        for r in db.execute(
            """
            SELECT i.*,
                   COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) AS budget_month
            FROM income_entries i
            WHERE COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) <= ?
            """,
            (ym,),
        ).fetchall()
    ]
    cum_ro_data = _compute_rollover_data(db, ym, ro_all_txs, ro_all_incomes)
    cum_ro_by_cat = cum_ro_data["by_category"]
    cum_ro_by_cat_lower = {k.lower(): v for k, v in cum_ro_by_cat.items()}

    total_prior_rollover_remaining = 0.0
    total_cumulative_rollover = 0.0
    for c_key, ro_entry in cum_ro_by_cat.items():
        if not ro_entry.get("allow_rollover") or _resolve_category_type(c_key, cat_type_map) == "savings":
            continue
        r_in_val = float(ro_entry.get("rollover_in") or 0.0)
        spent_from_ro_val = float(ro_entry.get("spent_from_rollover") or 0.0)
        r_out_val = float(ro_entry.get("rollover_out") or 0.0)
        prior_rem = round(max(0.0, r_in_val - spent_from_ro_val), 2)
        if prior_rem > 0 and r_out_val > 0:
            total_prior_rollover_remaining = round(total_prior_rollover_remaining + min(prior_rem, r_out_val), 2)
        if r_out_val > 0:
            total_cumulative_rollover = round(total_cumulative_rollover + r_out_val, 2)

    rollover_summary = {
        "has_prior_rollover": bool(total_prior_rollover_remaining > 0),
        "total_prior_rollover_remaining": total_prior_rollover_remaining,
        "total_cumulative_rollover": total_cumulative_rollover,
    }

    partners = db.execute("SELECT id, name, avatar_color FROM partners ORDER BY id").fetchall()
    partner_rollovers = []
    for p in partners:
        sm_cat = resolve_partner_spending_money_category(db, p["name"])
        matched_ro = next((r for r in this_leftover["rollover_categories"] if r["category"].lower() == sm_cat.lower()), None)
        cum_entry = cum_ro_by_cat_lower.get(sm_cat.lower())
        r_in_p = round(float(cum_entry.get("rollover_in") or 0.0), 2) if cum_entry else 0.0
        spent_ro_p = round(float(cum_entry.get("spent_from_rollover") or 0.0), 2) if cum_entry else 0.0
        cum_out_p = round(float(cum_entry.get("rollover_out") or 0.0), 2) if cum_entry else (matched_ro["rollover_out"] if matched_ro else 0.0)
        prior_rem_p = round(max(0.0, min(r_in_p - spent_ro_p, max(0.0, cum_out_p))), 2) if r_in_p > 0 else 0.0
        if matched_ro:
            partner_rollovers.append({
                "partner_name": p["name"],
                "category": sm_cat,
                "avatar_color": p["avatar_color"],
                "monthly_limit": matched_ro["monthly_limit"],
                "spent": matched_ro["spent"],
                "rollover_out": matched_ro["rollover_out"],
                "rollover_in": r_in_p,
                "prior_rollover_remaining": prior_rem_p,
                "cumulative_rollover_out": cum_out_p,
            })
        else:
            partner_rollovers.append({
                "partner_name": p["name"],
                "category": sm_cat,
                "avatar_color": p["avatar_color"],
                "monthly_limit": 0.0,
                "spent": 0.0,
                "rollover_out": 0.0,
                "rollover_in": r_in_p,
                "prior_rollover_remaining": prior_rem_p,
                "cumulative_rollover_out": cum_out_p,
            })

    # 8. Algorithmic Persona / Household Vibe
    top_cat_name = top_categories[0]["category"] if top_categories else ""
    top_cat_spent = top_categories[0]["spent"] if top_categories else 0.0

    if savings_rate_pct >= 30.0:
        persona = {
            "title": "The Super Savers 🚀",
            "badge": f"{savings_rate_pct:.0f}% Savings Rate",
            "tagline": "Building wealth like clockwork.",
            "description": f"You allocated {savings_rate_pct:.0f}% of your household income (${allocated_to_savings:,.2f}) into Savings this month. Future you is cheering!",
            "theme_gradient": "linear-gradient(135deg, #059669 0%, #10b981 50%, #06b6d4 100%)",
        }
    elif (expense_budget or total_budget) > 0 and this_spent <= ((expense_budget or total_budget) * 0.85):
        persona = {
            "title": "The Budget Champions 🏆",
            "badge": "15%+ Under Budget",
            "tagline": "Unbeatable discipline & precision.",
            "description": "Zero sweat, pure precision. Every category stayed safely beneath your monthly ceiling.",
            "theme_gradient": "linear-gradient(135deg, #4f46e5 0%, #6366f1 50%, #8b5cf6 100%)",
        }
    elif top_cat_name and any(k in top_cat_name.lower() for k in ["grocer", "din", "food", "eat", "restaurant"]) and (top_cat_spent / this_spent >= 0.35 if this_spent > 0 else False):
        persona = {
            "title": "The Foodie Household 🍕",
            "badge": "Culinary Connoisseurs",
            "tagline": "Living the good life, one meal at a time.",
            "description": "Delicious dining and great grocery hauls took center stage. High memory dividends!",
            "theme_gradient": "linear-gradient(135deg, #ea580c 0%, #f97316 50%, #fbbf24 100%)",
        }
    elif mom_direction == "down" and mom_spend_pct_val >= 10:
        persona = {
            "title": "The Comeback Ninjas 🥷",
            "badge": f"Spending Slashed by {mom_spend_pct_val:.0f}%",
            "tagline": "Reeling in expenses with style.",
            "description": f"You trimmed household spending by {mom_spend_pct_val:.0f}% compared to last month. Way to tighten up!",
            "theme_gradient": "linear-gradient(135deg, #0284c7 0%, #06b6d4 50%, #14b8a6 100%)",
        }
    elif net_cashflow > 0:
        steady_desc = (
            f"Allocated ${allocated_to_savings:,.2f} to Savings while keeping ${buffer_money:,.2f} in checking as Buffer Money."
            if allocated_to_savings > 0 and buffer_money > 0
            else (
                f"Positive cash flow with ${buffer_money:,.2f} kept as Buffer Money (unallocated checking surplus)."
                if buffer_money > 0
                else "Positive cash flow and dependable progress. Another solid month in the household vault."
            )
        )
        persona = {
            "title": "The Steady Builders 🧱",
            "badge": "In the Green",
            "tagline": "Consistent, positive, and dependable.",
            "description": steady_desc,
            "theme_gradient": "linear-gradient(135deg, #0d9488 0%, #10b981 50%, #34d399 100%)",
        }
    else:
        persona = {
            "title": "The Action Takers ⚡",
            "badge": "Full Throttle",
            "tagline": "An energetic, eventful month.",
            "description": "A bustling month of living life to the fullest. Time to reset and take on next month!",
            "theme_gradient": "linear-gradient(135deg, #d97706 0%, #f59e0b 50%, #ec4899 100%)",
        }

    # 9. Fun Facts & Deep-Dive Insights (Pace, Swings, Wealth/Goals, Household Activity)
    weekday_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    dow_spent = {name: 0.0 for name in weekday_names}
    dow_counts = {name: 0 for name in weekday_names}
    weekday_spent = 0.0
    weekend_spent = 0.0
    weekday_tx_count = 0
    weekend_tx_count = 0
    for tx in recap_shopping_txs:
        amt = float(tx.get("amount") or 0.0)
        raw_d = (tx.get("date") or "")[:10]
        try:
            dt_obj = date.fromisoformat(raw_d)
            w_idx = dt_obj.weekday()
        except Exception:
            w_idx = 0
        w_name = weekday_names[w_idx]
        dow_spent[w_name] = round(dow_spent[w_name] + amt, 2)
        dow_counts[w_name] += 1
        if w_idx >= 5:
            weekend_spent = round(weekend_spent + amt, 2)
            weekend_tx_count += 1
        else:
            weekday_spent = round(weekday_spent + amt, 2)
            weekday_tx_count += 1

    fav_dow_name = max(weekday_names, key=lambda k: (dow_spent[k], dow_counts[k])) if budget_txs else "Saturday"
    favorite_day_of_week = {
        "day_name": fav_dow_name,
        "spent": round(dow_spent.get(fav_dow_name, 0.0), 2),
        "tx_count": dow_counts.get(fav_dow_name, 0),
    }

    today_streak_cutoff = date.today().isoformat()
    elapsed_daily_spending = [d for d in daily_spending if d["date"] <= today_streak_cutoff]
    no_spend_days_count = sum(1 for d in elapsed_daily_spending if d["daily_spent"] <= 0)
    longest_no_spend_streak = 0
    cur_streak = 0
    for d in elapsed_daily_spending:
        if d["daily_spent"] <= 0:
            cur_streak += 1
            if cur_streak > longest_no_spend_streak:
                longest_no_spend_streak = cur_streak
        else:
            cur_streak = 0

    first_half_spent = round(sum(d["daily_spent"] for d in daily_spending if d["day"] <= 15), 2)
    second_half_spent = round(sum(d["daily_spent"] for d in daily_spending if d["day"] > 15), 2)
    total_daily_sum = first_half_spent + second_half_spent
    first_half_pct = round((first_half_spent / total_daily_sum) * 100, 1) if total_daily_sum > 0 else 50.0
    second_half_pct = round(100.0 - first_half_pct, 1) if total_daily_sum > 0 else 50.0
    if first_half_pct >= 60.0:
        pacing_label = "Front-Loaded Month (Days 1–15)"
    elif second_half_pct >= 60.0:
        pacing_label = "Back-Loaded Month (Days 16+)"
    else:
        pacing_label = "Evenly Paced Month"

    # MoM Category Swings (exclude savings categories)
    prev_cat_map = {
        c["category"]: c["spent"]
        for c in (prev_leftover["leftover_categories"] + prev_leftover["rollover_categories"])
        if not _is_savings_category_name(c["category"])
    }
    this_cat_map = {
        c["category"]: c["spent"]
        for c in (this_leftover["leftover_categories"] + this_leftover["rollover_categories"])
        if not _is_savings_category_name(c["category"])
    }
    all_swing_cats = set(prev_cat_map.keys()) | set(this_cat_map.keys())
    cat_deltas = []
    for c_name in all_swing_cats:
        p_val = float(prev_cat_map.get(c_name, 0.0))
        t_val = float(this_cat_map.get(c_name, 0.0))
        if p_val > 0 or t_val > 0:
            cat_deltas.append({
                "category": c_name,
                "prev_spent": round(p_val, 2),
                "this_spent": round(t_val, 2),
                "delta": round(t_val - p_val, 2),
            })
    biggest_category_drop = min((d for d in cat_deltas if d["delta"] < 0), key=lambda d: d["delta"], default=None)
    biggest_category_jump = max((d for d in cat_deltas if d["delta"] > 0), key=lambda d: d["delta"], default=None)

    essential_keywords = ("housing", "utilit", "rent", "mortgage", "bill", "insur", "health", "medical", "subscr", "internet", "phone", "grocer")
    essential_spent = 0.0
    discretionary_spent = 0.0
    for tx in budget_txs:
        c_low = (tx.get("category") or "").lower()
        if any(k in c_low for k in essential_keywords):
            essential_spent = round(essential_spent + float(tx.get("amount") or 0.0), 2)
        else:
            discretionary_spent = round(discretionary_spent + float(tx.get("amount") or 0.0), 2)

    month_incomes_rows = db.execute(
        """
        SELECT income_type, amount FROM income_entries
        WHERE COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) = ?
        """,
        (ym,),
    ).fetchall()
    returns_count = sum(1 for r in month_incomes_rows if is_return_refund((r["income_type"] or "").lower()))
    returns_total = round(
        sum(float(r["amount"] or 0.0) for r in month_incomes_rows if is_return_refund((r["income_type"] or "").lower())),
        2,
    )
    split_tx_count = sum(1 for t in budget_txs if bool(t.get("is_split")))
    savings_spends_month = round(sum(float(t.get("amount") or 0.0) for t in month_txs if is_tx_savings_spend(t)), 2)
    savings_transfers_month = round(
        sum(
            float(r["amount"] or 0.0)
            for r in month_incomes_rows
            if (r["income_type"] or "").strip().lower() in ("transfer", "account_transfer", "savings_transfer", "transfer_to_savings")
        ),
        2,
    )

    all_accs = [dict(r) for r in db.execute("SELECT * FROM accounts").fetchall()]
    total_sav_brok_balance = round(
        sum(
            float(a.get("balance_current") or 0.0)
            for a in all_accs
            if classify_savings_account(a)["is_savings_or_brokerage"]
        ),
        2,
    )

    try:
        fp_rows = db.execute("SELECT target_amount, current_saved FROM future_purchases WHERE status != 'completed'").fetchall()
        fp_count = len(fp_rows)
        fp_saved = round(sum(float(r["current_saved"] or 0.0) for r in fp_rows), 2)
        fp_target = round(sum(float(r["target_amount"] or 0.0) for r in fp_rows), 2)
        fp_pct = round((fp_saved / fp_target) * 100, 1) if fp_target > 0 else 0.0
    except Exception:
        fp_count, fp_saved, fp_target, fp_pct = 0, 0.0, 0.0, 0.0

    try:
        pr_rows = db.execute("SELECT amount FROM purchase_requests WHERE status IN ('approved', 'timeline')").fetchall()
        pr_approved_count = len(pr_rows)
        pr_approved_total = round(sum(float(r["amount"] or 0.0) for r in pr_rows), 2)
    except Exception:
        pr_approved_count, pr_approved_total = 0, 0.0

    today_iso_str = date.today().isoformat()
    gifts_revealed_txs = [
        t for t in month_txs
        if bool(t.get("is_gift"))
        and (t.get("gift_reveal_date") or "")[:7] == ym
        and (t.get("gift_reveal_date") or "")[:10] <= today_iso_str
    ]
    gifts_revealed_count = len(gifts_revealed_txs)
    gifts_revealed_total = round(sum(float(t.get("amount") or 0.0) for t in gifts_revealed_txs), 2)
    any_gift_marked = bool(db.execute("SELECT 1 FROM transactions WHERE is_gift = 1 LIMIT 1").fetchone())

    try:
        rt_completed = db.execute(
            "SELECT COUNT(*) AS cnt FROM recurring_task_completions WHERE substr(occurrence_date, 1, 7) = ? AND completed = 1",
            (ym,),
        ).fetchone()["cnt"]
    except Exception:
        rt_completed = 0

    try:
        groc_checked = db.execute("SELECT COUNT(*) AS cnt FROM grocery_items WHERE checked = 1").fetchone()["cnt"]
    except Exception:
        groc_checked = 0

    try:
        jewel_trader_completed = db.execute("SELECT COUNT(*) AS cnt FROM jewel_trader_games WHERE status = 'completed'").fetchone()["cnt"]
    except Exception:
        jewel_trader_completed = 0

    is_month_closed_flag = bool(
        db.execute("SELECT 1 FROM closed_months WHERE budget_month = ? LIMIT 1", (ym,)).fetchone()
    )

    fun_facts = {
        "weekday_spent": weekday_spent,
        "weekend_spent": weekend_spent,
        "weekday_tx_count": weekday_tx_count,
        "weekend_tx_count": weekend_tx_count,
        "favorite_day_of_week": favorite_day_of_week,
        "no_spend_days_count": no_spend_days_count,
        "longest_no_spend_streak": longest_no_spend_streak,
        "first_half_spent": first_half_spent,
        "second_half_spent": second_half_spent,
        "first_half_pct": first_half_pct,
        "second_half_pct": second_half_pct,
        "pacing_label": pacing_label,
        "biggest_category_drop": biggest_category_drop,
        "biggest_category_jump": biggest_category_jump,
        "essential_spent": essential_spent,
        "discretionary_spent": discretionary_spent,
        "returns_count": returns_count,
        "returns_total": returns_total,
        "split_tx_count": split_tx_count,
        "total_savings_brokerage_balance": total_sav_brok_balance,
        "savings_transfers_month": savings_transfers_month,
        "savings_spends_month": savings_spends_month,
        "future_purchases": {
            "active_count": fp_count,
            "total_saved": fp_saved,
            "total_target": fp_target,
            "progress_pct": fp_pct,
        },
        "approved_requests": {
            "count": pr_approved_count,
            "total": pr_approved_total,
        },
        "gifts_revealed": {
            "count": gifts_revealed_count,
            "total": gifts_revealed_total,
        },
        "household_activity": {
            "recurring_tasks_completed": rt_completed,
            "groceries_checked": groc_checked,
            "jewel_trader_games_completed": jewel_trader_completed,
        },
    }

    # 10. Milestone Badges Unlocked & Complete 50-Badge Showroom (Tiers, Endurance Streaks & Record Breakers)
    badge_data = _build_household_badge_showroom(
        db=db,
        ym=ym,
        month_label=month_label,
        this_leftover=this_leftover,
        this_income=this_income,
        this_spent=this_spent,
        total_budget=total_budget,
        net_cashflow=net_cashflow,
        total_leftover=total_leftover,
        savings_rate_pct=savings_rate_pct,
        mom_direction=mom_direction,
        mom_spend_pct_val=mom_spend_pct_val,
        mom_spend_trend=mom_spend_trend,
        longest_no_spend_streak=longest_no_spend_streak,
        partner_rollovers=partner_rollovers,
    )
    milestones = badge_data["milestones"]
    shame_badges = badge_data.get("shame_badges", [])
    month_unlocked_badges = badge_data.get("month_unlocked_badges", [])
    month_pending_badges = badge_data.get("month_pending_badges", [])
    badge_showroom = badge_data["badge_showroom"]

    # 10. Slide Deck Array (Spotify Wrapped stories format)
    slides = [
        {
            "id": "cover",
            "title": recap_title,
            "badge": persona["badge"],
            "headline": persona["title"],
            "subheadline": persona["tagline"],
            "description": persona["description"],
            "theme_gradient": persona["theme_gradient"],
        },
        {
            "id": "numbers",
            "title": "The Bottom Line",
            "badge": "Inflow & Outflow",
            "metrics": {
                "income": this_income,
                "spent": this_spent,
                "net_cashflow": net_cashflow,
                "allocated_to_savings": allocated_to_savings,
                "buffer_money": buffer_money,
                "savings_rate_pct": savings_rate_pct,
                "surplus_rate_pct": surplus_rate_pct,
            },
            "trends": {
                "mom_spend_trend": mom_spend_trend,
                "yoy_spend_trend": yoy_spend_trend,
                "mom_income_trend": mom_income_trend,
            },
        },
        {
            "id": "categories",
            "title": "Top Spending Categories",
            "badge": "Where It Went",
            "categories": top_categories,
        },
        {
            "id": "merchants",
            "title": "Merchant Spotlight",
            "badge": "Favorites & Splashes",
            "top_merchant": top_merchant,
            "biggest_purchase": biggest_purchase,
            "transaction_count": len(budget_txs),
            "average_tx_amount": round(this_spent / len(budget_txs), 2) if budget_txs else 0.0,
        },
        {
            "id": "mvps",
            "title": "Budget MVPs & Rollovers",
            "badge": "Wins & Carryovers",
            "budget_mvp": budget_mvp,
            "partner_rollovers": partner_rollovers,
        },
        {
            "id": "savings",
            "title": "Savings & Buffer Money",
            "badge": "Future Fuel",
            "allocated_to_savings": allocated_to_savings,
            "buffer_money": buffer_money,
            "buffer_swept_to_savings": this_leftover["buffer_swept_to_savings"],
            "cushion_excess_saved": this_leftover["cushion_excess_saved"],
            "total_leftover": total_leftover,
            "recommended_savings_transfer": this_leftover["recommended_savings_transfer"],
            "remaining_savings_transfer": this_leftover["remaining_savings_transfer"],
            "savings_transfer_target_met": this_leftover["savings_transfer_target_met"],
            "leftover_categories": [c for c in this_leftover["leftover_categories"] if c["leftover"] > 0],
            "instruction": (
                f"Allocated ${allocated_to_savings:.2f} to Savings (+${this_leftover['cushion_excess_saved']:.2f} above your ${this_leftover['recommended_savings_transfer']:.2f} Recommended Savings Transfer!)."
                if this_leftover["cushion_excess_saved"] > 0
                else (
                    f"Allocated ${allocated_to_savings:.2f} to Savings and kept ${buffer_money:.2f} as Buffer Money (unallocated checking surplus)."
                    if allocated_to_savings > 0 or buffer_money > 0
                    else "All monthly inflow was utilized across budget categories."
                )
            ),
        },
        {
            "id": "fun_facts",
            "title": "Month Fun Facts & Rhythm",
            "badge": "Deep Dive",
            "fun_facts": fun_facts,
        },
        {
            "id": "badge_showroom",
            "title": "Household Badge Showroom",
            "badge": "Trophy Case",
            "badge_showroom": badge_showroom,
        },
        {
            "id": "summary_poster",
            "title": f"{month_label} Wrapped",
            "badge": "Official Household Record",
            "persona": persona,
            "key_highlights": [
                {"label": "Income", "value": f"${this_income:,.2f}"},
                {"label": "Spent", "value": f"${this_spent:,.2f}"},
                {"label": "Allocated Savings", "value": f"${allocated_to_savings:,.2f}"},
                {"label": "Savings Rate", "value": f"{savings_rate_pct:.0f}%"},
                {"label": "Buffer Money", "value": f"${buffer_money:,.2f}"},
                {"label": "Top Category", "value": top_cat_name or "None"},
            ],
            "trends": [t for t in [mom_spend_trend, yoy_spend_trend, mom_income_trend] if t],
            "milestones": milestones,
        },
    ]

    return {
        "budget_month": ym,
        "month_name": month_name,
        "month_label": month_label,
        "is_closed": is_month_closed_flag,
        "recap_title": recap_title,
        "persona": persona,
        "overview": {
            "total_income": this_income,
            "projected_income": this_leftover["projected_income"],
            "income_vs_projected": this_leftover["income_vs_projected"],
            "income_vs_projected_pct": this_leftover["income_vs_projected_pct"],
            "excess_income": this_leftover["excess_income"],
            "exceeded_income_projection": this_leftover["exceeded_income_projection"],
            "recommended_savings_transfer": this_leftover["recommended_savings_transfer"],
            "remaining_savings_transfer": this_leftover["remaining_savings_transfer"],
            "savings_transfer_target_met": this_leftover["savings_transfer_target_met"],
            "cushion_excess_saved": this_leftover["cushion_excess_saved"],
            "allocated_to_savings": allocated_to_savings,
            "buffer_money": buffer_money,
            "buffer_swept_to_savings": this_leftover["buffer_swept_to_savings"],
            "total_spent": this_spent,
            "net_cashflow": net_cashflow,
            "savings_rate_pct": savings_rate_pct,
            "surplus_rate_pct": surplus_rate_pct,
            "total_budget": total_budget,
            "expense_budget": expense_budget,
            "budget_utilization_pct": budget_utilization_pct,
            "total_leftover": total_leftover,
        },
        "trends": {
            "mom_spend_trend": mom_spend_trend,
            "yoy_spend_trend": yoy_spend_trend,
            "mom_income_trend": mom_income_trend,
            "has_previous_month": bool(prev_spent > 0),
            "has_year_ago_month": bool(year_ago_spent > 0),
        },
        "top_categories": top_categories,
        "top_merchant": top_merchant,
        "merchant_runner_ups": merchant_runner_ups,
        "biggest_purchase": biggest_purchase,
        "biggest_purchase_runner_ups": biggest_purchase_runner_ups,
        "daily_spending": daily_spending,
        "peak_spending_day": peak_spending_day,
        "budget_mvp": budget_mvp,
        "budget_mvp_runner_ups": budget_mvp_runner_ups,
        "partner_rollovers": partner_rollovers,
        "rollover_summary": rollover_summary,
        "leftover_breakdown": this_leftover["leftover_categories"],
        "rollover_breakdown": this_leftover["rollover_categories"],
        "savings_goal_categories": this_leftover.get("savings_goal_categories", []),
        "fun_facts": fun_facts,
        "badge_showroom": badge_showroom,
        "month_unlocked_badges": month_unlocked_badges,
        "month_pending_badges": month_pending_badges,
        "badges_unlocked_count": len(milestones),
        "badges_total_count": len(badge_showroom),
        "milestones": milestones,
        "shame_badges": shame_badges,
        "slides": slides,
    }


def _plaid_headers_and_auth():
    client_id = current_app.config.get("PLAID_CLIENT_ID", "")
    secret = current_app.config.get("PLAID_SECRET", "")
    base_url = current_app.config.get("PLAID_BASE_URL", "https://production.plaid.com")
    return base_url, client_id, secret


def _get_plaid_sync_freshness(db) -> tuple[str, float | None, bool]:
    row = db.execute("SELECT value FROM app_settings WHERE key = 'last_plaid_sync_at'").fetchone()
    last_sync_str = (row["value"] or "").strip() if row else ""
    if not last_sync_str:
        return "", None, True
    try:
        dt = datetime.fromisoformat(last_sync_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        elapsed_hours = max(0.0, (now_utc - dt).total_seconds() / 3600.0)
        return last_sync_str, round(elapsed_hours, 2), elapsed_hours >= 12.0
    except Exception:
        return last_sync_str, None, True


@finance_bp.route("/plaid/status", methods=["GET"])
def plaid_status():
    base_url, client_id, secret = _plaid_headers_and_auth()
    env_name = current_app.config.get("PLAID_ENV", "production")
    db = get_db()
    items = []
    for r in db.execute(
        "SELECT id, item_id, institution_name, linked_by_partner_id, cursor, status, last_error_code, last_error, last_synced_at, created_at FROM plaid_items ORDER BY id DESC"
    ).fetchall():
        item_dict = dict(r)
        acc_cnt = db.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE item_id = ? OR (item_id IS NULL AND institution_name = ?)",
            (item_dict["item_id"], item_dict["institution_name"]),
        ).fetchone()["cnt"]
        item_dict["account_count"] = acc_cnt
        item_dict["has_cursor"] = bool(item_dict.get("cursor"))
        item_dict["requires_reauth"] = bool(
            item_dict.get("status") == "error"
            and item_dict.get("last_error_code") in [
                "ITEM_LOGIN_REQUIRED",
                "PENDING_EXPIRATION",
                "ITEM_LOCKED",
                "USER_PERMISSION_REVOKED",
                "INVALID_CREDENTIALS",
                "MFA_NOT_SUPPORTED",
            ]
        )
        items.append(item_dict)

    dismissed_row = db.execute(
        "SELECT value FROM app_settings WHERE key = 'plaid_banner_dismissed'"
    ).fetchone()
    banner_dismissed = bool(dismissed_row and dismissed_row["value"] == "1")
    last_sync_str, elapsed_hours, is_stale = _get_plaid_sync_freshness(db)

    return jsonify({
        "configured": bool(client_id and secret),
        "environment": env_name,
        "is_production": env_name == "production",
        "base_url": base_url,
        "client_id_preview": f"{client_id[:6]}...{client_id[-4:]}" if len(client_id) >= 10 else ("configured" if client_id else ""),
        "linked_items": items,
        "has_items_requiring_reauth": any(it.get("requires_reauth") for it in items),
        "banner_dismissed": banner_dismissed,
        "last_plaid_sync_at": last_sync_str,
        "hours_since_last_sync": elapsed_hours,
        "needs_auto_sync": bool(len(items) > 0 and is_stale),
    })


@finance_bp.route("/plaid/dismiss-banner", methods=["POST"])
def dismiss_plaid_banner():
    data = request.get_json(silent=True) or {}
    dismissed = "1" if data.get("dismissed", True) else "0"
    db = get_db()
    db.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('plaid_banner_dismissed', ?)",
        (dismissed,),
    )
    db.commit()
    return jsonify({"banner_dismissed": dismissed == "1"})


@finance_bp.route("/plaid/create_link_token", methods=["POST"])
def create_link_token():
    base_url, client_id, secret = _plaid_headers_and_auth()
    if not client_id or not secret:
        return jsonify({"error": "Plaid credentials (plaid_client_id / plaid_production_secret) are missing in environment"}), 400

    data = request.get_json(silent=True) or {}
    actor = getattr(g, "current_partner", None)
    partner_id = str(actor["id"] if actor else data.get("partner_id", "1"))
    target_item_id = data.get("item_id")

    base_payload = {
        "client_id": client_id,
        "secret": secret,
        "client_name": "Family Financial Hub",
        "user": {"client_user_id": f"partner-{partner_id}"},
        "country_codes": ["US"],
        "language": "en",
    }

    db = get_db()
    # If targeting an existing item, initialize Plaid Link in UPDATE MODE
    if target_item_id:
        item_row = db.execute("SELECT access_token FROM plaid_items WHERE item_id = ?", (target_item_id,)).fetchone()
        if not item_row or not item_row["access_token"]:
            return jsonify({"error": f"Plaid item '{target_item_id}' not found"}), 404
        raw_access_token = decrypt_plaid_token(item_row["access_token"])
        base_payload["access_token"] = raw_access_token
        # In Plaid Update Mode, products array must NOT be included
    else:
        # Standard initial link mode
        base_payload["products"] = ["transactions"]

    configured_uri = (current_app.config.get("PLAID_REDIRECT_URI") or "https://gibsonfamily.onrender.com").strip()
    if configured_uri.startswith("https://"):
        base_payload["webhook"] = f"{configured_uri.rstrip('/')}/api/finance/plaid/webhook"

    uri_candidates = []
    if configured_uri.startswith("https://"):
        no_slash = configured_uri.rstrip("/")
        with_slash = no_slash + "/"
        uri_candidates = [no_slash, with_slash, None]
    else:
        uri_candidates = [None]

    try:
        last_resp = None
        last_data = {}
        for candidate_uri in uri_candidates:
            payload = dict(base_payload)
            if candidate_uri:
                payload["redirect_uri"] = candidate_uri
            resp = requests.post(f"{base_url}/link/token/create", json=payload, timeout=15)
            resp_data = resp.json()
            if resp.status_code == 200:
                resp_data["used_redirect_uri"] = candidate_uri
                return jsonify(resp_data)
            last_resp = resp
            last_data = resp_data
            err_msg = (resp_data.get("error_message") or "").lower()
            if "redirect" not in err_msg and "uri" not in err_msg:
                break

        return jsonify({
            "error": last_data.get("error_message", "Plaid link token error"),
            "details": last_data,
        }), (last_resp.status_code if last_resp is not None else 400)
    except requests.RequestException as exc:
        return jsonify({"error": f"Unable to reach Plaid API: {exc}"}), 502


def _notify_account_owners_for_new_tx(
    db,
    account_id: int | None,
    tx_id: int,
    tx_name: str,
    amount: float,
    tx_date: str,
    actor_partner_id: int | None = None,
) -> None:
    """Notify partner(s) attached to an account to categorize a newly appeared expense."""
    if not account_id or amount <= 0:
        return
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        return
    # Respect per-account notification toggle (defaults to 1)
    notify_flag = acc["notify_on_tx"] if "notify_on_tx" in acc.keys() else 1
    if not notify_flag:
        return

    owner_pid = acc["owner_partner_id"]
    owner_scope = (acc["owner_scope"] or "shared").strip().lower()
    recipients: list[int] = []
    if owner_pid:
        recipients = [int(owner_pid)]
    elif owner_scope in ("shared", "both"):
        recipients = [int(r["id"]) for r in db.execute("SELECT id FROM partners").fetchall()]

    if not recipients:
        return

    clean_name = (tx_name or "New Expense").strip()
    acc_label = (acc["name"] or "Account").strip()
    for pid in recipients:
        create_notification(
            db,
            recipient_partner_id=pid,
            actor_partner_id=actor_partner_id,
            notif_type="tx_categorize",
            title=f"Categorize: {clean_name} (${abs(amount):.2f})",
            message=f"New transaction on {acc_label}: {clean_name} for ${abs(amount):.2f} ({tx_date}). Tap to categorize.",
            link_tab="finance",
            reference_id=tx_id,
        )


def _notify_if_closed_month_settled_higher(
    db,
    tx_name: str,
    authorized_amount: float | None,
    settled_amount: float,
    budget_month: str,
    tx_id: int | None = None,
    actor_partner_id: int | None = None,
) -> bool:
    """
    If a pending transaction settles/resolves for a higher amount than originally authorized
    AND its `budget_month` is already closed in `closed_months`, notify all partners to reopen the month.
    """
    ym = (budget_month or "").strip()[:7]
    if len(ym) != 7 or authorized_amount is None:
        return False
    auth_amt = round(float(authorized_amount), 2)
    set_amt = round(float(settled_amount), 2)
    if set_amt <= auth_amt or set_amt <= 0:
        return False

    closed_row = db.execute(
        "SELECT id FROM closed_months WHERE budget_month = ? LIMIT 1",
        (ym,),
    ).fetchone()
    if not closed_row:
        return False

    try:
        y, m = int(ym[:4]), int(ym[5:7])
        month_label = date(y, m, 1).strftime("%B '%y")
    except Exception:
        month_label = ym

    clean_name = (tx_name or "Pending Transaction").strip()
    diff_amt = round(set_amt - auth_amt, 2)
    partners = db.execute("SELECT id FROM partners ORDER BY id").fetchall()
    for p in partners:
        create_notification(
            db,
            recipient_partner_id=int(p["id"]),
            actor_partner_id=actor_partner_id,
            notif_type="reopen_closed_month",
            title=f"Re-Open {month_label}: Charge Settled +${diff_amt:.2f} Higher",
            message=(
                f"\"{clean_name}\" settled for ${set_amt:.2f} (originally authorized at ${auth_amt:.2f}) "
                f"in closed month {month_label}. Re-open {month_label} to review your budget & recap."
            ),
            link_tab="finance",
            reference_id=tx_id,
        )
    return True


def _extract_plaid_meta_json(tx: dict) -> str:
    """Extracts non-empty Plaid transaction metadata into a compact JSON string."""
    meta = {}
    if tx.get("payment_channel"):
        meta["payment_channel"] = tx.get("payment_channel")
    pfc = tx.get("personal_finance_category") or {}
    if isinstance(pfc, dict):
        if pfc.get("primary"):
            meta["pfc_primary"] = pfc.get("primary")
        if pfc.get("detailed"):
            meta["pfc_detailed"] = pfc.get("detailed")
        if pfc.get("confidence_level"):
            meta["pfc_confidence"] = pfc.get("confidence_level")
    if tx.get("authorized_date"):
        meta["authorized_date"] = tx.get("authorized_date")
    if tx.get("date"):
        meta["posted_date"] = tx.get("date")
    loc = tx.get("location") or {}
    if isinstance(loc, dict):
        clean_loc = {
            k: loc.get(k)
            for k in ("address", "city", "region", "postal_code", "country", "store_number")
            if loc.get(k) not in (None, "")
        }
        if clean_loc:
            meta["location"] = clean_loc
    if tx.get("website"):
        meta["website"] = tx.get("website")
    curr = tx.get("iso_currency_code") or tx.get("unofficial_currency_code")
    if curr:
        meta["iso_currency_code"] = curr
    if tx.get("transaction_code"):
        meta["transaction_code"] = tx.get("transaction_code")
    if tx.get("check_number"):
        meta["check_number"] = tx.get("check_number")
    cps = [
        c.get("name")
        for c in (tx.get("counterparties") or [])
        if isinstance(c, dict) and c.get("name")
    ]
    if cps:
        meta["counterparties"] = cps
    if tx.get("category") and isinstance(tx.get("category"), list):
        meta["legacy_category"] = tx.get("category")
    return json.dumps(meta) if meta else ""


def _resolve_plaid_mapped_category(db, candidate_cat: str, budget_month: str) -> str:
    """
    Resolves a Plaid bank-mapped category against the household's active tracked budget categories.
    If the category was deleted/archived (`is_archived = 1`) OR is not actively tracked in `budget_month`,
    returns 'Untracked' so deleted/untracked categories (like 'Shopping & Tech') are never added or resurrected.
    """
    clean = (candidate_cat or "").strip()
    if not clean or clean.lower() in NON_CATALOG_CATEGORIES:
        return UNTRACKED_CATEGORY

    cat_row = db.execute(
        "SELECT name, is_archived FROM category_catalog WHERE LOWER(TRIM(name)) = ? LIMIT 1",
        (clean.lower(),),
    ).fetchone()
    if cat_row and int(cat_row["is_archived"] or 0) == 1:
        return UNTRACKED_CATEGORY

    ym = (budget_month or date.today().strftime("%Y-%m")).strip()[:7]
    month_budgets = _ensure_monthly_budgets_for_month(db, ym)
    for b in month_budgets:
        b_cat = (b.get("category") or "").strip()
        if b_cat.lower() == clean.lower() and b.get("is_active", 1) and float(b.get("monthly_limit") or 0) > 0:
            return b_cat

    return UNTRACKED_CATEGORY


def _sync_plaid_accounts_and_transactions(
    access_token: str,
    institution_name: str,
    partner_id: int | None,
    item_id: str | None = None,
    reset_cursor: bool = False,
) -> tuple[int, int, str | None]:
    base_url, client_id, secret = _plaid_headers_and_auth()
    db = get_db()

    acc_resp = requests.post(
        f"{base_url}/accounts/get",
        json={"client_id": client_id, "secret": secret, "access_token": access_token},
        timeout=15,
    )
    acc_data = acc_resp.json()
    if acc_resp.status_code != 200:
        err_code = acc_data.get("error_code", "ACCOUNTS_GET_ERROR")
        err_msg = acc_data.get("error_message", "Failed to retrieve accounts from Plaid")
        if item_id:
            db.execute(
                "UPDATE plaid_items SET status = 'error', last_error_code = ?, last_error = ? WHERE item_id = ?",
                (err_code, err_msg, item_id),
            )
            db.commit()
        return 0, 0, f"{err_code}: {err_msg}"

    if not item_id and "item" in acc_data and "item_id" in acc_data["item"]:
        item_id = acc_data["item"]["item_id"]

    imported_accounts = 0
    account_id_map = {}

    # Load permanently deleted accounts blocklist so deleted Plaid accounts never reappear
    blocked_rows = db.execute(
        "SELECT plaid_account_id, institution_name, name, subtype, mask FROM deleted_accounts_blocklist"
    ).fetchall()
    blocked_plaid_ids = {r["plaid_account_id"] for r in blocked_rows if r["plaid_account_id"]}
    blocked_sigs = {
        (
            (r["institution_name"] or "").strip().lower(),
            (r["mask"] or "").strip(),
            (r["subtype"] or "").strip().lower(),
            (r["name"] or "").strip().lower(),
        )
        for r in blocked_rows
    }

    existing_count = db.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()["cnt"]

    for acc in acc_data.get("accounts", []):
        plaid_acc_id = acc.get("account_id")
        acc_name = acc.get("name", "Plaid Account")
        acc_subtype = acc.get("subtype", "checking")
        acc_mask = acc.get("mask") or "0000"
        sig = (
            (institution_name or "").strip().lower(),
            acc_mask.strip(),
            (acc_subtype or "").strip().lower(),
            (acc_name or "").strip().lower(),
        )

        # 1. Skip if this account or its signature was explicitly deleted by a user
        if (plaid_acc_id and plaid_acc_id in blocked_plaid_ids) or sig in blocked_sigs:
            continue

        # 2. Prevent duplicate accounts when the same bank was accidentally linked twice
        dup_existing = db.execute(
            """
            SELECT id, plaid_account_id FROM accounts
            WHERE LOWER(COALESCE(institution_name, '')) = ?
              AND COALESCE(mask, '') = ?
              AND LOWER(COALESCE(subtype, '')) = ?
              AND LOWER(COALESCE(name, '')) = ?
            ORDER BY id ASC
            LIMIT 1
            """,
            sig,
        ).fetchone()
        if dup_existing and dup_existing["plaid_account_id"] and dup_existing["plaid_account_id"] != plaid_acc_id:
            # Map transactions to the existing primary account so we don't double-count accounts or drop transactions
            account_id_map[plaid_acc_id] = dup_existing["id"]
            continue

        balances = acc.get("balances") or {}
        current_bal = float(balances.get("current") or 0.0)
        avail_bal = float(balances.get("available") if balances.get("available") is not None else current_bal)
        default_color = ACCOUNT_COLOR_PALETTE[(existing_count + imported_accounts) % len(ACCOUNT_COLOR_PALETTE)]

        db.execute(
            """
            INSERT INTO accounts (plaid_account_id, item_id, owner_partner_id, name, official_name, type, subtype, mask, balance_current, balance_available, owner_scope, institution_name, color)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'shared', ?, ?)
            ON CONFLICT(plaid_account_id) DO UPDATE SET
                item_id = COALESCE(excluded.item_id, accounts.item_id),
                owner_partner_id = accounts.owner_partner_id,
                balance_current = excluded.balance_current,
                balance_available = excluded.balance_available
            """,
            (
                plaid_acc_id,
                item_id,
                partner_id,
                acc_name,
                acc.get("official_name") or acc_name,
                acc.get("type", "depository"),
                acc_subtype,
                acc_mask,
                current_bal,
                avail_bal,
                institution_name,
                default_color,
            ),
        )
        row = db.execute("SELECT id FROM accounts WHERE plaid_account_id = ?", (plaid_acc_id,)).fetchone()
        if row:
            account_id_map[plaid_acc_id] = row["id"]
            _upsert_account_balance_snapshot(db, row["id"], current_bal)
        imported_accounts += 1

    # Ensure account_id_map includes all known local accounts for mapping
    for r in db.execute("SELECT id, plaid_account_id FROM accounts WHERE plaid_account_id IS NOT NULL").fetchall():
        if r["plaid_account_id"] and r["plaid_account_id"] not in account_id_map:
            account_id_map[r["plaid_account_id"]] = r["id"]

    # 1. Ask Plaid for an on-demand transaction refresh from the financial institution
    try:
        requests.post(
            f"{base_url}/transactions/refresh",
            json={"client_id": client_id, "secret": secret, "access_token": access_token},
            timeout=8,
        )
    except Exception:
        pass

    # 2. Retrieve last stored cursor for incremental sync (or None for initial pull / forced reset)
    cursor = None
    if reset_cursor and item_id:
        db.execute("UPDATE plaid_items SET cursor = NULL WHERE item_id = ?", (item_id,))
    elif item_id:
        item_row = db.execute("SELECT cursor FROM plaid_items WHERE item_id = ?", (item_id,)).fetchone()
        if item_row and item_row["cursor"]:
            cursor = item_row["cursor"]

    # 3. Paginate through all pages until has_more is False to reach the latest pending transactions
    imported_txs = 0
    has_more = True
    pages = 0
    max_pages = 25  # up to 25 * 500 = 12,500 transactions

    while has_more and pages < max_pages:
        pages += 1
        sync_payload = {
            "client_id": client_id,
            "secret": secret,
            "access_token": access_token,
            "count": 500,
            "options": {
                "include_personal_finance_category": True,
            },
        }
        if cursor:
            sync_payload["cursor"] = cursor

        tx_resp = requests.post(f"{base_url}/transactions/sync", json=sync_payload, timeout=20)
        tx_data = tx_resp.json()
        if tx_resp.status_code != 200:
            err_code = tx_data.get("error_code", "SYNC_ERROR")
            err_msg = tx_data.get("error_message", "Transactions sync failed")
            # If cursor is invalid or pagination was mutated at the bank, reset cursor and retry from beginning
            if cursor and err_code in ["TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION", "INVALID_CURSOR"]:
                cursor = None
                continue
            if item_id:
                db.execute(
                    "UPDATE plaid_items SET status = 'error', last_error_code = ?, last_error = ? WHERE item_id = ?",
                    (err_code, err_msg, item_id),
                )
                db.commit()
            return imported_accounts, imported_txs, f"{err_code}: {err_msg}"

        has_more = bool(tx_data.get("has_more", False))
        cursor = tx_data.get("next_cursor") or cursor

        for tx in tx_data.get("added", []):
            local_acc_id = account_id_map.get(tx.get("account_id"))
            if not local_acc_id:
                # Skip transactions belonging to deleted or deduplicated accounts
                continue

            amount = float(tx.get("amount") or 0.0)
            pfc = (tx.get("personal_finance_category") or {}).get("primary", "")
            tx_date = (
                tx.get("authorized_date")
                or tx.get("date")
                or (tx.get("authorized_datetime") or "")[:10]
                or (tx.get("datetime") or "")[:10]
                or date.today().isoformat()
            )
            tx_budget_month = tx_date[:7]
            is_pending = 1 if tx.get("pending") else 0
            pending_tx_id = tx.get("pending_transaction_id")

            # Enforce configured starting budget month for synced transactions
            if tx_budget_month < get_starting_budget_month(db):
                continue

            # In Plaid, negative amounts or INCOME / TRANSFER_IN primary category represent inflows/deposits
            if amount < 0 or pfc in ("INCOME", "TRANSFER_IN"):
                inc_amt = round(abs(amount), 2)
                if inc_amt > 0:
                    name_str = (tx.get("merchant_name") or tx.get("name") or "Plaid Deposit").strip()
                    name_lower = name_str.lower()
                    acc_row = db.execute("SELECT * FROM accounts WHERE id = ?", (local_acc_id,)).fetchone()
                    acc_dict = dict(acc_row) if acc_row else {}
                    is_credit_acc = bool(acc_dict and (acc_dict.get("type") == "credit" or "credit" in (acc_dict.get("subtype") or "").lower()))
                    is_sav_acc = classify_savings_account(acc_dict)["is_savings_or_brokerage"] if acc_dict else False

                    category_map = {
                        "FOOD_AND_DRINK": "Groceries & Dining",
                        "GENERAL_MERCHANDISE": "Shopping & Tech",
                        "ENTERTAINMENT": "Entertainment & Gaming",
                        "MEDICAL": "Health & Medical",
                        "RENT_AND_UTILITIES": "Housing & Utilities",
                        "TRAVEL": "Travel & Experiences",
                    }
                    raw_mapped_cat = category_map.get(pfc, "Shopping & Tech")
                    resolved_ret_cat = _resolve_plaid_mapped_category(db, raw_mapped_cat, tx_budget_month)
                    mapped_cat = "" if resolved_ret_cat == UNTRACKED_CATEGORY else resolved_ret_cat

                    # Auto-classify inflow: Credit Card Payment, Return, Account/Savings Transfer, or Payroll
                    if is_credit_acc or any(w in name_lower for w in ["payment", "autopay", "thank you", "card payment", "bill pay"]):
                        auto_income_type = "cc_payment"
                        ret_cat = ""
                    elif any(w in name_lower for w in ["return", "refund", "reimbursement", "credit for return"]) or pfc in ["GENERAL_MERCHANDISE", "FOOD_AND_DRINK", "ENTERTAINMENT"]:
                        auto_income_type = "return"
                        ret_cat = mapped_cat
                    elif (
                        pfc == "TRANSFER_IN"
                        or any(w in name_lower for w in ["transfer", "zelle", "venmo", "xfer", "wire", "deposit transfer", "internal transfer", "contribution"])
                        or (is_sav_acc and not any(w in name_lower for w in ["payroll", "salary", "paycheck", "direct dep"]))
                    ):
                        auto_income_type = "transfer"
                        ret_cat = ""
                    else:
                        auto_income_type = "payroll"
                        ret_cat = ""

                    # If this settled transaction replaces an earlier pending deposit, upgrade it in-place
                    if pending_tx_id:
                        existing_pending_inc = db.execute(
                            "SELECT id FROM income_entries WHERE plaid_transaction_id = ?",
                            (pending_tx_id,),
                        ).fetchone()
                        if existing_pending_inc:
                            db.execute(
                                """
                                UPDATE income_entries
                                SET plaid_transaction_id = ?, date = ?, amount = ?, source_name = ?, is_pending = ?
                                WHERE id = ?
                                """,
                                (tx.get("transaction_id"), tx_date, inc_amt, name_str, is_pending, existing_pending_inc["id"]),
                            )
                            continue

                    db.execute(
                        """
                        INSERT INTO income_entries
                        (partner_id, account_id, plaid_transaction_id, date, budget_month, source_name, amount, expected_monthly_amount, income_type, category, is_recurring, notes, is_pending)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                        ON CONFLICT(plaid_transaction_id) DO UPDATE SET
                            is_pending = excluded.is_pending,
                            amount = excluded.amount,
                            date = excluded.date,
                            source_name = excluded.source_name
                        """,
                        (
                            partner_id,
                            local_acc_id,
                            tx.get("transaction_id"),
                            tx_date,
                            tx_budget_month,
                            name_str,
                            inc_amt,
                            inc_amt if auto_income_type == "payroll" else 0.0,
                            auto_income_type,
                            ret_cat,
                            1 if auto_income_type == "payroll" else 0,
                            is_pending,
                        ),
                    )
                continue

            if amount == 0:
                continue

            category_map = {
                "FOOD_AND_DRINK": "Groceries & Dining",
                "GENERAL_MERCHANDISE": "Shopping & Tech",
                "ENTERTAINMENT": "Entertainment & Gaming",
                "MEDICAL": "Health & Medical",
                "RENT_AND_UTILITIES": "Housing & Utilities",
                "TRAVEL": "Travel & Experiences",
            }
            raw_mapped_cat = category_map.get(pfc, "Shopping & Tech")
            mapped_cat = _resolve_plaid_mapped_category(db, raw_mapped_cat, tx_budget_month)

            plaid_meta_json = _extract_plaid_meta_json(tx)

            # If this posted transaction replaces an earlier pending transaction, upgrade it in-place to preserve user's assigned category
            if pending_tx_id:
                existing_pending_tx = db.execute(
                    "SELECT id, amount, authorized_amount, is_pending, budget_month, date, name, merchant_name FROM transactions WHERE plaid_transaction_id = ?",
                    (pending_tx_id,),
                ).fetchone()
                if existing_pending_tx:
                    old_auth = (
                        existing_pending_tx["authorized_amount"]
                        if existing_pending_tx["authorized_amount"] is not None
                        else existing_pending_tx["amount"]
                    )
                    was_pending = bool(existing_pending_tx["is_pending"])
                    eff_ym = (existing_pending_tx["budget_month"] or (existing_pending_tx["date"] or tx_date)[:7]).strip()[:7]
                    settled_name = tx.get("merchant_name") or tx.get("name") or existing_pending_tx["merchant_name"] or existing_pending_tx["name"]
                    db.execute(
                        """
                        UPDATE transactions
                        SET plaid_transaction_id = ?,
                            date = ?,
                            amount = ?,
                            authorized_amount = COALESCE(authorized_amount, ?),
                            name = ?,
                            merchant_name = ?,
                            is_pending = ?,
                            plaid_meta = COALESCE(NULLIF(?, ''), plaid_meta)
                        WHERE id = ?
                        """,
                        (
                            tx.get("transaction_id"),
                            tx_date,
                            round(amount, 2),
                            round(float(old_auth or amount), 2),
                            tx.get("name", "Plaid Transaction"),
                            tx.get("merchant_name") or tx.get("name"),
                            is_pending,
                            plaid_meta_json,
                            existing_pending_tx["id"],
                        ),
                    )
                    if was_pending and not is_pending:
                        _notify_if_closed_month_settled_higher(
                            db,
                            settled_name,
                            old_auth,
                            round(amount, 2),
                            eff_ym,
                            tx_id=existing_pending_tx["id"],
                        )
                    imported_txs += 1
                    continue

            existing_plaid_tx = db.execute(
                "SELECT id, amount, authorized_amount, is_pending, budget_month, date, name, merchant_name FROM transactions WHERE plaid_transaction_id = ?",
                (tx.get("transaction_id"),),
            ).fetchone()

            cur_tx = db.execute(
                """
                INSERT INTO transactions
                (account_id, plaid_transaction_id, date, budget_month, name, merchant_name, amount, authorized_amount, category, partner_id, is_shared, notes, is_pending, plaid_meta)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, '', ?, ?)
                ON CONFLICT(plaid_transaction_id) DO UPDATE SET
                    is_pending = excluded.is_pending,
                    amount = excluded.amount,
                    authorized_amount = COALESCE(transactions.authorized_amount, excluded.authorized_amount),
                    date = excluded.date,
                    name = excluded.name,
                    merchant_name = excluded.merchant_name,
                    plaid_meta = COALESCE(NULLIF(excluded.plaid_meta, ''), transactions.plaid_meta)
                """,
                (
                    local_acc_id,
                    tx.get("transaction_id"),
                    tx_date,
                    tx_budget_month,
                    tx.get("name", "Plaid Transaction"),
                    tx.get("merchant_name") or tx.get("name"),
                    round(amount, 2),
                    round(amount, 2),
                    mapped_cat,
                    partner_id,
                    is_pending,
                    plaid_meta_json,
                ),
            )
            imported_txs += 1
            if existing_plaid_tx and bool(existing_plaid_tx["is_pending"]) and not is_pending:
                old_auth = (
                    existing_plaid_tx["authorized_amount"]
                    if existing_plaid_tx["authorized_amount"] is not None
                    else existing_plaid_tx["amount"]
                )
                eff_ym = (existing_plaid_tx["budget_month"] or (existing_plaid_tx["date"] or tx_date)[:7]).strip()[:7]
                _notify_if_closed_month_settled_higher(
                    db,
                    tx.get("merchant_name") or tx.get("name") or existing_plaid_tx["name"],
                    old_auth,
                    round(amount, 2),
                    eff_ym,
                    tx_id=existing_plaid_tx["id"],
                )
            elif not existing_plaid_tx and local_acc_id and amount > 0:
                cutoff_recent = (date.today() - timedelta(days=14)).isoformat()
                if tx_date >= cutoff_recent:
                    _notify_account_owners_for_new_tx(
                        db,
                        local_acc_id,
                        cur_tx.lastrowid,
                        tx.get("merchant_name") or tx.get("name") or "Plaid Transaction",
                        amount,
                        tx_date,
                    )

        # Process modified transactions (e.g., pending transitions to posted or amounts adjust)
        for mtx in tx_data.get("modified", []):
            m_plaid_id = mtx.get("transaction_id")
            if not m_plaid_id:
                continue
            m_pending = 1 if mtx.get("pending") else 0
            m_amt = float(mtx.get("amount") or 0.0)
            m_date = (
                mtx.get("authorized_date")
                or mtx.get("date")
                or (mtx.get("authorized_datetime") or "")[:10]
                or (mtx.get("datetime") or "")[:10]
                or date.today().isoformat()
            )
            m_plaid_meta = _extract_plaid_meta_json(mtx)
            prev_mod_tx = db.execute(
                "SELECT id, amount, authorized_amount, is_pending, budget_month, date, name, merchant_name FROM transactions WHERE plaid_transaction_id = ?",
                (m_plaid_id,),
            ).fetchone()
            db.execute(
                """
                UPDATE transactions
                SET is_pending = ?,
                    amount = ?,
                    date = ?,
                    name = COALESCE(?, name),
                    merchant_name = COALESCE(?, merchant_name),
                    plaid_meta = COALESCE(NULLIF(?, ''), plaid_meta)
                WHERE plaid_transaction_id = ?
                """,
                (
                    m_pending,
                    round(m_amt, 2),
                    m_date,
                    mtx.get("name"),
                    mtx.get("merchant_name") or mtx.get("name"),
                    m_plaid_meta,
                    m_plaid_id,
                ),
            )
            if prev_mod_tx and bool(prev_mod_tx["is_pending"]) and not m_pending and m_amt > 0:
                old_auth = (
                    prev_mod_tx["authorized_amount"]
                    if prev_mod_tx["authorized_amount"] is not None
                    else prev_mod_tx["amount"]
                )
                eff_ym = (prev_mod_tx["budget_month"] or (prev_mod_tx["date"] or m_date)[:7]).strip()[:7]
                _notify_if_closed_month_settled_higher(
                    db,
                    mtx.get("merchant_name") or mtx.get("name") or prev_mod_tx["merchant_name"] or prev_mod_tx["name"],
                    old_auth,
                    round(m_amt, 2),
                    eff_ym,
                    tx_id=prev_mod_tx["id"],
                )
            db.execute(
                """
                UPDATE income_entries
                SET is_pending = ?,
                    amount = ?,
                    date = ?,
                    source_name = COALESCE(?, source_name)
                WHERE plaid_transaction_id = ?
                """,
                (
                    m_pending,
                    round(abs(m_amt), 2),
                    m_date,
                    mtx.get("merchant_name") or mtx.get("name"),
                    m_plaid_id,
                ),
            )

        # Process removed transactions (e.g., cancelled pending items)
        for rtx in tx_data.get("removed", []):
            r_id = rtx.get("transaction_id") if isinstance(rtx, dict) else rtx
            if r_id:
                db.execute("DELETE FROM transactions WHERE plaid_transaction_id = ? AND is_pending = 1", (r_id,))
                db.execute("DELETE FROM income_entries WHERE plaid_transaction_id = ? AND is_pending = 1", (r_id,))

    # Save latest cursor for subsequent incremental syncs
    if cursor and item_id:
        db.execute("UPDATE plaid_items SET cursor = ? WHERE item_id = ?", (cursor, item_id))

    now_iso = datetime.now(timezone.utc).isoformat()
    if item_id:
        db.execute(
            "UPDATE plaid_items SET status = 'healthy', last_error_code = NULL, last_error = NULL, last_synced_at = ? WHERE item_id = ?",
            (now_iso, item_id),
        )
    db.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_plaid_sync_at', ?)",
        (now_iso,),
    )
    db.commit()
    return imported_accounts, imported_txs, None


@finance_bp.route("/plaid/exchange_public_token", methods=["POST"])
def exchange_public_token():
    base_url, client_id, secret = _plaid_headers_and_auth()
    if not client_id or not secret:
        return jsonify({"error": "Plaid credentials not configured"}), 400

    data = request.get_json(silent=True) or {}
    public_token = data.get("public_token")
    institution_name = data.get("institution_name", "Plaid Linked Bank")
    actor = getattr(g, "current_partner", None)
    partner_id_int = actor["id"] if actor else (int(data["partner_id"]) if data.get("partner_id") else None)

    if not public_token:
        return jsonify({"error": "public_token is required"}), 400

    try:
        ex_resp = requests.post(
            f"{base_url}/item/public_token/exchange",
            json={"client_id": client_id, "secret": secret, "public_token": public_token},
            timeout=15,
        )
        ex_data = ex_resp.json()
        if ex_resp.status_code != 200:
            return jsonify({"error": ex_data.get("error_message", "Exchange failed"), "details": ex_data}), ex_resp.status_code

        access_token = ex_data["access_token"]
        item_id = ex_data["item_id"]

        db = get_db()
        # If no active accounts exist for this institution, clear any prior blocklist entries so a fresh link works
        active_for_inst = db.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE LOWER(COALESCE(institution_name, '')) = ?",
            ((institution_name or "").strip().lower(),),
        ).fetchone()["cnt"]
        if active_for_inst == 0:
            db.execute(
                "DELETE FROM deleted_accounts_blocklist WHERE LOWER(COALESCE(institution_name, '')) = ?",
                ((institution_name or "").strip().lower(),),
            )

        db.execute(
            "INSERT OR REPLACE INTO plaid_items (item_id, access_token, institution_name, linked_by_partner_id) VALUES (?, ?, ?, ?)",
            (item_id, encrypt_plaid_token(access_token), institution_name, partner_id_int),
        )
        db.commit()

        imported_accounts, imported_txs, _ = _sync_plaid_accounts_and_transactions(access_token, institution_name, partner_id_int, item_id)
        return jsonify({
            "linked": True,
            "item_id": item_id,
            "institution_name": institution_name,
            "imported_accounts": imported_accounts,
            "imported_transactions": imported_txs,
        })
    except requests.RequestException as exc:
        return jsonify({"error": f"Plaid exchange network error: {exc}"}), 502


@finance_bp.route("/plaid/sandbox_quick_connect", methods=["POST"])
def sandbox_quick_connect():
    if current_app.config.get("PLAID_ENV", "production") == "production":
        return jsonify({"error": "Sandbox Quick Connect is disabled in the Plaid Production environment."}), 403

    base_url, client_id, secret = _plaid_headers_and_auth()
    if not client_id or not secret:
        return jsonify({"error": "Plaid credentials missing in .env"}), 400

    data = request.get_json(silent=True) or {}
    institution_id = data.get("institution_id", "ins_109508")
    institution_name = data.get("institution_name", "First Platypus Bank (Plaid Sandbox)")
    actor = getattr(g, "current_partner", None)
    partner_id_int = actor["id"] if actor else (int(data["partner_id"]) if data.get("partner_id") else None)

    try:
        pt_resp = requests.post(
            f"{base_url}/sandbox/public_token/create",
            json={
                "client_id": client_id,
                "secret": secret,
                "institution_id": institution_id,
                "initial_products": ["transactions"],
            },
            timeout=15,
        )
        pt_data = pt_resp.json()
        if pt_resp.status_code != 200:
            return jsonify({"error": pt_data.get("error_message", "Sandbox public token creation failed"), "details": pt_data}), pt_resp.status_code

        public_token = pt_data["public_token"]
        ex_resp = requests.post(
            f"{base_url}/item/public_token/exchange",
            json={"client_id": client_id, "secret": secret, "public_token": public_token},
            timeout=15,
        )
        ex_data = ex_resp.json()
        if ex_resp.status_code != 200:
            return jsonify({"error": ex_data.get("error_message", "Token exchange failed"), "details": ex_data}), ex_resp.status_code

        access_token = ex_data["access_token"]
        item_id = ex_data["item_id"]

        db = get_db()
        active_for_inst = db.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE LOWER(COALESCE(institution_name, '')) = ?",
            ((institution_name or "").strip().lower(),),
        ).fetchone()["cnt"]
        if active_for_inst == 0:
            db.execute(
                "DELETE FROM deleted_accounts_blocklist WHERE LOWER(COALESCE(institution_name, '')) = ?",
                ((institution_name or "").strip().lower(),),
            )

        db.execute(
            "INSERT OR REPLACE INTO plaid_items (item_id, access_token, institution_name, linked_by_partner_id) VALUES (?, ?, ?, ?)",
            (item_id, encrypt_plaid_token(access_token), institution_name, partner_id_int),
        )
        db.commit()

        imported_accounts, imported_txs, _ = _sync_plaid_accounts_and_transactions(access_token, institution_name, partner_id_int, item_id)
        return jsonify({
            "linked": True,
            "item_id": item_id,
            "institution_name": institution_name,
            "imported_accounts": imported_accounts,
            "imported_transactions": imported_txs,
        })
    except requests.RequestException as exc:
        return jsonify({"error": f"Plaid Sandbox connection error: {exc}"}), 502


@finance_bp.route("/plaid/sync", methods=["POST"])
def sync_all_plaid_items():
    data = request.get_json(silent=True) or {}
    reset_cursor = bool(data.get("reset_cursor", False) or data.get("force", False))
    target_item_id = data.get("item_id")

    db = get_db()
    if target_item_id:
        items = db.execute("SELECT * FROM plaid_items WHERE item_id = ?", (target_item_id,)).fetchall()
    else:
        items = db.execute("SELECT * FROM plaid_items").fetchall()

    if not items:
        return jsonify({"error": "No Plaid bank items linked yet. Connect a bank first."}), 400

    total_acc = 0
    total_tx = 0
    item_errors = []
    for item in items:
        raw_access_token = decrypt_plaid_token(item["access_token"])
        acc_cnt, tx_cnt, err = _sync_plaid_accounts_and_transactions(
            raw_access_token,
            item["institution_name"],
            item["linked_by_partner_id"],
            item["item_id"],
            reset_cursor=reset_cursor,
        )
        total_acc += acc_cnt
        total_tx += tx_cnt
        if err:
            item_errors.append({
                "item_id": item["item_id"],
                "institution_name": item["institution_name"],
                "error": err,
                "requires_reauth": any(k in err for k in ["ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "ITEM_LOCKED", "USER_PERMISSION_REVOKED", "INVALID_CREDENTIALS"]),
            })

    return jsonify({
        "synced": True,
        "updated_accounts": total_acc,
        "imported_transactions": total_tx,
        "reset_cursor": reset_cursor,
        "item_errors": item_errors,
        "last_plaid_sync_at": datetime.now(timezone.utc).isoformat(),
    })


_PLAID_KEY_CACHE = {}


def verify_plaid_webhook(req) -> bool:
    """
    Cryptographically verifies Plaid webhook requests via JWT signature (Plaid-Verification header),
    request body hash matching, and timestamp freshness.
    """
    if not current_app.config.get("PLAID_VERIFY_WEBHOOKS", True):
        return True

    token = req.headers.get("Plaid-Verification")
    if not token:
        # In test mode or when Plaid secret is not configured, permit unverified calls unless header is present
        if current_app.config.get("TESTING") or not current_app.config.get("PLAID_SECRET"):
            return True
        return False

    try:
        parts = token.split(".")
        if len(parts) != 3:
            return False
        header_b64, payload_b64, signature_b64 = parts

        def b64url_decode(s: str) -> bytes:
            padding = "=" * ((4 - len(s) % 4) % 4)
            return base64.urlsafe_b64decode(s + padding)

        header = json.loads(b64url_decode(header_b64).decode("utf-8"))
        claims = json.loads(b64url_decode(payload_b64).decode("utf-8"))

        if header.get("alg") != "ES256":
            return False

        kid = header.get("kid")
        if not kid:
            return False

        # Validate timestamp within 5 minutes (300 seconds)
        iat = claims.get("iat")
        if not iat or abs(time.time() - float(iat)) > 300:
            return False

        # Validate body SHA-256
        body_sha = hashlib.sha256(req.get_data()).hexdigest()
        if claims.get("request_body_sha256") != body_sha:
            return False

        now = time.time()
        pub_key = None
        if kid in _PLAID_KEY_CACHE and _PLAID_KEY_CACHE[kid]["expires_at"] > now:
            pub_key = _PLAID_KEY_CACHE[kid]["key"]
        else:
            plaid_base = current_app.config.get("PLAID_BASE_URL", "https://production.plaid.com")
            client_id = current_app.config.get("PLAID_CLIENT_ID", "")
            secret = current_app.config.get("PLAID_SECRET", "")
            if not client_id or not secret:
                return False

            resp = requests.post(
                f"{plaid_base}/webhook_verification_key/get",
                json={"client_id": client_id, "secret": secret, "key_id": kid},
                timeout=10,
            )
            if resp.status_code != 200:
                return False
            key_data = resp.json().get("key", {})
            x_bytes = b64url_decode(key_data["x"])
            y_bytes = b64url_decode(key_data["y"])
            from cryptography.hazmat.primitives.asymmetric import ec
            pub_key = ec.EllipticCurvePublicKey.from_encoded_point(
                ec.SECP256R1(), b"\x04" + x_bytes + y_bytes
            )
            _PLAID_KEY_CACHE[kid] = {"key": pub_key, "expires_at": now + 86400}

        raw_sig = b64url_decode(signature_b64)
        if len(raw_sig) != 64:
            return False
        r = int.from_bytes(raw_sig[:32], "big")
        s = int.from_bytes(raw_sig[32:], "big")
        from cryptography.hazmat.primitives.asymmetric import utils
        from cryptography.hazmat.primitives import hashes
        der_sig = utils.encode_dss_signature(r, s)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False


@finance_bp.route("/plaid/webhook", methods=["POST"])
def plaid_webhook():
    """
    Public webhook receiver for Plaid asynchronous lifecycle events.
    Verifies Plaid JWT signature before processing events.
    Handles TRANSACTIONS updates (SYNC_UPDATES_AVAILABLE, DEFAULT_UPDATE, etc.)
    and ITEM errors (ITEM_LOGIN_REQUIRED).
    """
    if not verify_plaid_webhook(request):
        return jsonify({"error": "Plaid webhook verification failed"}), 401

    data = request.get_json(silent=True) or {}
    webhook_type = (data.get("webhook_type") or "").upper()
    webhook_code = (data.get("webhook_code") or "").upper()
    item_id = data.get("item_id")

    if not item_id:
        return jsonify({"received": True, "note": "No item_id provided"}), 200

    db = get_db()
    item = db.execute("SELECT * FROM plaid_items WHERE item_id = ?", (item_id,)).fetchone()
    if not item:
        return jsonify({"received": True, "note": "Item not found"}), 200

    if webhook_type == "TRANSACTIONS":
        raw_token = decrypt_plaid_token(item["access_token"])

        def _bg_webhook_sync(app_ctx, token, inst, partner, i_id):
            with app_ctx:
                _sync_plaid_accounts_and_transactions(token, inst, partner, i_id)
                bump_state_version(get_db())

        app_obj = current_app._get_current_object()
        threading.Thread(
            target=_bg_webhook_sync,
            args=(app_obj.app_context(), raw_token, item["institution_name"], item["linked_by_partner_id"], item_id),
            daemon=True,
        ).start()
        return jsonify({"received": True, "action": "sync_dispatched", "webhook_code": webhook_code}), 200

    elif webhook_type == "ITEM" and webhook_code == "ERROR":
        err_obj = data.get("error") or {}
        err_code = err_obj.get("error_code", "ITEM_ERROR")
        err_msg = err_obj.get("error_message", "Item error reported by Plaid")
        db.execute(
            "UPDATE plaid_items SET status = 'error', last_error_code = ?, last_error = ? WHERE item_id = ?",
            (err_code, err_msg, item_id),
        )
        bump_state_version(db)
        db.commit()
        return jsonify({"received": True, "action": "item_error_recorded", "error_code": err_code}), 200

    return jsonify({"received": True, "unhandled_type": webhook_type}), 200


@finance_bp.route("/plaid/auto-sync", methods=["POST"])
def auto_sync_plaid_items():
    """
    Background server action triggered on page load.
    If Plaid bank accounts are linked and haven't been synced in >= 12 hours,
    triggers a background sync (or synchronous if `background=False`).
    """
    data = request.get_json(silent=True) or {}
    run_in_background = bool(data.get("background", True))
    force = bool(data.get("force", False))

    db = get_db()
    items = [dict(r) for r in db.execute("SELECT * FROM plaid_items").fetchall()]
    if not items:
        return jsonify({
            "triggered": False,
            "reason": "no_linked_items",
            "last_plaid_sync_at": None,
        })

    last_sync_iso, hours_since, is_stale = _get_plaid_sync_freshness(db, max_age_hours=12.0)
    if not is_stale and not force:
        return jsonify({
            "triggered": False,
            "reason": "recently_synced",
            "last_plaid_sync_at": last_sync_iso,
            "hours_since_last_sync": hours_since,
        })

    # Stamp immediately so concurrent page loads don't trigger duplicate syncs
    now_iso = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_plaid_sync_at', ?)",
        (now_iso,),
    )
    db.commit()

    app_obj = current_app._get_current_object()

    def _perform_sync():
        with app_obj.app_context():
            bg_db = get_db()
            t_acc = 0
            t_tx = 0
            for item in items:
                try:
                    raw_token = decrypt_plaid_token(item["access_token"])
                    ac, tc, _ = _sync_plaid_accounts_and_transactions(
                        raw_token,
                        item["institution_name"],
                        item["linked_by_partner_id"],
                        item["item_id"],
                    )
                    t_acc += ac
                    t_tx += tc
                except Exception:
                    pass
            bump_state_version(bg_db)
            return t_acc, t_tx

    if run_in_background:
        t = threading.Thread(target=_perform_sync, daemon=True)
        t.start()
        return jsonify({
            "triggered": True,
            "background": True,
            "last_plaid_sync_at": now_iso,
            "previous_hours_since_sync": hours_since,
        })
    else:
        acc_cnt, tx_cnt = _perform_sync()
        return jsonify({
            "triggered": True,
            "background": False,
            "updated_accounts": acc_cnt,
            "imported_transactions": tx_cnt,
            "last_plaid_sync_at": now_iso,
            "previous_hours_since_sync": hours_since,
        })


@finance_bp.route("/plaid/items/<item_identifier>", methods=["DELETE"])
def delete_plaid_item(item_identifier: str):
    """
    Unlinks and removes a Plaid linked bank item.
    Deletes the item from plaid_items, removes its synced accounts, and purges
    all duplicate transactions and income entries imported for those accounts.
    """
    db = get_db()
    item = db.execute(
        "SELECT * FROM plaid_items WHERE id = ? OR item_id = ?",
        (item_identifier, item_identifier),
    ).fetchone()
    if not item:
        return jsonify({"error": "Plaid bank connection not found"}), 404

    base_url, client_id, secret = _plaid_headers_and_auth()
    # Attempt to de-register from Plaid API servers (best-effort)
    if client_id and secret and item["access_token"]:
        try:
            raw_access_token = decrypt_plaid_token(item["access_token"])
            requests.post(
                f"{base_url}/item/remove",
                json={"client_id": client_id, "secret": secret, "access_token": raw_access_token},
                timeout=10,
            )
        except Exception:
            pass

    # 1. First find accounts where item_id matches this item
    matched_acc_rows = db.execute(
        "SELECT id FROM accounts WHERE item_id = ?", (item["item_id"],)
    ).fetchall()
    matched_acc_ids = [r["id"] for r in matched_acc_rows]

    # 2. If no accounts have item_id, try fetching account IDs from Plaid using decrypted token
    if not matched_acc_ids and item["access_token"]:
        try:
            raw_access_token = decrypt_plaid_token(item["access_token"])
            acc_resp = requests.post(
                f"{base_url}/accounts/get",
                json={"client_id": client_id, "secret": secret, "access_token": raw_access_token},
                timeout=10,
            )
            if acc_resp.status_code == 200:
                p_acc_ids = [a["account_id"] for a in acc_resp.json().get("accounts", [])]
                if p_acc_ids:
                    ph = ",".join("?" * len(p_acc_ids))
                    matched_acc_ids = [
                        r["id"]
                        for r in db.execute(
                            f"SELECT id FROM accounts WHERE plaid_account_id IN ({ph})",
                            p_acc_ids,
                        ).fetchall()
                    ]
        except Exception:
            pass

    # 3. Fallback: if still no match and there are accounts matching this institution_name
    other_items = db.execute(
        "SELECT COUNT(*) AS cnt FROM plaid_items WHERE institution_name = ? AND id != ?",
        (item["institution_name"], item["id"]),
    ).fetchone()["cnt"]
    if not matched_acc_ids and other_items == 0:
        matched_acc_ids = [
            r["id"]
            for r in db.execute(
                "SELECT id FROM accounts WHERE institution_name = ?",
                (item["institution_name"],),
            ).fetchall()
        ]

    # Delete transactions, income_entries, and accounts belonging to this connection
    deleted_tx_cnt = 0
    deleted_inc_cnt = 0
    deleted_acc_cnt = len(matched_acc_ids)

    if matched_acc_ids:
        ph = ",".join("?" * len(matched_acc_ids))
        acc_rows_to_del = db.execute(
            f"SELECT * FROM accounts WHERE id IN ({ph})", matched_acc_ids
        ).fetchall()
        for ar in acc_rows_to_del:
            db.execute(
                """
                INSERT INTO deleted_accounts_blocklist (plaid_account_id, item_id, institution_name, name, subtype, mask)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ar["plaid_account_id"],
                    ar["item_id"] or item["item_id"],
                    ar["institution_name"] or item["institution_name"],
                    ar["name"],
                    ar["subtype"],
                    ar["mask"],
                ),
            )
        deleted_tx_cnt = db.execute(
            f"DELETE FROM transactions WHERE account_id IN ({ph})", matched_acc_ids
        ).rowcount
        deleted_inc_cnt = db.execute(
            f"DELETE FROM income_entries WHERE account_id IN ({ph})", matched_acc_ids
        ).rowcount
        db.execute(f"DELETE FROM accounts WHERE id IN ({ph})", matched_acc_ids)

    # Finally delete from plaid_items
    db.execute("DELETE FROM plaid_items WHERE id = ?", (item["id"],))
    db.commit()

    return jsonify({
        "unlinked": True,
        "item_id": item["item_id"],
        "institution_name": item["institution_name"],
        "deleted_accounts": deleted_acc_cnt,
        "deleted_transactions": deleted_tx_cnt,
        "deleted_income_entries": deleted_inc_cnt,
    })


@finance_bp.route("/gift-addon", methods=["GET", "PUT"])
def gift_addon_setting():
    db = get_db()
    if request.method == "GET":
        return jsonify({"gift_addon_enabled": is_gift_addon_enabled(db)})

    data = request.get_json(silent=True) or {}
    was_enabled = is_gift_addon_enabled(db)
    if "enabled" in data:
        new_enabled = bool(data["enabled"])
    else:
        new_enabled = not was_enabled

    db.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('gift_addon_enabled', ?)",
        ("1" if new_enabled else "0",),
    )
    db.commit()

    if new_enabled and not was_enabled:
        actor = getattr(g, "current_partner", None)
        actor_name = actor["name"] if actor else "A partner"
        actor_id = actor["id"] if actor else None
        for p_row in db.execute("SELECT id FROM partners").fetchall():
            create_notification(
                db,
                recipient_partner_id=p_row["id"],
                actor_partner_id=actor_id,
                notif_type="gift_addon_enabled",
                title="Gift Surprises Add-on Enabled",
                message=(
                    f"{actor_name} turned on the Gift Surprises add-on in Budget. "
                    "Gift transactions still count in all budget totals, but stay hidden from the other partner's ledger until the delivery date."
                ),
                link_tab="finance",
            )

    return jsonify({"gift_addon_enabled": new_enabled})


@finance_bp.route("/summary", methods=["GET"])
def finance_summary():
    db = get_db()
    actor = getattr(g, "current_partner", None)
    actor_id = actor["id"] if actor else None
    starting_ym = get_starting_budget_month(db)
    current_ym = max(date.today().strftime("%Y-%m"), starting_ym)
    raw_req_month = (request.args.get("month") or "").strip()[:7]
    selected_month = raw_req_month if len(raw_req_month) == 7 else current_ym
    include_all = request.args.get("include_all_months") == "true"
    accounts = []
    for r in db.execute(
        """
        SELECT a.*,
               p.name AS owner_partner_name,
               p.avatar_color AS owner_partner_color
        FROM accounts a
        LEFT JOIN partners p ON a.owner_partner_id = p.id
        ORDER BY a.type, a.subtype, a.name
        """
    ).fetchall():
        acc_d = dict(r)
        acc_d.update(classify_savings_account(acc_d))
        accounts.append(acc_d)

    household_partners = [
        dict(r)
        for r in db.execute(
            "SELECT id, name, email, avatar_color, monthly_fun_allowance FROM partners ORDER BY id"
        ).fetchall()
    ]
    month_budgets = _ensure_monthly_budgets_for_month(db, selected_month)

    all_transactions = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS effective_budget_month,
                   p.name AS partner_name,
                   p.avatar_color AS partner_color,
                   a.name AS account_name,
                   a.color AS account_color,
                   a.mask AS account_mask,
                   a.institution_name AS account_institution,
                   sa.name AS savings_account_name,
                   sa.color AS savings_account_color
            FROM transactions t
            LEFT JOIN partners p ON t.partner_id = p.id
            LEFT JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts sa ON t.savings_account_id = sa.id
            ORDER BY t.date DESC, t.id DESC
            """
        ).fetchall()
    ]

    # Do not auto-generate months prior to configured starting_ym
    month_set = {
        m
        for m in [
            starting_ym,
            selected_month,
            _shift_year_month(selected_month, 1),
            current_ym,
        ]
        if m >= starting_ym
    }
    splits_by_tx = {}
    for sr in db.execute(
        "SELECT id, transaction_id, category, amount, notes FROM transaction_splits ORDER BY id ASC"
    ).fetchall():
        splits_by_tx.setdefault(sr["transaction_id"], []).append({
            "id": sr["id"],
            "transaction_id": sr["transaction_id"],
            "category": sr["category"],
            "amount": round(float(sr["amount"]), 2),
            "notes": sr["notes"] or "",
        })

    tx_categories = set()
    for tx in all_transactions:
        tx["budget_month"] = tx["effective_budget_month"]
        tx["original_date_month"] = (tx["date"] or "")[:7]
        tx["previous_budget_month"] = _shift_year_month(tx["budget_month"], -1)
        tx["next_budget_month"] = _shift_year_month(tx["budget_month"], 1)
        raw_pmeta = tx.get("plaid_meta")
        if raw_pmeta:
            try:
                tx["plaid_details"] = json.loads(raw_pmeta)
            except Exception:
                tx["plaid_details"] = None
        else:
            tx["plaid_details"] = None
        tx["is_savings_spend"] = is_tx_savings_spend(tx)
        tx["is_cc_payment"] = is_tx_cc_payment(tx)
        tx["is_gift"] = bool(tx.get("is_gift"))
        tx["gift_reveal_date"] = (tx.get("gift_reveal_date") or "").strip()[:10]
        tx["gift_buyer_partner_id"] = tx.get("gift_buyer_partner_id")
        tx["is_gift_revealed"] = bool(
            tx["is_gift"]
            and tx["gift_reveal_date"]
            and date.today().isoformat() >= tx["gift_reveal_date"]
        )
        tx_splits = splits_by_tx.get(tx["id"], [])
        tx["splits"] = tx_splits
        tx["is_split"] = bool(tx.get("is_split")) or len(tx_splits) > 0
        if tx["budget_month"] and tx["budget_month"] >= starting_ym:
            month_set.add(tx["budget_month"])
        if not tx["is_savings_spend"] and not tx["is_cc_payment"]:
            if tx["is_split"] and tx_splits:
                for sp in tx_splits:
                    if sp.get("category") and sp.get("category").strip().lower() not in NON_BUDGET_CATEGORIES:
                        tx_categories.add(sp["category"])
            elif tx.get("category") and tx.get("category").strip().lower() not in NON_BUDGET_CATEGORIES:
                tx_categories.add(tx["category"])

    # Also include any months from monthly_budgets and income_entries (>= starting_ym)
    for mb_row in db.execute("SELECT DISTINCT budget_month FROM monthly_budgets WHERE is_active = 1").fetchall():
        if mb_row["budget_month"] and mb_row["budget_month"] >= starting_ym:
            month_set.add(mb_row["budget_month"])

    all_income_entries = [
        dict(r)
        for r in db.execute(
            """
            SELECT i.*,
                   COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) AS effective_budget_month,
                   p.name AS partner_name,
                   p.avatar_color AS partner_color,
                   a.name AS account_name,
                   a.color AS account_color,
                   a.mask AS account_mask,
                   a.institution_name AS account_institution
            FROM income_entries i
            LEFT JOIN partners p ON i.partner_id = p.id
            LEFT JOIN accounts a ON i.account_id = a.id
            ORDER BY i.date DESC, i.id DESC
            """
        ).fetchall()
    ]

    income_by_month = {}
    expected_by_month = {}
    recurring_by_month = {}
    variable_by_month = {}
    returns_by_month = {}
    transfers_by_month = {}

    for inc in all_income_entries:
        ym = inc["effective_budget_month"]
        inc["budget_month"] = ym
        itype = (inc.get("income_type") or "payroll").strip().lower()
        amt = float(inc["amount"] or 0.0)
        exp = float(inc["expected_monthly_amount"]) if inc.get("expected_monthly_amount") is not None else amt

        is_real = is_real_earned_income(itype)
        is_ret = is_return_refund(itype)
        is_trans = is_transfer_or_cc_payment(itype)
        inc["is_real_income"] = is_real
        inc["is_return"] = is_ret
        inc["is_transfer_or_cc"] = is_trans

        if ym:
            if ym >= starting_ym:
                month_set.add(ym)
            if is_real:
                income_by_month[ym] = income_by_month.get(ym, 0.0) + amt
                expected_by_month[ym] = expected_by_month.get(ym, 0.0) + exp
                if itype in ["paycheck", "payroll"]:
                    recurring_by_month[ym] = recurring_by_month.get(ym, 0.0) + amt
                else:
                    variable_by_month[ym] = variable_by_month.get(ym, 0.0) + amt
            elif is_ret:
                returns_by_month[ym] = returns_by_month.get(ym, 0.0) + amt
            elif is_trans:
                transfers_by_month[ym] = transfers_by_month.get(ym, 0.0) + amt

    month_income_entries = [inc for inc in all_income_entries if inc["budget_month"] == selected_month]
    month_returns = [inc for inc in month_income_entries if inc["is_return"]]
    month_transfers = [inc for inc in month_income_entries if inc["is_transfer_or_cc"]]

    total_monthly_income = round(income_by_month.get(selected_month, 0.0), 2)
    total_monthly_returns = round(sum(float(inc["amount"] or 0.0) for inc in month_returns), 2)
    total_cc_payments = round(sum(float(inc["amount"] or 0.0) for inc in month_transfers if "cc" in (inc.get("income_type") or "")), 2)
    total_transfers = round(sum(float(inc["amount"] or 0.0) for inc in month_transfers if "transfer" in (inc.get("income_type") or "")), 2)

    returns_by_cat = {}
    for ret in month_returns:
        rcat = (ret.get("category") or "").strip()
        if rcat:
            returns_by_cat[rcat] = returns_by_cat.get(rcat, 0.0) + float(ret["amount"] or 0.0)

    prev_ym = _shift_year_month(selected_month, -1)
    previous_month_income = round(income_by_month.get(prev_ym, 0.0), 2)
    active_income_months = [v for v in income_by_month.values() if v > 0]
    average_monthly_income = (
        round(sum(active_income_months) / len(active_income_months), 2)
        if active_income_months
        else 0.0
    )
    expected_monthly_income = round(
        expected_by_month.get(selected_month, average_monthly_income or previous_month_income),
        2,
    )

    # Compute Auto Projected Monthly Income based on previous months (< selected_month, up to trailing 6 active months)
    prior_active_yms = sorted(
        [ym for ym, tot in income_by_month.items() if ym < selected_month and tot > 0]
    )[-6:]
    if prior_active_yms:
        prior_totals = [round(income_by_month[ym], 2) for ym in prior_active_yms]
        auto_projected_income = round(sum(prior_totals) / len(prior_totals), 2)
        projected_recurring_income = round(
            sum(recurring_by_month.get(ym, 0.0) for ym in prior_active_yms) / len(prior_active_yms),
            2,
        )
        projected_variable_income = round(
            sum(variable_by_month.get(ym, 0.0) for ym in prior_active_yms) / len(prior_active_yms),
            2,
        )
        projected_income_min = round(min(prior_totals), 2)
        projected_income_max = round(max(prior_totals), 2)
        projected_income_months_used = [
            {"month": ym, "total_income": round(income_by_month[ym], 2)}
            for ym in prior_active_yms
        ]
    else:
        # Fallback if no prior months have logged income yet: use current expected or multi-month average
        fallback_proj = expected_monthly_income or average_monthly_income or total_monthly_income
        auto_projected_income = round(fallback_proj, 2)
        projected_recurring_income = round(recurring_by_month.get(selected_month, fallback_proj), 2)
        projected_variable_income = round(variable_by_month.get(selected_month, 0.0), 2)
        projected_income_min = auto_projected_income
        projected_income_max = auto_projected_income
        projected_income_months_used = []

    # Check for custom projected income override
    proj_row = db.execute(
        "SELECT custom_projected_income FROM monthly_income_projections WHERE budget_month = ?",
        (selected_month,),
    ).fetchone()
    if proj_row and proj_row["custom_projected_income"] is not None and float(proj_row["custom_projected_income"]) > 0:
        custom_projected_income = round(float(proj_row["custom_projected_income"]), 2)
        projected_monthly_income = custom_projected_income
        is_custom_projection = True
    else:
        custom_projected_income = None
        projected_monthly_income = auto_projected_income
        is_custom_projection = False

    income_vs_projected = round(total_monthly_income - projected_monthly_income, 2)
    income_vs_projected_pct = (
        round((income_vs_projected / projected_monthly_income) * 100, 1)
        if projected_monthly_income > 0
        else 0.0
    )

    income_fluctuation_vs_prev = round(total_monthly_income - previous_month_income, 2)
    income_fluctuation_vs_prev_pct = (
        round((income_fluctuation_vs_prev / previous_month_income) * 100, 1)
        if previous_month_income > 0
        else 0.0
    )
    income_fluctuation_vs_expected = round(total_monthly_income - expected_monthly_income, 2)
    income_fluctuation_vs_avg = round(total_monthly_income - average_monthly_income, 2)

    month_transactions = [
        tx for tx in all_transactions if tx["budget_month"] == selected_month
    ]
    budget_month_transactions = [
        tx for tx in month_transactions if not tx["is_savings_spend"] and not tx["is_cc_payment"]
    ]
    savings_month_transactions = [
        tx for tx in month_transactions if tx["is_savings_spend"]
    ]
    cc_payment_transactions = [
        tx for tx in month_transactions if tx["is_cc_payment"]
    ]

    total_cash = sum(a["balance_current"] for a in accounts if a["type"] == "depository")
    total_credit_used = sum(a["balance_current"] for a in accounts if a["type"] == "credit")

    spend_by_category = {}
    for tx in budget_month_transactions:
        if tx.get("is_split") and tx.get("splits"):
            for sp in tx["splits"]:
                sp_cat = sp["category"]
                if sp_cat and sp_cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                    spend_by_category[sp_cat] = spend_by_category.get(sp_cat, 0.0) + float(sp["amount"])
        elif not tx.get("is_split"):
            cat = tx.get("category") or ""
            if cat and cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                spend_by_category[cat] = spend_by_category.get(cat, 0.0) + float(tx["amount"])

    rollover_data = _compute_rollover_data(
        db, selected_month, all_transactions, all_income_entries
    )
    ro_by_cat = rollover_data["by_category"]
    ro_ledgers = rollover_data["ledgers"]
    allow_ro_map = rollover_data["allow_rollover_map"]

    enriched_budgets = []
    total_budget_limit = 0.0
    total_budget_spent = 0.0
    total_budget_gross_spent = 0.0
    cat_type_map_summary = _get_category_type_map(db)
    for b in month_budgets:
        cat_name = b["category"]
        cat_type = _resolve_category_type(cat_name, cat_type_map_summary)
        is_sav_cat = cat_type == "savings"
        gross_spent = round(spend_by_category.get(cat_name, 0.0), 2)
        cat_returns = round(returns_by_cat.get(cat_name, 0.0), 2)
        net_spent = round(max(0.0, gross_spent - cat_returns), 2)
        limit_val = round(float(b["monthly_limit"]), 2)
        total_budget_limit += limit_val
        if not is_sav_cat:
            total_budget_gross_spent += gross_spent
            total_budget_spent += net_spent

        allow_ro = bool(
            b.get("allow_rollover")
            or allow_ro_map.get(cat_name, False)
            or is_spending_money_category(cat_name)
        )
        ro_info = ro_by_cat.get(cat_name, {})
        rollover_in = round(float(ro_info.get("rollover_in", 0.0)), 2) if allow_ro else 0.0
        rollover_out = (
            round(float(ro_info.get("rollover_out", limit_val - net_spent)), 2)
            if allow_ro
            else round(limit_val - net_spent, 2)
        )
        spent_from_rollover = (
            round(float(ro_info.get("spent_from_rollover", 0.0)), 2) if allow_ro else 0.0
        )
        is_using_rollover = bool(ro_info.get("is_using_rollover", False)) if allow_ro else False
        is_in_debt = (
            False
            if is_sav_cat
            else (
                bool(ro_info.get("is_in_debt", False))
                if allow_ro
                else bool(net_spent > limit_val and limit_val > 0)
            )
        )
        is_savings_goal_exceeded = bool(is_sav_cat and net_spent > limit_val and limit_val > 0)
        effective_available = (
            round(float(ro_info.get("effective_available", limit_val + rollover_in)), 2)
            if allow_ro
            else limit_val
        )
        effective_remaining = (
            round(float(ro_info.get("effective_remaining", rollover_out)), 2)
            if allow_ro
            else round(limit_val - net_spent, 2)
        )

        if allow_ro and rollover_in < 0 and limit_val > 0:
            pct = round(((net_spent + abs(rollover_in)) / limit_val) * 100, 1)
        elif limit_val > 0:
            pct = round((net_spent / limit_val) * 100, 1)
        else:
            pct = 100.0 if (net_spent > 0 or (allow_ro and rollover_in < 0)) else 0.0

        enriched_budgets.append({
            **b,
            "monthly_limit": limit_val,
            "allow_rollover": allow_ro,
            "category_type": cat_type,
            "is_savings_category": is_sav_cat,
            "is_savings_goal_exceeded": is_savings_goal_exceeded,
            "gross_spent": gross_spent,
            "returns_credited": cat_returns,
            "spent": net_spent,
            "remaining": round(limit_val - net_spent, 2),
            "rollover_in": rollover_in,
            "rollover_out": rollover_out,
            "spent_from_rollover": spent_from_rollover,
            "effective_available": effective_available,
            "effective_remaining": effective_remaining,
            "is_using_rollover": is_using_rollover,
            "is_in_debt": is_in_debt,
            "utilization_pct": max(0.0, pct),
        })

    cat_mgmt = _build_category_management_payload(
        db, selected_month, month_budgets, month_transactions, all_transactions
    )
    all_categories = cat_mgmt["active_categories"]

    # Build dedicated "{user}'s Spending Money" summary & accumulated rollover ledger for each partner
    partner_spending_money = []
    for p in household_partners:
        sm_cat = resolve_partner_spending_money_category(db, p["name"])
        ro_info = ro_by_cat.get(sm_cat, {})
        sm_ledger = ro_ledgers.get(sm_cat, [])
        sm_limit = round(float(ro_info.get("monthly_limit", 0.0)), 2)
        sm_gross = round(float(ro_info.get("gross_spent", 0.0)), 2)
        sm_ret = round(float(ro_info.get("returns_credited", 0.0)), 2)
        sm_spent = round(float(ro_info.get("spent", 0.0)), 2)
        sm_r_in = round(float(ro_info.get("rollover_in", 0.0)), 2)
        sm_r_out = round(float(ro_info.get("rollover_out", sm_limit - sm_spent)), 2)
        sm_spent_from_ro = round(float(ro_info.get("spent_from_rollover", 0.0)), 2)
        sm_using_ro = bool(ro_info.get("is_using_rollover", False))
        sm_in_debt = bool(ro_info.get("is_in_debt", False))
        sm_eff_avail = round(float(ro_info.get("effective_available", sm_limit + sm_r_in)), 2)
        sm_eff_rem = round(float(ro_info.get("effective_remaining", sm_r_out)), 2)
        if sm_r_in < 0 and sm_limit > 0:
            sm_pct = round(((sm_spent + abs(sm_r_in)) / sm_limit) * 100, 1)
        elif sm_limit > 0:
            sm_pct = round((sm_spent / sm_limit) * 100, 1)
        else:
            sm_pct = 100.0 if (sm_spent > 0 or sm_r_in < 0) else 0.0

        sm_txs = []
        for tx in all_transactions:
            if tx["is_savings_spend"] or tx["is_cc_payment"]:
                continue
            if tx.get("is_split") and tx.get("splits"):
                for sp in tx["splits"]:
                    if (sp.get("category") or "").strip() == sm_cat:
                        sm_txs.append({
                            **tx,
                            "amount": round(float(sp["amount"]), 2),
                            "category": sm_cat,
                            "notes": sp.get("notes") or tx.get("notes") or "",
                            "is_split_allocation": True,
                            "parent_amount": round(float(tx["amount"]), 2),
                        })
            elif (tx.get("category") or "").strip() == sm_cat:
                sm_txs.append(tx)

        partner_spending_money.append({
            "partner_id": p["id"],
            "partner_name": p["name"],
            "avatar_color": p.get("avatar_color") or "#ec4899",
            "category": sm_cat,
            "allow_rollover": True,
            "is_budgeted": sm_limit > 0,
            "monthly_limit": sm_limit,
            "rollover_in": sm_r_in,
            "gross_spent": sm_gross,
            "returns_credited": sm_ret,
            "spent": sm_spent,
            "spent_from_rollover": sm_spent_from_ro,
            "month_delta": round(sm_limit - sm_spent, 2),
            "rollover_out": sm_r_out,
            "effective_available": sm_eff_avail,
            "effective_remaining": sm_eff_rem,
            "utilization_pct": max(0.0, sm_pct),
            "is_using_rollover": sm_using_ro,
            "is_in_debt": sm_in_debt,
            "rollover_ledger": sm_ledger,
            "transactions": [t for t in sm_txs if not _is_gift_hidden_for_partner(t, actor_id)],
            "month_transactions": [
                t
                for t in sm_txs
                if t.get("budget_month") == selected_month
                and not _is_gift_hidden_for_partner(t, actor_id)
            ],
        })

    # Mark each transaction with whether its category is currently tracked in its budget month
    tracked_cat_names = {b["category"] for b in enriched_budgets}
    for tx in all_transactions:
        if tx["is_savings_spend"] or tx["is_cc_payment"]:
            tx["is_category_tracked"] = True
        elif tx.get("is_split"):
            if tx.get("splits"):
                tx["is_category_tracked"] = all(sp.get("category") in tracked_cat_names for sp in tx["splits"])
            else:
                tx["is_category_tracked"] = True
        else:
            tx["is_category_tracked"] = tx.get("category") in tracked_cat_names

    savings_category_gross = 0.0
    savings_category_returns = 0.0
    for cat_name_k, gross_val in spend_by_category.items():
        if _resolve_category_type(cat_name_k, cat_type_map_summary) == "savings":
            savings_category_gross += float(gross_val or 0.0)
            savings_category_returns += float(returns_by_cat.get(cat_name_k, 0.0) or 0.0)
    savings_category_gross = round(savings_category_gross, 2)
    savings_category_returns = round(savings_category_returns, 2)
    savings_category_contributed = round(max(0.0, savings_category_gross - savings_category_returns), 2)

    total_rollover_spent = round(
        sum(
            float(ro_info.get("spent_from_rollover", 0.0))
            for cat_k, ro_info in ro_by_cat.items()
            if ro_info.get("allow_rollover")
            and _resolve_category_type(cat_k, cat_type_map_summary) != "savings"
        ),
        2,
    )
    allocated_savings_gross = round(
        sum(
            amt
            for cat, amt in spend_by_category.items()
            if _resolve_category_type(cat, cat_type_map_summary) == "savings"
        ),
        2,
    )
    allocated_savings_returns = round(
        sum(
            amt
            for cat, amt in returns_by_cat.items()
            if _resolve_category_type(cat, cat_type_map_summary) == "savings"
        ),
        2,
    )
    allocated_to_savings = round(max(0.0, allocated_savings_gross - allocated_savings_returns), 2)

    expense_gross_sum = 0.0
    for tx in budget_month_transactions:
        if tx.get("is_split") and tx.get("splits"):
            for sp in tx["splits"]:
                sp_cat = sp.get("category") or ""
                if _resolve_category_type(sp_cat, cat_type_map_summary) != "savings":
                    expense_gross_sum += float(sp["amount"])
        else:
            tx_cat = tx.get("category") or ""
            if _resolve_category_type(tx_cat, cat_type_map_summary) != "savings":
                expense_gross_sum += float(tx["amount"])

    total_gross_spent = round(expense_gross_sum, 2)
    expense_returns = round(max(0.0, total_monthly_returns - allocated_savings_returns), 2)
    total_savings_spent = round(sum(float(t["amount"]) for t in savings_month_transactions), 2)
    total_cc_payments_spent = round(sum(float(t["amount"]) for t in cc_payment_transactions), 2)
    # Net monthly spent subtracts expense returns AND spent_from_rollover (and excludes "Savings" category allocations)
    # so equilibrium is maintained and allocating to Savings or spending saved rollover never triggers overspending alerts
    total_monthly_spent = round(max(0.0, total_gross_spent - expense_returns - total_rollover_spent), 2)
    net_monthly_cashflow = round(total_monthly_income - total_monthly_spent, 2)
    buffer_money = round(max(0.0, net_monthly_cashflow - allocated_to_savings), 2)
    allocated_savings_rate_pct = (
        round((allocated_to_savings / total_monthly_income) * 100, 1)
        if total_monthly_income > 0
        else 0.0
    )
    unallocated_income = round(total_monthly_income - total_budget_limit, 2)
    projected_net_cashflow = round(projected_monthly_income - total_monthly_spent, 2)
    projected_unallocated_income = round(projected_monthly_income - total_budget_limit, 2)

    # Balanced Budget & Overlap Analysis (Projected Income max, Grey Savings at end, Expense Budgets & Actual Spend)
    savings_budget_limit = round(
        sum(
            float(b["monthly_limit"])
            for b in month_budgets
            if _resolve_category_type(b.get("category") or "", cat_type_map_summary) == "savings"
        ),
        2,
    )
    expense_budget_limit = round(max(0.0, total_budget_limit - savings_budget_limit), 2)
    unallocated_projected_savings = round(max(0.0, projected_monthly_income - total_budget_limit), 2)
    projected_savings_reserve = round(savings_budget_limit + unallocated_projected_savings, 2)
    savings_zone_start = round(max(0.0, projected_monthly_income - projected_savings_reserve), 2)

    savings_goal_exceeded = bool(
        savings_budget_limit > 0 and savings_category_contributed > savings_budget_limit
    )
    savings_goal_exceeded_amount = (
        round(max(0.0, savings_category_contributed - savings_budget_limit), 2)
        if savings_goal_exceeded
        else 0.0
    )

    budget_exceeds_projected_income = bool(
        projected_monthly_income > 0 and total_budget_limit > projected_monthly_income
    )
    budget_over_projected_amount = (
        round(max(0.0, total_budget_limit - projected_monthly_income), 2)
        if projected_monthly_income > 0
        else 0.0
    )
    budget_exceeds_actual_income = bool(total_budget_limit > total_monthly_income)
    budget_over_actual_amount = round(max(0.0, total_budget_limit - total_monthly_income), 2)

    spent_exceeds_projected_income = bool(
        projected_monthly_income > 0 and total_monthly_spent > projected_monthly_income
    )
    spent_over_projected_amount = (
        round(max(0.0, total_monthly_spent - projected_monthly_income), 2)
        if projected_monthly_income > 0
        else 0.0
    )
    spent_dipping_into_savings = bool(
        projected_monthly_income > 0
        and projected_savings_reserve > 0
        and total_monthly_spent > savings_zone_start
    )
    spent_dipping_into_savings_amount = (
        round(max(0.0, total_monthly_spent - savings_zone_start), 2)
        if spent_dipping_into_savings
        else 0.0
    )
    is_balanced_budget = bool(
        projected_monthly_income > 0
        and total_budget_limit <= projected_monthly_income
        and not spent_dipping_into_savings
        and not spent_exceeds_projected_income
    )

    # Month close eligibility & status
    is_eligible, days_until_eligible, notif_date_str = get_month_close_eligibility(selected_month)
    closed_row = db.execute(
        """
        SELECT cm.*, p.name AS closed_by_partner_name
        FROM closed_months cm
        LEFT JOIN partners p ON cm.closed_by_partner_id = p.id
        WHERE cm.budget_month = ?
        """,
        (selected_month,),
    ).fetchone()
    leftover_info = _compute_month_leftover_data(db, selected_month)

    # Check for month close notification triggers
    check_and_create_month_close_notifications(db)

    visible_month_transactions = [
        tx for tx in month_transactions if not _is_gift_hidden_for_partner(tx, actor_id)
    ]
    visible_all_transactions = [
        tx for tx in all_transactions if not _is_gift_hidden_for_partner(tx, actor_id)
    ]
    visible_savings_transactions = [
        tx for tx in savings_month_transactions if not _is_gift_hidden_for_partner(tx, actor_id)
    ]

    expense_budget_spent = round(
        sum(
            float(b["spent"])
            for b in enriched_budgets
            if not b.get("is_savings_category")
        ),
        2,
    )

    return jsonify({
        "gift_addon_enabled": is_gift_addon_enabled(db),
        "starting_budget_month": starting_ym,
        "selected_month": selected_month,
        "current_calendar_month": current_ym,
        "previous_month": prev_ym,
        "next_month": _shift_year_month(selected_month, 1),
        "available_months": sorted(month_set, reverse=True),
        "all_categories": all_categories,
        "categories_catalog": cat_mgmt["categories_catalog"],
        "untracked_categories": cat_mgmt["untracked_categories"],
        "untracked_count": cat_mgmt["untracked_count"],
        "untracked_with_spend_count": cat_mgmt["untracked_with_spend_count"],
        "untracked_tx_count": cat_mgmt["untracked_tx_count"],
        "untracked_tx_spent": cat_mgmt["untracked_tx_spent"],
        "untracked_monthly_spent": cat_mgmt["untracked_monthly_spent"],
        "net_cash": round(total_cash, 2),
        "credit_balance": round(total_credit_used, 2),
        "net_liquid": round(total_cash - total_credit_used, 2),
        "total_monthly_budget": round(total_budget_limit, 2),
        "expense_budget_limit": expense_budget_limit,
        "savings_budget_limit": savings_budget_limit,
        "savings_category_contributed": savings_category_contributed,
        "savings_goal_exceeded": savings_goal_exceeded,
        "savings_goal_exceeded_amount": savings_goal_exceeded_amount,
        "projected_savings_reserve": projected_savings_reserve,
        "savings_zone_start": savings_zone_start,
        "budget_exceeds_projected_income": budget_exceeds_projected_income,
        "budget_over_projected_amount": budget_over_projected_amount,
        "budget_exceeds_actual_income": budget_exceeds_actual_income,
        "budget_over_actual_amount": budget_over_actual_amount,
        "spent_exceeds_projected_income": spent_exceeds_projected_income,
        "spent_over_projected_amount": spent_over_projected_amount,
        "spent_dipping_into_savings": spent_dipping_into_savings,
        "spent_dipping_into_savings_amount": spent_dipping_into_savings_amount,
        "is_balanced_budget": is_balanced_budget,
        "total_monthly_spent": total_monthly_spent,
        "total_gross_spent": total_gross_spent,
        "total_rollover_spent": total_rollover_spent,
        "total_savings_spent": total_savings_spent,
        "savings_spend_count": len(savings_month_transactions),
        "savings_transactions": visible_savings_transactions,
        "total_monthly_returns": total_monthly_returns,
        "total_cc_payments": total_cc_payments,
        "total_cc_payments_spent": total_cc_payments_spent,
        "cc_payment_spend_count": len(cc_payment_transactions),
        "total_transfers": total_transfers,
        "budgeted_categories_spent": round(max(0.0, expense_budget_spent - total_rollover_spent), 2),
        "total_monthly_income": total_monthly_income,
        "expected_monthly_income": expected_monthly_income,
        "previous_month_income": previous_month_income,
        "average_monthly_income": average_monthly_income,
        "projected_monthly_income": projected_monthly_income,
        "auto_projected_income": auto_projected_income,
        "custom_projected_income": custom_projected_income,
        "is_custom_projection": is_custom_projection,
        "projected_recurring_income": projected_recurring_income,
        "projected_variable_income": projected_variable_income,
        "projected_income_min": projected_income_min,
        "projected_income_max": projected_income_max,
        "projected_income_months_used": projected_income_months_used,
        "projected_income_months_count": len(projected_income_months_used),
        "income_vs_projected": income_vs_projected,
        "income_vs_projected_pct": income_vs_projected_pct,
        "projected_net_cashflow": projected_net_cashflow,
        "projected_unallocated_income": projected_unallocated_income,
        "income_fluctuation_vs_prev": income_fluctuation_vs_prev,
        "income_fluctuation_vs_prev_pct": income_fluctuation_vs_prev_pct,
        "income_fluctuation_vs_expected": income_fluctuation_vs_expected,
        "income_fluctuation_vs_avg": income_fluctuation_vs_avg,
        "net_monthly_cashflow": net_monthly_cashflow,
        "allocated_to_savings": allocated_to_savings,
        "buffer_money": buffer_money,
        "buffer_swept_to_savings": leftover_info["buffer_swept_to_savings"],
        "allocated_savings_rate_pct": allocated_savings_rate_pct,
        "unallocated_income": unallocated_income,
        "income_entries": all_income_entries if include_all else month_income_entries,
        "accounts": accounts,
        "partners": household_partners,
        "partner_spending_money": partner_spending_money,
        "rollover_ledgers": ro_ledgers,
        "budgets": enriched_budgets,
        "transactions": visible_all_transactions if include_all else visible_month_transactions,
        "month_transaction_count": len(visible_month_transactions),
        "total_transaction_count": len(visible_all_transactions),
        "month_close": {
            "budget_month": selected_month,
            "is_closed": bool(closed_row),
            "closed_at": closed_row["closed_at"] if closed_row else None,
            "closed_by_partner_name": closed_row["closed_by_partner_name"] if closed_row else None,
            "is_eligible": is_eligible,
            "days_until_eligible": days_until_eligible,
            "notification_date": notif_date_str,
            "leftover_amount": leftover_info["total_leftover"],
            "recommended_savings_transfer": leftover_info["recommended_savings_transfer"],
            "remaining_savings_transfer": leftover_info["remaining_savings_transfer"],
            "savings_transfer_target_met": leftover_info["savings_transfer_target_met"],
            "cushion_excess_saved": leftover_info["cushion_excess_saved"],
            "allocated_to_savings": leftover_info["allocated_to_savings"],
            "buffer_money": leftover_info["buffer_money"],
            "buffer_swept_to_savings": leftover_info["buffer_swept_to_savings"],
            "allocated_savings_rate_pct": leftover_info["allocated_savings_rate_pct"],
            "leftover_categories": leftover_info["leftover_categories"],
            "rollover_categories": leftover_info["rollover_categories"],
            "transferred_to_savings": bool(closed_row and closed_row["transferred_to_savings"]),
            "has_recap": bool(closed_row and closed_row["recap_data"]),
        },
    })


@finance_bp.route("/month-close-status", methods=["GET"])
def month_close_status():
    """
    Returns the close status, eligibility, leftover transfer amount, and tasks for a given month.
    """
    db = get_db()
    current_ym = max(date.today().strftime("%Y-%m"), get_starting_budget_month(db))
    raw_req_month = (request.args.get("month") or "").strip()[:7]
    selected_month = raw_req_month if len(raw_req_month) == 7 else current_ym

    # Run notification trigger check
    check_and_create_month_close_notifications(db)

    is_eligible, days_until_eligible, notif_date_str = get_month_close_eligibility(selected_month)
    closed_row = db.execute(
        """
        SELECT cm.*, p.name AS closed_by_partner_name
        FROM closed_months cm
        LEFT JOIN partners p ON cm.closed_by_partner_id = p.id
        WHERE cm.budget_month = ?
        """,
        (selected_month,),
    ).fetchone()

    leftover_info = _compute_month_leftover_data(db, selected_month)

    # Check pending transactions in selected_month
    pending_count = db.execute(
        """
        SELECT COUNT(*) AS cnt FROM transactions
        WHERE COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) = ? AND is_pending = 1
        """,
        (selected_month,),
    ).fetchone()["cnt"]

    # Check untracked categories with spending in selected_month
    month_budgets = _ensure_monthly_budgets_for_month(db, selected_month)
    tracked_cats = {b["category"].lower() for b in month_budgets}
    all_month_txs = db.execute(
        """
        SELECT category, amount FROM transactions
        WHERE COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) = ?
        AND is_savings_spend = 0 AND is_cc_payment = 0
        """,
        (selected_month,),
    ).fetchall()
    untracked_spend_count = sum(1 for t in all_month_txs if (t["category"] or "").strip().lower() not in tracked_cats and (t["category"] or "").strip().lower() not in NON_BUDGET_CATEGORIES)

    # Check account balance snapshots in selected_month
    snapshots_count = db.execute(
        "SELECT COUNT(*) AS cnt FROM account_balance_snapshots WHERE snapshot_month = ?",
        (selected_month,),
    ).fetchone()["cnt"]

    # Savings accounts list for leftover transfer destination
    savings_accounts = [
        dict(r)
        for r in db.execute(
            """
            SELECT id, name, official_name, subtype, mask, balance_current, color
            FROM accounts
            WHERE type = 'depository' AND (subtype = 'savings' OR is_savings_account = 1 OR LOWER(name) LIKE '%saving%')
            ORDER BY name
            """
        ).fetchall()
    ]

    is_closed = bool(closed_row)
    transferred = bool(closed_row and closed_row["transferred_to_savings"])

    rem_transfer = leftover_info["remaining_savings_transfer"]
    target_met = leftover_info["savings_transfer_target_met"]
    cushion_extra = leftover_info["cushion_excess_saved"]
    rec_transfer = leftover_info["recommended_savings_transfer"]
    alloc_sav = leftover_info["allocated_to_savings"]

    tasks = [
        {
            "id": "pending_txs",
            "title": "Pending bank transactions",
            "status": "completed" if pending_count == 0 else "info",
            "count": pending_count,
            "details": (
                "All transactions have posted to your accounts."
                if pending_count == 0
                else f"{pending_count} pending transaction(s) await bank settlement — you can close now; we'll notify you to reopen if any settle higher than authorized."
            ),
        },
        {
            "id": "untracked_spending",
            "title": "Categorize unbudgeted spending",
            "status": "completed" if untracked_spend_count == 0 else "action_needed",
            "count": untracked_spend_count,
            "details": "All expenses are assigned to tracked budget categories." if untracked_spend_count == 0 else f"{untracked_spend_count} transaction(s) in unbudgeted categories.",
        },
        {
            "id": "transfer_leftover",
            "title": (
                f"Savings transfer target met (${alloc_sav:.2f} allocated)"
                if (target_met and alloc_sav > 0)
                else (
                    f"Transfer remaining ${rem_transfer:.2f} surplus to savings (or keep buffer)"
                    if (rem_transfer > 0 and alloc_sav > 0)
                    else f"Transfer ${rem_transfer:.2f} surplus to savings (or keep buffer)"
                )
            ),
            "status": "completed"
            if (transferred or target_met or rem_transfer <= 0)
            else "action_needed",
            "amount": rem_transfer,
            "details": (
                f"You already allocated ${alloc_sav:.2f} to Savings (exceeding the ${rec_transfer:.2f} recommended transfer by +${cushion_extra:.2f} — unlocking Change under the cushions!)."
                if cushion_extra > 0
                else (
                    f"You met your ${rec_transfer:.2f} recommended savings transfer (${alloc_sav:.2f} allocated to Savings • ${leftover_info['buffer_money']:.2f} kept as Buffer Money)."
                    if (target_met and alloc_sav > 0)
                    else (
                        f"${alloc_sav:.2f} allocated so far toward ${rec_transfer:.2f} recommended transfer (${rem_transfer:.2f} remaining, or keep in checking as Buffer Money)."
                        if alloc_sav > 0
                        else (
                            f"Move up to ${leftover_info['total_leftover']:.2f} unspent budget + ${leftover_info['excess_income']:.2f} excess income into your Savings category (any unallocated surplus stays in checking as Buffer Money)."
                            if leftover_info["excess_income"] > 0
                            else (
                                f"Move unspent ${leftover_info['total_leftover']:.2f} from non-rollover categories into your Savings category, or keep a portion in checking as Buffer Money."
                                if leftover_info["total_leftover"] > 0
                                else "No leftover budget surplus this month."
                            )
                        )
                    )
                )
            ),
        },
        {
            "id": "partner_rollovers",
            "title": "Confirm partner spending money carryovers",
            "status": "completed",
            "details": "Rollover balances carry forward automatically into next month's budget.",
        },
        {
            "id": "balance_snapshots",
            "title": "Record end-of-month account balances",
            "status": "completed" if snapshots_count > 0 else "action_needed",
            "count": snapshots_count,
            "details": "Balances captured for long-term MoM and YoY tracking." if snapshots_count > 0 else "No balance snapshots recorded yet for this month.",
        },
    ]

    recap_obj = _build_algorithmic_month_recap(db, selected_month)
    if is_closed:
        try:
            db.execute(
                "UPDATE closed_months SET recap_data = ? WHERE budget_month = ?",
                (json.dumps(recap_obj), selected_month),
            )
            db.commit()
        except Exception:
            pass

    try:
        y, m = int(selected_month[:4]), int(selected_month[5:7])
        month_label = date(y, m, 1).strftime("%B '%y")
    except Exception:
        month_label = selected_month

    return jsonify({
        "budget_month": selected_month,
        "month_label": month_label,
        "is_closed": is_closed,
        "closed_at": closed_row["closed_at"] if closed_row else None,
        "closed_by_partner_id": closed_row["closed_by_partner_id"] if closed_row else None,
        "closed_by_partner_name": closed_row["closed_by_partner_name"] if closed_row else None,
        "is_eligible": is_eligible,
        "days_until_eligible": days_until_eligible,
        "notification_date": notif_date_str,
        "leftover_amount": leftover_info["total_leftover"],
        "excess_income": leftover_info["excess_income"],
        "recommended_savings_transfer": leftover_info["recommended_savings_transfer"],
        "remaining_savings_transfer": leftover_info["remaining_savings_transfer"],
        "savings_transfer_target_met": leftover_info["savings_transfer_target_met"],
        "cushion_excess_saved": leftover_info["cushion_excess_saved"],
        "allocated_to_savings": leftover_info["allocated_to_savings"],
        "buffer_money": leftover_info["buffer_money"],
        "buffer_swept_to_savings": leftover_info["buffer_swept_to_savings"],
        "allocated_savings_rate_pct": leftover_info["allocated_savings_rate_pct"],
        "total_spend": leftover_info["total_spend"],
        "net_cashflow": leftover_info["net_cashflow"],
        "projected_income": leftover_info["projected_income"],
        "total_income": leftover_info["total_income"],
        "income_vs_projected": leftover_info["income_vs_projected"],
        "income_vs_projected_pct": leftover_info["income_vs_projected_pct"],
        "exceeded_income_projection": leftover_info["exceeded_income_projection"],
        "leftover_categories": leftover_info["leftover_categories"],
        "rollover_categories": leftover_info["rollover_categories"],
        "savings_goal_categories": leftover_info.get("savings_goal_categories", []),
        "transferred_to_savings": transferred,
        "savings_account_id": closed_row["savings_account_id"] if closed_row else None,
        "savings_accounts": savings_accounts,
        "pending_tx_count": pending_count,
        "untracked_spend_count": untracked_spend_count,
        "tasks": tasks,
        "recap": recap_obj,
    })


@finance_bp.route("/close-month", methods=["POST"])
def close_month():
    """
    Closes a budget month, records leftover transfer to savings if requested,
    stores the algorithmic recap, creates celebration notification, and bumps state version.
    """
    data = request.get_json(silent=True) or {}
    raw_month = (data.get("month") or "").strip()[:7]
    if len(raw_month) != 7:
        return jsonify({"error": "Valid YYYY-MM month is required"}), 400

    actor = getattr(g, "current_partner", None)
    partner_id = actor["id"] if actor else None

    db = get_db()
    leftover_info = _compute_month_leftover_data(db, raw_month)
    total_leftover = leftover_info["total_leftover"]

    transferred = bool(data.get("transferred_to_savings", False))
    savings_account_id = data.get("savings_account_id")
    if savings_account_id:
        try:
            savings_account_id = int(savings_account_id)
        except (ValueError, TypeError):
            savings_account_id = None

    transfer_amount = float(data.get("transfer_amount", total_leftover)) if transferred else 0.0

    # If user requests recording the savings transfer and provides a savings account
    if transferred and savings_account_id and transfer_amount > 0:
        acc = db.execute("SELECT * FROM accounts WHERE id = ?", (savings_account_id,)).fetchone()
        if acc:
            try:
                y, m = int(raw_month[:4]), int(raw_month[5:7])
                m_label = date(y, m, 1).strftime("%B '%y")
            except Exception:
                m_label = raw_month

            db.execute(
                """
                INSERT INTO income_entries (partner_id, account_id, date, budget_month, source_name, amount, expected_monthly_amount, income_type, category, is_recurring, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'transfer', 'Transfer to Savings', 0, ?)
                """,
                (
                    partner_id,
                    savings_account_id,
                    date.today().isoformat(),
                    raw_month,
                    f"Month-End Leftover ({m_label})",
                    round(transfer_amount, 2),
                    round(transfer_amount, 2),
                    f"Leftover non-rollover budget surplus from {m_label} transferred to {acc['name']}.",
                ),
            )
            db.execute(
                "UPDATE accounts SET balance_current = balance_current + ?, balance_available = balance_available + ? WHERE id = ?",
                (round(transfer_amount, 2), round(transfer_amount, 2), savings_account_id),
            )
            _upsert_account_balance_snapshot(
                db, savings_account_id, float(acc["balance_current"] or 0.0) + transfer_amount, raw_month, f"Month-end close transfer for {m_label}"
            )

    notes = (data.get("notes") or "").strip()
    tasks_json = json.dumps(data.get("tasks_completed") or {})

    # Record closed month first so _build_algorithmic_month_recap recognizes `raw_month` as officially closed for badge unlocking
    allocated_savings_val = round(float(leftover_info.get("allocated_to_savings") or 0.0), 2)
    buffer_val = round(float(leftover_info.get("buffer_money") or 0.0), 2)
    db.execute(
        """
        INSERT INTO closed_months (budget_month, closed_at, closed_by_partner_id, leftover_amount, allocated_savings_amount, buffer_amount, transferred_to_savings, savings_account_id, tasks_completed, recap_data, notes)
        VALUES (?, datetime('now'), ?, ?, ?, ?, ?, ?, ?, '', ?)
        ON CONFLICT(budget_month) DO UPDATE SET
            closed_at = datetime('now'),
            closed_by_partner_id = excluded.closed_by_partner_id,
            leftover_amount = excluded.leftover_amount,
            allocated_savings_amount = excluded.allocated_savings_amount,
            buffer_amount = excluded.buffer_amount,
            transferred_to_savings = excluded.transferred_to_savings,
            savings_account_id = excluded.savings_account_id,
            tasks_completed = excluded.tasks_completed,
            notes = excluded.notes
        """,
        (
            raw_month,
            partner_id,
            round(total_leftover, 2),
            allocated_savings_val,
            buffer_val,
            1 if transferred else 0,
            savings_account_id,
            tasks_json,
            notes,
        ),
    )

    # Generate algorithmic recap now that month is closed
    recap_obj = _build_algorithmic_month_recap(db, raw_month)
    recap_json = json.dumps(recap_obj)
    db.execute(
        "UPDATE closed_months SET recap_data = ? WHERE budget_month = ?",
        (recap_json, raw_month),
    )

    try:
        y, m = int(raw_month[:4]), int(raw_month[5:7])
        month_label = date(y, m, 1).strftime("%B '%y")
    except Exception:
        month_label = raw_month

    # Mark prior month_close notifications for this month as read
    db.execute(
        "UPDATE notifications SET is_read = 1 WHERE notif_type = 'month_close' AND title LIKE ?",
        (f"%{month_label}%",),
    )

    # Create celebration notification for all household partners
    partners = db.execute("SELECT id FROM partners").fetchall()
    for p in partners:
        create_notification(
            db,
            recipient_partner_id=p["id"],
            actor_partner_id=partner_id,
            notif_type="month_close_celebrate",
            title=f"🎉 {month_label} is Closed!",
            message=f"Nice work! Your {month_label} Recap is ready to view.",
            link_tab="finance",
        )

    db.commit()
    bump_state_version(db)
    return jsonify({
        "closed": True,
        "budget_month": raw_month,
        "month_label": month_label,
        "leftover_amount": round(total_leftover, 2),
        "allocated_to_savings": allocated_savings_val,
        "buffer_money": buffer_val,
        "transferred_to_savings": transferred,
        "recap": recap_obj,
    }), 201


@finance_bp.route("/reopen-month", methods=["POST"])
def reopen_month():
    """
    Reopens a previously closed month so transactions and budgets can be modified again.
    """
    data = request.get_json(silent=True) or {}
    raw_month = (data.get("month") or "").strip()[:7]
    if len(raw_month) != 7:
        return jsonify({"error": "Valid YYYY-MM month is required"}), 400

    db = get_db()
    db.execute("DELETE FROM closed_months WHERE budget_month = ?", (raw_month,))
    db.commit()
    bump_state_version(db)
    return jsonify({"reopened": True, "budget_month": raw_month})


@finance_bp.route("/month-recap", methods=["GET"])
def get_month_recap():
    """
    Returns the algorithmic recap for a month. If closed, returns the stored recap;
    if not closed, generates a live preview.
    """
    db = get_db()
    current_ym = max(date.today().strftime("%Y-%m"), get_starting_budget_month(db))
    raw_month = (request.args.get("month") or "").strip()[:7]
    selected_month = raw_month if len(raw_month) == 7 else current_ym

    closed_row = db.execute(
        "SELECT recap_data FROM closed_months WHERE budget_month = ?",
        (selected_month,),
    ).fetchone()

    recap_data = _build_algorithmic_month_recap(db, selected_month)
    if closed_row:
        try:
            db.execute(
                "UPDATE closed_months SET recap_data = ? WHERE budget_month = ?",
                (json.dumps(recap_data), selected_month),
            )
            db.commit()
        except Exception:
            pass

    return jsonify(recap_data)


@finance_bp.route("/month-close/transfer-savings", methods=["POST"])
def transfer_month_leftover_to_savings():
    """
    Transfers the specific leftover amount into a selected savings account.
    """
    data = request.get_json(silent=True) or {}
    raw_month = (data.get("month") or "").strip()[:7]
    if len(raw_month) != 7:
        return jsonify({"error": "Valid YYYY-MM month is required"}), 400

    raw_acc_id = data.get("savings_account_id")
    if not raw_acc_id or not str(raw_acc_id).isdigit():
        return jsonify({"error": "Valid savings_account_id is required"}), 400
    account_id = int(raw_acc_id)

    db = get_db()
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        return jsonify({"error": "Savings account not found"}), 404

    leftover_info = _compute_month_leftover_data(db, raw_month)
    default_amt = leftover_info["total_leftover"]
    try:
        amount = round(float(data.get("amount", default_amt)), 2)
    except (ValueError, TypeError):
        amount = default_amt

    if amount <= 0:
        return jsonify({"error": "Transfer amount must be greater than zero"}), 400

    actor = getattr(g, "current_partner", None)
    partner_id = actor["id"] if actor else None

    try:
        y, m = int(raw_month[:4]), int(raw_month[5:7])
        m_label = date(y, m, 1).strftime("%B '%y")
    except Exception:
        m_label = raw_month

    db.execute(
        """
        INSERT INTO income_entries (partner_id, account_id, date, budget_month, source_name, amount, expected_monthly_amount, income_type, category, is_recurring, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'transfer', 'Transfer to Savings', 0, ?)
        """,
        (
            partner_id,
            account_id,
            date.today().isoformat(),
            raw_month,
            f"Month-End Leftover ({m_label})",
            amount,
            amount,
            f"Leftover non-rollover budget surplus from {m_label} transferred to {acc['name']}.",
        ),
    )

    db.execute(
        "UPDATE accounts SET balance_current = balance_current + ?, balance_available = balance_available + ? WHERE id = ?",
        (amount, amount, account_id),
    )
    _upsert_account_balance_snapshot(
        db, account_id, float(acc["balance_current"] or 0.0) + amount, raw_month, f"Month-end close transfer for {m_label}"
    )

    db.execute(
        "UPDATE closed_months SET transferred_to_savings = 1, savings_account_id = ? WHERE budget_month = ?",
        (account_id, raw_month),
    )
    db.commit()
    bump_state_version(db)
    return jsonify({
        "transferred": True,
        "budget_month": raw_month,
        "amount": amount,
        "account_id": account_id,
        "account_name": acc["name"],
    })


@finance_bp.route("/history", methods=["GET"])
def finance_history():
    """
    Returns month-by-month historical spending & budget breakdown across all months.
    """
    db = get_db()
    current_ym = date.today().strftime("%Y-%m")

    all_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS effective_budget_month
            FROM transactions t
            ORDER BY t.date DESC
            """
        ).fetchall()
    ]

    all_incomes = [
        dict(r)
        for r in db.execute(
            """
            SELECT i.*,
                   COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) AS effective_budget_month
            FROM income_entries i
            ORDER BY i.date DESC
            """
        ).fetchall()
    ]

    splits_by_tx = {}
    for sr in db.execute(
        "SELECT id, transaction_id, category, amount, notes FROM transaction_splits ORDER BY id ASC"
    ).fetchall():
        splits_by_tx.setdefault(sr["transaction_id"], []).append({
            "id": sr["id"],
            "category": sr["category"],
            "amount": round(float(sr["amount"]), 2),
            "notes": sr["notes"] or "",
        })

    for tx in all_txs:
        tx_splits = splits_by_tx.get(tx["id"], [])
        tx["splits"] = tx_splits
        tx["is_split"] = bool(tx.get("is_split")) or len(tx_splits) > 0
        tx["is_savings_spend"] = is_tx_savings_spend(tx)
        tx["is_cc_payment"] = is_tx_cc_payment(tx)
        tx["is_gift"] = bool(tx.get("is_gift"))
        tx["gift_reveal_date"] = (tx.get("gift_reveal_date") or "").strip()[:10]
        tx["gift_buyer_partner_id"] = tx.get("gift_buyer_partner_id")
        tx["is_gift_revealed"] = bool(
            tx["is_gift"]
            and tx["gift_reveal_date"]
            and date.today().isoformat() >= tx["gift_reveal_date"]
        )

    starting_ym = get_starting_budget_month(db)
    months_set = {
        max(current_ym, starting_ym),
    }
    for tx in all_txs:
        if tx["effective_budget_month"] and tx["effective_budget_month"] >= starting_ym:
            months_set.add(tx["effective_budget_month"])
    for inc in all_incomes:
        if inc["effective_budget_month"] and inc["effective_budget_month"] >= starting_ym:
            months_set.add(inc["effective_budget_month"])
    for mb in db.execute("SELECT DISTINCT budget_month FROM monthly_budgets").fetchall():
        if mb["budget_month"] and mb["budget_month"] >= starting_ym:
            months_set.add(mb["budget_month"])

    income_totals_by_month = {}
    expected_totals_by_month = {}
    returns_by_month = {}
    transfers_by_month = {}

    for inc in all_incomes:
        ym = inc["effective_budget_month"]
        itype = (inc.get("income_type") or "payroll").strip().lower()
        amt = float(inc["amount"] or 0.0)
        exp = float(inc["expected_monthly_amount"]) if inc.get("expected_monthly_amount") is not None else amt
        if is_real_earned_income(itype):
            income_totals_by_month[ym] = income_totals_by_month.get(ym, 0.0) + amt
            expected_totals_by_month[ym] = expected_totals_by_month.get(ym, 0.0) + exp
        elif is_return_refund(itype):
            returns_by_month[ym] = returns_by_month.get(ym, 0.0) + amt
        elif is_transfer_or_cc_payment(itype):
            transfers_by_month[ym] = transfers_by_month.get(ym, 0.0) + amt

    custom_proj_rows = db.execute(
        "SELECT budget_month, custom_projected_income FROM monthly_income_projections"
    ).fetchall()
    custom_proj_map = {
        r["budget_month"]: round(float(r["custom_projected_income"]), 2)
        for r in custom_proj_rows
        if r["custom_projected_income"] and float(r["custom_projected_income"]) > 0
    }

    sorted_months = sorted(months_set, reverse=True)
    catalog_rows_hist = _sync_category_catalog(db)
    max_hist_ym = sorted_months[0] if sorted_months else current_ym
    hist_ro_data = _compute_rollover_data(db, max_hist_ym, all_txs, all_incomes, catalog_rows_hist)
    hist_ro_ledgers = hist_ro_data["ledgers"]
    cat_type_map_hist = _get_category_type_map(db)
    rollover_spent_by_month = {}
    for cat_name, ledger_rows in hist_ro_ledgers.items():
        if _resolve_category_type(cat_name, cat_type_map_hist) == "savings":
            continue
        for lr in ledger_rows:
            m_key = lr["month"]
            rollover_spent_by_month[m_key] = round(
                rollover_spent_by_month.get(m_key, 0.0) + float(lr.get("spent_from_rollover", 0.0)), 2
            )

    history_list = []
    cat_type_map_hist = _get_category_type_map(db)
    closed_months_rows = db.execute(
        "SELECT budget_month, closed_at, leftover_amount, allocated_savings_amount, buffer_amount, transferred_to_savings, recap_data FROM closed_months"
    ).fetchall()
    closed_months_map = {r["budget_month"]: dict(r) for r in closed_months_rows}

    for ym in sorted_months:
        m_budgets = _ensure_monthly_budgets_for_month(db, ym)
        m_txs = [tx for tx in all_txs if tx["effective_budget_month"] == ym]
        budget_m_txs = [tx for tx in m_txs if not is_tx_savings_spend(tx) and not is_tx_cc_payment(tx)]
        savings_m_txs = [tx for tx in m_txs if is_tx_savings_spend(tx)]
        cc_payment_m_txs = [tx for tx in m_txs if is_tx_cc_payment(tx)]
        m_incomes = [inc for inc in all_incomes if inc["effective_budget_month"] == ym]

        spend_by_cat = {}
        expense_gross_m = 0.0
        for tx in budget_m_txs:
            if tx.get("is_split") and tx.get("splits"):
                for sp in tx["splits"]:
                    cat = sp["category"]
                    if cat and cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                        spend_by_cat[cat] = spend_by_cat.get(cat, 0.0) + float(sp["amount"])
                    if _resolve_category_type(cat or "", cat_type_map_hist) != "savings":
                        expense_gross_m += float(sp["amount"])
            elif not tx.get("is_split"):
                cat = tx.get("category") or ""
                if cat and cat.strip().lower() not in NON_BUDGET_CATEGORIES:
                    spend_by_cat[cat] = spend_by_cat.get(cat, 0.0) + float(tx["amount"])
                if _resolve_category_type(cat, cat_type_map_hist) != "savings":
                    expense_gross_m += float(tx["amount"])

        cat_returns_map = {}
        for r_inc in m_incomes:
            if is_return_refund(r_inc.get("income_type")):
                rc = (r_inc.get("category") or "").strip()
                if rc:
                    cat_returns_map[rc] = cat_returns_map.get(rc, 0.0) + float(r_inc.get("amount") or 0.0)

        sav_gross_m = round(
            sum(
                amt
                for cat, amt in spend_by_cat.items()
                if _resolve_category_type(cat, cat_type_map_hist) == "savings"
            ),
            2,
        )
        sav_ret_m = round(
            sum(
                amt
                for cat, amt in cat_returns_map.items()
                if _resolve_category_type(cat, cat_type_map_hist) == "savings"
            ),
            2,
        )
        allocated_to_savings_m = round(max(0.0, sav_gross_m - sav_ret_m), 2)
        sav_cat_contributed = allocated_to_savings_m

        month_ret = returns_by_month.get(ym, 0.0)
        expense_ret_m = round(max(0.0, month_ret - sav_ret_m), 2)
        month_ro_spent = rollover_spent_by_month.get(ym, 0.0)
        gross_spent = round(expense_gross_m, 2)
        savings_spent = round(sum(float(tx["amount"]) for tx in savings_m_txs), 2)
        total_spent = round(max(0.0, gross_spent - expense_ret_m - month_ro_spent), 2)
        total_limit = round(sum(float(b["monthly_limit"]) for b in m_budgets), 2)
        expense_limit_m = round(
            sum(
                float(b["monthly_limit"])
                for b in m_budgets
                if _resolve_category_type(b["category"], cat_type_map_hist) != "savings"
            ),
            2,
        )
        total_income = round(income_totals_by_month.get(ym, 0.0), 2)
        net_cashflow_m = round(total_income - total_spent, 2)
        buffer_money_m = round(max(0.0, net_cashflow_m - allocated_to_savings_m), 2)
        savings_rate_pct_m = (
            round((allocated_to_savings_m / total_income) * 100, 1)
            if total_income > 0
            else 0.0
        )
        expected_income = round(expected_totals_by_month.get(ym, 0.0), 2)
        prev_ym = _shift_year_month(ym, -1)
        prev_income = round(income_totals_by_month.get(prev_ym, 0.0), 2)
        prior_hist_yms = sorted([k for k, v in income_totals_by_month.items() if k < ym and v > 0])[-6:]
        auto_proj_inc = (
            round(sum(income_totals_by_month[k] for k in prior_hist_yms) / len(prior_hist_yms), 2)
            if prior_hist_yms
            else round(expected_income or total_income, 2)
        )
        is_custom_proj = ym in custom_proj_map
        projected_inc = custom_proj_map[ym] if is_custom_proj else auto_proj_inc

        inc_delta = round(total_income - prev_income, 2)
        inc_delta_pct = round((inc_delta / prev_income) * 100, 1) if prev_income > 0 else 0.0

        cat_breakdown = []
        seen_cats = set()
        for b in m_budgets:
            cat = b["category"]
            seen_cats.add(cat)
            cat_gross = round(spend_by_cat.get(cat, 0.0), 2)
            cat_ret = round(cat_returns_map.get(cat, 0.0), 2)
            spent = round(cat_gross - cat_ret, 2)
            lim = float(b["monthly_limit"])
            cat_breakdown.append({
                "category": cat,
                "gross_spent": cat_gross,
                "returns_credited": cat_ret,
                "spent": spent,
                "monthly_limit": lim,
                "remaining": round(lim - spent, 2),
                "utilization_pct": round((spent / lim) * 100, 1) if lim > 0 else 0.0,
                "is_budgeted": True,
                "is_active": bool(b.get("is_active", 1)),
            })

        for cat, spent_val in spend_by_cat.items():
            if cat not in seen_cats:
                cat_ret = round(cat_returns_map.get(cat, 0.0), 2)
                spent = round(spent_val - cat_ret, 2)
                cat_breakdown.append({
                    "category": cat,
                    "gross_spent": round(spent_val, 2),
                    "returns_credited": cat_ret,
                    "spent": spent,
                    "monthly_limit": 0.0,
                    "remaining": -round(spent, 2),
                    "utilization_pct": 100.0,
                    "is_budgeted": False,
                    "is_active": False,
                })

        history_list.append({
            "month": ym,
            "budget_month": ym,
            "total_spent": total_spent,
            "total_gross_spent": gross_spent,
            "savings_category_contributed": sav_cat_contributed,
            "total_rollover_spent": month_ro_spent,
            "total_savings_spent": savings_spent,
            "savings_spend_count": len(savings_m_txs),
            "total_returns": month_ret,
            "total_budget": total_limit,
            "expense_budget": expense_limit_m,
            "total_income": total_income,
            "projected_income": projected_inc,
            "is_custom_projection": is_custom_proj,
            "expected_income": expected_income,
            "net_cashflow": net_cashflow_m,
            "allocated_to_savings": allocated_to_savings_m,
            "buffer_money": buffer_money_m,
            "savings_rate_pct": savings_rate_pct_m,
            "income_fluctuation_delta": inc_delta,
            "income_fluctuation_pct": inc_delta_pct,
            "income_count": len(m_incomes),
            "net_variance": round(expense_limit_m - total_spent, 2) if expense_limit_m > 0 else round(total_limit - total_spent, 2),
            "utilization_pct": round((total_spent / expense_limit_m) * 100, 1) if expense_limit_m > 0 else (round((total_spent / total_limit) * 100, 1) if total_limit > 0 else 0.0),
            "transaction_count": len(budget_m_txs),
            "is_closed": ym in closed_months_map,
            "closed_at": closed_months_map[ym]["closed_at"] if ym in closed_months_map else None,
            "leftover_amount": closed_months_map[ym]["leftover_amount"] if ym in closed_months_map else None,
            "has_recap": bool(ym in closed_months_map and closed_months_map[ym].get("recap_data")),
            "categories": cat_breakdown,
        })

    return jsonify({"history": history_list})


@finance_bp.route("/income", methods=["POST"])
def create_income_entry():
    data = request.get_json(silent=True) or {}
    source_name = (data.get("source_name") or "").strip()
    amount = float(data.get("amount", 0))
    if not source_name or amount <= 0:
        return jsonify({"error": "Source name and positive income amount are required"}), 400

    actor = getattr(g, "current_partner", None)
    partner_id = data.get("partner_id") or (actor["id"] if actor else None)
    account_id = data.get("account_id")

    inc_date = (data.get("date") or date.today().isoformat()).strip()
    date_ym = inc_date[:7]
    explicit_bm = (data.get("budget_month") or "").strip()[:7]
    budget_month = explicit_bm if len(explicit_bm) == 7 else date_ym

    expected_raw = data.get("expected_monthly_amount")
    expected_amt = (
        round(float(expected_raw), 2)
        if expected_raw is not None and str(expected_raw).strip() != ""
        else round(amount, 2)
    )
    income_type = (data.get("income_type") or "payroll").strip()
    category = (data.get("category") or "").strip()
    is_recurring = 1 if data.get("is_recurring", income_type in ["paycheck", "payroll"]) else 0
    notes = (data.get("notes") or "").strip()

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO income_entries
        (partner_id, account_id, date, budget_month, source_name, amount, expected_monthly_amount, income_type, category, is_recurring, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(partner_id) if partner_id else None,
            int(account_id) if account_id else None,
            inc_date,
            budget_month,
            source_name,
            round(amount, 2),
            expected_amt,
            income_type,
            category,
            is_recurring,
            notes,
        ),
    )
    db.commit()
    row = dict(db.execute("SELECT * FROM income_entries WHERE id = ?", (cur.lastrowid,)).fetchone())
    return jsonify(row), 201


@finance_bp.route("/income/<int:income_id>", methods=["PUT"])
def update_income_entry(income_id: int):
    data = request.get_json(silent=True) or {}
    db = get_db()
    existing = db.execute("SELECT * FROM income_entries WHERE id = ?", (income_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Income entry not found"}), 404

    source_name = (data.get("source_name") or existing["source_name"]).strip()
    amount = round(float(data.get("amount", existing["amount"])), 2)
    expected_raw = data.get("expected_monthly_amount", existing["expected_monthly_amount"])
    expected_amt = round(float(expected_raw), 2) if expected_raw is not None and str(expected_raw) != "" else amount
    income_type = (data.get("income_type") or existing["income_type"]).strip()
    category = (data.get("category") if "category" in data else (existing.get("category") or "")).strip()
    budget_month = (data.get("budget_month") or existing["budget_month"] or existing["date"][:7]).strip()[:7]
    notes = data.get("notes", existing["notes"])

    db.execute(
        """
        UPDATE income_entries
        SET source_name = ?, amount = ?, expected_monthly_amount = ?, income_type = ?, category = ?, budget_month = ?, notes = ?
        WHERE id = ?
        """,
        (source_name, amount, expected_amt, income_type, category, budget_month, notes, income_id),
    )
    db.commit()
    updated = dict(db.execute("SELECT * FROM income_entries WHERE id = ?", (income_id,)).fetchone())
    return jsonify(updated)


@finance_bp.route("/income/<int:income_id>", methods=["DELETE"])
def delete_income_entry(income_id: int):
    db = get_db()
    db.execute("DELETE FROM income_entries WHERE id = ?", (income_id,))
    db.commit()
    return jsonify({"deleted": True, "id": income_id})


@finance_bp.route("/projected-income", methods=["POST", "PUT"])
def set_custom_projected_income():
    data = request.get_json(silent=True) or {}
    budget_month = (data.get("budget_month") or date.today().strftime("%Y-%m")).strip()[:7]
    raw_amount = (
        data.get("custom_projected_income")
        if "custom_projected_income" in data
        else data.get("projected_income")
    )

    db = get_db()
    if raw_amount is None or str(raw_amount).strip() == "":
        db.execute("DELETE FROM monthly_income_projections WHERE budget_month = ?", (budget_month,))
        db.commit()
        return jsonify({
            "budget_month": budget_month,
            "custom_projected_income": None,
            "is_custom": False,
            "is_custom_projection": False,
            "reverted_to_auto": True,
        })

    try:
        custom_val = round(float(raw_amount), 2)
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid projected income amount"}), 400

    if custom_val <= 0:
        db.execute("DELETE FROM monthly_income_projections WHERE budget_month = ?", (budget_month,))
        db.commit()
        return jsonify({
            "budget_month": budget_month,
            "custom_projected_income": None,
            "is_custom": False,
            "is_custom_projection": False,
            "reverted_to_auto": True,
        })

    db.execute(
        """
        INSERT INTO monthly_income_projections (budget_month, custom_projected_income, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(budget_month) DO UPDATE SET
            custom_projected_income = excluded.custom_projected_income,
            updated_at = datetime('now')
        """,
        (budget_month, custom_val),
    )
    db.commit()
    return jsonify({
        "budget_month": budget_month,
        "custom_projected_income": custom_val,
        "is_custom": True,
        "is_custom_projection": True,
    })


@finance_bp.route("/projected-income", methods=["DELETE"])
def delete_custom_projected_income():
    budget_month = (request.args.get("month") or date.today().strftime("%Y-%m")).strip()[:7]
    db = get_db()
    db.execute("DELETE FROM monthly_income_projections WHERE budget_month = ?", (budget_month,))
    db.commit()
    return jsonify({"budget_month": budget_month, "reverted_to_auto": True})


@finance_bp.route("/accounts", methods=["POST"])
def create_account():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Account name is required"}), 400

    raw_pid = data.get("owner_partner_id")
    if raw_pid is not None and str(raw_pid).isdigit() and int(raw_pid) > 0:
        owner_partner_id = int(raw_pid)
    else:
        owner_partner_id = None

    raw_sav_flag = data.get("is_savings_account")
    if raw_sav_flag is None or str(raw_sav_flag).strip().lower() in ["", "auto", "null", "none"]:
        is_savings_account = None
    else:
        is_savings_account = 1 if bool(raw_sav_flag) and str(raw_sav_flag).lower() not in ["0", "false"] else 0

    db = get_db()
    existing_cnt = db.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()["cnt"]
    color = (data.get("color") or "").strip() or ACCOUNT_COLOR_PALETTE[existing_cnt % len(ACCOUNT_COLOR_PALETTE)]
    bal_curr = float(data.get("balance_current", 0.0))
    bal_avail = float(data.get("balance_available", bal_curr))
    notify_on_tx = 1 if data.get("notify_on_tx", True) else 0

    cur = db.execute(
        """
        INSERT INTO accounts (name, official_name, type, subtype, mask, balance_current, balance_available, owner_scope, owner_partner_id, institution_name, color, is_savings_account, notify_on_tx)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            data.get("official_name") or name,
            data.get("type", "depository"),
            data.get("subtype", "checking"),
            data.get("mask", "0000"),
            bal_curr,
            bal_avail,
            data.get("owner_scope", "individual" if owner_partner_id else "shared"),
            owner_partner_id,
            data.get("institution_name", "Manual Entry"),
            color,
            is_savings_account,
            notify_on_tx,
        ),
    )
    _upsert_account_balance_snapshot(db, cur.lastrowid, bal_curr)
    db.commit()
    acc = dict(
        db.execute(
            """
            SELECT a.*, p.name AS owner_partner_name, p.avatar_color AS owner_partner_color
            FROM accounts a
            LEFT JOIN partners p ON a.owner_partner_id = p.id
            WHERE a.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    )
    acc.update(classify_savings_account(acc))
    return jsonify(acc), 201


@finance_bp.route("/accounts/<int:acc_id>", methods=["PUT"])
def update_account(acc_id: int):
    db = get_db()
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not acc:
        return jsonify({"error": "Account not found"}), 404

    data = request.get_json(silent=True) or {}
    fields = []
    params = []

    if "name" in data and str(data["name"]).strip():
        fields.append("name = ?")
        params.append(str(data["name"]).strip())

    if "official_name" in data:
        fields.append("official_name = ?")
        params.append(str(data["official_name"]).strip() if data["official_name"] else None)

    if "type" in data and str(data["type"]).strip():
        fields.append("type = ?")
        params.append(str(data["type"]).strip())

    if "subtype" in data and str(data["subtype"]).strip():
        fields.append("subtype = ?")
        params.append(str(data["subtype"]).strip())

    if "mask" in data:
        fields.append("mask = ?")
        params.append(str(data["mask"]).strip())

    if "institution_name" in data and str(data["institution_name"]).strip():
        fields.append("institution_name = ?")
        params.append(str(data["institution_name"]).strip())

    if "balance_current" in data:
        fields.append("balance_current = ?")
        params.append(float(data["balance_current"]))
        _upsert_account_balance_snapshot(db, acc_id, float(data["balance_current"]))

    if "balance_available" in data:
        fields.append("balance_available = ?")
        params.append(float(data["balance_available"]))

    if "color" in data and str(data["color"]).strip():
        fields.append("color = ?")
        params.append(str(data["color"]).strip())

    if "is_savings_account" in data:
        raw_sav = data["is_savings_account"]
        if raw_sav is None or str(raw_sav).strip().lower() in ["", "auto", "null", "none"]:
            fields.append("is_savings_account = ?")
            params.append(None)
        else:
            fields.append("is_savings_account = ?")
            params.append(1 if bool(raw_sav) and str(raw_sav).lower() not in ["0", "false"] else 0)

    if "owner_partner_id" in data:
        raw_pid = data["owner_partner_id"]
        if raw_pid is None or str(raw_pid).strip().lower() in ["", "none", "null", "0", "shared"]:
            fields.append("owner_partner_id = ?")
            params.append(None)
            if "owner_scope" not in data:
                fields.append("owner_scope = ?")
                params.append("shared")
        else:
            fields.append("owner_partner_id = ?")
            params.append(int(raw_pid))
            if "owner_scope" not in data:
                fields.append("owner_scope = ?")
                params.append("individual")

    if "owner_scope" in data:
        fields.append("owner_scope = ?")
        params.append(str(data["owner_scope"]).strip())

    if "notify_on_tx" in data:
        fields.append("notify_on_tx = ?")
        params.append(1 if data["notify_on_tx"] else 0)

    if fields:
        params.append(acc_id)
        db.execute(f"UPDATE accounts SET {', '.join(fields)} WHERE id = ?", params)
        db.commit()

    updated = dict(
        db.execute(
            """
            SELECT a.*, p.name AS owner_partner_name, p.avatar_color AS owner_partner_color
            FROM accounts a
            LEFT JOIN partners p ON a.owner_partner_id = p.id
            WHERE a.id = ?
            """,
            (acc_id,),
        ).fetchone()
    )
    updated.update(classify_savings_account(updated))
    return jsonify(updated)


@finance_bp.route("/accounts/<int:acc_id>", methods=["DELETE"])
def delete_account(acc_id: int):
    db = get_db()
    acc = db.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not acc:
        return jsonify({"error": "Account not found"}), 404

    # 1. Also locate any duplicate Plaid accounts matching the same institution/mask/subtype/name
    sig = (
        (acc["institution_name"] or "").strip().lower(),
        (acc["mask"] or "").strip(),
        (acc["subtype"] or "").strip().lower(),
        (acc["name"] or "").strip().lower(),
    )
    matching_rows = db.execute(
        """
        SELECT * FROM accounts
        WHERE id = ?
           OR (
               plaid_account_id IS NOT NULL
               AND LOWER(COALESCE(institution_name, '')) = ?
               AND COALESCE(mask, '') = ?
               AND LOWER(COALESCE(subtype, '')) = ?
               AND LOWER(COALESCE(name, '')) = ?
           )
        """,
        (acc_id, *sig),
    ).fetchall()

    target_acc_ids = [r["id"] for r in matching_rows]
    affected_item_ids = {r["item_id"] for r in matching_rows if r["item_id"]}

    # 2. Record in deleted_accounts_blocklist so future Plaid syncs never re-create this account
    for r in matching_rows:
        if r["plaid_account_id"] or r["institution_name"]:
            db.execute(
                """
                INSERT INTO deleted_accounts_blocklist (plaid_account_id, item_id, institution_name, name, subtype, mask)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    r["plaid_account_id"],
                    r["item_id"],
                    r["institution_name"],
                    r["name"],
                    r["subtype"],
                    r["mask"],
                ),
            )

    # 3. Delete transactions, income entries, and account rows
    ph = ",".join("?" * len(target_acc_ids))
    deleted_tx = db.execute(f"DELETE FROM transactions WHERE account_id IN ({ph})", target_acc_ids).rowcount
    deleted_inc = db.execute(f"DELETE FROM income_entries WHERE account_id IN ({ph})", target_acc_ids).rowcount
    db.execute(f"DELETE FROM accounts WHERE id IN ({ph})", target_acc_ids)

    # 4. Clean up plaid_items if no accounts remain for that item_id OR for that institution_name
    for it_id in affected_item_ids:
        remaining = db.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE item_id = ?", (it_id,)
        ).fetchone()["cnt"]
        if remaining == 0:
            db.execute("DELETE FROM plaid_items WHERE item_id = ?", (it_id,))

    if acc["institution_name"]:
        rem_inst = db.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE LOWER(COALESCE(institution_name, '')) = ? AND plaid_account_id IS NOT NULL",
            ((acc["institution_name"] or "").strip().lower(),),
        ).fetchone()["cnt"]
        if rem_inst == 0:
            db.execute(
                "DELETE FROM plaid_items WHERE LOWER(COALESCE(institution_name, '')) = ?",
                ((acc["institution_name"] or "").strip().lower(),),
            )

    db.commit()
    return jsonify({
        "deleted": True,
        "id": acc_id,
        "deleted_account_ids": target_acc_ids,
        "deleted_accounts_count": len(target_acc_ids),
        "deleted_transactions": deleted_tx,
        "deleted_income_entries": deleted_inc,
    })


@finance_bp.route("/transactions", methods=["POST"])
def create_transaction():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    amount = float(data.get("amount", 0))
    if not name or amount <= 0:
        return jsonify({"error": "Valid transaction name and positive amount are required"}), 400

    account_id = data.get("account_id")
    raw_sav_acc = data.get("savings_account_id")
    savings_account_id = (
        int(raw_sav_acc)
        if raw_sav_acc and str(raw_sav_acc).isdigit() and int(raw_sav_acc) > 0
        else None
    )
    actor = getattr(g, "current_partner", None)
    partner_id = actor["id"] if actor else data.get("partner_id")

    tx_date = (data.get("date") or date.today().isoformat()).strip()
    date_ym = tx_date[:7]

    explicit_budget_month = (data.get("budget_month") or "").strip()[:7]
    month_offset = int(data.get("month_offset", 0))
    if explicit_budget_month and len(explicit_budget_month) == 7:
        budget_month = explicit_budget_month
    elif month_offset != 0:
        budget_month = _shift_year_month(date_ym, month_offset)
    else:
        budget_month = date_ym

    category = (data.get("category") or "Groceries & Dining").strip()
    is_pending = 1 if data.get("is_pending") else 0
    is_savings_spend = 1 if (bool(data.get("is_savings_spend")) or category.lower() in SAVINGS_SPEND_ALIASES) else 0
    if is_savings_spend:
        category = SAVINGS_SPEND_CATEGORY

    is_cc_payment = 1 if (bool(data.get("is_cc_payment")) or category.lower() in CC_PAYMENT_ALIASES) else 0
    if is_cc_payment:
        category = CC_PAYMENT_CATEGORY

    db = get_db()
    is_gift = 1 if bool(data.get("is_gift")) else 0
    gift_reveal_date = None
    gift_buyer_partner_id = None
    if is_gift:
        if not is_gift_addon_enabled(db):
            return jsonify({"error": "Gift Surprises add-on is currently disabled. Enable it in Budget Options or Settings."}), 400
        ok, reveal_or_err = _validate_gift_reveal_date(tx_date, data.get("gift_reveal_date") or "")
        if not ok:
            return jsonify({"error": reveal_or_err}), 400
        gift_reveal_date = reveal_or_err
        gift_buyer_partner_id = int(actor["id"]) if actor else (int(partner_id) if partner_id else None)
        is_cc_payment = 0

    if not is_savings_spend and not is_cc_payment and category.lower() != "split":
        _ensure_category_in_catalog(db, category, is_preloaded=1 if category in DEFAULT_CATEGORIES else 0, unarchive=True)
    cur = db.execute(
        """
        INSERT INTO transactions (account_id, savings_account_id, date, budget_month, name, merchant_name, amount, authorized_amount, category, partner_id, is_shared, notes, is_pending, is_savings_spend, is_cc_payment, is_split, is_gift, gift_reveal_date, gift_buyer_partner_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(account_id) if account_id else None,
            savings_account_id,
            tx_date,
            budget_month,
            name,
            data.get("merchant_name") or name,
            round(amount, 2),
            round(amount, 2),
            category,
            int(partner_id) if partner_id else None,
            1 if data.get("is_shared", True) else 0,
            data.get("notes", ""),
            is_pending,
            is_savings_spend,
            is_cc_payment,
            0,
            is_gift,
            gift_reveal_date,
            gift_buyer_partner_id,
        ),
    )
    new_id = cur.lastrowid
    db.commit()
    if account_id and category.lower() in ("general", "uncategorized", "untracked", "") and not is_savings_spend and not is_cc_payment:
        actor = getattr(g, "current_partner", None)
        _notify_account_owners_for_new_tx(
            db,
            int(account_id),
            new_id,
            data.get("merchant_name") or name,
            amount,
            tx_date,
            actor_partner_id=actor["id"] if actor else None,
        )
    tx = dict(
        db.execute(
            """
            SELECT t.*,
                   a.name AS account_name, a.color AS account_color, a.mask AS account_mask,
                   sa.name AS savings_account_name, sa.color AS savings_account_color
            FROM transactions t
            LEFT JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts sa ON t.savings_account_id = sa.id
            WHERE t.id = ?
            """,
            (new_id,),
        ).fetchone()
    )
    tx["is_savings_spend"] = is_tx_savings_spend(tx)
    tx["is_cc_payment"] = is_tx_cc_payment(tx)
    tx["is_gift"] = bool(tx.get("is_gift"))
    tx["gift_reveal_date"] = (tx.get("gift_reveal_date") or "").strip()[:10]
    tx["gift_buyer_partner_id"] = tx.get("gift_buyer_partner_id")
    tx["is_gift_revealed"] = bool(
        tx["is_gift"] and tx["gift_reveal_date"] and date.today().isoformat() >= tx["gift_reveal_date"]
    )
    tx["splits"] = []
    tx["is_split"] = False
    return jsonify(tx), 201


@finance_bp.route("/transactions/<int:tx_id>", methods=["PUT"])
def update_transaction(tx_id: int):
    data = request.get_json(silent=True) or {}
    db = get_db()
    existing = db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Transaction not found"}), 404

    current_budget_month = existing["budget_month"] or existing["date"][:7]
    date_month = existing["date"][:7]

    new_category = (data.get("category") or existing["category"]).strip()
    if not new_category:
        return jsonify({"error": "Category cannot be empty"}), 400

    new_is_split = int(existing["is_split"] or 0)

    # 1. Savings Spend Handling
    if "is_savings_spend" in data:
        if bool(data["is_savings_spend"]):
            new_is_savings_spend = 1
            new_category = SAVINGS_SPEND_CATEGORY
            new_is_cc_payment = 0
            new_is_split = 0
            db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
        else:
            new_is_savings_spend = 0
            if new_category.lower() in SAVINGS_SPEND_ALIASES:
                new_category = (data.get("fallback_category") or "Shopping & Tech").strip()
    else:
        if "category" in data:
            if new_category.lower() in SAVINGS_SPEND_ALIASES:
                new_is_savings_spend = 1
                new_category = SAVINGS_SPEND_CATEGORY
                new_is_cc_payment = 0
                new_is_split = 0
                db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
            else:
                new_is_savings_spend = 0
        else:
            new_is_savings_spend = int(existing["is_savings_spend"] or 0)
            if new_category.lower() in SAVINGS_SPEND_ALIASES:
                new_is_savings_spend = 1

    # 2. CC Payment Handling
    if "is_cc_payment" in data:
        if bool(data["is_cc_payment"]):
            new_is_cc_payment = 1
            new_category = CC_PAYMENT_CATEGORY
            new_is_savings_spend = 0
            new_is_split = 0
            db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
        else:
            new_is_cc_payment = 0
            if new_category.lower() in CC_PAYMENT_ALIASES:
                new_category = (data.get("fallback_category") or "General").strip()
    else:
        if "category" in data:
            if new_category.lower() in CC_PAYMENT_ALIASES:
                new_is_cc_payment = 1
                new_category = CC_PAYMENT_CATEGORY
                new_is_savings_spend = 0
                new_is_split = 0
                db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
            else:
                new_is_cc_payment = 0
        else:
            new_is_cc_payment = int(existing["is_cc_payment"] or 0)
            if new_category.lower() in CC_PAYMENT_ALIASES:
                new_is_cc_payment = 1

    # 3. Split reset if user sets a regular category
    if "category" in data and data["category"].strip().lower() not in ("split", ""):
        if not new_is_savings_spend and not new_is_cc_payment:
            db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
            new_is_split = 0

    if "allocate_direction" in data:
        direction = data["allocate_direction"]
        if direction == "prev":
            new_budget_month = _shift_year_month(current_budget_month, -1)
        elif direction == "next":
            new_budget_month = _shift_year_month(current_budget_month, 1)
        elif direction == "reset":
            new_budget_month = date_month
        else:
            new_budget_month = current_budget_month
    elif "budget_month" in data and str(data["budget_month"]).strip():
        new_budget_month = str(data["budget_month"]).strip()[:7]
    else:
        new_budget_month = current_budget_month

    new_notes = data.get("notes", existing["notes"])
    new_name = (data.get("name") or existing["name"]).strip()
    if "account_id" in data:
        raw_acc = data["account_id"]
        new_account_id = int(raw_acc) if raw_acc and str(raw_acc).isdigit() and int(raw_acc) > 0 else None
    else:
        new_account_id = existing["account_id"]

    if "savings_account_id" in data:
        raw_sav = data["savings_account_id"]
        new_savings_account_id = int(raw_sav) if raw_sav and str(raw_sav).isdigit() and int(raw_sav) > 0 else None
    else:
        new_savings_account_id = existing["savings_account_id"]

    new_is_pending = (1 if data["is_pending"] else 0) if "is_pending" in data else existing["is_pending"]
    if "amount" in data and data["amount"] is not None:
        try:
            new_amount = round(float(data["amount"]), 2)
        except (ValueError, TypeError):
            new_amount = round(float(existing["amount"]), 2)
    else:
        new_amount = round(float(existing["amount"]), 2)

    # 4. Gift Surprise Handling (works seamlessly with both regular categories AND Spent from Savings)
    actor = getattr(g, "current_partner", None)
    if "is_gift" in data:
        if bool(data["is_gift"]):
            if not is_gift_addon_enabled(db):
                return jsonify({"error": "Gift Surprises add-on is currently disabled. Enable it in Budget Options or Settings."}), 400
            ok, reveal_or_err = _validate_gift_reveal_date(
                existing["date"], data.get("gift_reveal_date") or ""
            )
            if not ok:
                return jsonify({"error": reveal_or_err}), 400
            new_is_gift = 1
            new_gift_reveal_date = reveal_or_err
            new_gift_buyer_partner_id = (
                actor["id"]
                if actor
                else (existing["gift_buyer_partner_id"] or existing["partner_id"])
            )
            new_is_cc_payment = 0
            new_is_split = 0
            db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
        else:
            new_is_gift = 0
            new_gift_reveal_date = None
            new_gift_buyer_partner_id = None
    else:
        new_is_gift = int(existing["is_gift"] or 0)
        new_gift_reveal_date = existing["gift_reveal_date"]
        new_gift_buyer_partner_id = existing["gift_buyer_partner_id"]
        if new_is_cc_payment:
            new_is_gift = 0
            new_gift_reveal_date = None
            new_gift_buyer_partner_id = None

    if not new_is_savings_spend and not new_is_cc_payment and new_category.lower() != "split":
        _ensure_category_in_catalog(db, new_category, is_preloaded=1 if new_category in DEFAULT_CATEGORIES else 0, unarchive=True)
    db.execute(
        """
        UPDATE transactions
        SET category = ?, budget_month = ?, notes = ?, name = ?, amount = ?, account_id = ?, savings_account_id = ?, is_pending = ?, is_savings_spend = ?, is_cc_payment = ?, is_split = ?, is_gift = ?, gift_reveal_date = ?, gift_buyer_partner_id = ?
        WHERE id = ?
        """,
        (
            new_category,
            new_budget_month,
            new_notes,
            new_name,
            new_amount,
            new_account_id,
            new_savings_account_id,
            new_is_pending,
            new_is_savings_spend,
            new_is_cc_payment,
            new_is_split,
            new_is_gift,
            new_gift_reveal_date,
            new_gift_buyer_partner_id,
            tx_id,
        ),
    )
    if bool(existing["is_pending"]) and not new_is_pending:
        old_auth = (
            existing["authorized_amount"]
            if "authorized_amount" in existing.keys() and existing["authorized_amount"] is not None
            else existing["amount"]
        )
        _notify_if_closed_month_settled_higher(
            db,
            existing["merchant_name"] or new_name,
            old_auth,
            new_amount,
            new_budget_month,
            tx_id=tx_id,
            actor_partner_id=actor["id"] if actor else None,
        )
    db.commit()

    updated = dict(
        db.execute(
            """
            SELECT t.*,
                   a.name AS account_name, a.color AS account_color, a.mask AS account_mask,
                   sa.name AS savings_account_name, sa.color AS savings_account_color
            FROM transactions t
            LEFT JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts sa ON t.savings_account_id = sa.id
            WHERE t.id = ?
            """,
            (tx_id,),
        ).fetchone()
    )
    updated["is_savings_spend"] = is_tx_savings_spend(updated)
    updated["is_cc_payment"] = is_tx_cc_payment(updated)
    updated["is_gift"] = bool(updated.get("is_gift"))
    updated["gift_reveal_date"] = (updated.get("gift_reveal_date") or "").strip()[:10]
    updated["gift_buyer_partner_id"] = updated.get("gift_buyer_partner_id")
    updated["is_gift_revealed"] = bool(
        updated["is_gift"]
        and updated["gift_reveal_date"]
        and date.today().isoformat() >= updated["gift_reveal_date"]
    )
    split_rows = db.execute(
        "SELECT id, transaction_id, category, amount, notes FROM transaction_splits WHERE transaction_id = ? ORDER BY id ASC",
        (tx_id,),
    ).fetchall()
    updated["splits"] = [
        {
            "id": r["id"],
            "transaction_id": r["transaction_id"],
            "category": r["category"],
            "amount": round(float(r["amount"]), 2),
            "notes": r["notes"] or "",
        }
        for r in split_rows
    ]
    updated["is_split"] = bool(updated.get("is_split")) or len(updated["splits"]) > 0
    return jsonify(updated)


@finance_bp.route("/transactions/<int:tx_id>/split", methods=["POST"])
def split_transaction(tx_id: int):
    data = request.get_json(silent=True) or {}
    splits = data.get("splits")
    if not isinstance(splits, list) or len(splits) == 0:
        return jsonify({"error": "Splits array must contain at least one item"}), 400

    db = get_db()
    existing = db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Transaction not found"}), 404

    tx_amount = round(float(existing["amount"]), 2)

    # If only 1 split provided, treat as reverting to single category
    if len(splits) == 1:
        cat = (splits[0].get("category") or "General").strip()
        db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
        _ensure_category_in_catalog(db, cat, unarchive=True)
        db.execute(
            "UPDATE transactions SET category = ?, is_split = 0, is_cc_payment = 0, is_savings_spend = 0 WHERE id = ?",
            (cat, tx_id),
        )
        db.commit()
        return jsonify({
            "message": "Transaction reverted to single category",
            "id": tx_id,
            "category": cat,
            "is_split": False,
            "splits": [],
        })

    # Validate each split item and sum
    sum_amounts = 0.0
    cleaned_splits = []
    for sp in splits:
        cat = (sp.get("category") or "").strip()
        if not cat:
            return jsonify({"error": "Every split must have a selected category"}), 400
        try:
            amt = round(float(sp.get("amount") or 0.0), 2)
        except (ValueError, TypeError):
            return jsonify({"error": f"Invalid amount for category '{cat}'"}), 400
        if amt <= 0:
            return jsonify({"error": f"Split amount for '{cat}' must be greater than $0.00"}), 400
        sum_amounts += amt
        cleaned_splits.append({
            "category": cat,
            "amount": amt,
            "notes": (sp.get("notes") or "").strip(),
        })

    sum_amounts = round(sum_amounts, 2)
    # Allow 1 cent rounding difference and auto-adjust last split if needed
    diff = round(tx_amount - sum_amounts, 2)
    if abs(diff) > 0.01:
        return (
            jsonify({
                "error": f"Total split amounts (${sum_amounts:.2f}) must equal transaction amount (${tx_amount:.2f}). Difference: ${diff:.2f}"
            }),
            400,
        )
    if diff != 0.0:
        cleaned_splits[-1]["amount"] = round(cleaned_splits[-1]["amount"] + diff, 2)

    # Delete previous splits
    db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))

    # Insert new splits & ensure categories exist in catalog
    for sp in cleaned_splits:
        _ensure_category_in_catalog(db, sp["category"], unarchive=True)
        db.execute(
            """
            INSERT INTO transaction_splits (transaction_id, category, amount, notes)
            VALUES (?, ?, ?, ?)
            """,
            (tx_id, sp["category"], sp["amount"], sp["notes"]),
        )

    db.execute(
        """
        UPDATE transactions
        SET is_split = 1, is_cc_payment = 0, is_savings_spend = 0, category = 'Split'
        WHERE id = ?
        """,
        (tx_id,),
    )
    db.commit()

    saved_splits = [
        dict(r)
        for r in db.execute(
            "SELECT id, transaction_id, category, amount, notes FROM transaction_splits WHERE transaction_id = ? ORDER BY id ASC",
            (tx_id,),
        ).fetchall()
    ]
    return jsonify({
        "message": "Transaction split successfully",
        "id": tx_id,
        "is_split": True,
        "category": "Split",
        "splits": saved_splits,
    })


@finance_bp.route("/transactions/<int:tx_id>/split", methods=["DELETE"])
def revert_split_transaction(tx_id: int):
    data = request.get_json(silent=True) or {}
    db = get_db()
    existing = db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Transaction not found"}), 404

    # Determine fallback category: user specified, or first split category, or 'General'
    fallback_cat = (data.get("category") or "").strip()
    if not fallback_cat:
        first_sp = db.execute(
            "SELECT category FROM transaction_splits WHERE transaction_id = ? ORDER BY id ASC LIMIT 1",
            (tx_id,),
        ).fetchone()
        if first_sp and first_sp["category"]:
            fallback_cat = first_sp["category"]
        else:
            fallback_cat = "General"
    if fallback_cat.strip().lower() in NON_BUDGET_CATEGORIES:
        fallback_cat = "General"

    db.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (tx_id,))
    _ensure_category_in_catalog(db, fallback_cat, unarchive=True)
    db.execute(
        "UPDATE transactions SET is_split = 0, category = ? WHERE id = ?",
        (fallback_cat, tx_id),
    )
    db.commit()

    return jsonify({
        "message": "Transaction split removed, reverted to single category",
        "id": tx_id,
        "is_split": False,
        "category": fallback_cat,
        "splits": [],
    })


@finance_bp.route("/transactions/<int:tx_id>", methods=["DELETE"])
def delete_transaction(tx_id: int):
    db = get_db()
    db.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
    db.commit()
    return jsonify({"deleted": True, "id": tx_id})


@finance_bp.route("/budgets", methods=["POST"])
def upsert_budget():
    """
    Creates or updates a monthly category budget for a specific `budget_month`.
    `apply_scope`:
      - 'this_and_future' (default): updates `budget_month` and future months (plus base template), leaving past historical months untouched!
      - 'only_this_month': updates ONLY `budget_month`.
    """
    data = request.get_json(silent=True) or {}
    category = (data.get("category") or "").strip()
    monthly_limit = round(float(data.get("monthly_limit", 0)), 2)
    if not category or monthly_limit <= 0:
        return jsonify({"error": "Category and positive monthly_limit are required"}), 400
    if category.lower() in NON_BUDGET_CATEGORIES:
        return jsonify({"error": f"'{category}' is a transaction status and cannot be budgeted as a category."}), 400

    color = data.get("color", "#6366f1")
    target_month = (data.get("budget_month") or date.today().strftime("%Y-%m")).strip()[:7]
    apply_scope = data.get("apply_scope", "this_and_future")

    db = get_db()
    existing_cat_row = db.execute("SELECT * FROM category_catalog WHERE name = ?", (category,)).fetchone()
    if "allow_rollover" in data and data.get("allow_rollover") is not None:
        allow_rollover = 1 if bool(data.get("allow_rollover")) else 0
    elif existing_cat_row is not None and "allow_rollover" in existing_cat_row.keys():
        allow_rollover = 1 if existing_cat_row["allow_rollover"] else (1 if is_spending_money_category(category) else 0)
    else:
        allow_rollover = 1 if is_spending_money_category(category) else 0

    raw_ctype = (data.get("category_type") or (existing_cat_row["category_type"] if existing_cat_row and "category_type" in existing_cat_row.keys() else "") or "").strip().lower()
    category_type = raw_ctype if raw_ctype in VALID_CATEGORY_TYPES else _infer_default_category_type(category)

    _ensure_category_in_catalog(
        db,
        category,
        color=color,
        is_preloaded=1 if category in DEFAULT_CATEGORIES else 0,
        unarchive=True,
        allow_rollover=allow_rollover,
    )
    db.execute(
        "UPDATE category_catalog SET allow_rollover = ?, color = ?, category_type = ? WHERE name = ?",
        (allow_rollover, color, category_type, category),
    )
    db.execute("UPDATE budgets SET category_type = ? WHERE category = ?", (category_type, category))
    db.execute("UPDATE monthly_budgets SET category_type = ? WHERE category = ?", (category_type, category))
    # Ensure the target month is initialized before modifying it
    _ensure_monthly_budgets_for_month(db, target_month)

    db.execute(
        """
        INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
        VALUES (?, ?, ?, ?, 1, ?)
        ON CONFLICT(budget_month, category) DO UPDATE SET
            monthly_limit = excluded.monthly_limit,
            color = excluded.color,
            is_active = 1,
            allow_rollover = excluded.allow_rollover
        """,
        (target_month, category, monthly_limit, color, allow_rollover),
    )

    if apply_scope == "this_and_future":
        # Update base template for future uninitialized months
        db.execute(
            """
            INSERT INTO budgets (category, monthly_limit, color, allow_rollover)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(category) DO UPDATE SET
                monthly_limit = excluded.monthly_limit,
                color = excluded.color,
                allow_rollover = excluded.allow_rollover
            """,
            (category, monthly_limit, color, allow_rollover),
        )
        # Also update any already-initialized future months (> target_month), leaving past months (< target_month) untouched!
        future_months = db.execute(
            "SELECT DISTINCT budget_month FROM monthly_budgets WHERE budget_month > ?",
            (target_month,),
        ).fetchall()
        for fm in future_months:
            db.execute(
                """
                INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(budget_month, category) DO UPDATE SET
                    monthly_limit = excluded.monthly_limit,
                    color = excluded.color,
                    is_active = 1,
                    allow_rollover = excluded.allow_rollover
                """,
                (fm["budget_month"], category, monthly_limit, color, allow_rollover),
            )
        _sync_spending_money_to_partner(db, category, monthly_limit)
    else:
        # Even if only_this_month for limit, keep allow_rollover synced across category
        db.execute("UPDATE budgets SET allow_rollover = ? WHERE category = ?", (allow_rollover, category))
        db.execute("UPDATE monthly_budgets SET allow_rollover = ? WHERE category = ?", (allow_rollover, category))

    db.commit()
    row = dict(
        db.execute(
            "SELECT * FROM monthly_budgets WHERE budget_month = ? AND category = ?",
            (target_month, category),
        ).fetchone()
    )
    return jsonify(row), 201


@finance_bp.route("/budgets/<int:budget_id>", methods=["DELETE"])
def delete_budget(budget_id: int):
    """
    Removes/cancels a budget category in `month` (e.g. when cancelling Netflix).
    `apply_scope`:
      - 'this_and_future' (default): removes from `month` and future months, while keeping it in historical months `< month`!
      - 'only_this_month': removes from `month` only.
    """
    db = get_db()
    apply_scope = request.args.get("apply_scope", "this_and_future")

    mb_row = db.execute("SELECT * FROM monthly_budgets WHERE id = ?", (budget_id,)).fetchone()
    if mb_row:
        target_month = mb_row["budget_month"]
        category = mb_row["category"]
        db.execute("UPDATE monthly_budgets SET is_active = 0 WHERE id = ?", (budget_id,))
        if apply_scope == "this_and_future":
            db.execute("DELETE FROM budgets WHERE category = ?", (category,))
            db.execute(
                "UPDATE monthly_budgets SET is_active = 0 WHERE category = ? AND budget_month >= ?",
                (category, target_month),
            )
    else:
        # Fallback if deleting by base budgets id
        b_row = db.execute("SELECT * FROM budgets WHERE id = ?", (budget_id,)).fetchone()
        if b_row:
            db.execute("DELETE FROM budgets WHERE id = ?", (budget_id,))
            db.execute(
                "UPDATE monthly_budgets SET is_active = 0 WHERE category = ?",
                (b_row["category"],),
            )

    db.commit()
    return jsonify({"deleted": True, "id": budget_id})


# --- Category Management Panel API (Pre-Loaded & Custom Categories + Untracked Flagging) ---

@finance_bp.route("/categories", methods=["GET"])
def list_categories_catalog():
    current_ym = date.today().strftime("%Y-%m")
    selected_month = (request.args.get("month") or current_ym).strip()[:7]
    db = get_db()
    month_budgets = _ensure_monthly_budgets_for_month(db, selected_month)
    all_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS effective_budget_month
            FROM transactions t
            """
        ).fetchall()
    ]
    month_txs = [tx for tx in all_txs if tx["effective_budget_month"] == selected_month]
    payload = _build_category_management_payload(db, selected_month, month_budgets, month_txs, all_txs)
    return jsonify(payload)


@finance_bp.route("/categories", methods=["POST"])
def create_or_restore_category():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Category name is required"}), 400
    if name.lower() in NON_BUDGET_CATEGORIES:
        return jsonify({"error": f"'{name}' is a transaction status and cannot be tracked as a category."}), 400

    color = (data.get("color") or "#06b6d4").strip()
    monthly_limit = round(float(data.get("monthly_limit") or 0.0), 2)
    target_month = (data.get("budget_month") or date.today().strftime("%Y-%m")).strip()[:7]
    apply_scope = data.get("apply_scope", "this_and_future")
    if "allow_rollover" in data and data.get("allow_rollover") is not None:
        allow_rollover = 1 if bool(data.get("allow_rollover")) else 0
    else:
        allow_rollover = 1 if is_spending_money_category(name) else 0

    raw_ctype = (data.get("category_type") or "").strip().lower()
    category_type = raw_ctype if raw_ctype in VALID_CATEGORY_TYPES else _infer_default_category_type(name)

    db = get_db()
    _sync_category_catalog(db)
    db.execute(
        """
        INSERT INTO category_catalog (name, is_preloaded, is_archived, color, allow_rollover, category_type)
        VALUES (?, ?, 0, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            is_archived = 0,
            color = excluded.color,
            allow_rollover = excluded.allow_rollover,
            category_type = excluded.category_type
        """,
        (name, 1 if name in DEFAULT_CATEGORIES else 0, color, allow_rollover, category_type),
    )

    if monthly_limit > 0:
        _ensure_monthly_budgets_for_month(db, target_month)
        db.execute(
            """
            INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
            VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(budget_month, category) DO UPDATE SET
                monthly_limit = excluded.monthly_limit,
                color = excluded.color,
                is_active = 1,
                allow_rollover = excluded.allow_rollover
            """,
            (target_month, name, monthly_limit, color, allow_rollover),
        )
        if apply_scope == "this_and_future":
            db.execute(
                """
                INSERT INTO budgets (category, monthly_limit, color, allow_rollover)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(category) DO UPDATE SET
                    monthly_limit = excluded.monthly_limit,
                    color = excluded.color,
                    allow_rollover = excluded.allow_rollover
                """,
                (name, monthly_limit, color, allow_rollover),
            )
            future_months = db.execute(
                "SELECT DISTINCT budget_month FROM monthly_budgets WHERE budget_month > ?",
                (target_month,),
            ).fetchall()
            for fm in future_months:
                db.execute(
                    """
                    INSERT INTO monthly_budgets (budget_month, category, monthly_limit, color, is_active, allow_rollover)
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(budget_month, category) DO UPDATE SET
                        monthly_limit = excluded.monthly_limit,
                        color = excluded.color,
                        is_active = 1,
                        allow_rollover = excluded.allow_rollover
                    """,
                    (fm["budget_month"], name, monthly_limit, color, allow_rollover),
                )

    db.commit()
    cat_row = dict(db.execute("SELECT * FROM category_catalog WHERE name = ?", (name,)).fetchone())
    return jsonify(cat_row), 201


@finance_bp.route("/categories/type", methods=["PUT"])
def update_category_type():
    """Updates `category_type` ('everyday', 'fixed_bill', 'subscription', 'savings') for a category across catalog and budgets."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or data.get("category") or "").strip()
    raw_type = (data.get("category_type") or "").strip().lower()
    if not name or raw_type not in VALID_CATEGORY_TYPES:
        return jsonify({"error": f"Valid category name and category_type ({', '.join( sorted(VALID_CATEGORY_TYPES) )}) are required"}), 400

    db = get_db()
    _ensure_category_in_catalog(db, name, is_preloaded=1 if name in DEFAULT_CATEGORIES else 0, unarchive=False)
    db.execute("UPDATE category_catalog SET category_type = ? WHERE name = ?", (raw_type, name))
    db.execute("UPDATE budgets SET category_type = ? WHERE category = ?", (raw_type, name))
    db.execute("UPDATE monthly_budgets SET category_type = ? WHERE category = ?", (raw_type, name))
    db.commit()
    cat_row = db.execute("SELECT * FROM category_catalog WHERE name = ?", (name,)).fetchone()
    return jsonify(dict(cat_row) if cat_row else {"name": name, "category_type": raw_type})


@finance_bp.route("/categories/rollover", methods=["PUT"])
def toggle_category_rollover():
    """
    Enables or disables rollover spending (`allow_rollover`) for a category
    across `category_catalog`, `budgets`, and `monthly_budgets`.
    """
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or data.get("category") or "").strip()
    if not name:
        return jsonify({"error": "Category name is required"}), 400
    allow_rollover = 1 if bool(data.get("allow_rollover")) else 0

    db = get_db()
    _ensure_category_in_catalog(
        db,
        name,
        is_preloaded=1 if name in DEFAULT_CATEGORIES else 0,
        unarchive=True,
        allow_rollover=allow_rollover,
    )
    db.execute("UPDATE category_catalog SET allow_rollover = ? WHERE name = ?", (allow_rollover, name))
    db.execute("UPDATE budgets SET allow_rollover = ? WHERE category = ?", (allow_rollover, name))
    db.execute("UPDATE monthly_budgets SET allow_rollover = ? WHERE category = ?", (allow_rollover, name))
    db.commit()

    cat_row = db.execute("SELECT * FROM category_catalog WHERE name = ?", (name,)).fetchone()
    return jsonify({
        "name": name,
        "allow_rollover": bool(allow_rollover),
        "category": dict(cat_row) if cat_row else {"name": name, "allow_rollover": allow_rollover},
    })


@finance_bp.route("/categories", methods=["PUT"])
def rename_or_merge_category():
    """
    Renames a category or merges `old_name` into `new_name` across all transactions,
    budgets, monthly_budgets, purchase_requests, future_purchases, and category_catalog.
    """
    data = request.get_json(silent=True) or {}
    old_name = (data.get("old_name") or "").strip()
    new_name = (data.get("new_name") or "").strip()
    if not old_name or not new_name:
        return jsonify({"error": "Both old_name and new_name are required"}), 400
    if new_name.lower() in NON_BUDGET_CATEGORIES:
        return jsonify({"error": f"Cannot rename category to '{new_name}' (reserved transaction status)"}), 400

    db = get_db()
    _sync_category_catalog(db)

    if old_name == new_name:
        return jsonify({"updated": True, "old_name": old_name, "new_name": new_name})

    rename_category_in_db(db, old_name, new_name)
    db.commit()
    return jsonify({"updated": True, "old_name": old_name, "new_name": new_name})


@finance_bp.route("/categories", methods=["DELETE"])
def delete_or_archive_category():
    """
    Removes/archives a pre-loaded or custom category so it no longer clutters dropdowns or budgets.
    Optionally reassigns any existing transactions to `reassign_to`.
    """
    data = request.get_json(silent=True) or {}
    name = (request.args.get("name") or data.get("name") or "").strip()
    reassign_to = (request.args.get("reassign_to") or data.get("reassign_to") or "").strip()
    target_month = (request.args.get("month") or data.get("month") or date.today().strftime("%Y-%m")).strip()[:7]

    if not name:
        return jsonify({"error": "Category name is required"}), 400

    db = get_db()
    _sync_category_catalog(db)

    if reassign_to and reassign_to != name:
        _ensure_category_in_catalog(
            db,
            reassign_to,
            is_preloaded=1 if reassign_to in DEFAULT_CATEGORIES else 0,
            unarchive=True,
        )
        db.execute("UPDATE transactions SET category = ? WHERE category = ?", (reassign_to, name))
        db.execute("UPDATE transaction_splits SET category = ? WHERE category = ?", (reassign_to, name))
        db.execute("UPDATE purchase_requests SET category = ? WHERE category = ?", (reassign_to, name))
        db.execute("UPDATE future_purchases SET category = ? WHERE category = ?", (reassign_to, name))
    else:
        # Mark active/future-month transactions using this deleted category as 'Untracked' so the deleted category isn't shown as trackable
        db.execute(
            """
            UPDATE transactions
            SET category = ?
            WHERE category = ?
              AND COALESCE(NULLIF(budget_month, ''), substr(date, 1, 7)) >= ?
            """,
            (UNTRACKED_CATEGORY, name, target_month),
        )

    # Remove from base budgets and deactivate in monthly_budgets from target_month onward
    db.execute("DELETE FROM budgets WHERE category = ?", (name,))
    db.execute(
        "UPDATE monthly_budgets SET is_active = 0 WHERE category = ? AND budget_month >= ?",
        (name, target_month),
    )

    # Always archive in category_catalog so neither Plaid sync nor catalog discovery resurrects this deleted category
    db.execute(
        """
        INSERT INTO category_catalog (name, is_preloaded, is_archived, color)
        VALUES (?, ?, 1, '#6366f1')
        ON CONFLICT(name) DO UPDATE SET is_archived = 1
        """,
        (name, 1 if name in DEFAULT_CATEGORIES else 0),
    )

    db.commit()
    return jsonify({"deleted": True, "name": name, "reassigned_to": reassign_to or None})


# --- Savings & Brokerage Long-Term Analytics Module API ---

def _build_continuous_month_range(min_ym: str, max_ym: str) -> list[str]:
    if not min_ym or not max_ym or min_ym > max_ym:
        return [max_ym or date.today().strftime("%Y-%m")]
    months = []
    curr = min_ym
    guard = 0
    while curr <= max_ym and guard < 120:
        months.append(curr)
        curr = _shift_year_month(curr, 1)
        guard += 1
    return months


@finance_bp.route("/savings", methods=["GET"])
def get_savings_analytics():
    """
    Returns comprehensive Month-over-Month (MoM) and Year-over-Year (YoY) analytics
    for Savings & Brokerage accounts, Transfers into Savings, and Purchases Funded from Savings.
    """
    db = get_db()
    starting_ym = get_starting_budget_month(db)
    current_ym = max(date.today().strftime("%Y-%m"), starting_ym)
    raw_req_month = (request.args.get("month") or "").strip()[:7]
    selected_month = raw_req_month if len(raw_req_month) == 7 else current_ym
    household_partners = [
        dict(r)
        for r in db.execute(
            "SELECT id, name, email, avatar_color FROM partners ORDER BY id"
        ).fetchall()
    ]

    all_accounts = []
    for r in db.execute(
        """
        SELECT a.*,
               p.name AS owner_partner_name,
               p.avatar_color AS owner_partner_color
        FROM accounts a
        LEFT JOIN partners p ON a.owner_partner_id = p.id
        ORDER BY a.type, a.subtype, a.name
        """
    ).fetchall():
        acc_d = dict(r)
        acc_d.update(classify_savings_account(acc_d))
        all_accounts.append(acc_d)

    savings_accounts = [a for a in all_accounts if a["is_savings_or_brokerage"]]
    sav_acc_ids = {a["id"] for a in savings_accounts}
    acc_lookup = {a["id"]: a for a in all_accounts}

    # Ensure current month snapshot exists for each savings/brokerage account if it has no snapshot for current_ym
    for sa in savings_accounts:
        existing_snap = db.execute(
            "SELECT id FROM account_balance_snapshots WHERE account_id = ? AND snapshot_month = ?",
            (sa["id"], current_ym),
        ).fetchone()
        if not existing_snap:
            _upsert_account_balance_snapshot(db, sa["id"], float(sa["balance_current"] or 0.0), current_ym)
    db.commit()

    # Load all snapshots
    snapshot_rows = db.execute(
        "SELECT * FROM account_balance_snapshots ORDER BY snapshot_month ASC"
    ).fetchall()
    snapshots_by_acc = {}
    snapshot_months = set()
    for sr in snapshot_rows:
        aid = sr["account_id"]
        sm = (sr["snapshot_month"] or "").strip()[:7]
        if len(sm) == 7 and aid in sav_acc_ids:
            snapshots_by_acc.setdefault(aid, {})[sm] = {
                "id": sr["id"],
                "account_id": aid,
                "snapshot_month": sm,
                "balance": round(float(sr["balance"] or 0.0), 2),
                "notes": sr["notes"] or "",
                "updated_at": sr["updated_at"],
            }
            snapshot_months.add(sm)

    # Fetch all inflows and identify Transfers Into Savings
    all_incomes = [
        dict(r)
        for r in db.execute(
            """
            SELECT i.*,
                   COALESCE(NULLIF(i.budget_month, ''), substr(i.date, 1, 7)) AS effective_budget_month,
                   p.name AS partner_name,
                   p.avatar_color AS partner_color,
                   a.name AS account_name,
                   a.color AS account_color,
                   a.mask AS account_mask,
                   a.subtype AS account_subtype,
                   a.type AS account_type,
                   a.institution_name AS account_institution
            FROM income_entries i
            LEFT JOIN partners p ON i.partner_id = p.id
            LEFT JOIN accounts a ON i.account_id = a.id
            ORDER BY i.date DESC, i.id DESC
            """
        ).fetchall()
    ]

    savings_transfers = []
    for inc in all_incomes:
        inc["budget_month"] = inc["effective_budget_month"]
        itype = (inc.get("income_type") or "").strip().lower()
        aid = inc.get("account_id")
        text_blob = f"{inc.get('source_name') or ''} {inc.get('notes') or ''}".lower()
        is_sav_transfer = False
        if aid in sav_acc_ids and not is_return_refund(itype) and itype != "cc_payment":
            is_sav_transfer = True
        elif itype in ("savings_transfer", "transfer_to_savings"):
            is_sav_transfer = True
        elif itype in ("transfer", "account_transfer") and any(
            k in text_blob for k in ("saving", "hysa", "brokerage", "invest", "ira", "roth", "401k", "vault", "reserve")
        ):
            is_sav_transfer = True

        if is_sav_transfer:
            acc_info = acc_lookup.get(aid)
            inc["savings_bucket"] = acc_info["savings_bucket"] if acc_info else "savings"
            savings_transfers.append(inc)

    # Fetch all transactions and identify Purchases Funded from Savings
    all_txs = [
        dict(r)
        for r in db.execute(
            """
            SELECT t.*,
                   COALESCE(NULLIF(t.budget_month, ''), substr(t.date, 1, 7)) AS effective_budget_month,
                   p.name AS partner_name,
                   p.avatar_color AS partner_color,
                   a.name AS account_name,
                   a.color AS account_color,
                   a.mask AS account_mask,
                   a.institution_name AS account_institution,
                   sa.name AS savings_account_name,
                   sa.color AS savings_account_color,
                   sa.mask AS savings_account_mask
            FROM transactions t
            LEFT JOIN partners p ON t.partner_id = p.id
            LEFT JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts sa ON t.savings_account_id = sa.id
            ORDER BY t.date DESC, t.id DESC
            """
        ).fetchall()
    ]

    savings_spends = []
    today_iso_sav = date.today().isoformat()
    for tx in all_txs:
        tx["budget_month"] = tx["effective_budget_month"]
        tx["is_savings_spend"] = is_tx_savings_spend(tx)
        tx["is_gift"] = bool(tx.get("is_gift"))
        tx["gift_reveal_date"] = (tx.get("gift_reveal_date") or "").strip()[:10]
        tx["gift_buyer_partner_id"] = tx.get("gift_buyer_partner_id")
        tx["is_gift_revealed"] = bool(
            tx["is_gift"] and tx["gift_reveal_date"] and today_iso_sav >= tx["gift_reveal_date"]
        )
        if tx["is_savings_spend"] or (tx.get("account_id") in sav_acc_ids):
            eff_sav_acc_id = tx.get("savings_account_id") or (
                tx.get("account_id") if tx.get("account_id") in sav_acc_ids else None
            )
            tx["effective_savings_account_id"] = eff_sav_acc_id
            if eff_sav_acc_id and eff_sav_acc_id in acc_lookup:
                s_acc = acc_lookup[eff_sav_acc_id]
                tx["effective_savings_account_name"] = s_acc["name"]
                tx["effective_savings_account_color"] = s_acc["color"]
                tx["savings_bucket"] = s_acc["savings_bucket"]
            else:
                tx["effective_savings_account_name"] = "Household Savings"
                tx["effective_savings_account_color"] = "#10b981"
                tx["savings_bucket"] = "savings"
            savings_spends.append(tx)

    # Build timeline of months
    raw_months = {starting_ym, current_ym, selected_month}
    raw_months.update(snapshot_months)
    for tr in savings_transfers:
        if tr["budget_month"] and tr["budget_month"] >= starting_ym:
            raw_months.add(tr["budget_month"])
    for sp in savings_spends:
        if sp["budget_month"] and sp["budget_month"] >= starting_ym:
            raw_months.add(sp["budget_month"])
    for mb in db.execute("SELECT DISTINCT budget_month FROM monthly_budgets WHERE is_active = 1").fetchall():
        if mb["budget_month"] and mb["budget_month"] >= starting_ym:
            raw_months.add(mb["budget_month"])

    valid_months = sorted(m for m in raw_months if m and len(m) == 7)
    chron_months = _build_continuous_month_range(valid_months[0], valid_months[-1]) if valid_months else [current_ym]

    # Map inflows & outflows per account & month, plus unassigned household flows
    inflows_by_acc_ym = {aid: {} for aid in sav_acc_ids}
    unassigned_inflows_by_ym = {}
    total_inflows_by_ym = {}

    for tr in savings_transfers:
        ym = tr["budget_month"]
        amt = round(float(tr["amount"] or 0.0), 2)
        total_inflows_by_ym[ym] = round(total_inflows_by_ym.get(ym, 0.0) + amt, 2)
        aid = tr.get("account_id")
        if aid in sav_acc_ids:
            inflows_by_acc_ym[aid][ym] = round(inflows_by_acc_ym[aid].get(ym, 0.0) + amt, 2)
        else:
            unassigned_inflows_by_ym[ym] = round(unassigned_inflows_by_ym.get(ym, 0.0) + amt, 2)

    outflows_by_acc_ym = {aid: {} for aid in sav_acc_ids}
    unassigned_outflows_by_ym = {}
    total_outflows_by_ym = {}

    for sp in savings_spends:
        ym = sp["budget_month"]
        amt = round(float(sp["amount"] or 0.0), 2)
        total_outflows_by_ym[ym] = round(total_outflows_by_ym.get(ym, 0.0) + amt, 2)
        aid = sp.get("effective_savings_account_id")
        if aid in sav_acc_ids:
            outflows_by_acc_ym[aid][ym] = round(outflows_by_acc_ym[aid].get(ym, 0.0) + amt, 2)
        else:
            unassigned_outflows_by_ym[ym] = round(unassigned_outflows_by_ym.get(ym, 0.0) + amt, 2)

    # Reconstruct monthly balance curve per account
    account_series = {}
    acc_bal_by_ym = {aid: {} for aid in sav_acc_ids}

    for sa in savings_accounts:
        aid = sa["id"]
        curr_live_bal = round(float(sa["balance_current"] or 0.0), 2)
        acc_snaps = snapshots_by_acc.get(aid, {})

        # Step 1: Anchor known snapshots; always anchor current_ym to live balance unless a snapshot was explicitly set
        month_vals = {}
        for m, s_obj in acc_snaps.items():
            month_vals[m] = s_obj["balance"]
        if current_ym in chron_months:
            month_vals[current_ym] = curr_live_bal
        elif chron_months:
            month_vals[chron_months[-1]] = curr_live_bal

        # Step 2: Fill backwards from the earliest anchored month
        anchor_indices = [i for i, m in enumerate(chron_months) if m in month_vals]
        if not anchor_indices:
            for m in chron_months:
                month_vals[m] = curr_live_bal
        else:
            first_idx = anchor_indices[0]
            for idx in range(first_idx - 1, -1, -1):
                next_m = chron_months[idx + 1]
                curr_m = chron_months[idx]
                next_net = inflows_by_acc_ym[aid].get(next_m, 0.0) - outflows_by_acc_ym[aid].get(next_m, 0.0)
                month_vals[curr_m] = round(max(0.0, month_vals[next_m] - next_net), 2)

            # Step 3: Fill forwards between/after anchored months
            for idx in range(first_idx + 1, len(chron_months)):
                curr_m = chron_months[idx]
                if curr_m not in month_vals:
                    prev_m = chron_months[idx - 1]
                    curr_net = inflows_by_acc_ym[aid].get(curr_m, 0.0) - outflows_by_acc_ym[aid].get(curr_m, 0.0)
                    month_vals[curr_m] = round(max(0.0, month_vals[prev_m] + curr_net), 2)

        series_list = []
        for idx, m in enumerate(chron_months):
            end_bal = round(month_vals.get(m, curr_live_bal), 2)
            acc_bal_by_ym[aid][m] = end_bal
            tin = round(inflows_by_acc_ym[aid].get(m, 0.0), 2)
            tout = round(outflows_by_acc_ym[aid].get(m, 0.0), 2)
            nflow = round(tin - tout, 2)
            start_bal = round(month_vals[chron_months[idx - 1]], 2) if idx > 0 else round(max(0.0, end_bal - nflow), 2)
            mom_chg = round(end_bal - start_bal, 2)
            mom_pct = round((mom_chg / start_bal) * 100, 1) if start_bal > 0 else 0.0
            series_list.append({
                "month": m,
                "year": m[:4],
                "starting_balance": start_bal,
                "balance": end_bal,
                "ending_balance": end_bal,
                "transfers_in": tin,
                "savings_spent": tout,
                "net_flow": nflow,
                "mom_change": mom_chg,
                "mom_change_pct": mom_pct,
                "is_snapshot": m in acc_snaps,
            })
        account_series[str(aid)] = series_list

    # Build Combined Month-over-Month (MoM) Series
    monthly_chron = []
    combined_bal_by_ym = {}

    for idx, m in enumerate(chron_months):
        sav_bal = round(
            sum(acc_bal_by_ym[a["id"]].get(m, 0.0) for a in savings_accounts if a["savings_bucket"] == "savings"),
            2,
        )
        brok_bal = round(
            sum(acc_bal_by_ym[a["id"]].get(m, 0.0) for a in savings_accounts if a["savings_bucket"] == "brokerage"),
            2,
        )
        comb_bal = round(sav_bal + brok_bal, 2)
        combined_bal_by_ym[m] = comb_bal

        tin = round(total_inflows_by_ym.get(m, 0.0), 2)
        tout = round(total_outflows_by_ym.get(m, 0.0), 2)
        unassigned_out = round(unassigned_outflows_by_ym.get(m, 0.0), 2)
        nflow = round(tin - tout, 2)

        start_bal = combined_bal_by_ym[chron_months[idx - 1]] if idx > 0 else round(max(0.0, comb_bal - nflow), 2)
        mom_chg = round(comb_bal - start_bal, 2)
        mom_pct = round((mom_chg / start_bal) * 100, 1) if start_bal > 0 else 0.0

        prev_year_m = _shift_year_month(m, -12)
        if prev_year_m in combined_bal_by_ym:
            yoy_base = combined_bal_by_ym[prev_year_m]
        else:
            yoy_base = start_bal if idx == 0 else combined_bal_by_ym[chron_months[0]]
        yoy_chg = round(comb_bal - yoy_base, 2)
        yoy_pct = round((yoy_chg / yoy_base) * 100, 1) if yoy_base > 0 else 0.0

        monthly_chron.append({
            "month": m,
            "year": m[:4],
            "starting_balance": start_bal,
            "combined_balance": comb_bal,
            "savings_balance": sav_bal,
            "brokerage_balance": brok_bal,
            "transfers_in": tin,
            "savings_spent": tout,
            "unassigned_savings_spent": unassigned_out,
            "net_flow": nflow,
            "mom_change": mom_chg,
            "mom_change_pct": mom_pct,
            "yoy_change": yoy_chg,
            "yoy_change_pct": yoy_pct,
            "account_balances": {str(a["id"]): acc_bal_by_ym[a["id"]].get(m, 0.0) for a in savings_accounts},
            "account_transfers_in": {str(a["id"]): inflows_by_acc_ym[a["id"]].get(m, 0.0) for a in savings_accounts},
            "account_savings_spent": {str(a["id"]): outflows_by_acc_ym[a["id"]].get(m, 0.0) for a in savings_accounts},
        })

    # Build Year-over-Year (YoY) Series
    years_order = sorted({m[:4] for m in chron_months})
    yearly_chron = []
    for y_idx, yr in enumerate(years_order):
        yr_months = [row for row in monthly_chron if row["year"] == yr]
        if not yr_months:
            continue
        first_m = yr_months[0]
        last_m = yr_months[-1]
        yr_start_bal = yearly_chron[y_idx - 1]["ending_balance"] if y_idx > 0 else first_m["starting_balance"]
        yr_end_bal = last_m["combined_balance"]
        yr_sav_end = last_m["savings_balance"]
        yr_brok_end = last_m["brokerage_balance"]
        yr_tin = round(sum(r["transfers_in"] for r in yr_months), 2)
        yr_tout = round(sum(r["savings_spent"] for r in yr_months), 2)
        yr_unassigned_out = round(sum(r["unassigned_savings_spent"] for r in yr_months), 2)
        yr_net = round(yr_tin - yr_tout, 2)
        yoy_chg = round(yr_end_bal - yr_start_bal, 2)
        yoy_pct = round((yoy_chg / yr_start_bal) * 100, 1) if yr_start_bal > 0 else 0.0

        acc_yr_tin = {
            str(a["id"]): round(sum(r["account_transfers_in"].get(str(a["id"]), 0.0) for r in yr_months), 2)
            for a in savings_accounts
        }
        acc_yr_tout = {
            str(a["id"]): round(sum(r["account_savings_spent"].get(str(a["id"]), 0.0) for r in yr_months), 2)
            for a in savings_accounts
        }

        yearly_chron.append({
            "year": yr,
            "starting_balance": yr_start_bal,
            "ending_balance": yr_end_bal,
            "combined_balance": yr_end_bal,
            "savings_ending_balance": yr_sav_end,
            "brokerage_ending_balance": yr_brok_end,
            "transfers_in": yr_tin,
            "savings_spent": yr_tout,
            "unassigned_savings_spent": yr_unassigned_out,
            "net_flow": yr_net,
            "yoy_change": yoy_chg,
            "yoy_change_pct": yoy_pct,
            "months_count": len(yr_months),
            "account_ending_balances": last_m["account_balances"],
            "account_transfers_in": acc_yr_tin,
            "account_savings_spent": acc_yr_tout,
        })

    # Enrich each savings_account with current month & MoM/YoY metrics
    for sa in savings_accounts:
        aid = sa["id"]
        s_list = account_series.get(str(aid), [])
        sel_entry = next((r for r in s_list if r["month"] == selected_month), s_list[-1] if s_list else None)
        first_entry = s_list[0] if s_list else None
        sa["month_transfers_in"] = sel_entry["transfers_in"] if sel_entry else 0.0
        sa["month_savings_spent"] = sel_entry["savings_spent"] if sel_entry else 0.0
        sa["month_net_flow"] = sel_entry["net_flow"] if sel_entry else 0.0
        sa["mom_change"] = sel_entry["mom_change"] if sel_entry else 0.0
        sa["mom_change_pct"] = sel_entry["mom_change_pct"] if sel_entry else 0.0
        yoy_base_val = first_entry["starting_balance"] if first_entry else float(sa["balance_current"] or 0.0)
        sa["yoy_change"] = round(float(sa["balance_current"] or 0.0) - yoy_base_val, 2)
        sa["yoy_change_pct"] = (
            round((sa["yoy_change"] / yoy_base_val) * 100, 1) if yoy_base_val > 0 else 0.0
        )

    total_savings_bal = round(
        sum(float(a["balance_current"] or 0.0) for a in savings_accounts if a["savings_bucket"] == "savings"),
        2,
    )
    total_brokerage_bal = round(
        sum(float(a["balance_current"] or 0.0) for a in savings_accounts if a["savings_bucket"] == "brokerage"),
        2,
    )
    total_combined_bal = round(total_savings_bal + total_brokerage_bal, 2)

    sel_month_row = next(
        (r for r in monthly_chron if r["month"] == selected_month),
        monthly_chron[-1] if monthly_chron else None,
    )
    curr_year_row = yearly_chron[-1] if yearly_chron else None

    kpis = {
        "total_combined_balance": total_combined_bal,
        "total_savings_balance": total_savings_bal,
        "total_brokerage_balance": total_brokerage_bal,
        "savings_account_count": sum(1 for a in savings_accounts if a["savings_bucket"] == "savings"),
        "brokerage_account_count": sum(1 for a in savings_accounts if a["savings_bucket"] == "brokerage"),
        "total_tracked_accounts": len(savings_accounts),
        "month_transfers_in": sel_month_row["transfers_in"] if sel_month_row else 0.0,
        "month_savings_spent": sel_month_row["savings_spent"] if sel_month_row else 0.0,
        "month_net_flow": sel_month_row["net_flow"] if sel_month_row else 0.0,
        "mom_balance_change": sel_month_row["mom_change"] if sel_month_row else 0.0,
        "mom_balance_change_pct": sel_month_row["mom_change_pct"] if sel_month_row else 0.0,
        "yoy_balance_change": curr_year_row["yoy_change"] if curr_year_row else 0.0,
        "yoy_balance_change_pct": curr_year_row["yoy_change_pct"] if curr_year_row else 0.0,
        "all_time_transfers_in": round(sum(float(t["amount"] or 0.0) for t in savings_transfers), 2),
        "all_time_savings_spent": round(sum(float(s["amount"] or 0.0) for s in savings_spends), 2),
        "all_time_net_flow": round(
            sum(float(t["amount"] or 0.0) for t in savings_transfers)
            - sum(float(s["amount"] or 0.0) for s in savings_spends),
            2,
        ),
    }

    actor_sav = getattr(g, "current_partner", None)
    actor_sav_id = actor_sav["id"] if actor_sav else None
    visible_savings_spends = [
        tx for tx in savings_spends if not _is_gift_hidden_for_partner(tx, actor_sav_id)
    ]

    return jsonify({
        "starting_budget_month": starting_ym,
        "selected_month": selected_month,
        "current_calendar_month": current_ym,
        "available_months": list(reversed(chron_months)),
        "chronological_months": chron_months,
        "available_years": list(reversed(years_order)),
        "kpis": kpis,
        "savings_accounts": savings_accounts,
        "all_accounts": all_accounts,
        "partners": household_partners,
        "monthly_history": list(reversed(monthly_chron)),
        "monthly_chronological": monthly_chron,
        "yearly_history": list(reversed(yearly_chron)),
        "yearly_chronological": yearly_chron,
        "account_series": account_series,
        "savings_transfers": savings_transfers,
        "savings_spends": visible_savings_spends,
    })


@finance_bp.route("/savings/transfer", methods=["POST"])
def log_savings_transfer():
    """
    Logs a transfer/deposit into a savings or brokerage account.
    Optionally updates the target account's current balance and monthly snapshot.
    """
    data = request.get_json(silent=True) or {}
    amount = float(data.get("amount") or 0.0)
    if amount <= 0:
        return jsonify({"error": "Positive transfer amount is required"}), 400

    raw_acc_id = data.get("account_id")
    account_id = int(raw_acc_id) if raw_acc_id and str(raw_acc_id).isdigit() and int(raw_acc_id) > 0 else None

    actor = getattr(g, "current_partner", None)
    partner_id = data.get("partner_id") or (actor["id"] if actor else None)

    tx_date = (data.get("date") or date.today().isoformat()).strip()
    budget_month = (data.get("budget_month") or tx_date[:7]).strip()[:7]
    source_name = (data.get("source_name") or "Transfer to Savings").strip()
    notes = (data.get("notes") or "").strip()
    update_balance = bool(data.get("update_account_balance", True))

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO income_entries
        (partner_id, account_id, date, budget_month, source_name, amount, expected_monthly_amount, income_type, category, is_recurring, notes)
        VALUES (?, ?, ?, ?, ?, ?, 0.0, 'transfer', '', 0, ?)
        """,
        (
            int(partner_id) if partner_id else None,
            account_id,
            tx_date,
            budget_month,
            source_name,
            round(amount, 2),
            notes,
        ),
    )

    if account_id and update_balance:
        acc_row = db.execute("SELECT balance_current, balance_available FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if acc_row:
            new_curr = round(float(acc_row["balance_current"] or 0.0) + amount, 2)
            new_avail = round(float(acc_row["balance_available"] or 0.0) + amount, 2)
            db.execute(
                "UPDATE accounts SET balance_current = ?, balance_available = ? WHERE id = ?",
                (new_curr, new_avail, account_id),
            )
            _upsert_account_balance_snapshot(db, account_id, new_curr, budget_month, f"After +${amount:.2f} transfer")

    db.commit()
    row = dict(db.execute("SELECT * FROM income_entries WHERE id = ?", (cur.lastrowid,)).fetchone())
    return jsonify(row), 201


@finance_bp.route("/savings/spend", methods=["POST"])
def log_savings_spend():
    """
    Logs a big purchase funded from savings (`is_savings_spend = 1`, `category = 'Spent from Savings'`).
    Excluded from monthly living budgets, tracked in long-term Savings & Analytics.
    """
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    amount = float(data.get("amount") or 0.0)
    if not name or amount <= 0:
        return jsonify({"error": "Purchase name and positive amount are required"}), 400

    raw_acc_id = data.get("account_id")
    account_id = int(raw_acc_id) if raw_acc_id and str(raw_acc_id).isdigit() and int(raw_acc_id) > 0 else None

    raw_sav_id = data.get("savings_account_id") or raw_acc_id
    savings_account_id = int(raw_sav_id) if raw_sav_id and str(raw_sav_id).isdigit() and int(raw_sav_id) > 0 else None

    actor = getattr(g, "current_partner", None)
    partner_id = data.get("partner_id") or (actor["id"] if actor else None)

    tx_date = (data.get("date") or date.today().isoformat()).strip()
    budget_month = (data.get("budget_month") or tx_date[:7]).strip()[:7]
    notes = (data.get("notes") or "").strip()
    deduct_balance = bool(
        data.get("deduct_from_account_balance") or data.get("update_account_balance")
    )

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO transactions
        (account_id, savings_account_id, date, budget_month, name, merchant_name, amount, category, partner_id, is_shared, notes, is_pending, is_savings_spend)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0, 1)
        """,
        (
            account_id,
            savings_account_id,
            tx_date,
            budget_month,
            name,
            data.get("merchant_name") or name,
            round(amount, 2),
            SAVINGS_SPEND_CATEGORY,
            int(partner_id) if partner_id else None,
            notes,
        ),
    )

    if savings_account_id and deduct_balance:
        acc_row = db.execute("SELECT balance_current, balance_available FROM accounts WHERE id = ?", (savings_account_id,)).fetchone()
        if acc_row:
            new_curr = round(max(0.0, float(acc_row["balance_current"] or 0.0) - amount), 2)
            new_avail = round(max(0.0, float(acc_row["balance_available"] or 0.0) - amount), 2)
            db.execute(
                "UPDATE accounts SET balance_current = ?, balance_available = ? WHERE id = ?",
                (new_curr, new_avail, savings_account_id),
            )
            _upsert_account_balance_snapshot(db, savings_account_id, new_curr, budget_month, f"After -${amount:.2f} savings spend")

    db.commit()
    tx = dict(
        db.execute(
            """
            SELECT t.*,
                   a.name AS account_name, a.color AS account_color, a.mask AS account_mask,
                   sa.name AS savings_account_name, sa.color AS savings_account_color
            FROM transactions t
            LEFT JOIN accounts a ON t.account_id = a.id
            LEFT JOIN accounts sa ON t.savings_account_id = sa.id
            WHERE t.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    )
    tx["is_savings_spend"] = True
    return jsonify(tx), 201


@finance_bp.route("/savings/snapshots", methods=["POST", "PUT"])
def upsert_savings_snapshot():
    """
    Records or updates a monthly balance snapshot for a savings or brokerage account.
    """
    data = request.get_json(silent=True) or {}
    raw_acc_id = data.get("account_id")
    if not raw_acc_id or not str(raw_acc_id).isdigit():
        return jsonify({"error": "Valid account_id is required"}), 400
    account_id = int(raw_acc_id)

    snapshot_month = (data.get("snapshot_month") or date.today().strftime("%Y-%m")).strip()[:7]
    if len(snapshot_month) != 7:
        return jsonify({"error": "Valid YYYY-MM snapshot_month is required"}), 400

    try:
        balance = round(float(data.get("balance", 0.0)), 2)
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid balance amount"}), 400

    notes = (data.get("notes") or "").strip()
    db = get_db()
    current_ym = max(date.today().strftime("%Y-%m"), get_starting_budget_month(db))
    _upsert_account_balance_snapshot(db, account_id, balance, snapshot_month, notes or "Manual snapshot")

    # If updating the current month (or if update_current_balance is requested), sync live account balance
    if snapshot_month == current_ym or data.get("update_current_balance"):
        db.execute(
            "UPDATE accounts SET balance_current = ?, balance_available = ? WHERE id = ?",
            (balance, balance, account_id),
        )
    db.commit()
    snap = dict(
        db.execute(
            "SELECT * FROM account_balance_snapshots WHERE account_id = ? AND snapshot_month = ?",
            (account_id, snapshot_month),
        ).fetchone()
    )
    return jsonify(snap), 201

