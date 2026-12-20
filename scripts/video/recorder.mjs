// Video tooling only (not needed to run Kassa).
// Opens the real cashier screen in headless Chromium, takes a screenshot every
// 400 ms, and lets scripts/demo.py drive the screen like a cashier would:
//   POST /order   {"text": "..."}          types the order, clicks "Read order", then "Create invoice"
//   POST /refund  {"no": 1001, "sku": "croissant", "reason": "..."}   clicks the order's refund button
//   POST /summary {}                        clicks "Owner summary"
// Frames go to demo-out/frames/<ms since T0>.png (T0 = env DEMO_T0, unix seconds).
import chromium from "@sparticuz/chromium";
import puppeteer from "puppeteer-core";
import http from "node:http";
import fs from "node:fs";

const OUT = process.env.FRAMES || "demo-out/frames";
const T0 = parseFloat(process.env.DEMO_T0 || String(Date.now() / 1000));
fs.mkdirSync(OUT, { recursive: true });

const browser = await puppeteer.launch({ executablePath: await chromium.executablePath(), args: chromium.args, headless: true });
const page = await browser.newPage();
await page.setViewport({ width: 1280, height: 860 });
await page.goto("http://127.0.0.1:8090/", { waitUntil: "networkidle0" });

let answers = [];
page.on("dialog", async (d) => { const a = answers.shift(); a === undefined ? await d.dismiss() : await d.accept(a); });

let busy = false;
setInterval(async () => {
  if (busy) return;
  busy = true;
  try { await page.screenshot({ path: `${OUT}/${Math.round((Date.now() / 1000 - T0) * 1000)}.png` }); } catch {}
  busy = false;
}, 400);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function order(text) {
  await page.click("#text");
  await page.type("#text", text, { delay: 70 });
  await sleep(400);
  await page.click("button[onclick='parse()']");
  await page.waitForSelector("#mk", { visible: true });
  await sleep(1200);
  await page.click("#mk");
  await sleep(1800);
  return page.evaluate(async () => (await (await fetch("/api/state")).json()).invoices[0]);
}

async function refund(no, sku, reason) {
  answers = [sku || "all", reason];
  await page.evaluate((n) => refund(n), no);
  await sleep(1500);
}

async function summary() {
  await page.click("button[onclick='summary()']");
  await sleep(1500);
  return page.evaluate(() => document.getElementById("owner").textContent);
}

http.createServer(async (req, res) => {
  let body = "";
  for await (const c of req) body += c;
  const b = body ? JSON.parse(body) : {};
  let out = {};
  try {
    if (req.url === "/order") out = await order(b.text);
    else if (req.url === "/refund") await refund(b.no, b.sku, b.reason);
    else if (req.url === "/summary") out = { text: await summary() };
    else if (req.url === "/quit") { res.end("{}"); await browser.close(); process.exit(0); }
  } catch (e) { out = { error: String(e) }; }
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(out));
}).listen(8099, "127.0.0.1", () => console.log("recorder ready"));
