# Kassa: private Zcash checkout for a campus café

A till for a small café that takes payment in shielded Zcash. Prices are in tenge, every order gets its own one-time Orchard address, the till handles every messy payment case on its own (partial, over, late, plain wallets without a memo), refunds go back shielded, and the café's accountant can produce the books and reconcile them against the till **with a viewing key only, no spending power**.

**The twist: a loyalty card the café can't use to track you.** "Buy 5, get a latte free" usually means an account and a purchase history. In Kassa, stamps are **blind signatures carried inside encrypted Zcash memos**: the café signs each stamp without seeing it, so when you redeem, it can check the stamps are real and unused but cannot tell which visits they came from. Requesting, receiving and redeeming stamps all happen in shielded transactions, with no app, account, email or phone number.

Test funds only: regtest coins in the demo. No real money.

| | |
|---|---|
| Category | I. Payments, Finance & Commerce (starter ideas combined: merchant checkout, payment reconciliation, refund management, business accounting from a viewing key) |
| Challenge | None (an optional Overpay AI integration is included but was not verified live, see [AI and Overpay](#ai-and-overpay)) |
| Team | Artyom (GitHub `GGRANOX`), solo: idea, product decisions, review, demo |
| License | MIT |
| Network | Local Zcash **regtest** chain (real `zcashd` v6.20.0 nodes, NU6.1 rules, Orchard). Same RPC calls work on testnet, see [Testnet](#running-on-testnet) |
| Demo video | `demo-out/kassa-demo.mp4` in this repo (2:51, silent with captions; narrated version posted in the event's Telegram Submissions topic) |
| Repository | https://github.com/GGRANOX/zcash-kassa (submitted commit: the one given in the submission form, `git rev-parse HEAD`) |

## Problem and solution

A café near campus wants to take ZEC. Three things get in the way:

1. **Matching money to orders.** With one shop address, the cashier cannot tell which of five incoming payments is which order, and asking customers to type an order number into a memo fails at a busy counter.
2. **Real payments are messy.** People send too little, too much, pay after the price expired, or pay from a wallet that cannot add a memo. Someone has to refund the difference, and a refund on a transparent chain links the customer to the shop forever.
3. **The books.** The owner's accountant needs income, refunds and fees, but must not hold a key that can spend the café's money.

Kassa solves each with a Zcash feature:

| Need | How |
|---|---|
| Match payment to order | Each invoice is a fresh **diversified Orchard address** of the café's one account (diversifier index = order number). Nothing to type: the address itself is the order. Two payments to two orders are unlinkable on chain |
| Fair price | Menu in KZT; quote converted to ZEC at the owner's rate and valid for N blocks |
| Messy payments | Partial payments wait for a top-up until the quote expires, then are refunded. Overpayments are paid out as change. Late and extra payments are refunded. All refunds are **Orchard-to-Orchard with an encrypted memo** naming the order |
| Wallets with no memo | The refund is held; the customer can later send a 0-value shielded memo `KASSA1 REFUND <their address>` to the same one-time address, and the refund is released |
| Staff refunds | Refund one item or the whole order from the cashier screen; the café pays the fee |
| Loyalty without tracking | The payment memo carries a **blinded** token (RSA blind signature, Chaum). When the order is paid, the till signs it and returns the signature in an **encrypted 0-value memo** to the customer. Their wallet unblinds it into a stamp the café has never seen. To redeem, one 0-value shielded memo to a new order's one-time address carries N tokens and **one aggregate signature**; the till checks it, marks the tokens spent and takes the reward off the order |
| Books without spending power | `kassa-ledger` (Rust, `orchard` crate) scans the chain with the café's **Unified Full Viewing Key**: income per order (from the diversifier index of each received note), refunds (recovered with the **outgoing viewing key**), fees, balance. It then reconciles every order and refund against the till's records |

Audience: small merchants who want to accept ZEC without leaking their customers' purchase history, and the people who keep their books.

## What works now

All of this was run end to end on the local chain (`scripts/demo.py`, log in `demo-out/demo-log.jsonl`):

1. Alice orders "два латте и круассан" (Russian) on the cashier screen; her wallet pays the ZIP-321 request that the QR encodes, exactly: **paid**.
2. Bob orders "3 americano and a croissant", pays 0.006 of 0.014 ZEC: **partial**, then pays the rest: **paid**.
3. Alice orders "екі шай, бір самса" (Kazakh) and overpays by 0.005 ZEC: **paid**, 0.0049 ZEC change sent back to her, shielded.
4. Bob pays for a latte after the 8-block quote expired: **expired**, refunded minus the network fee.
5. Bob pays a cappuccino from a "plain wallet" with no memo and overpays: refund **held**; he sends a 0-value memo with his address; refund **released and sent**.
6. Staff refund: the croissant in order #1001 was stale, its price is refunded to Alice.
7. Loyalty: Alice asked for a stamp with orders #1001 and #1003 (blinded, inside her payment memos) and got two blind signatures back in encrypted memos. Her wallet unblinds them, she orders a latte (#1006) and pays with one 0-value memo holding both stamps and an aggregate signature: **free with loyalty stamps**. (Demo setting: 2 stamps = 1200 KZT off; default 5.)
8. End of day: owner summary from aggregate numbers.
9. A node with no keys shows a café payment as 2 Orchard actions and a fee, nothing else.
10. The accountant exports the viewing key, scans a **separate node that holds no keys**, and gets:

```
Sales by invoice (diversified address = invoice number):
  #1001  0.01280000 ZEC in 1 payment(s)
  #1002  0.01400000 ZEC in 2 payment(s)
  #1003  0.01140000 ZEC in 1 payment(s)
  #1004  0.00480000 ZEC in 1 payment(s)
  #1005  0.00740000 ZEC in 2 payment(s)
  #1006  0.00000000 ZEC in 1 payment(s)
Refunds sent (recovered with the outgoing viewing key):
  #1003  0.00490000 ZEC  (KASSA1 REFUNDED #1003 overpayment)
  #1004  0.00470000 ZEC  (KASSA1 REFUNDED #1004 paid after the quote expired)
  #1005  0.00290000 ZEC  (KASSA1 REFUNDED #1005 overpayment)
  #1001  0.00320000 ZEC  (KASSA1 REFUNDED #1001 staff: stale croissant)
Loyalty stamps sent (0-value encrypted memos): #1001, #1003
Total sales received : 0.05040000 ZEC
Total refunds        : 0.01570000 ZEC
Network fees paid    : 0.00060000 ZEC
Balance (unspent)    : 0.13410000 ZEC
Reconciliation with the till: OK, every order and refund matches the chain
```

The balance from the viewing key (0.1341 ZEC) equals the till wallet's own `z_getbalanceforaccount`.

## Architecture

```
 customer wallet ──ZIP-321 QR──> pays one-time Orchard address (order #N)
                                        │
 cashier screen (web, localhost) ── kassa.till ──JSON-RPC──> café zcashd wallet (spending key)
   order text ─> AI or offline parser       │   z_getaddressforaccount(acct, orchard, N)
   cart ─> invoice, QR, status board        │   z_listreceivedbyaddress + z_viewtransaction -> which order
                                            │   z_sendmany(FullPrivacy) -> refunds with memo
                                            └── engine.py: state machine, persisted after every step

 accountant: kassa.books ──getblock──> any full node (no keys)
             raw txs ──> kassa-ledger (Rust) + UFVK ──> in / change / out / spend events ──> report + reconciliation
```

| File | What it does |
|---|---|
| `kassa/engine.py` | Invoice and refund state machine (pure logic, unit tested) |
| `kassa/till.py` | Daemon: chain watcher, refund sender, cashier screen and JSON API |
| `kassa/customer.py` | Demo customer wallet CLI: pays ZIP-321 requests, sends refund-address memos |
| `kassa/stamps.py` | Blind-signature loyalty stamps: blind, sign, unblind, aggregate, verify |
| `kassa/books.py` | Accountant's report and reconciliation |
| `ledger/src/main.rs` | `kassa-ledger`: Orchard trial decryption with a UFVK (incoming, change, OVK recovery, nullifier tracking) |
| `kassa/ai.py` | Overpay client, order parsing, owner summary, offline fallback |
| `kassa/menu.py`, `kassa/menu.json` | Menu in KZT, KZT to zatoshi quote |
| `web/index.html` | Cashier screen |
| `scripts/` | Regtest network, funding, block producer, end-to-end demo, chain view, Overpay live check |
| `scripts/video/` | Demo video tooling only: `recorder.mjs` drives and screenshots the real cashier screen in headless Chromium during `DEMO_UI=1 python3 scripts/demo.py`; `render.py` composes those screenshots and the recorded log into the video, with `narration.json` as captions |

## Zcash integration

- **Why Zcash**: a café's sales are a list of who bought what and when. On a transparent chain that list is public, and every refund links a customer to the shop. Orchard hides amounts, parties and memos, and viewing keys let the café share exactly that list with its accountant and nobody else.
- **Tools**: `zcashd` v6.20.0 JSON-RPC (`z_getaddressforaccount` with diversifier indices, `z_listreceivedbyaddress`, `z_viewtransaction`, `z_sendmany` with `FullPrivacy`, `z_exportviewingkey`, `getblock`), ZIP-321 payment URIs, Orchard-only unified addresses, encrypted 512-byte memos, block height as the quote clock. Rust crates `orchard`, `zcash_primitives`, `zcash_keys`, `zcash_note_encryption`, `zcash_protocol` for viewing-key decryption, because `zcashd` cannot import Orchard viewing keys ("Unified full viewing key import is not yet supported").
- **Network**: local regtest, all upgrades through NU6.1 active from block 1. Public testnet servers and faucets could not be reached from the build environment, so the recorded run is on regtest, which runs the same consensus rules and Orchard circuits.
- **Guarantees from Zcash**: confidentiality of amounts, memos and addresses on chain; unlinkability of different diversified addresses of the same wallet; no double spending; a viewing key that can decrypt but not spend.
- **Guarantees from this app**: each received note counted once; quote expiry by block height; refund rules; a refund address can be set once per order and not replaced; the till sends at most one transaction per block; state saved atomically after every step.
- **Loyalty in memos**: stamp requests, signed stamps and redemptions all ride in 512-byte encrypted memos (a 2048-bit blinded value plus a regtest unified address fits with room to spare; a redemption of up to 6 stamps fits in one memo thanks to signature aggregation). Stamps are delivered as 0-value Orchard notes, so the café's only cost is the network fee.
- **What stays private**: an observer of the chain sees Orchard actions and fees only. The till knows orders and (if given) the customer's refund address, never who the customer is. The accountant learns amounts, order numbers and refund memos, nothing that can spend.

## Security and privacy model

| Risk | Handling |
|---|---|
| Two customers' payments linked through the shop's address | One diversified address per order (`test_exact_payment`, demo) |
| Paying after the price moved | Quote valid for N blocks; later payments refunded (`test_late_payment_...`, demo scene 4) |
| Short or double payment | Partial waits then refunds; extra payments refunded (`test_partial_...`, `test_second_payment_...`) |
| Someone redirects a refund | Only the payer knows the one-time address; the first refund address on an order wins and cannot be replaced (`test_refund_address_cannot_be_replaced`) |
| Replayed note after restart | Notes keyed by `txid:outindex`, state persisted; notes mined before the till started are ignored (`test_mark_sent_and_state_round_trip`) |
| Café links stamps to visits | Stamps are signed blind; the till only ever sees the blinded value, and the unblinded token first appears at redemption (`test_cafe_sees_only_blinded_value`) |
| Fake or reused stamps | Aggregate signature checked against the café's key; each token can be spent once, duplicates in one redemption rejected, spent tokens persisted (`test_stamps_cannot_be_reused`, `test_forged_or_short_redemption_rejected`) |
| Accountant can steal | Accountant gets a UFVK only; `kassa-ledger` has no spending key code path |
| Leaking customer data to the AI | The AI sees only the typed order text and aggregate daily numbers, never addresses, memos or amounts per customer |
| Secrets in the repo | None. RPC password `regtest-only` is for the throwaway local chain. Overpay key comes from `OVERPAY_TOKEN` env only |

**Trust assumptions, plainly**: the till is the café's own software and holds the café's spending key, as any shop wallet does. The exchange rate is set by the owner (`--rate`); there is no live price feed in this build. A customer's refund address is visible to the café (it has to be, to pay it back). The cashier screen binds to localhost and has no login; run it on the till machine only.

## Installation and running

Prerequisites: Linux or macOS, Docker, Python 3.10+, Rust (for the accountant tool). Optional: `pip install -r requirements.txt` for QR codes on the cashier screen.

```bash
git clone <repo URL> && cd zcash-kassa

# 1. Five zcashd regtest nodes (miner, cafe, alice, bob, ledger) and funded wallets (about 1 min)
bash scripts/regtest_up.sh

# 2. Build the viewing-key scanner
cargo build --release --manifest-path ledger/Cargo.toml

# 3. One-command end-to-end demo (all ten scenes above), about 2 minutes
python3 scripts/demo.py           # log: demo-out/demo-log.jsonl, report: demo-out/books.txt
```

Or by hand:

```bash
export KASSA_RPC_PASSWORD=regtest-only                 # regtest placeholder, not a secret
python3 scripts/miner.py 3 &                           # a block every 3 s (regtest only)
python3 -m kassa.till --rpc http://127.0.0.1:18232 --rate 250000 --quote-blocks 20 --stamp-key cafe-stamps.key
# open http://127.0.0.1:8090, type an order, create the invoice, copy the zcash: URI
python3 -m kassa.customer --rpc http://127.0.0.1:18242 pay "zcash:uregtest1...?amount=0.0128&message=Order%20%231001" \
    --stamp-key-url http://127.0.0.1:8090/api/stamp-key      # optional: ask for a loyalty stamp
python3 -m kassa.customer --rpc http://127.0.0.1:18242 stamps            # collect signed stamps from incoming memos
python3 -m kassa.customer --rpc http://127.0.0.1:18242 redeem "zcash:..."  # pay a new order with stamps
# accountant, any time later:
docker exec kassa-cafe zcash-cli z_exportviewingkey "$(docker exec kassa-cafe zcash-cli z_getaddressforaccount 0 '["orchard"]' 0 | python3 -c 'import json,sys;print(json.load(sys.stdin)["address"])')" > cafe.ufvk
python3 -m kassa.books --rpc http://127.0.0.1:18272 --ufvk-file cafe.ufvk --from 112 --till-state kassa-state.json
```

Configuration: `KASSA_RPC_URL`, `KASSA_RPC_USER`, `KASSA_RPC_PASSWORD`; `OVERPAY_TOKEN` (optional), `OVERPAY_MODEL` (default `~anthropic/claude-haiku-latest`); `--rate` KZT per ZEC; `--quote-blocks`; `--confirmations`; `--menu path.json`; `--stamp-key` (loyalty signing key, created if missing; omit to turn loyalty off), `--stamps-per-reward`, `--reward-kzt`. Never commit RPC passwords, spending keys, viewing keys or API tokens (`*.ufvk` and `*.key` are git-ignored; the customer's stamp secrets live in `~/.kassa/wallet.json`, mode 0600).

### Running on testnet

Point `--rpc` at a testnet `zcashd` wallet with an Orchard account, use `--confirmations 2 --quote-blocks 12` (75-second blocks), and run `kassa.books --network testnet`. This uses the same code, but was **not exercised** for the submission because testnet servers were unreachable from the build environment. `zcashd` is being replaced by Zebra and Zallet; the wallet layer is one small file (`kassa/rpc.py`).

## AI and Overpay

`kassa/ai.py` implements the Overpay inference flow from Overpay's docs: `POST /api/v1/orders` with the inference listing, a `buyer_note` holding the model and prompt, `"pay": "merchant_credits"`; then `GET /api/v1/orders/{id}` until `delivered_content` arrives, reading `description` and `charged_cents`. Two features use it:

- **Order taking**: free text in Russian, Kazakh or English becomes a cart. The cart is always validated against the menu (unknown items dropped, quantities bounded) and the cashier sees it before an invoice exists.
- **Owner summary**: three sentences from aggregate daily numbers.

Each AI call's cost is recorded per order, and the cashier screen shows the day's AI spend beside revenue, so the owner can see whether sales cover the AI. The café can top up Overpay credits with ZEC it earned (Overpay gives each account a shielded allowance address; `Overpay.allowance_address()` reads it). Kassa does not send that top-up itself.

**What is verified**: the client is tested against a local stand-in server that follows the documented request and response shapes (`OverpayClientTest`). **What is not**: the build environment could not reach overpay.com, so the recorded demo uses the offline keyword parser, and every screen and log line says "offline parser" / "offline template", never AI. To check the live path with your own key (no Zcash node needed): `OVERPAY_TOKEN=... python3 scripts/overpay_check.py`.

## Testing

```bash
python3 -m unittest discover -s tests -t . -v
```

36 unit tests: every payment rule (exact, partial, top-up, expiry, overpayment, tiny overpayment kept, late, extra, replay, held refund released by memo, refund address can't be replaced, staff item and full refunds), menu validation and rounding, ZIP-321 URIs, offline parser in three languages, the Overpay order flow against a stand-in server, the books report and reconciliation, and loyalty stamps with a real 2048-bit key (blind signing, aggregation, memo sizes, collect and redeem, partial reward, reuse, forgery, duplicate tokens, state round trip). Expected: `Ran 36 tests ... OK` (output in `demo-out/tests.txt`).

On chain: `python3 scripts/demo.py`, expected outcomes as listed in [What works now](#what-works-now), ending with `Reconciliation with the till: OK`.

## Demo video

`demo-out/kassa-demo.mp4` (1920x1080, 2:51) is made only from one real run (`DEMO_UI=1 python3 scripts/demo.py`): the left side is screenshots of the real cashier page while a script types the orders into it, the right side is the exact lines the customers' wallets and the till printed. Waiting for blocks is cut and marked "fast-forward" on screen. The captions are the narration text (`demo-out/narration.md`). The raw log of that run is `demo-out/demo-log.jsonl`. To rebuild: `cd scripts/video && npm install`, then `DEMO_UI=1 python3 scripts/demo.py && python3 scripts/video/render.py`.

## Limitations and known issues

- Demonstrated on regtest, not public testnet or mainnet.
- Overpay path not exercised live (see above).
- Fixed exchange rate set by the owner; no price feed.
- Refunds of customers who never send a refund address stay held (visible on the cashier screen).
- Refund fee is a flat 10,000 zat (ZIP-317 minimum for 2 actions); a till with many small notes may pay more, from its float.
- `zcashd` v6.20 can crash if a block arrives while it builds an Orchard transaction; the regtest miner waits for wallets to be idle, and the till sends at most one transaction per block.
- Loyalty: stamps are demo-grade RSA-FDH blind signatures with same-key aggregation, not audited and not a standard (RFC 9474) implementation. A customer who asks for a stamp must include a refund address in the same memo so the stamp can be delivered. The café can still see timing (a redemption happens at some visit) and the count of stamps a customer redeems at once.
- The diversifier index is a 64-bit counter; order numbers are not secret from the accountant.

## Pre-event work, reuse and AI disclosure

- **Before the event**: nothing for this project. It was started and built during Build Weekend (from Saturday 19 December 2026, after the 11:00 Astana start), on a local Zcash regtest network of real `zcashd` nodes.
- **Reused**: `kassa/rpc.py`, `scripts/regtest_up.sh`, `scripts/bootstrap.py` and `scripts/miner.py` are adapted from the author's other Build Weekend entry, Zcash Arena (MIT, same author). Libraries: Zcash Rust crates `orchard`, `zcash_primitives`, `zcash_keys`, `zcash_note_encryption`, `zcash_protocol` (MIT/Apache-2.0), `serde_json`, `hex` (MIT/Apache-2.0), optional `qrcode` (BSD). Docker image `electriccoinco/zcashd:v6.20.0`. Demo recording tools only: `puppeteer-core` (Apache-2.0), `@sparticuz/chromium` (MIT).
- **AI assistance**: most of the code, tests and this README were written with significant help from Claude (Anthropic), directed and reviewed by Artyom, who chose the idea, the product rules and the scope.

## Links

- Repository: https://github.com/GGRANOX/zcash-kassa
- Submitted commit: as given in the submission form (`git rev-parse HEAD`)
- Demo video: `demo-out/kassa-demo.mp4`; narrated version in the event's Telegram Submissions topic
- Application URL: not applicable (runs locally next to a Zcash node)
