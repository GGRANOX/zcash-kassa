"""AI features, paid through Overpay (https://overpay.com), with an offline fallback.

Overpay sells AI inference as orders paid from merchant credits, and those
credits are topped up with ZEC. So a café that earns ZEC can pay for its own
AI with the same money. Two features use it:

  * parse_order: free text in Russian, Kazakh or English ("два латте и круассан")
    -> a cart of menu items. The cart is always validated against the menu and
    shown to the cashier before an invoice is made.
  * daily_summary: a short end-of-day note for the owner, written from
    aggregate numbers only (no addresses, no memos, no customer data).

Without OVERPAY_TOKEN, a small keyword parser is used instead and every
result is labelled "offline parser", so nobody mistakes it for AI output.

API used (from Overpay's inference docs):
  POST {base}/api/v1/orders  {"listing_id": ..., "buyer_note": "<json: model, prompt>", "pay": "merchant_credits"}
  GET  {base}/api/v1/orders/{id}  -> order with "delivered_content" (JSON string with "description", "charged_cents")
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid

from .menu import Menu

OVERPAY_BASE = os.environ.get("OVERPAY_BASE", "https://overpay.com")
INFERENCE_LISTING = "7d695e95-6c9c-5a26-a685-57fec7f8bfad"
DEFAULT_MODEL = os.environ.get("OVERPAY_MODEL", "~anthropic/claude-haiku-latest")


class OverpayError(RuntimeError):
    pass


class Overpay:
    def __init__(self, token: str, base: str = OVERPAY_BASE, model: str = DEFAULT_MODEL, timeout: float = 30):
        self.token = token
        self.base = base.rstrip("/")
        self.model = model
        self.timeout = timeout

    def _req(self, method: str, path: str, body: dict | None = None, idem: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read())
            except ValueError:
                err = {}
            raise OverpayError(f"HTTP {exc.code} {err.get('code', '')} {err.get('error', '')}".strip()) from exc
        return payload.get("data", payload)

    def ask(self, prompt: str, wait: float = 60) -> tuple[str, float]:
        """Run one inference order; returns (answer text, charged cents)."""
        note = json.dumps({"model": self.model, "prompt": prompt})
        order = self._req("POST", "/api/v1/orders",
                          {"listing_id": INFERENCE_LISTING, "buyer_note": note, "pay": "merchant_credits"},
                          idem=str(uuid.uuid4()))
        oid = order.get("id") or order.get("order_id")
        deadline = time.time() + wait
        while not order.get("delivered_content"):
            if order.get("status") in ("failed", "cancelled", "refunded"):
                raise OverpayError(f"order {oid} {order.get('status')}")
            if time.time() > deadline:
                raise OverpayError(f"order {oid} not delivered in {wait}s")
            time.sleep(1)
            order = self._req("GET", f"/api/v1/orders/{oid}")
        content = order["delivered_content"]
        content = json.loads(content) if isinstance(content, str) else content
        if content.get("error"):
            raise OverpayError(str(content["error"]))
        cents = float(content.get("charged_cents") or 0)
        return str(content.get("description", "")), cents

    def credits(self) -> dict:
        """Merchant credit balances (read only)."""
        return self._req("GET", "/api/v1/merchant_credits")

    def allowance_address(self) -> dict:
        """The account's fixed shielded Zcash address for topping up credits (read only)."""
        return self._req("GET", "/api/v1/merchant_credits/allowance_address")


def client_from_env() -> Overpay | None:
    token = os.environ.get("OVERPAY_TOKEN", "").strip()
    return Overpay(token) if token else None


# ---------------------------------------------------------------- order parsing

ORDER_PROMPT = """You are the order taker of a campus café in Kazakhstan.
Menu (sku: name, aliases): {menu}
Customer said: "{text}"
Return ONLY a JSON array like [{{"sku": "latte", "qty": 2}}] using skus from the menu.
Skip anything not on the menu. No prose."""

NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "один": 1, "одна": 1, "одно": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "бір": 1, "екі": 2, "үш": 3, "төрт": 4, "бес": 5,
}


def offline_parse(text: str, menu: Menu) -> list[dict]:
    """Keyword parser: '2 латте и круассан' -> [{latte, 2}, {croissant, 1}]. Not AI."""
    words = re.findall(r"[\w-]+", text.lower())
    cart: dict[str, int] = {}
    qty = None
    for w in words:
        if w.isdigit():
            qty = int(w)
            continue
        if w in NUMBER_WORDS:
            qty = NUMBER_WORDS[w]
            continue
        for item in menu.items.values():
            if any(w == a or (len(a) > 4 and w.startswith(a[:-1])) for a in item.aliases):
                cart[item.sku] = cart.get(item.sku, 0) + (qty or 1)
                qty = None
                break
    return [{"sku": s, "qty": q} for s, q in cart.items()]


def _extract_json_array(answer: str) -> list:
    m = re.search(r"\[.*\]", answer, re.S)
    if not m:
        raise OverpayError("AI answer had no JSON array")
    return json.loads(m.group(0))


def parse_order(text: str, menu: Menu, client: Overpay | None = None) -> dict:
    """Returns {"cart": [...], "parsed_by": str, "cost_cents": float}. The cart is menu-validated."""
    if client is None:
        return {"cart": menu.cart(offline_parse(text, menu)), "parsed_by": "offline parser", "cost_cents": 0.0}
    listing = "; ".join(f"{i.sku}: {i.name} ({', '.join(i.aliases)})" for i in menu.items.values())
    answer, cents = client.ask(ORDER_PROMPT.format(menu=listing, text=text.replace('"', "'")[:300]))
    lines = [line for line in _extract_json_array(answer) if str(line.get("sku", "")).lower() in menu.items]
    return {"cart": menu.cart(lines), "parsed_by": f"overpay:{client.model}", "cost_cents": cents}


SUMMARY_PROMPT = """Write 3 short sentences for a café owner about today's sales, in plain English.
Numbers (aggregate only): {numbers}"""


def daily_summary(numbers: dict, client: Overpay | None = None) -> dict:
    if client is None:
        top = max(numbers.get("items", {"-": 0}).items(), key=lambda kv: kv[1])[0]
        text = (f"{numbers['orders_paid']} paid orders, {numbers['revenue_kzt']} KZT. "
                f"Best seller: {top}. Refunds: {numbers['refunds']}. (offline template, not AI)")
        return {"text": text, "by": "offline template", "cost_cents": 0.0}
    text, cents = client.ask(SUMMARY_PROMPT.format(numbers=json.dumps(numbers)))
    return {"text": text, "by": f"overpay:{client.model}", "cost_cents": cents}
