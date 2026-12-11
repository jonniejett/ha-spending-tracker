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

# Plaid categories that are moving money around, not real spending
NOT_SPENDING = {"Transfer Out", "Transfer In", "Loan Payments"}

# Plaid's main categories, always offered in the list
STANDARD_CATEGORIES = [
    "Bank Fees", "Entertainment", "Food And Drink", "General Merchandise", "General Services",
    "Government And Non Profit", "Home Improvement", "Income", "Loan Payments", "Medical",
    "Personal Care", "Rent And Utilities", "Transfer In", "Transfer Out", "Transportation", "Travel",
]


def load_rules():
    if os.path.exists(RULES_FILE):
        with open(RULES_FILE) as f:
            r = json.load(f)
    else:
        r = {}
    r.setdefault("merchants", {})
    r.setdefault("transactions", {})
    r.setdefault("custom", [])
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
    return t["category"]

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
    cursor = data.get("cursor")
    txns = data.get("transactions", {})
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

    accounts = []
    account_names = {}
    for a in accounts_result["accounts"]:
        name = a.get("official_name") or a.get("name")
        account_names[a["account_id"]] = name
        accounts.append({
            "name": name,
            "mask": a.get("mask"),
            "type": a.get("subtype") or a.get("type"),
            "current": a["balances"].get("current"),
            "available": a["balances"].get("available"),
        })

    # Transactions for the chosen month, with your own categories applied
    rules = load_rules()
    all_txns = []
    for txn_id, t in data["transactions"].items():
        t = dict(t)
        t["id"] = txn_id
        t["plaid_category"] = t["category"]
        t["category"] = effective_category(txn_id, t, rules)
        all_txns.append(t)
    months = sorted({t["date"][:7] for t in all_txns}, reverse=True)
    month_txns = [t for t in all_txns if t["date"].startswith(month)]
    month_txns.sort(key=lambda t: t["date"], reverse=True)

    by_category = defaultdict(float)
    spent = 0.0
    money_in = 0.0
    for t in month_txns:
        if t["amount"] > 0:
            # Skip moving money between your own accounts and paying off cards,
            # so they don't count as "spending" twice.
            if t["category"] in NOT_SPENDING:
                continue
            by_category[t["category"]] += t["amount"]
            spent += t["amount"]
        else:
            money_in += -t["amount"]

    categories = sorted(
        [{"category": c, "total": round(v, 2)} for c, v in by_category.items()],
        key=lambda x: x["total"],
        reverse=True,
    )

    for t in month_txns:
        t["account"] = account_names.get(t["account_id"], "")
        t["has_rule"] = merchant_key(t.get("name")) in rules["merchants"]

    # Every category name you can pick from
    all_category_names = sorted(
        {t["category"] for t in all_txns} | set(STANDARD_CATEGORIES) | set(rules["custom"]) | set(rules["merchants"].values())
    )

    return jsonify({
        "month": month,
        "months": months,
        "spent": round(spent, 2),
        "money_in": round(money_in, 2),
        "categories": categories,
        "transactions": month_txns,
        "accounts": accounts,
        "all_categories": all_category_names,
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
