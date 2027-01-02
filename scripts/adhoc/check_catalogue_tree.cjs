// Browser verification for the CellStructureMech tree, 2026-12-15. Input: local or hosted Pages base URL.
// Reports counts and a tested record after checking the published category memberships and destinations.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

async function checkSkip(page, route, jsEnabled) {
  await page.goto(route.href);
  const records = page.locator(".mt-record .mt-id");
  let ids;
  if (jsEnabled) {
    await records.first().waitFor();
    ids = await records.allTextContents();
    assert.match(await page.locator(".mt-heading").textContent(), /Page 2 of/);
  }
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", {name: "Skip to main content", exact: true});
  assert.ok(await skip.evaluate(link => link === document.activeElement));
  const nativeURL = await skip.evaluate(link => link.href);
  await page.keyboard.press("Enter");
  assert.equal(page.url(), jsEnabled ? route.href : nativeURL);
  assert.ok(await page.locator("main").evaluate(main => main === document.activeElement));
  if (jsEnabled) assert.deepEqual(await records.allTextContents(), ids);
}

// The browser can restore scroll after the hash change and animate the subsequent focus.
async function settleScroll(page) {
  await page.evaluate(() => new Promise(resolve => {
    let last = scrollY, still = 0;
    function frame() {
      still = last === scrollY ? still + 1 : 0;
      last = scrollY;
      if (still >= 6) resolve();
      else requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }));
}

async function tabToNext(page) {
  const next = page.getByRole("link", {name: "Next", exact: true});
  const limit = await page.locator("a, button, input, summary").count();
  for (let i = 0; i < limit; i++) {
    await page.keyboard.press("Tab");
    if (await next.evaluate(link => link === document.activeElement)) {
      await settleScroll(page);
      return;
    }
  }
  assert.fail("Tab did not reach Next");
}

async function checkRestoredHeading(page, number) {
  const heading = page.locator(".mt-heading:focus").filter({hasText: "Page " + number + " of"});
  await heading.waitFor();
  await settleScroll(page);
  const box = await heading.boundingBox();
  assert.ok(box.y >= 0 && box.y + box.height <= page.viewportSize().height,
    `Page ${number} focused heading is outside the viewport at y=${box.y}`);
  await page.keyboard.press("Tab");
  assert.ok(await page.locator(".mt-pane").evaluate(pane =>
    pane.querySelector(".mt-meta a, .mt-record") === document.activeElement),
    "Tab should continue from the restored heading");
}

async function checkKeyboardHistory(page, route) {
  await page.goto("about:blank");
  await page.goto(route.href);
  await page.locator(".mt-record").first().waitFor();
  await tabToNext(page);
  await page.keyboard.press("Enter");
  const next = new URL(route.href.replace("page=2", "page=3"));
  await page.waitForURL(next.href);
  await page.locator(".mt-heading:focus").filter({hasText: "Page 3 of"}).waitFor();
  // Leave both history entries scrolled down to their pager.
  await tabToNext(page);
  await page.goBack();
  assert.equal(page.url(), route.href);
  await checkRestoredHeading(page, 2);
  await page.goForward();
  assert.equal(page.url(), next.href);
  await checkRestoredHeading(page, 3);
}

async function check(browser, base, width, checkLocalFiles) {
  const page = await browser.newPage({viewport: {width, height: 850}});
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    const selection = new URL("catalogue-tree.html#group=Cell+structures&category=other&page=2", base);
    await checkSkip(page, selection, true);
    const fallback = await browser.newPage({javaScriptEnabled: false, viewport: {width, height: 850}});
    try { await checkSkip(fallback, selection, false); }
    finally { await fallback.close(); }
    await checkKeyboardHistory(page, selection);
    const response = await page.request.get(new URL("index.json", base).href);
    assert.ok(response.ok());
    const records = (await response.json()).map(row => ({
      id: row.identifier, label: row.label, group: "Cell structures", category: row.category.toLowerCase().replaceAll("_", " "), page: row.page,
    }));
    assert.equal(new Set(records.map(row => row.id)).size, records.length);
    const counts = new Map();
    for (const row of records) {
      if (checkLocalFiles) assert.ok(fs.existsSync(path.join(__dirname, "../../pages", row.page)), row.page);
      const route = new URLSearchParams({group: row.group, category: row.category}).toString();
      counts.set(route, (counts.get(route) || 0) + 1);
    }
    await page.goto(new URL("index.html", base).href);
    await page.getByRole("link", {name: "Explore the structure tree"}).click();
    await page.locator(".mt-chart-link").first().waitFor();
    await page.getByRole("link", {name: "Structure tree overview", exact: true}).focus();
    const actual = await page.locator(".mt-category").evaluateAll(links => links.map(link => [
      link.hash.slice(1), Number(link.querySelector(".mt-count").textContent.replaceAll(",", "")),
    ]));
    assert.equal(actual.length, counts.size);
    assert.deepEqual(new Map(actual), counts);
    const row = records[0];
    const lookup = page.getByRole("textbox", {name: "Open a record by ID"});
    await lookup.fill(row.id);
    await lookup.press("Enter");
    const full = page.getByRole("link", {name: "Open full record"});
    await full.waitFor();
    assert.equal(await page.locator(".mt-primary-id").textContent(), row.id);
    const selected = page.url();
    const target = new URL(row.page, base).href;
    assert.equal(await full.getAttribute("href"), target);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const [nativeResponse] = await Promise.all([
      page.waitForResponse(response => response.url() === target && response.request().isNavigationRequest()),
      page.waitForURL(url => url.href === target), full.click(),
    ]);
    assert.ok(nativeResponse.ok(), target);
    assert.ok((await page.locator("h1").textContent()).includes(row.label));
    await page.goBack();
    await full.waitFor();
    assert.equal(page.url(), selected);
    await page.reload();
    await full.waitFor();
    assert.equal(await page.locator(".mt-primary-id").textContent(), row.id);
    const [category, size] = [...counts].find(([, count]) => count > 50) || counts.entries().next().value;
    const route = new URL("catalogue-tree.html#" + category + (size > 50 ? "&page=2" : ""), base);
    await page.goto("about:blank");
    const coldPage = await page.goto(route.href + "&record=missing");
    assert.ok(coldPage?.ok(), "Expected a fresh tree document for the missing identifier.");
    await page.getByRole("link", {name: "Return to category"}).click();
    await page.locator(".mt-record").first().waitFor();
    assert.equal(page.url(), route.href);
    assert.deepEqual(errors, []);
    console.log(width + "px: " + records.length + " indexed records, " + counts.size
      + " category counts and " + row.id + " HTTP navigation verified."
      + (checkLocalFiles ? " All indexed files exist in the local build." : ""));
  } finally { await page.close(); }
}
async function main() {
  const {parseArgs} = require("node:util");
  const {values, positionals} = parseArgs({
    options: {"local-files": {type: "boolean"}}, allowPositionals: true,
  });
  if (positionals.length !== 1) throw new Error("Pass one Pages directory or tree page URL.");
  const base = new URL(positionals[0]);
  if (base.pathname.endsWith(".html")) base.pathname = new URL(".", base).pathname;
  if (!base.pathname.endsWith("/")) base.pathname += "/";
  base.search = "";
  base.hash = "";
  const checkLocalFiles = values["local-files"];
  if (checkLocalFiles && !["localhost", "127.0.0.1", "[::1]"].includes(base.hostname)) {
    throw new Error("--local-files requires the URL of the local preview.");
  }
  const browser = await chromium.launch({channel: "chrome"});
  try { for (const width of [320, 390, 1280]) await check(browser, base, width, checkLocalFiles); }
  finally { await browser.close(); }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
