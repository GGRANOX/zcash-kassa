//! kassa-ledger: read-only Orchard scanner for a merchant's accountant.
//!
//! Input: a Unified Full Viewing Key (no spending authority) and, on stdin,
//! one JSON object per line: {"height": <u32>, "txid": "<hex>", "hex": "<raw tx hex>"},
//! in chain order (the Python side reads them from any full node with `getblock h 2`).
//!
//! Output: one JSON object per line for every Orchard action that the key can see:
//!   {"kind":"in",     ...}  payment received on an external (customer-facing) address,
//!                           with its diversifier index (= invoice number) and memo
//!   {"kind":"change", ...}  change returned to the wallet's internal address
//!   {"kind":"out",    ...}  payment sent to someone else, recovered with the outgoing viewing key
//!   {"kind":"spend",  ...}  one of our notes was spent (nullifier match)
//! The key can decrypt, but can never sign: there is no spending key anywhere in this program.

use std::collections::HashMap;
use std::io::{self, BufRead, Write};

use orchard::keys::{FullViewingKey, PreparedIncomingViewingKey, Scope};
use orchard::note_encryption::OrchardDomain;
use serde_json::{json, Value};
use zcash_keys::keys::UnifiedFullViewingKey;
use zcash_note_encryption::{try_note_decryption, try_output_recovery_with_ovk};
use zcash_primitives::transaction::Transaction;
use zcash_protocol::consensus::{BlockHeight, BranchId, Network, NetworkType, NetworkUpgrade, Parameters};

/// Regtest with every upgrade active from block 1 (matches scripts/regtest_up.sh).
#[derive(Clone, Copy)]
enum Net {
    Regtest,
    Known(Network),
}

impl Parameters for Net {
    fn network_type(&self) -> NetworkType {
        match self {
            Net::Regtest => NetworkType::Regtest,
            Net::Known(n) => n.network_type(),
        }
    }
    fn activation_height(&self, nu: NetworkUpgrade) -> Option<BlockHeight> {
        match self {
            Net::Regtest => Some(BlockHeight::from_u32(1)),
            Net::Known(n) => n.activation_height(nu),
        }
    }
}

fn memo_text(memo: &[u8; 512]) -> String {
    if memo[0] == 0xf6 {
        return String::new(); // "no memo"
    }
    let end = memo.iter().rposition(|b| *b != 0).map(|i| i + 1).unwrap_or(0);
    String::from_utf8(memo[..end].to_vec()).unwrap_or_default()
}

fn di_u64(di: orchard::keys::DiversifierIndex) -> u64 {
    let b = di.as_bytes();
    let mut v = [0u8; 8];
    v.copy_from_slice(&b[..8]);
    u64::from_le_bytes(v)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mut network = "regtest".to_string();
    let mut ufvk_str = std::env::var("KASSA_UFVK").unwrap_or_default();
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--network" => {
                network = args[i + 1].clone();
                i += 1;
            }
            "--ufvk-file" => {
                ufvk_str = std::fs::read_to_string(&args[i + 1]).expect("read ufvk file").trim().to_string();
                i += 1;
            }
            "--help" | "-h" => {
                eprintln!("usage: kassa-ledger [--network regtest|testnet|mainnet] [--ufvk-file PATH] < txs.jsonl\n(or set KASSA_UFVK)");
                return;
            }
            other => panic!("unknown argument {other}"),
        }
        i += 1;
    }
    let params = match network.as_str() {
        "regtest" => Net::Regtest,
        "testnet" => Net::Known(Network::TestNetwork),
        "mainnet" => Net::Known(Network::MainNetwork),
        n => panic!("unknown network {n}"),
    };
    let ufvk = UnifiedFullViewingKey::decode(&params, &ufvk_str).expect("not a valid UFVK for this network");
    let fvk: &FullViewingKey = ufvk.orchard().expect("UFVK has no Orchard component");
    let ivk_ext = fvk.to_ivk(Scope::External);
    let ivk_int = fvk.to_ivk(Scope::Internal);
    let pivk_ext = PreparedIncomingViewingKey::new(&ivk_ext);
    let pivk_int = PreparedIncomingViewingKey::new(&ivk_int);
    let ovks = [fvk.to_ovk(Scope::External), fvk.to_ovk(Scope::Internal)];

    // nullifier -> (txid, action, value) of every note we own
    let mut ours: HashMap<[u8; 32], (String, usize, u64)> = HashMap::new();
    let stdout = io::stdout();
    let mut out = stdout.lock();
    let mut emit = |v: Value| {
        writeln!(out, "{v}").unwrap();
    };

    for line in io::stdin().lock().lines() {
        let line = line.expect("stdin");
        if line.trim().is_empty() {
            continue;
        }
        let rec: Value = serde_json::from_str(&line).expect("json line");
        let height = rec["height"].as_u64().unwrap() as u32;
        let txid = rec["txid"].as_str().unwrap().to_string();
        let raw = hex::decode(rec["hex"].as_str().unwrap()).expect("hex");
        let branch = BranchId::for_height(&params, BlockHeight::from_u32(height));
        let tx = match Transaction::read(&raw[..], branch) {
            Ok(t) => t,
            Err(_) => continue, // not a transaction we can parse (e.g. pre-NU5 format) -> no Orchard
        };
        let Some(bundle) = tx.orchard_bundle() else { continue };
        for (idx, action) in bundle.actions().iter().enumerate() {
            // 1. Did we spend a note here?
            let nf = action.nullifier().to_bytes();
            if let Some((ptx, pidx, val)) = ours.get(&nf) {
                emit(json!({"kind": "spend", "height": height, "txid": txid, "action": idx,
                            "spent_txid": ptx, "spent_action": pidx, "zat": val}));
            }
            let domain = OrchardDomain::for_action(action);
            // 2. Incoming to a customer-facing address (invoice addresses are diversified external addresses).
            if let Some((note, addr, memo)) = try_note_decryption(&domain, &pivk_ext, action) {
                let di = fvk.scope_for_address(&addr).and(ivk_ext.diversifier_index(&addr)).map(di_u64);
                ours.insert(note.nullifier(fvk).to_bytes(), (txid.clone(), idx, note.value().inner()));
                emit(json!({"kind": "in", "height": height, "txid": txid, "action": idx,
                            "zat": note.value().inner(), "diversifier_index": di, "memo": memo_text(&memo)}));
                continue;
            }
            // 3. Change back to ourselves.
            if let Some((note, _addr, _memo)) = try_note_decryption(&domain, &pivk_int, action) {
                ours.insert(note.nullifier(fvk).to_bytes(), (txid.clone(), idx, note.value().inner()));
                emit(json!({"kind": "change", "height": height, "txid": txid, "action": idx,
                            "zat": note.value().inner()}));
                continue;
            }
            // 4. Sent by us to someone else (refunds, payouts): recoverable with our OVK.
            for ovk in &ovks {
                if let Some((note, _addr, memo)) = try_output_recovery_with_ovk(
                    &domain, ovk, action, action.cv_net(), &action.encrypted_note().out_ciphertext,
                ) {
                    emit(json!({"kind": "out", "height": height, "txid": txid, "action": idx,
                                "zat": note.value().inner(), "memo": memo_text(&memo)}));
                    break;
                }
            }
        }
    }
}
