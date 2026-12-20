# Kassa demo: narration script

Read this over `demo-out/kassa-demo.mp4` (171 s). Times are where each sentence's caption appears.
About 2.5 words per second; the captions on screen show the same words.


**0:00.3–0:05.0**  This is Kassa, a private Zcash checkout for a campus café.
**0:05.0–0:14.4**  Prices are in tenge, every order gets its own shielded address, and refunds, loyalty and the books all work without exposing customers.

**0:15.0–0:17.5**  Alice types her order in Russian.
**0:17.5–0:26.6**  The till reads it, prices it in tenge, converts it to ZEC and shows a QR code for a one-time Orchard address.
**0:26.6–0:34.0**  She pays, the order turns paid, and in the same encrypted memo she asked for a loyalty stamp.

**0:34.6–0:38.5**  Bob pays only part of his order.
**0:38.5–0:42.3**  The till marks it partial and waits.
**0:42.3–0:49.5**  He sends the rest before the quote expires, and the order is paid.
**0:49.5–0:55.1**  Nobody types an order number: the address is the order.

**0:55.7–0:58.1**  Alice overpays by 0.005 ZEC.
**0:58.1–1:06.7**  The till keeps the price and sends her change back as a shielded refund with an encrypted memo.

**1:07.2–1:10.2**  Bob pays after the eight-block quote expired.
**1:10.2–1:16.9**  The price may have moved, so the till refunds him in full, minus the network fee.
**1:16.9–1:19.8**  Waiting is fast-forwarded and marked on screen.

**1:20.5–1:23.8**  Now a plain wallet with no memo overpays.
**1:23.8–1:29.6**  The till can't know where to send the change, so the refund is held.
**1:29.6–1:37.1**  Bob sends a zero-value memo with his address to the same one-time address, and the refund goes out.

**1:37.7–1:45.1**  A staff refund: the croissant in order 1001 was stale, so the cashier refunds just that item.

**1:45.7–1:47.7**  The twist: loyalty without tracking.
**1:47.7–1:51.4**  The café signed Alice's stamps blind, inside encrypted memos.
**1:51.4–1:56.8**  She redeems two stamps in one shielded memo and her latte is free.
**1:56.8–2:03.4**  The café knows the stamps are real and unused, but not which visits they came from.

**2:04.0–2:08.2**  End of day: the owner summary uses only totals.

**2:08.9–2:16.5**  This is what a node with no keys sees of Alice's payment: two Orchard actions and a fee.
**2:16.5–2:19.9**  No sender, receiver, amount, memo or order number.

**2:20.5–2:21.7**  Finally, the accountant.
**2:21.7–2:35.3**  With only the café's viewing key, on a separate node with no keys, our Rust scanner rebuilds every sale, refund and stamp, the fees and the balance, and checks them against the till.
**2:35.3–2:36.1**  Everything matches.
**2:36.1–2:39.5**  The viewing key can read, but never spend.

**2:40.1–2:45.7**  Kassa: private payments, fair refunds, loyalty without tracking, and books without spending keys.
**2:45.7–2:50.6**  Recorded on a local Zcash regtest network of real zcashd nodes.
