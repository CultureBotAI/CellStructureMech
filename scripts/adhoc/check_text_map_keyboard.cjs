// Run against a served pages/ directory or its text-map/index.html.
const assert = require("node:assert/strict");
const { before, after, test } = require("node:test");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const map = new URL(process.argv[2]);
if (!map.pathname.endsWith(".html")) {
  if (!map.pathname.endsWith("/")) map.pathname += "/";
  map.pathname += "text-map/index.html";
}
const target = "GO:0097684";
const destination = new URL("../structures/other/dinoflagellate_antapex.html", map).href;
let browser;
before(async () => { browser = await chromium.launch({ channel: "chrome" }); });
after(async () => { await browser?.close(); });

async function openFirstTabStop(page) {
  await page.keyboard.press("Tab");
  const focused = await page.evaluate(() => document.activeElement.href);
  await page.keyboard.press("Enter");
  assert.equal(focused, destination, "first Tab should select the matching record");
  await page.waitForURL(destination, {waitUntil: "commit"});
}

async function clickPoint(page, id) {
  const canvas = page.locator("#map");
  const position = await canvas.evaluate((c, id) => {
    const rows = JSON.parse(document.querySelector("#points").textContent);
    const row = rows.find(r => r.identifier === id);
    function position(axis, size) {
      const values = rows.map(r => r[axis]);
      const min = Math.min(...values), max = Math.max(...values);
      return (20 + (row[axis] - min) / (max - min) * (size - 40)) / devicePixelRatio;
    }
    return {x: position("x", c.width), y: position("y", c.height)};
  }, id);
  await canvas.click({position});
  assert.ok((await page.locator("#detail a").textContent()).includes(id));
}

for (const width of [390, 1280]) {
  for (const action of ["Back", "new search"]) {
    test(`${width}px: first Tab opens the filtered record after ${action}`, async () => {
      const page = await browser.newPage({viewport: {width, height: 850}});
      try {
        await page.goto(map.href);
        const search = page.getByRole("searchbox");
        if (action === "new search") await clickPoint(page, "cellstructuremech:holdfast");
        await search.fill(target);
        assert.equal(await page.locator("#matches a").count(), 1);
        if (action === "Back") {
          await page.locator("#matches a").click();
          await page.waitForURL(destination, {waitUntil: "commit"});
          await page.goBack({waitUntil: "commit"});
          await page.waitForURL(map.href, {waitUntil: "commit"});
          await page.waitForFunction(id => document.getElementById("search")?.value === id, target);
          await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          assert.equal(await page.locator("#matches a").count(), 1, "Back must restore the filter");
        }
        await openFirstTabStop(page);
      } finally { await page.close(); }
    });
  }
}
