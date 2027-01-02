// Run with Node and Playwright Chromium. An optional argument selects a freshly rendered pages directory.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const pages = path.resolve(process.argv[2] || path.join(__dirname, "../pages"));
const records = [
  "other/rpd3l_expanded_complex",
  "other/saga_complex",
  "appendage/bacterial_type_flagellum_secretion_apparatus",
];

async function checkFigure(page, figure) {
  const frame = figure.getByRole("region");
  const nodes = figure.locator(".graph-node");
  const edges = figure.locator(".graph-edge");
  const evidence = figure.locator("xpath=following-sibling::*[1]");
  const checkbox = figure.getByRole("checkbox");
  const count = await edges.count();
  assert.ok(count > 0);
  assert.equal(await checkbox.isChecked(), false);
  const restingStroke = await edges.first().locator("path").evaluate(p => getComputedStyle(p).strokeWidth);
  await checkbox.scrollIntoViewIfNeeded();
  await checkbox.focus();
  await page.keyboard.press("Tab");
  assert.ok(await frame.evaluate(el => el === document.activeElement));
  for (const node of await nodes.all()) {
    await page.keyboard.press("Tab");
    assert.ok(await node.evaluate(el => el === document.activeElement));
  }

  async function checkEdge(index, key) {
    await page.keyboard.press(key);
    const edge = edges.nth(index);
    assert.ok(await edge.evaluate(el => el.contains(document.activeElement)), `${key} edge ${index + 1}`);
    assert.notEqual(await edge.locator("path").evaluate(p => getComputedStyle(p).strokeWidth), restingStroke);
    // The page uses smooth scrolling. Check where Chromium brings the label to rest.
    await page.waitForFunction(() => {
      const edge = document.activeElement.closest(".graph-edge");
      const label = edge.querySelector("text").getBoundingClientRect();
      const frame = edge.closest('[role="region"]').getBoundingClientRect();
      return label.top >= Math.max(frame.top, 0) && label.bottom <= Math.min(frame.bottom, innerHeight)
        && label.left >= Math.max(frame.left, 0) && label.right <= Math.min(frame.right, innerWidth);
    }, null, { timeout: 3000 }).catch(async error => {
      const bounds = await edge.evaluate(el => [el.querySelector("text"), el.closest('[role="region"]')]
        .map(item => item.getBoundingClientRect().toJSON()));
      throw new Error(`${key} edge ${index + 1}: label and frame ${JSON.stringify(bounds)}`, { cause: error });
    });
  }
  for (let i = 0; i < count; i++) await checkEdge(i, "Tab");
  await page.keyboard.press("Tab");
  assert.ok(await evidence.evaluate(el => el === document.activeElement && !!el.querySelector("table")));
  for (let i = count - 1; i >= 0; i--) await checkEdge(i, "Shift+Tab");
  await page.keyboard.press("Shift+Tab");
  assert.ok(await nodes.last().evaluate(el => el === document.activeElement));
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const width of [390, 1280]) {
      for (const colorScheme of ["light", "dark"]) {
        const page = await browser.newPage({ colorScheme, viewport: { width, height: 844 } });
        for (const record of records) {
          await page.goto(pathToFileURL(path.join(pages, "structures", record + ".html")).href);
          const figures = page.locator("figure.mechanism-diagram");
          assert.ok(await figures.count(), record);
          for (const figure of await figures.all()) {
            try {
              await checkFigure(page, figure);
            } catch (error) {
              throw new Error(`${record} at ${width}px in ${colorScheme} mode`, { cause: error });
            }
          }
        }
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
