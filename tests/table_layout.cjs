// Run against the generated site with Node and Playwright Chromium.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const site = path.resolve(process.argv[2] || path.join(__dirname, "../pages"));
const pages = [
  "structures/appendage/cilium.html",
  "structures/other/i_aaa_complex.html",
  "browse.html", "category/appendage.html", "schema.html", "index.html",
];

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  const failures = [];
  try {
    for (const width of [390, 768, 1280]) {
      await page.setViewportSize({ width, height: 850 });
      for (const name of pages) {
        const file = path.join(site, name);
        await page.goto(pathToFileURL(file).href);
        const result = await page.evaluate(() => {
          const errors = [];
          const tables = Array.from(document.querySelectorAll("table"));
          if (!tables.length) errors.push("no table");
          if (document.documentElement.scrollWidth > innerWidth + 1) errors.push("page scrolls sideways");
          for (const table of tables) {
            const frame = table.closest(".table-scroll, .record-table-scroll, .tbl-scroll");
            if (!frame) { errors.push("missing table frame"); continue; }
            if (frame.scrollWidth > frame.clientWidth + 1) {
              frame.scrollLeft = 80;
              if (!frame.scrollLeft) errors.push("cannot scroll table");
              frame.scrollLeft = 0;
            }
            // Measure painted words. A range crossing a line has multiple line tops.
            const cells = [...table.querySelectorAll("th, td")].slice(0, 200);
            for (const cell of cells) {
              const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
              for (let node; (node = walker.nextNode());) {
                const tokens = /https?:\/\/\S+|[\p{L}\p{N}_]+(?::[\w.-]+)?/gu;
                for (const match of node.data.matchAll(tokens)) {
                  if (match[0].length < 3 || /^https?:/.test(match[0])) continue;
                  const range = document.createRange();
                  range.setStart(node, match.index);
                  range.setEnd(node, match.index + match[0].length);
                  const lines = new Set([...range.getClientRects()].filter(r => r.width).map(r => r.top));
                  if (lines.size > 1 && errors.length < 5) errors.push("split " + match[0]);
                }
              }
            }
          }
          if (location.pathname.endsWith("/cilium.html")) {
            const cells = [...document.querySelectorAll("table a")];
            const address = cells.find(a => a.textContent.trim().startsWith("https://"));
            const identifier = cells.find(a => a.textContent.trim() === "GO:0005930");
            if (!address || !identifier) throw new Error("Expected cilium table links");
            // Stress the two kinds of link in a narrow cell using the rendered markup.
            const probe = document.createElement("table");
            probe.style.width = "12rem";
            const cell = probe.insertRow().insertCell();
            const lines = link => {
              cell.replaceChildren(link.cloneNode(true));
              const range = document.createRange();
              range.selectNodeContents(cell.querySelector("code") || cell.firstElementChild);
              return new Set([...range.getClientRects()].filter(r => r.width).map(r => r.top)).size;
            };
            document.body.append(probe);
            const long = address.cloneNode(true);
            (long.querySelector("code") || long).textContent = "https://example.org/" + "a".repeat(150);
            if (lines(long) < 2 || probe.offsetWidth > 195) errors.push("address widens the table");
            const id = identifier.cloneNode(true);
            (id.querySelector("code") || id).textContent = "example:long-identifier-with-hyphens";
            if (lines(id) !== 1) errors.push("split identifier");
            probe.remove();
          }
          return errors;
        });
        if (result.length) failures.push({ name, width, result });
      }
    }
    assert.deepEqual(failures, []);
  } finally { await browser.close(); }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
