import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from kassa import stamps as S
from kassa.customer import StampBook
from kassa.engine import Config, Engine
from kassa.menu import Menu, kzt_to_zat

RATE = Decimal(250000)
MENU = Menu.load()
UA = "uregtest1" + "q" * 106  # realistic length of a regtest Orchard-only unified address


class StampCryptoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = S.PrivateKey.generate(2048)
        cls.pub = cls.key.pub

    def issue(self):
        t = S.new_token()
        b, r = S.blind(t, self.pub)
        return t, S.unblind(S.sign_blinded(self.key, b), r, self.pub)

    def test_blind_signature_verifies(self):
        t, sig = self.issue()
        self.assertTrue(S.verify(self.pub, t, sig))
        self.assertFalse(S.verify(self.pub, S.new_token(), sig))

    def test_cafe_sees_only_blinded_value(self):
        t = S.new_token()
        b1, _ = S.blind(t, self.pub)
        b2, _ = S.blind(t, self.pub)
        self.assertNotEqual(b1, b2)  # same token, unrelated blinded values: nothing to link
        self.assertNotIn(S.b64e(t), b1)

    def test_aggregate(self):
        cards = [self.issue() for _ in range(3)]
        agg = S.aggregate([s for _, s in cards], self.pub)
        tokens = [t for t, _ in cards]
        self.assertTrue(S.verify_aggregate(self.pub, tokens, agg))
        self.assertFalse(S.verify_aggregate(self.pub, tokens[:2] + [S.new_token()], agg))
        self.assertFalse(S.verify_aggregate(self.pub, [tokens[0]] * 3, agg))  # duplicates rejected
        t, s = cards[0]
        self.assertFalse(S.verify_aggregate(self.pub, [t, t], S.aggregate([s, s], self.pub)))

    def test_memos_fit_in_512_bytes(self):
        b, _ = S.blind(S.new_token(), self.pub)
        self.assertLessEqual(len(f"KASSA1 REFUND {UA} STAMP {b}".encode()), 512)
        cards = [self.issue() for _ in range(6)]
        memo = f"KASSA1 REDEEM {'.'.join(S.b64e(t) for t, _ in cards)} {S.aggregate([s for _, s in cards], self.pub)}"
        self.assertLessEqual(len(memo.encode()), 512)

    def test_key_file_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "k.json"
            self.key.save(p)
            self.assertEqual(S.PrivateKey.load(p), self.key)


class LoyaltyFlowTest(unittest.TestCase):
    """Engine + customer StampBook together, with a real key."""

    @classmethod
    def setUpClass(cls):
        cls.key = S.PrivateKey.generate(2048)

    def setUp(self):
        self.e = Engine(Config(quote_blocks=10, stamps_per_reward=2, reward_kzt=1200))
        self.e.signer = lambda b: S.sign_blinded(self.key, b)
        self.e.verifier = lambda toks, sig: S.verify_aggregate(self.key.pub, [S.b64d(t) for t in toks], sig)
        self.tmp = tempfile.TemporaryDirectory()
        self.book = StampBook(Path(self.tmp.name) / "w.json")
        self.info = {**self.key.pub.to_json(), "stamps_per_reward": 2, "reward_kzt": 1200}
        self.h = 100

    def tearDown(self):
        self.tmp.cleanup()

    def buy(self, lines=({"sku": "latte", "qty": 1},)):
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart(list(lines)), RATE, self.h)
        blinded = self.book.request(self.info, inv.no)
        self.h += 1
        self.e.process_note(inv.no, f"t{inv.no}", 0, inv.due_zat, self.h, f"KASSA1 REFUND {UA} STAMP {blinded}")
        [notice] = [r for r in self.e.pending_refunds() if r.memo]
        addr, zat, memo = self.e.refund_output(notice)
        self.assertEqual((addr, zat), (UA, 0))
        self.e.mark_sent(notice.id, "tx", self.h)
        return inv, memo

    def test_collect_and_redeem(self):
        _, m1 = self.buy()
        _, m2 = self.buy()
        self.assertEqual(self.book.collect([m1, m2, "unrelated memo"]), 2)
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "latte", "qty": 1}]), RATE, self.h)
        self.e.process_note(inv.no, "tr", 0, 0, self.h + 1, self.book.redeem_memo(2))
        self.assertEqual(inv.status, "paid")  # the latte is free
        self.assertEqual(inv.due_zat, 0)
        self.assertEqual(inv.discount_kzt, 1200)

    def test_partial_reward_lowers_price(self):
        self.book.collect([self.buy()[1], self.buy()[1]])
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "latte", "qty": 2}]), RATE, self.h)
        self.e.process_note(inv.no, "tr", 0, 0, self.h + 1, self.book.redeem_memo(2))
        self.assertEqual(inv.status, "open")
        self.assertEqual(inv.due_zat, kzt_to_zat(1200, RATE))

    def test_stamps_cannot_be_reused(self):
        self.book.collect([self.buy()[1], self.buy()[1]])
        memo = self.book.redeem_memo(2)
        a = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "tea", "qty": 1}]), RATE, self.h)
        b = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "tea", "qty": 1}]), RATE, self.h)
        self.e.process_note(a.no, "r1", 0, 0, self.h + 1, memo)
        self.e.process_note(b.no, "r2", 0, 0, self.h + 1, memo)  # same memo replayed on another order
        self.assertEqual(a.status, "paid")
        self.assertEqual(b.status, "open")
        self.assertIn("already used", self.e.events[-1]["text"])

    def test_forged_or_short_redemption_rejected(self):
        self.book.collect([self.buy()[1]])
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "tea", "qty": 1}]), RATE, self.h)
        tok = self.book.data["stamps"][0]["token"]
        self.e.process_note(inv.no, "f1", 0, 0, self.h + 1, f"KASSA1 REDEEM {tok}.{S.b64e(S.new_token())} AAAA")
        self.assertIn("bad signature", self.e.events[-1]["text"])
        self.e.process_note(inv.no, "f2", 0, 0, self.h + 1, f"KASSA1 REDEEM {tok} AAAA")
        self.assertIn("need 2", self.e.events[-1]["text"])
        self.assertEqual(inv.status, "open")

    def test_no_stamp_for_late_payment_or_without_request(self):
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "tea", "qty": 1}]), RATE, self.h)
        self.e.process_note(inv.no, "p", 0, inv.due_zat, self.h + 1, f"KASSA1 REFUND {UA}")
        self.assertFalse(any(r.memo for r in self.e.refunds.values()))

    def test_state_round_trip_keeps_spent_tokens(self):
        self.book.collect([self.buy()[1], self.buy()[1]])
        inv = self.e.create_invoice(lambda n: f"addr{n}", MENU.cart([{"sku": "tea", "qty": 1}]), RATE, self.h)
        self.e.process_note(inv.no, "r1", 0, 0, self.h + 1, self.book.redeem_memo(2))
        e2 = Engine.from_dict(json.loads(json.dumps(self.e.to_dict())))
        self.assertEqual(e2.spent_tokens, self.e.spent_tokens)


if __name__ == "__main__":
    unittest.main()
