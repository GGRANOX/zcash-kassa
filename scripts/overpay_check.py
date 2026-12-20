"""One-off live check of the Overpay integration (needs internet and your own developer key).

  export OVERPAY_TOKEN=...        # from overpay.com/account/api_keys; never commit it
  python3 scripts/overpay_check.py

Runs one real order-parsing request and one owner summary through Overpay,
prints the answers and what they cost. Needs no Zcash node.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kassa import ai  # noqa: E402
from kassa.menu import Menu  # noqa: E402

client = ai.client_from_env()
if client is None:
    raise SystemExit("set OVERPAY_TOKEN first")
menu = Menu.load()
for text in ("два латте и круассан", "екі шай, бір самса", "one americano and two samsas please"):
    res = ai.parse_order(text, menu, client)
    print(f"{text!r} -> {[(l['sku'], l['qty']) for l in res['cart']]}  ({res['parsed_by']}, {res['cost_cents']}¢)")
s = ai.daily_summary({"orders_paid": 4, "revenue_kzt": 9400, "refunds": 4, "items": {"Latte": 3, "Americano": 3}}, client)
print(f"summary ({s['by']}, {s['cost_cents']}¢): {s['text']}")
