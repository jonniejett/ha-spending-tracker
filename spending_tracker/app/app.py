"""
Spending Tracker - a small app that uses the Plaid API.

What this file does (the "server"):
  1. Keeps your Plaid keys secret (they never go to the web page).
  2. Talks to Plaid for you: connects a bank, pulls transactions and balances.
  3. Saves what it downloads in data.json so it doesn't re-download everything.
  4. Sends the web page (templates/index.html) to your browser.

Run it with:  python app.py   then open http://localhost:5050
"""

import json
import os
import re
import time
from collections import defaultdict
from datetime import date

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

# ---------------------------------------------------------------------------
# Step 1: Load your settings from the .env file
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
# Where keys and bank data are kept. Inside Home Assistant this is /data, which survives restarts and updates.
DATA_DIR = os.getenv("DATA_DIR", HERE)
load_dotenv(os.path.join(DATA_DIR, "plaid-keys.txt"))  # your keys live here
load_dotenv(os.path.join(HERE, ".env"))

PLAID_CLIENT_ID = os.getenv("PLAID_CLIENT_ID", "")
PLAID_SECRET = os.getenv("PLAID_SECRET", "")
# Ignore the placeholder text if the keys were never pasted in
if PLAID_CLIENT_ID.startswith("paste_"):
    PLAID_CLIENT_ID = ""
if PLAID_SECRET.startswith("paste_"):
    PLAID_SECRET = ""

PLAID_ENV = os.getenv("PLAID_ENV", "sandbox").lower()  # "sandbox" or "production"

PLAID_URLS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}
PLAID_BASE_URL = PLAID_URLS.get(PLAID_ENV, PLAID_URLS["sandbox"])

DATA_FILE = os.path.join(DATA_DIR, "data.json")

app = Flask(__name__)


# ---------------------------------------------------------------------------
# Step 2: Small helpers
# ---------------------------------------------------------------------------
class PlaidError(Exception):
    pass


def plaid_post(endpoint, body):
    """Send one request to Plaid. Every request includes your keys."""
    payload = {"client_id": PLAID_CLIENT_ID, "secret": PLAID_SECRET, **body}
    base = PLAID_URLS.get(PLAID_ENV, PLAID_URLS["sandbox"])
    resp = requests.post(f"{base}{endpoint}", json=payload, timeout=30)
    data = resp.json()
    if resp.status_code != 200:
        # Plaid explains what went wrong in these fields
        msg = data.get("error_message") or str(data)
        code = data.get("error_code", "UNKNOWN")
        raise PlaidError(f"{code}: {msg}")
    return data


def load_data():
    """Read saved info (bank connection, transactions) from data.json."""
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            return json.load(f)
    return {"access_token": None, "cursor": None, "transactions": {}}


def save_data(data):
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)


def pretty_category(raw):
    """Turn 'FOOD_AND_DRINK' into 'Food And Drink'."""
    if not raw:
        return "Other"
    return raw.replace("_", " ").title()



# ---------------------------------------------------------------------------
# Your own categories
#   rules.json keeps your choices separate from the bank data, so they
#   survive even if you disconnect and reconnect the bank.
#   - "merchants": always put this store in this category
#   - "transactions": just this one purchase goes in this category
#   - "custom": categories you created yourself
# ---------------------------------------------------------------------------
RULES_FILE = os.path.join(DATA_DIR, "rules.json")

from categories import GROUPS, SPECIAL, auto_category, group_of


def load_rules():
    if os.path.exists(RULES_FILE):
        with open(RULES_FILE) as f:
            r = json.load(f)
    else:
        r = {}
    r.setdefault("merchants", {})
    r.setdefault("transactions", {})
    r.setdefault("custom", [])
    r.setdefault("account_labels", {})
    r.setdefault("custom_groups", {})
    return r


def save_rules(r):
    with open(RULES_FILE, "w") as f:
        json.dump(r, f, indent=2)


def merchant_key(name):
    return (name or "").strip().lower()


def effective_category(txn_id, t, rules):
    if txn_id in rules["transactions"]:
        return rules["transactions"][txn_id]
    m = merchant_key(t.get("name"))
    if m in rules["merchants"]:
        return rules["merchants"][m]
    return auto_category(t)

def find_recurring(transactions):
    """Charges from the same store, about the same amount, in at least 2 different months."""
    from statistics import median
    skip_words = ("xfer", "transfer to", "payment received", "thank you", "deposit", "zelle", "venmo")
    # (Oportun's savings moves are skipped later as transfers; its fee still counts)
    by_store = defaultdict(list)
    for txn_id, t in transactions.items():
        name = merchant_key(t.get("name"))
        if t["amount"] <= 0 or not name or any(w in name for w in skip_words):
            continue
        by_store[name].append((txn_id, t))

    txn_ids, bills = set(), []
    this_month = date.today().strftime("%Y-%m")
    for name, items in by_store.items():
        # a store can have more than one plan (e.g. two Klarna orders), so group by similar amounts
        items.sort(key=lambda x: x[1]["amount"])
        clusters = []
        for txn_id, t in items:
            for c in clusters:
                if abs(t["amount"] - c["mid"]) <= max(1.0, 0.1 * c["mid"]):
                    c["items"].append((txn_id, t))
                    c["mid"] = median(x[1]["amount"] for x in c["items"])
                    break
            else:
                clusters.append({"mid": t["amount"], "items": [(txn_id, t)]})
        for c in clusters:
            months = {t["date"][:7] for _, t in c["items"]}
            if len(months) < 2:
                continue
            c["items"].sort(key=lambda x: x[1]["date"])
            last_id, last = c["items"][-1]
            txn_ids.update(i for i, _ in c["items"])
            amounts = [x[1]["amount"] for x in c["items"]]
            bills.append({
                "name": last.get("name"),
                "amount": round(c["mid"], 2),
                "count": len(c["items"]),
                "spread": round(max(amounts) - min(amounts), 2),
                "months": len(months),
                "last_date": last["date"],
                "last_id": last_id,
                "this_month": this_month in months,
                # loan and pay-later payments often show as transfers but are real monthly bills
                "keep_if_transfer": False,
            })
    return {"txn_ids": txn_ids, "bills": bills}


# ---------------------------------------------------------------------------
# Step 3: The web page
# ---------------------------------------------------------------------------
@app.route("/")
def home():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# Step 4: Connecting a bank (Plaid "Link")
#   a) The page asks us for a "link token" (a one-time pass to open Plaid).
#   b) You log in to your bank inside Plaid's pop-up.
#   c) Plaid gives the page a "public token".
#   d) We trade that for an "access token" and save it. That access token
#      is what lets us read this bank's data from now on.
# ---------------------------------------------------------------------------
@app.route("/api/link-token", methods=["POST"])
def create_link_token():
    try:
        result = plaid_post("/link/token/create", {
            "client_name": "My Spending Tracker",
            "user": {"client_user_id": "local-user"},
            "products": ["transactions"],
            "country_codes": ["US"],
            "language": "en",
        })
        return jsonify({"link_token": result["link_token"]})
    except PlaidError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/exchange-token", methods=["POST"])
def exchange_token():
    public_token = request.json.get("public_token")
    try:
        result = plaid_post("/item/public_token/exchange", {"public_token": public_token})
    except PlaidError as e:
        return jsonify({"error": str(e)}), 400

    # A new bank connection starts fresh
    data = {"access_token": result["access_token"], "cursor": None, "transactions": {}}
    save_data(data)
    return jsonify({"ok": True})


@app.route("/api/save-keys", methods=["POST"])
def save_keys():
    """Check the keys typed into the web page, then save them in plaid-keys.txt."""
    global PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV
    new_env = request.json.get("environment") or PLAID_ENV
    if new_env not in PLAID_URLS:
        return jsonify({"error": "Unknown environment."}), 400
    client_id = "".join((request.json.get("client_id") or "").split())
    secret = "".join((request.json.get("secret") or "").split())
    if not client_id or not secret:
        return jsonify({"error": "Please fill in both boxes."}), 400
    if client_id == secret:
        return jsonify({"error": "Both boxes have the same code. The second box needs the Sandbox secret, not the client_id."}), 400
    if not re.fullmatch(r"[0-9a-f]{24}", client_id):
        return jsonify({"error": f"The client_id doesn't look right. It should be 24 letters and numbers; you pasted {len(client_id)} characters."}), 400
    if not re.fullmatch(r"[0-9a-f]{30}", secret):
        return jsonify({"error": f"The secret doesn't look right. A Plaid secret is 30 letters and numbers; you pasted {len(secret)} characters."}), 400

    # Ask Plaid whether these keys work before saving them
    old = (PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV)
    PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV = client_id, secret, new_env
    try:
        plaid_post("/link/token/create", {
            "client_name": "My Spending Tracker",
            "user": {"client_user_id": "local-user"},
            "products": ["transactions"],
            "country_codes": ["US"],
            "language": "en",
        })
    except PlaidError as e:
        PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV = old
        msg = str(e)
        row = "Production" if new_env == "production" else "Sandbox"
        if "INVALID_API_KEYS" in msg:
            msg = (f"Plaid says these keys don't match. Make sure the second box has the secret from the "
                   f"{row} row, and that both codes are from the same Plaid account.")
        return jsonify({"error": msg}), 400

    # A bank connected in test mode doesn't work with real keys (and the other way round),
    # so switching between them starts fresh.
    if new_env != old[2]:
        data = load_data()
        if data.get("access_token"):
            try:
                PLAID_ENV = old[2]
                PLAID_CLIENT_ID, PLAID_SECRET = old[0], old[1]
                plaid_post("/item/remove", {"access_token": data["access_token"]})
            except Exception:
                pass
            finally:
                PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV = client_id, secret, new_env
        if os.path.exists(DATA_FILE):
            os.remove(DATA_FILE)

    with open(os.path.join(DATA_DIR, "plaid-keys.txt"), "w") as f:
        f.write("# Your Plaid keys (saved by the app)\n")
        f.write(f"PLAID_CLIENT_ID={client_id}\n")
        f.write(f"PLAID_SECRET={secret}\n")
        f.write(f"PLAID_ENV={PLAID_ENV}\n")
    return jsonify({"ok": True})


@app.route("/api/status")
def status():
    data = load_data()
    return jsonify({
        "connected": bool(data.get("access_token")),
        "environment": PLAID_ENV,
        "keys_set": bool(PLAID_CLIENT_ID and PLAID_SECRET),
    })


# ---------------------------------------------------------------------------
# Step 5: Getting transactions
#   Plaid's /transactions/sync gives us only what changed since last time:
#   new ones (added), changed ones (modified), and deleted ones (removed).
#   The "cursor" is a bookmark that remembers where we left off.
# ---------------------------------------------------------------------------
def sync_transactions(data):
    txns = data.get("transactions", {})
    # Older saved data didn't keep Plaid's detailed category; download everything again once.
    if any("detailed" not in t for t in txns.values()):
        txns = {}
        data["cursor"] = None
    cursor = data.get("cursor")
    has_more = True
    attempts = 0

    while has_more:
        body = {"access_token": data["access_token"], "count": 500}
        if cursor:
            body["cursor"] = cursor
        result = plaid_post("/transactions/sync", body)

        # Right after connecting, Plaid may still be gathering your history.
        # If nothing came back yet, wait a few seconds and try again.
        nothing_yet = not result["added"] and not cursor and not result["has_more"]
        if nothing_yet and attempts < 5:
            attempts += 1
            time.sleep(3)
            continue

        for t in result["added"] + result["modified"]:
            pfc = t.get("personal_finance_category") or {}
            txns[t["transaction_id"]] = {
                "date": t["date"],
                "name": t.get("merchant_name") or t.get("name"),
                "amount": t["amount"],  # positive = money out, negative = money in
                "category": pretty_category(pfc.get("primary")),
                "primary": pfc.get("primary") or "",
                "detailed": pfc.get("detailed") or "",
                "pending": t.get("pending", False),
                "account_id": t["account_id"],
            }
        for t in result["removed"]:
            txns.pop(t["transaction_id"], None)

        cursor = result["next_cursor"]
        has_more = result["has_more"]

    data["cursor"] = cursor
    data["transactions"] = txns
    save_data(data)


@app.route("/api/refresh", methods=["POST"])
def refresh():
    data = load_data()
    if not data.get("access_token"):
        return jsonify({"error": "No bank connected yet."}), 400
    try:
        sync_transactions(data)
    except PlaidError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "count": len(data["transactions"])})


# ---------------------------------------------------------------------------
# Step 6: The summary the web page shows
# ---------------------------------------------------------------------------
@app.route("/api/summary")
def summary():
    data = load_data()
    if not data.get("access_token"):
        return jsonify({"error": "No bank connected yet."}), 400

    month = request.args.get("month") or date.today().strftime("%Y-%m")

    # Account balances
    try:
        accounts_result = plaid_post("/accounts/get", {"access_token": data["access_token"]})
    except PlaidError as e:
        return jsonify({"error": str(e)}), 400

    rules = load_rules()

    # Simple account names, e.g. "Checking ••7400"
    accounts = []
    account_names = {}
    for a in accounts_result["accounts"]:
        kind = (a.get("subtype") or a.get("type") or "account").replace("_", " ").title()
        short = f"{kind} ••{a.get('mask') or ''}"
        account_names[a["account_id"]] = short
        bal = a["balances"]
        is_debt = a.get("type") in ("credit", "loan")
        accounts.append({
            "id": a["account_id"],
            "name": short,
            "bank_name": a.get("official_name") or a.get("name"),
            "mask": a.get("mask"),
            "type": kind,
            "is_debt": is_debt,
            "current": bal.get("current"),
            "available": bal.get("available"),
            "person": rules["account_labels"].get(a["account_id"], ""),
        })
    # cash first, then cards and loans
    accounts.sort(key=lambda x: (x["is_debt"], x["name"]))

    def person_of(account_id):
        return rules["account_labels"].get(account_id) or account_names.get(account_id, "Unknown")

    # Find charges that come out every month (same store, about the same amount, 2+ months)
    recurring = find_recurring(data["transactions"])

    # Sort every purchase into a category and group
    all_txns = []
    for txn_id, t in data["transactions"].items():
        t = dict(t)
        t["id"] = txn_id
        t["recurring"] = txn_id in recurring["txn_ids"]
        if txn_id in rules["transactions"]:
            t["category"] = rules["transactions"][txn_id]
        elif merchant_key(t.get("name")) in rules["merchants"]:
            t["category"] = rules["merchants"][merchant_key(t.get("name"))]
        else:
            t["category"] = auto_category(t)
        t["group"] = group_of(t["category"], rules["custom_groups"])
        t["is_transfer"] = t["category"] == "Transfer"
        t["is_income"] = t["category"] == "Income"
        t["person"] = person_of(t["account_id"])
        all_txns.append(t)

    months = sorted({t["date"][:7] for t in all_txns} | {month}, reverse=True)
    y, mo = map(int, month.split("-"))
    prev_month = f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"
    person_filter = request.args.get("person") or ""

    def totals_for(month_str):
        spent, money_in = 0.0, 0.0
        by_cat = defaultdict(lambda: defaultdict(float))
        for t in all_txns:
            if not t["date"].startswith(month_str) or t["is_transfer"]:
                continue
            if person_filter and t["person"] != person_filter:
                continue
            if t["is_income"]:
                money_in += -t["amount"]
                continue
            # Purchases add to spending; refunds (negative) take it back off
            by_cat[t["category"]][t["person"]] += t["amount"]
            spent += t["amount"]
        return spent, money_in, by_cat

    spent, money_in, by_cat = totals_for(month)

    # Money moved into Oportun savings this month (out minus back in)
    saved_oportun = sum(
        t["amount"] for t in all_txns
        if t["date"].startswith(month) and "oportun" in (t.get("name") or "").lower() and t["is_transfer"]
    )
    prev_spent, _, prev_by_cat = totals_for(prev_month)

    def pct(v):
        return round(100 * v / spent, 1) if spent > 0 else 0

    groups = {}
    for cat, per in by_cat.items():
        total = sum(per.values())
        if total <= 0.005:
            continue
        g = group_of(cat, rules["custom_groups"])
        grp = groups.setdefault(g, {"group": g, "total": 0.0, "last_month": 0.0,
                                     "by_person": defaultdict(float), "categories": []})
        grp["total"] += total
        for p, v in per.items():
            grp["by_person"][p] += v
        grp["categories"].append({
            "category": cat,
            "total": round(total, 2),
            "share": pct(total),
            "last_month": round(sum(prev_by_cat.get(cat, {}).values()), 2),
            "by_person": {p: round(v, 2) for p, v in per.items() if abs(v) > 0.005},
        })
    for cat, per in prev_by_cat.items():
        g = group_of(cat, rules["custom_groups"])
        if g in groups:
            groups[g]["last_month"] += sum(per.values())
    group_list = []
    for g in groups.values():
        g["categories"].sort(key=lambda c: c["total"], reverse=True)
        g["share"] = pct(g["total"])
        g["total"] = round(g["total"], 2)
        g["last_month"] = round(g["last_month"], 2)
        g["by_person"] = {p: round(v, 2) for p, v in g["by_person"].items() if abs(v) > 0.005}
        group_list.append(g)
    group_list.sort(key=lambda g: g["total"], reverse=True)

    per_person = defaultdict(float)
    for per in by_cat.values():
        for p, v in per.items():
            per_person[p] += v

    month_txns = [t for t in all_txns if t["date"].startswith(month)
                  and (not person_filter or t["person"] == person_filter)]
    month_txns.sort(key=lambda t: t["date"], reverse=True)
    for t in month_txns:
        t["account"] = account_names.get(t["account_id"], "")
        t["has_rule"] = merchant_key(t.get("name")) in rules["merchants"]

    # Categories to pick from, grouped like the page
    choices = {g: list(cats) for g, cats in GROUPS.items()}
    for cat, g in rules["custom_groups"].items():
        choices.setdefault(g, [])
        if cat not in choices[g]:
            choices[g].append(cat)
    for cat in set(rules["merchants"].values()) | set(rules["transactions"].values()):
        g = group_of(cat, rules["custom_groups"])
        if g not in SPECIAL and cat not in choices.setdefault(g, []):
            choices[g].append(cat)
    choices["Not spending"] = list(SPECIAL)

    # Monthly bills list
    by_id = {t["id"]: t for t in all_txns}
    bills = []
    for b in recurring["bills"]:
        last = by_id.get(b["last_id"])
        if not last or last["is_income"]:
            continue
        if last["is_transfer"] and not b["keep_if_transfer"]:
            continue
        # A bill comes about once a month (not every few days like groceries)
        if b["count"] > b["months"] + 1:
            continue
        # Everyday shopping only counts if it's the exact same amount every time (like Prime)
        everyday = last["group"] in ("Groceries", "Eating Out", "Shopping") or last["category"] in (
            "Gas (Car)", "Public Transit", "Uber & Taxis", "Parking & Tolls", "Home Repairs & Furniture")
        if everyday and (b["spread"] > 0.01 or b["count"] != b["months"]):
            continue
        if not everyday and b["spread"] > max(1.0, 0.05 * b["amount"]):
            continue
        bills.append({
            "name": b["name"],
            "amount": b["amount"],
            "months": b["months"],
            "last_date": b["last_date"],
            "category": last["category"],
            "group": last["group"],
            "this_month": b["this_month"] if month == date.today().strftime("%Y-%m") else None,
        })
    bills.sort(key=lambda b: (b["group"], -b["amount"]))

    labeled = bool(rules["account_labels"])
    people = sorted({person_of(a) for a in account_names}) if labeled else []

    return jsonify({
        "month": month,
        "months": months,
        "spent": round(spent, 2),
        "money_in": round(money_in, 2),
        "groups": group_list,
        "transactions": month_txns,
        "accounts": accounts,
        "category_choices": choices,
        "group_names": list(GROUPS.keys()),
        "prev_month": prev_month,
        "prev_spent": round(prev_spent, 2),
        "per_person": {p: round(v, 2) for p, v in per_person.items()} if labeled else {},
        "people": people,
        "person_filter": person_filter,
        "bills": bills,
        "saved_oportun": round(saved_oportun, 2),
        "bills_total": round(sum(b["amount"] for b in bills), 2),
    })


@app.route("/api/set-category", methods=["POST"])
def set_category():
    """Change a transaction's category, and optionally every purchase from that store."""
    body = request.json or {}
    txn_id = body.get("transaction_id")
    category = " ".join((body.get("category") or "").split())[:40]
    for_store = bool(body.get("apply_to_merchant"))
    if not category:
        return jsonify({"error": "Please type a category name."}), 400

    data = load_data()
    t = data.get("transactions", {}).get(txn_id)
    if not t:
        return jsonify({"error": "That transaction wasn't found. Try Refresh."}), 400

    rules = load_rules()
    if category not in rules["custom"]:
        rules["custom"].append(category)
    new_group = (body.get("group") or "").strip()
    if new_group and new_group in GROUPS and group_of(category, rules["custom_groups"]) == "Other" \
            and category not in GROUPS.get("Other", []):
        rules["custom_groups"][category] = new_group
    if for_store:
        m = merchant_key(t.get("name"))
        rules["merchants"][m] = category
        # a store rule replaces one-off choices for that store
        for other_id, other in data["transactions"].items():
            if merchant_key(other.get("name")) == m:
                rules["transactions"].pop(other_id, None)
    else:
        rules["transactions"][txn_id] = category
    save_rules(rules)
    return jsonify({"ok": True})


@app.route("/api/label-account", methods=["POST"])
def label_account():
    """Say whose card/account this is, e.g. "Leonora"."""
    body = request.json or {}
    account_id = body.get("account_id")
    label = " ".join((body.get("label") or "").split())[:30]
    if not account_id:
        return jsonify({"error": "Missing account."}), 400
    rules = load_rules()
    if label:
        rules["account_labels"][account_id] = label
    else:
        rules["account_labels"].pop(account_id, None)
    save_rules(rules)
    return jsonify({"ok": True})


@app.route("/api/remove-store-rule", methods=["POST"])
def remove_store_rule():
    """Stop always putting a store in one category (go back to the bank's category)."""
    body = request.json or {}
    data = load_data()
    t = data.get("transactions", {}).get(body.get("transaction_id"))
    if not t:
        return jsonify({"error": "That transaction wasn't found."}), 400
    rules = load_rules()
    rules["merchants"].pop(merchant_key(t.get("name")), None)
    save_rules(rules)
    return jsonify({"ok": True})


@app.route("/api/disconnect", methods=["POST"])
def disconnect():
    """Forget the bank connection and delete the saved data."""
    data = load_data()
    if data.get("access_token"):
        try:
            plaid_post("/item/remove", {"access_token": data["access_token"]})
        except PlaidError:
            pass
    if os.path.exists(DATA_FILE):
        os.remove(DATA_FILE)
    return jsonify({"ok": True})


if __name__ == "__main__":
    if not (PLAID_CLIENT_ID and PLAID_SECRET):
        print("\n*** Your Plaid keys are missing. Open plaid-keys.txt and fill them in. ***\n")
    print(f"Using Plaid {PLAID_ENV}. Open http://localhost:5050 in your browser.")
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=5050, debug=False)
