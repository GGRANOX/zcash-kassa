import json
import threading
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

from kassa import ai
from kassa.books import build_report, reconcile
from kassa.customer import parse_uri
from kassa.engine import Config, Engine, parse_memo
from kassa.menu import Menu, kzt_to_zat
from kassa.till import payment_uri

RATE = Decimal(250000)  # KZT per ZEC (demo rate)
MENU = Menu.load()
REFUND = "KASSA1 REFUND uregtest1customer"


def addr(no):
    return f"uregtest1invoice{no}"


def new_engine(**kw):
    return Engine(Config(quote_blocks=10, **kw))


def invoice(e, height=100, lines=({"sku": "latte", "qty": 2}, {"sku": "croissant", "qty": 1})):
    return e.create_invoice(addr, MENU.cart(list(lines)), RATE, height)


class MenuTest(unittest.TestCase):
    def test_price_rounds_up_to_1000_zat(self):
        self.assertEqual(kzt_to_zat(3200, RATE), 1_280_000)  # 3200/250000 ZEC exactly
        self.assertEqual(kzt_to_zat(1, RATE), 1000)  # tiny amounts round up, never down

    def test_unknown_item_rejected(self):
        with self.assertRaises(ValueError):
            MENU.cart([{"sku": "vodka", "qty": 1}])
        with self.assertRaises(ValueError):
            MENU.cart([{"sku": "latte", "qty": 99}])
        with self.assertRaises(ValueError):
            MENU.cart([])


class EngineTest(unittest.TestCase):
    def test_exact_payment(self):
        e = new_engine()
        inv = invoice(e)
        self.assertEqual(inv.no, 1001)
        self.assertEqual(inv.total_kzt, 3200)
        e.process_note(1001, "t1", 0, inv.due_zat, 101, REFUND)
        self.assertEqual(inv.status, "paid")
        self.assertEqual(e.pending_refunds(), [])
        self.assertEqual(inv.refund_address, "uregtest1customer")

    def test_partial_then_top_up(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, 1_000_000, 101, REFUND)
        self.assertEqual(inv.status, "partial")
        e.process_note(1001, "t2", 0, inv.due_zat - 1_000_000, 103, "")
        self.assertEqual(inv.status, "paid")
        self.assertEqual(e.pending_refunds(), [])

    def test_partial_then_expiry_refunds_minus_fee(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, 1_000_000, 101, REFUND)
        e.tick(111)
        self.assertEqual(inv.status, "expired")
        [r] = e.pending_refunds()
        self.assertEqual(r.zat, 1_000_000 - 10_000)
        self.assertEqual(e.refund_output(r)[0], "uregtest1customer")

    def test_overpayment_refunds_excess(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat + 500_000, 101, REFUND)
        self.assertEqual(inv.status, "paid")
        [r] = e.pending_refunds()
        self.assertEqual(r.zat, 500_000 - 10_000)
        self.assertEqual(r.reason, "overpayment")

    def test_tiny_overpayment_is_kept(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat + 5_000, 101, REFUND)
        self.assertEqual(e.pending_refunds(), [])
        self.assertEqual(list(e.refunds.values())[0].status, "kept")

    def test_late_payment_refunded_in_full_minus_fee(self):
        e = new_engine()
        inv = invoice(e)
        e.tick(111)
        self.assertEqual(inv.status, "expired")
        e.process_note(1001, "t1", 0, inv.due_zat, 112, REFUND)
        self.assertEqual(inv.status, "expired")
        [r] = e.pending_refunds()
        self.assertEqual(r.zat, inv.due_zat - 10_000)
        self.assertIn("expired", r.reason)

    def test_payment_mined_at_deadline_counts(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat, 110, REFUND)  # expires_height == 110
        self.assertEqual(inv.status, "paid")

    def test_second_payment_after_paid_is_refunded(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat, 101, REFUND)
        e.process_note(1001, "t2", 0, inv.due_zat, 102, REFUND)
        [r] = e.pending_refunds()
        self.assertIn("extra payment", r.reason)

    def test_replayed_note_counted_once(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, 1_000_000, 101, REFUND)
        e.process_note(1001, "t1", 0, 1_000_000, 101, REFUND)
        self.assertEqual(inv.paid_zat, 1_000_000)

    def test_refund_held_until_memo_with_address(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat + 300_000, 101, "")  # plain wallet, no memo
        self.assertEqual(e.pending_refunds(), [])
        self.assertEqual(list(e.refunds.values())[0].status, "held")
        e.process_note(1001, "t2", 0, 0, 104, REFUND)  # customer sends a 0-value memo later
        [r] = e.pending_refunds()
        self.assertEqual(r.zat, 300_000 - 10_000)

    def test_refund_address_cannot_be_replaced(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat, 101, REFUND)
        e.process_note(1001, "t2", 0, 0, 102, "KASSA1 REFUND uregtest1attacker")
        self.assertEqual(inv.refund_address, "uregtest1customer")

    def test_staff_refund_full_and_item(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat, 101, REFUND)
        r1 = e.refund_items(1001, "croissant", "stale croissant", 102)
        self.assertEqual(r1.zat, kzt_to_zat(800, RATE))  # café pays the fee on its own mistake
        self.assertEqual(inv.status, "paid")
        r2 = e.refund_items(1001, None, "coffee cold", 103)
        self.assertEqual(r1.zat + r2.zat, inv.due_zat)
        self.assertEqual(inv.status, "refunded")
        with self.assertRaises(ValueError):
            e.refund_items(1001, None, "again", 104)

    def test_cannot_refund_unpaid(self):
        e = new_engine()
        invoice(e)
        with self.assertRaises(ValueError):
            e.refund_items(1001, None, "x", 101)

    def test_unknown_invoice_ignored(self):
        e = new_engine()
        e.process_note(4242, "t1", 0, 1000, 101, "")
        self.assertEqual(e.events[-1]["kind"], "ignored")

    def test_mark_sent_and_state_round_trip(self):
        e = new_engine()
        inv = invoice(e)
        e.process_note(1001, "t1", 0, inv.due_zat + 500_000, 101, REFUND)
        [r] = e.pending_refunds()
        e.mark_sent(r.id, "txr", 102)
        e2 = Engine.from_dict(json.loads(json.dumps(e.to_dict())))
        self.assertEqual(e2.refunds[r.id].status, "sent")
        self.assertEqual(e2.pending_refunds(), [])
        e2.process_note(1001, "t1", 0, inv.due_zat + 500_000, 101, REFUND)  # replay after restart
        self.assertEqual(e2.invoices[1001].paid_zat, inv.due_zat + 500_000)

    def test_memo_parser(self):
        self.assertEqual(parse_memo("KASSA1 REFUND u1abc"), {"refund": "u1abc"})
        self.assertEqual(parse_memo("hello"), {})
        self.assertEqual(parse_memo("KASSA1 REFUND t1transparent"), {})


class UriTest(unittest.TestCase):
    def test_zip321_round_trip(self):
        uri = payment_uri("uregtest1abc", 1_280_000, 1001)
        self.assertEqual(uri, "zcash:uregtest1abc?amount=0.0128&message=Order%20%231001")
        self.assertEqual(parse_uri(uri), ("uregtest1abc", 1_280_000, "Order #1001"))


class OfflineParserTest(unittest.TestCase):
    def cart(self, text):
        return {(l["sku"], l["qty"]) for l in ai.parse_order(text, MENU, None)["cart"]}

    def test_russian(self):
        self.assertEqual(self.cart("два латте и круассан"), {("latte", 2), ("croissant", 1)})

    def test_kazakh_and_english(self):
        self.assertEqual(self.cart("екі шай, бір самса"), {("tea", 2), ("samsa", 1)})
        self.assertEqual(self.cart("3 americano and a croissant"), {("americano", 3), ("croissant", 1)})

    def test_label(self):
        self.assertEqual(ai.parse_order("латте", MENU, None)["parsed_by"], "offline parser")


class FakeOverpay(BaseHTTPRequestHandler):
    """Local test double that follows the documented Overpay order flow. Test-only."""
    orders = {}
    answer = '[{"sku": "latte", "qty": 2}, {"sku": "vodka", "qty": 1}]'

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer test-token"
        assert body["pay"] == "merchant_credits" and body["listing_id"] == ai.INFERENCE_LISTING
        note = json.loads(body["buyer_note"])
        assert "model" in note and "prompt" in note
        oid = f"o{len(self.orders) + 1}"
        self.orders[oid] = 0
        self._json({"data": {"id": oid, "status": "pending"}})

    def do_GET(self):
        oid = self.path.rsplit("/", 1)[1]
        self.orders[oid] += 1
        if self.orders[oid] < 2:
            return self._json({"data": {"id": oid, "status": "in_progress"}})
        content = json.dumps({"description": self.answer, "charged_cents": 0.12, "error": None})
        self._json({"data": {"id": oid, "status": "delivered", "delivered_content": content}})


class OverpayClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeOverpay)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.client = ai.Overpay("test-token", base=f"http://127.0.0.1:{cls.server.server_port}")
        import urllib.request
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_order_flow_and_menu_validation(self):
        res = ai.parse_order("two lattes and a vodka", MENU, self.client)
        self.assertEqual([(l["sku"], l["qty"]) for l in res["cart"]], [("latte", 2)])  # vodka dropped
        self.assertEqual(res["cost_cents"], 0.12)
        self.assertTrue(res["parsed_by"].startswith("overpay:"))


class BooksTest(unittest.TestCase):
    EVENTS = [
        {"kind": "in", "txid": "f", "zat": 10_000_000, "diversifier_index": 0, "height": 5, "memo": "float"},
        {"kind": "in", "txid": "a", "zat": 1_280_000, "diversifier_index": 1001, "height": 6, "memo": ""},
        {"kind": "in", "txid": "b", "zat": 1_500_000, "diversifier_index": 1002, "height": 7, "memo": ""},
        {"kind": "spend", "txid": "r", "zat": 1_500_000, "height": 8},
        {"kind": "out", "txid": "r", "zat": 490_000, "height": 8, "memo": "KASSA1 REFUNDED #1002 overpayment"},
        {"kind": "change", "txid": "r", "zat": 1_000_000, "height": 8},
    ]

    def test_report(self):
        rep = build_report(self.EVENTS)
        self.assertEqual(rep["sales_received_zat"], 2_780_000)
        self.assertEqual(rep["refunds"][0]["invoice"], 1002)
        self.assertEqual(rep["fees_zat"], 10_000)
        self.assertEqual(rep["balance_zat"], 10_000_000 + 2_780_000 - 490_000 - 10_000)

    def test_reconcile(self):
        rep = build_report(self.EVENTS)
        till = {"invoices": {
            "1001": {"paid_zat": 1_280_000, "due_zat": 1_280_000, "status": "paid", "payments": []},
            "1002": {"paid_zat": 1_500_000, "due_zat": 1_000_000, "status": "paid", "payments": []}},
            "refunds": {"R1002-1": {"invoice": 1002, "zat": 490_000, "status": "sent"}}}
        self.assertEqual(reconcile(rep, till), [])
        till["invoices"]["1001"]["paid_zat"] = 2_000_000
        self.assertEqual(reconcile(rep, till), ["#1001: till counted 2000000 zat, chain shows 1280000 zat"])


if __name__ == "__main__":
    unittest.main()
