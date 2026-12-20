"""The till's state machine. Pure logic: no network, no wallet, fully unit-tested.

Every invoice gets its own diversified Orchard address (diversifier index =
invoice number). The chain watcher reports each shielded note received on an
invoice address; the engine decides whether it pays the invoice, is a partial
payment, an overpayment, a late or extra payment, or just carries a refund
address in its memo. Refunds are queued as actions that the till daemon sends
as shielded transactions and then confirms with `mark_sent`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal

from .menu import kzt_to_zat, total_kzt

MEMO_PREFIX = "KASSA1"
REFUND_FEE_ZAT = 10_000  # ZIP-317 fee of a 2-action Orchard transaction; refunds below 2x this are kept


@dataclass
class Config:
    quote_blocks: int = 20  # how long a price quote is valid, in blocks
    first_invoice: int = 1001  # diversifier index 0 stays the café's main address
    refund_fee_zat: int = REFUND_FEE_ZAT
    stamps_per_reward: int = 5  # loyalty: N stamps = reward_kzt off one order (max 6, memo size)
    reward_kzt: int = 1200  # one latte


@dataclass
class Payment:
    txid: str
    outindex: int
    zat: int
    height: int
    memo: str
    kind: str  # "payment", "late", "extra", "memo-only"


@dataclass
class Refund:
    id: str
    invoice: int
    zat: int  # amount sent to the customer
    reason: str
    status: str = "queued"  # queued, held (no refund address yet), sent, kept (too small)
    txid: str = ""
    created_height: int = 0
    sent_height: int = 0
    memo: str = ""  # set for loyalty stamp notices (zat == 0)


@dataclass
class Invoice:
    no: int
    address: str
    cart: list
    total_kzt: int
    rate_kzt_per_zec: str
    due_zat: int
    created_height: int
    expires_height: int
    status: str = "open"  # open, partial, paid, expired, refunded
    paid_zat: int = 0
    paid_height: int = 0
    refund_address: str = ""
    order_text: str = ""
    parsed_by: str = ""  # "overpay:<model>", "offline parser" or "cashier"
    ai_cost_cents: float = 0.0
    stamp_request: str = ""  # blinded loyalty token from the payment memo
    stamp: str = ""  # "", "queued", "held", "sent"
    discount_kzt: int = 0  # loyalty reward applied
    payments: list = field(default_factory=list)
    refunds: list = field(default_factory=list)


def parse_memo(memo: str) -> dict:
    """Customer memos understood by the till (anything else is ignored):
         KASSA1 REFUND <unified address> [STAMP <blinded token>]
         KASSA1 REDEEM <token>.<token>... <aggregate signature>
    """
    parts = memo.split()
    if len(parts) < 3 or parts[0] != MEMO_PREFIX:
        return {}
    out: dict = {}
    if parts[1] == "REFUND" and parts[2][:1] == "u":
        out["refund"] = parts[2]
        if len(parts) >= 5 and parts[3] == "STAMP":
            out["stamp"] = parts[4]
    elif parts[1] == "REDEEM" and len(parts) >= 4:
        out["redeem"] = (parts[2].split("."), parts[3])
    return out


class Engine:
    def __init__(self, config: Config | None = None):
        self.config = config or Config()
        self.invoices: dict[int, Invoice] = {}
        self.refunds: dict[str, Refund] = {}
        self.seen: set[str] = set()  # "txid:outindex" already processed
        self.events: list[dict] = []
        self.next_no = self.config.first_invoice
        self.spent_tokens: set[str] = set()
        # Set by the till (never persisted): signer(blinded) -> blind signature,
        # verifier(tokens, aggregate_sig) -> bool. Without them, loyalty is off.
        self.signer = None
        self.verifier = None

    # ---------------------------------------------------------------- helpers

    def _log(self, height: int, kind: str, text: str, invoice: int | None = None) -> None:
        self.events.append({"height": height, "kind": kind, "text": text, "invoice": invoice})

    def _queue_refund(self, inv: Invoice, gross_zat: int, reason: str, height: int, cafe_pays_fee: bool) -> Refund:
        fee = 0 if cafe_pays_fee else self.config.refund_fee_zat
        rid = f"R{inv.no}-{len(inv.refunds) + 1}"
        if gross_zat - fee < self.config.refund_fee_zat:
            r = Refund(rid, inv.no, 0, reason, "kept", created_height=height)
            self._log(height, "kept", f"#{inv.no}: {gross_zat} zat {reason}, too small to refund (network fee), kept", inv.no)
        else:
            status = "queued" if inv.refund_address else "held"
            r = Refund(rid, inv.no, gross_zat - fee, reason, status, created_height=height)
            text = f"#{inv.no}: refund {r.zat} zat queued ({reason})"
            if status == "held":
                text = f"#{inv.no}: refund {r.zat} zat held ({reason}); waiting for the customer's refund address"
            self._log(height, "refund", text, inv.no)
        self.refunds[rid] = r
        inv.refunds.append(rid)
        return r

    def _release_held(self, inv: Invoice, height: int) -> None:
        for rid in inv.refunds:
            r = self.refunds[rid]
            if r.status == "held":
                r.status = "queued"
                what = "loyalty stamp" if r.memo else f"refund {r.zat} zat"
                self._log(height, "refund", f"#{inv.no}: refund address received, {what} released", inv.no)
        if inv.stamp == "held":
            inv.stamp = "queued"

    def _issue_stamp(self, inv: Invoice, height: int) -> None:
        """Sign the customer's blinded token and queue it as an encrypted 0-value memo."""
        if not inv.stamp_request or inv.stamp or self.signer is None or inv.paid_zat == 0:
            return
        try:
            sig = self.signer(inv.stamp_request)
        except ValueError:
            self._log(height, "stamp", f"#{inv.no}: invalid stamp request ignored", inv.no)
            return
        rid = f"S{inv.no}"
        status = "queued" if inv.refund_address else "held"
        self.refunds[rid] = Refund(rid, inv.no, 0, "loyalty stamp", status, created_height=height,
                                   memo=f"{MEMO_PREFIX} STAMP #{inv.no} {sig}")
        inv.refunds.append(rid)
        inv.stamp = status
        self._log(height, "stamp", f"#{inv.no}: loyalty stamp signed blind, sending to the customer", inv.no)

    def _redeem(self, inv: Invoice, tokens: list[str], agg_sig: str, height: int) -> None:
        def reject(why: str) -> None:
            self._log(height, "rejected", f"#{inv.no}: stamp redemption rejected ({why})", inv.no)

        if self.verifier is None:
            return reject("loyalty is off")
        if inv.status not in ("open", "partial") or height > inv.expires_height:
            return reject(f"order is {inv.status}")
        if inv.discount_kzt:
            return reject("reward already applied")
        if len(tokens) != self.config.stamps_per_reward or len(set(tokens)) != len(tokens):
            return reject(f"need {self.config.stamps_per_reward} different stamps")
        if any(t in self.spent_tokens for t in tokens):
            return reject("a stamp was already used")
        if not self.verifier(tokens, agg_sig):
            return reject("bad signature")
        self.spent_tokens.update(tokens)
        inv.discount_kzt = min(self.config.reward_kzt, inv.total_kzt)
        inv.due_zat = kzt_to_zat(inv.total_kzt - inv.discount_kzt, Decimal(inv.rate_kzt_per_zec))
        self._log(height, "reward", f"#{inv.no}: {len(tokens)} stamps redeemed, {inv.discount_kzt} KZT off, "
                                    f"now due {inv.due_zat} zat", inv.no)
        if inv.paid_zat >= inv.due_zat:
            inv.status = "paid"
            inv.paid_height = height
            how = "free with loyalty stamps" if inv.due_zat == 0 else f"paid {inv.paid_zat} zat of {inv.due_zat}"
            self._log(height, "paid", f"#{inv.no}: {how}", inv.no)
            if inv.paid_zat > inv.due_zat:
                self._queue_refund(inv, inv.paid_zat - inv.due_zat, "overpayment", height, cafe_pays_fee=False)
        elif inv.paid_zat:
            inv.status = "partial"

    # ---------------------------------------------------------------- cashier

    def create_invoice(self, address_for, cart: list, rate_kzt_per_zec: Decimal, height: int,
                       order_text: str = "", parsed_by: str = "cashier", ai_cost_cents: float = 0.0) -> Invoice:
        """address_for(no) must return the diversified address with diversifier index `no`."""
        no = self.next_no
        self.next_no += 1
        kzt = total_kzt(cart)
        inv = Invoice(
            no=no,
            address=address_for(no),
            cart=cart,
            total_kzt=kzt,
            rate_kzt_per_zec=str(rate_kzt_per_zec),
            due_zat=kzt_to_zat(kzt, rate_kzt_per_zec),
            created_height=height,
            expires_height=height + self.config.quote_blocks,
            order_text=order_text,
            parsed_by=parsed_by,
            ai_cost_cents=ai_cost_cents,
        )
        self.invoices[no] = inv
        self._log(height, "invoice", f"#{no}: {kzt} KZT = {inv.due_zat} zat, valid until block {inv.expires_height}", no)
        return inv

    def refund_items(self, no: int, sku: str | None, reason: str, height: int) -> Refund:
        """Staff refund of a paid order (all of it, or one line). The café pays the network fee."""
        inv = self.invoices[no]
        if inv.status != "paid":
            raise ValueError(f"invoice #{no} is {inv.status}, only paid orders can be refunded")
        already = sum(self.refunds[r].zat for r in inv.refunds if self.refunds[r].reason.startswith("staff"))
        if sku is None:
            amount = inv.due_zat - already
        else:
            line = next((line for line in inv.cart if line["sku"] == sku), None)
            if line is None:
                raise ValueError(f"{sku} is not in invoice #{no}")
            amount = kzt_to_zat(line["price_kzt"], Decimal(inv.rate_kzt_per_zec))
            amount = min(amount, inv.due_zat - already)
        if amount <= 0:
            raise ValueError(f"invoice #{no} is already fully refunded")
        r = self._queue_refund(inv, amount, f"staff: {reason}", height, cafe_pays_fee=True)
        if sku is None or already + amount >= inv.due_zat:
            inv.status = "refunded"
        return r

    # ---------------------------------------------------------------- chain input

    def process_note(self, no: int, txid: str, outindex: int, zat: int, height: int, memo: str) -> None:
        key = f"{txid}:{outindex}"
        if key in self.seen:
            return  # replayed / already counted
        self.seen.add(key)
        inv = self.invoices.get(no)
        if inv is None:
            self._log(height, "ignored", f"note {zat} zat on unknown invoice address {no}")
            return
        info = parse_memo(memo)
        if info.get("refund") and not inv.refund_address:
            inv.refund_address = info["refund"]
            self._release_held(inv, height)
        if info.get("stamp") and not inv.stamp_request:
            inv.stamp_request = info["stamp"]
        if zat == 0:
            inv.payments.append(asdict(Payment(txid, outindex, zat, height, memo[:80], "memo-only")))
            if info.get("redeem"):
                self._redeem(inv, *info["redeem"], height)
            return

        if inv.status in ("open", "partial") and height <= inv.expires_height:
            inv.paid_zat += zat
            inv.payments.append(asdict(Payment(txid, outindex, zat, height, memo, "payment")))
            if inv.paid_zat >= inv.due_zat:
                inv.status = "paid"
                inv.paid_height = height
                self._log(height, "paid", f"#{no}: paid {inv.paid_zat} zat of {inv.due_zat}", no)
                excess = inv.paid_zat - inv.due_zat
                if excess > 0:
                    self._queue_refund(inv, excess, "overpayment", height, cafe_pays_fee=False)
                self._issue_stamp(inv, height)
            else:
                inv.status = "partial"
                self._log(height, "partial", f"#{no}: got {inv.paid_zat} of {inv.due_zat} zat, waiting for the rest", no)
            return

        kind = "late" if inv.status in ("open", "partial", "expired") else "extra"
        inv.payments.append(asdict(Payment(txid, outindex, zat, height, memo, kind)))
        reason = "paid after the quote expired" if kind == "late" else f"extra payment on a {inv.status} order"
        self._queue_refund(inv, zat, reason, height, cafe_pays_fee=False)

    def tick(self, height: int) -> None:
        """Expire quotes whose window has passed; partial payments are refunded."""
        for inv in self.invoices.values():
            if inv.status in ("open", "partial") and height > inv.expires_height:
                was = inv.status
                inv.status = "expired"
                self._log(height, "expired", f"#{inv.no}: quote expired", inv.no)
                if was == "partial":
                    self._queue_refund(inv, inv.paid_zat, "incomplete payment", height, cafe_pays_fee=False)

    # ---------------------------------------------------------------- refunds out

    def pending_refunds(self) -> list[Refund]:
        return [r for r in self.refunds.values() if r.status == "queued"]

    def refund_output(self, r: Refund) -> tuple[str, int, str]:
        inv = self.invoices[r.invoice]
        return (inv.refund_address, r.zat, r.memo or f"{MEMO_PREFIX} REFUNDED #{inv.no} {r.reason}"[:500])

    def mark_sent(self, rid: str, txid: str, height: int) -> None:
        r = self.refunds[rid]
        r.status, r.txid, r.sent_height = "sent", txid, height
        if r.memo:
            self.invoices[r.invoice].stamp = "sent"
            self._log(height, "sent", f"#{r.invoice}: loyalty stamp sent (encrypted memo)", r.invoice)
        else:
            self._log(height, "sent", f"#{r.invoice}: refund {r.zat} zat sent", r.invoice)

    # ---------------------------------------------------------------- persistence

    def to_dict(self) -> dict:
        return {
            "config": asdict(self.config),
            "next_no": self.next_no,
            "invoices": {str(k): asdict(v) for k, v in self.invoices.items()},
            "refunds": {k: asdict(v) for k, v in self.refunds.items()},
            "seen": sorted(self.seen),
            "spent_tokens": sorted(self.spent_tokens),
            "events": self.events,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Engine":
        e = cls(Config(**d["config"]))
        e.next_no = d["next_no"]
        e.invoices = {int(k): Invoice(**v) for k, v in d["invoices"].items()}
        e.refunds = {k: Refund(**v) for k, v in d["refunds"].items()}
        e.seen = set(d["seen"])
        e.spent_tokens = set(d.get("spent_tokens", []))
        e.events = d["events"]
        return e
