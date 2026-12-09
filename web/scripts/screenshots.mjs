// Produces docs/screenshots/* from the running compose stack (docker compose up -d).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const here = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.resolve(here, '../../docs/screenshots');
const WEB = process.env.WEB_URL ?? 'http://localhost:3002';
const API = process.env.API_URL ?? 'http://localhost:8000';
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
fs.mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } });
const shot = async (name, opts = {}) => {
  await page.screenshot({ path: path.join(OUT, name), ...opts });
  console.log('wrote', name);
};
const openInvoice = async (text) => {
  await page.locator('.queue li', { hasText: text }).first().click();
  await page.waitForSelector('.rhead');
  await page.waitForTimeout(500);
};

await page.goto(WEB);
await page.click('text=Load sample invoices');
await page.waitForSelector('.queue li:not(.note)');

// 1. review queue, least confident first, with the photo open
await openInvoice('invoice-photo.png');
await shot('01-review-photo.png', { fullPage: true });

// 2. focus the blurry grand total: its box lights up on the original
await page.focus('input[aria-label="gross_total"]');
await page.waitForTimeout(300);
await shot('02-evidence-highlight.png', { fullPage: true });

// 3. fix the misread VKN: the error disappears, approval unlocks
await page.fill('input[aria-label="seller.tax_id"]', '1234567808');
await page.click('text=Save corrections');
await page.waitForSelector('.banner.answered');
await page.waitForTimeout(300);
await shot('03-corrected-ready-to-approve.png', { fullPage: true });
await page.click('button.act:text-is("Approve")');
await page.waitForTimeout(500);

// 4. UBL whose stated gross total does not add up
await openInvoice('invoice-ubl-bad-totals.xml');
await shot('04-arithmetic-mismatch.png', { fullPage: true });

// 5. vendor master catches a right VKN with the wrong company name
await openInvoice('invoice-pdf-name-mismatch.pdf');
await shot('05-vendor-name-mismatch.png', { fullPage: true });

// 6. straight-through approvals
await page.click('.tab:text-is("approved")');
await page.waitForTimeout(500);
await openInvoice('invoice-ubl-clean.xml');
await shot('06-straight-through-approved.png', { fullPage: true });

// 7. audit trail + stats as served by the API
const list = await (await fetch(`${API}/invoices?status=approved`)).json();
const photo = list.find((i) => i.filename === 'invoice-photo.png');
const events = await (await fetch(`${API}/invoices/${photo.id}/events`)).json();
const stats = await (await fetch(`${API}/stats`)).json();
const card = await browser.newPage({ viewport: { width: 1100, height: 200 } });
await card.setContent(`<html><body style="margin:0;background:#0d1117;color:#c9d1d9;font:13px system-ui">
  <style>table{border-collapse:collapse;width:100%;margin:8px 0 18px}th{text-align:left;color:#8b949e;font-weight:500;padding:4px 8px}td{padding:5px 8px;border-top:1px solid #30363d;vertical-align:top}h2{color:#58a6ff;font-size:16px;margin:0}code{color:#d2a8ff}</style>
  <div style="padding:22px 28px;width:1040px">
  <h2>Audit trail: invoice-photo.png</h2>
  <table><thead><tr><th>Event</th><th>Actor</th><th>Detail</th></tr></thead><tbody>
  ${events.map((e) => `<tr><td>${esc(e.kind)}</td><td>${esc(e.actor)}</td><td><code>${esc(JSON.stringify(e.detail))}</code></td></tr>`).join('')}
  </tbody></table>
  <h2>GET /stats</h2><pre style="font:12px ui-monospace,Consolas,monospace">${esc(JSON.stringify(stats, null, 2))}</pre>
  </div></body></html>`);
await card.screenshot({ path: path.join(OUT, '07-audit-trail.png'), fullPage: true });
console.log('wrote 07-audit-trail.png');

// 8. Swagger
await page.goto(`${API}/docs`);
await page.waitForSelector('.opblock');
await shot('08-swagger-ui.png');
await browser.close();
