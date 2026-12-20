"""Render the demo video from a real recorded run (video tooling, not needed to run Kassa).

Input:  demo-out/demo-log.jsonl  every line printed by the till, wallets, books, with timestamps
        demo-out/frames/*.png    real screenshots of the cashier screen (scripts/video/recorder.mjs)
        scripts/video/narration.json   narration text per scene (burned in as captions)
Output: demo-out/kassa-demo.mp4 (1920x1080, silent), demo-out/narration.md (timed script)

Idle waiting for blocks is cut and marked "fast-forward" on screen. Nothing is drawn
that the programs did not print or show.
"""

import bisect
import json
import re
import subprocess
import textwrap
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "demo-out"
NARR = json.loads((Path(__file__).parent / "narration.json").read_text())
W, H, FPS = 1920, 1080, 8
WPS = 2.5  # narration speed, words per second

INTER = "/usr/share/fonts/opentype/inter/Inter-{}.otf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
f_title = ImageFont.truetype(INTER.format("Bold"), 30)
f_cap = ImageFont.truetype(INTER.format("Medium"), 27)
f_head = ImageFont.truetype(INTER.format("SemiBold"), 20)
f_small = ImageFont.truetype(INTER.format("Regular"), 20)
f_big = ImageFont.truetype(INTER.format("Bold"), 84)
f_mid = ImageFont.truetype(INTER.format("Medium"), 34)
f_mono = ImageFont.truetype(MONO, 17)
f_mono_l = ImageFont.truetype(MONO, 24)

BG, PANEL, LINE = (15, 17, 21), (24, 27, 34), (42, 47, 58)
TEXT, MUTED, GOLD = (233, 236, 241), (150, 160, 178), (244, 183, 40)
GREEN, BLUE, PINK = (76, 195, 138), (120, 175, 255), (240, 140, 190)

events = [json.loads(line) for line in (OUT / "demo-log.jsonl").open()]
log = [e for e in events if e["pane"] not in ("miner", "recorder", "scene")]
scenes = [(e["t"], e["text"]) for e in events if e["pane"] == "scene" and e.get("kind") == "title"]
end_t = scenes[-1][0]  # "done"
scenes = scenes[:-1]
frames = sorted((int(p.stem), p) for p in (OUT / "frames").glob("*.png"))
frame_ts = [t for t, _ in frames]


def words(s):
    return len(s.split())


# ------------------------------------------------------------------ timeline
# segments: ("card", key, dur) | ("live", real_a, real_b) | ("ff", real_a, real_b) | ("hold", real_t, dur, full)
segments = [("card", "intro", words(NARR["intro"]) / WPS + 1.5)]
for i, (st, title) in enumerate(scenes):
    num = title.split(".")[0]
    en = scenes[i + 1][0] if i + 1 < len(scenes) else end_t
    full = num in ("9", "10")
    ts = sorted(e["t"] for e in log if st <= e["t"] < en)
    iv = []
    for t in [st] + ts:
        a, b = max(st, t - 0.3), min(en, t + 2.2)
        if iv and a <= iv[-1][1] + 0.01:
            iv[-1][1] = max(iv[-1][1], b)
        else:
            iv.append([a, b])
    segs = []
    for j, (a, b) in enumerate(iv):
        if j:
            segs.append(("ff", iv[j - 1][1], a))
        segs.append(("live", a, b, full))
    used = sum(s[2] - s[1] for s in segs if s[0] == "live") + 1.0 * sum(1 for s in segs if s[0] == "ff")
    need = words(NARR[num]) / WPS + 1.2
    if used < need:
        segs.append(("hold", iv[-1][1], need - used, full))
    segments.append(("title", num, title))
    segments += segs
segments.append(("card", "end", words(NARR["end"]) / WPS + 1.5))


def seg_len(s):
    return {"card": lambda: s[2], "title": lambda: 0.0, "live": lambda: s[2] - s[1],
            "ff": lambda: 1.0, "hold": lambda: s[2]}[s[0]]()


total = sum(seg_len(s) for s in segments)
print(f"video length {total:.1f}s")
assert total < 178, "video must stay under 3 minutes"

# captions: narration sentences spread over each scene's video span
captions = []  # (v_start, v_end, text, scene)
v = 0.0
spans = {}
cur = None
for s in segments:
    if s[0] == "card":
        spans[s[1]] = [v, v + s[2]]
    elif s[0] == "title":
        cur = s[1]
        spans[cur] = [v, v]
    else:
        spans[cur][1] = v + seg_len(s)
    v += seg_len(s)
for key, (a, b) in spans.items():
    sents = re.split(r"(?<=[.!?])\s+", NARR[key])
    total_w = sum(words(x) for x in sents)
    t = a + 0.3
    for x in sents:
        d = (b - a - 0.6) * words(x) / total_w
        captions.append((t, t + d, x, key))
        t += d

# ------------------------------------------------------------------ drawing


@lru_cache(maxsize=8)
def browser(path):
    return Image.open(path).convert("RGB").resize((1240, 833), Image.LANCZOS)


def strip(text):
    return re.sub(r"^\[till \d\d:\d\d:\d\d\] ", "", text)


def pane(d, x, y, w, h, title, lines, font=f_mono, lh=22, colors=None):
    d.rounded_rectangle([x, y, x + w, y + h], 12, fill=PANEL, outline=LINE)
    d.text((x + 16, y + 12), title, font=f_head, fill=MUTED)
    maxc = int((w - 32) / font.getlength("M"))
    wrapped = []
    for who, t in lines:
        for k, part in enumerate(textwrap.wrap(t, maxc) or [""]):
            wrapped.append((who, ("  " if k else "") + part))
    rows = (h - 52) // lh
    for i, (who, t) in enumerate(wrapped[-rows:]):
        col = (colors or {}).get(who, TEXT)
        if t.lstrip().startswith("$"):
            col = GOLD
        d.text((x + 16, y + 46 + i * lh), t, font=font, fill=col)


def draw_frame(v, real, title, live_kind, full):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((24, 18), "Kassa", font=f_title, fill=GOLD)
    d.text((24 + f_title.getlength("Kassa  "), 18), title, font=f_title, fill=TEXT)
    tag = "local Zcash regtest · real zcashd nodes · silent demo"
    if 24 + f_title.getlength("Kassa  " + title) < W - 40 - f_small.getlength(tag):
        d.text((W - 24 - f_small.getlength(tag), 26), tag, font=f_small, fill=MUTED)
    seen = [e for e in log if e["t"] <= real]
    if full:
        lines = [(e["pane"], e["text"]) for e in seen if e["pane"] in ("chain", "books")]
        lines = lines[-30:] if lines else []
        key = "books" if any(p == "books" for p, _ in lines) else "chain"
        lines = [l for l in lines if l[0] == key]
        pane(d, 20, 75, W - 40, 833, "Accountant: viewing key only, separate node with no keys" if key == "books"
             else "What anyone watching the chain sees", lines, font=f_mono_l, lh=31)
    else:
        i = bisect.bisect_right(frame_ts, real * 1000) - 1
        if i >= 0:
            img.paste(browser(frames[i][1]), (20, 75))
            d.rectangle([20, 75, 1260, 908], outline=LINE)
            d.text((32, 884), "real cashier screen (web/index.html) in headless Chromium", font=f_small, fill=MUTED)
        wal = [(e["pane"], f"{e['pane']}: {e['text']}") for e in seen if e["pane"] in ("alice", "bob")]
        till = [("till", strip(e["text"])) for e in seen if e["pane"] in ("till",)]
        pane(d, 1280, 75, 620, 400, "Customer wallets (separate zcashd nodes)", wal[-14:],
             colors={"alice": PINK, "bob": BLUE})
        pane(d, 1280, 488, 620, 420, "Till log", till[-16:], colors={"till": TEXT})
    if live_kind == "ff":
        msg = "⏩ fast-forward: waiting for blocks"
        bw = f_head.getlength(msg) + 40
        d.rounded_rectangle([W / 2 - bw / 2, 470, W / 2 + bw / 2, 520], 10, fill=(60, 50, 20), outline=GOLD)
        d.text((W / 2 - bw / 2 + 20, 482), msg, font=f_head, fill=GOLD)
    caption(d, v)
    return img


def caption(d, v):
    for a, b, text, _ in captions:
        if a <= v < b:
            ls = textwrap.wrap(text, 110)[:3]
            y = 928 + (3 - len(ls)) * 17
            for k, line in enumerate(ls):
                d.text(((W - f_cap.getlength(line)) / 2, y + k * 38), line, font=f_cap, fill=TEXT)


def card(v, key):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    if key == "intro":
        d.text((140, 300), "Kassa", font=f_big, fill=GOLD)
        d.text((140, 410), "Private Zcash checkout for a campus café", font=f_mid, fill=TEXT)
        for k, t in enumerate(["Category I · Payments, Finance & Commerce · Zcash Build Weekend 2026",
                               "Real run on a local Zcash regtest network (5 zcashd v6.20 nodes, Orchard).",
                               "Silent recording; waiting for blocks is fast-forwarded and marked."]):
            d.text((140, 500 + k * 40), t, font=f_small, fill=MUTED)
    else:
        d.text((140, 330), "Kassa", font=f_big, fill=GOLD)
        for k, t in enumerate(["One-time Orchard address per order · shielded refunds",
                               "Loyalty stamps via blind signatures in encrypted memos",
                               "Books and reconciliation from a viewing key alone",
                               "36 unit tests · github.com/GGRANOX/zcash-kassa"]):
            d.text((140, 450 + k * 48), t, font=f_mid if k < 3 else f_small, fill=TEXT if k < 3 else MUTED)
    caption(d, v)
    return img


ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                       "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "30",
                       "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(OUT / "kassa-demo.mp4")],
                      stdin=subprocess.PIPE)
v = 0.0
title = ""
for s in segments:
    n = round(seg_len(s) * FPS)
    for k in range(n):
        vt = v + k / FPS
        if s[0] == "card":
            img = card(vt, s[1])
        elif s[0] == "live":
            img = draw_frame(vt, s[1] + k / FPS, title, "live", s[3])
        elif s[0] == "ff":
            img = draw_frame(vt, s[1] + (s[2] - s[1]) * k / max(n, 1), title, "ff", False)
        else:
            img = draw_frame(vt, s[1], title, "hold", s[3])
        ff.stdin.write(img.tobytes())
    if s[0] == "title":
        title = s[2]
    v += n / FPS
ff.stdin.close()
ff.wait()

md = ["# Kassa demo: narration script", "",
      f"Read this over `demo-out/kassa-demo.mp4` ({v:.0f} s). Times are where each sentence's caption appears.",
      "About 2.5 words per second; the captions on screen show the same words.", ""]
last = None
for a, b, text, key in captions:
    if key != last:
        md.append("")
        last = key
    md.append(f"**{int(a // 60)}:{a % 60:04.1f}–{int(b // 60)}:{b % 60:04.1f}**  {text}")
(OUT / "narration.md").write_text("\n".join(md) + "\n")
print(f"wrote {OUT / 'kassa-demo.mp4'} ({v:.1f}s)")
