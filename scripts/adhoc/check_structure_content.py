"""Verify CellStructureMech record content from YAML and generated HTML, fleet #663, 2026-12-12.

Use --counts-only before building. With no arguments, check every indexed detail, cell and link.
"""

import argparse
import json
from collections import Counter
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import yaml

ROOT = Path(__file__).resolve().parents[2]
KEYS = ('synonyms', 'xrefs', 'image')


def source_rows():
    rows = {}
    for path in sorted((ROOT / 'data/structures').rglob('*.yaml')):
        record = yaml.load(path.read_bytes(), Loader=yaml.CSafeLoader)
        hosted = any(im.get('file') for im in record.get('images', []))
        states = (record.get('synonyms'), record.get('xrefs'), hosted)
        rows[record['identifier']] = ''.join('+' if present else '-' for present in states)
    return rows


class Cells(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.row = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'tr' and 'data-content-vector' in attrs:
            self.row = attrs['data-id']
            self.rows[self.row] = (attrs['data-content-vector'], {})
        if self.row and 'data-feature' in attrs:
            self.rows[self.row][1][attrs['data-feature']] = attrs['data-state']

    def handle_endtag(self, tag):
        if tag == 'tr':
            self.row = None


def check_browser(url, expected):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as runner:
        browser = runner.chromium.launch(channel="chrome")
        for width in (320, 390, 1280):
            page = browser.new_page(viewport={"width": width, "height": 900})
            errors = []
            page.on("pageerror", lambda error, seen=errors: seen.append(str(error)))
            page.goto(url + "?from=browser#record-table")
            panel = page.locator("#content-filters")
            panel.locator("summary").focus()
            page.keyboard.press("Enter")
            expect(panel).to_have_attribute("open", "")
            rows = page.locator("#record-table tbody tr:visible")

            def select(key, state, page=page):
                page.locator(f'[data-content-filter="{key}"]').select_option(state)

            def check_rows(criteria, rows=rows, page=page):
                wanted = {key.lower() for key, vector in expected.items()
                          if all(vector[i] == mark for i, mark in criteria.items())}
                message = f"{len(wanted)} of {len(expected)} records shown"
                expect(page.locator("#record-count")).to_have_text(message)
                assert set(rows.evaluate_all("rows => rows.map(r => r.dataset.id)")) == wanted

            for i, key in enumerate(KEYS):
                for state, mark in (("present", "+"), ("missing", "-")):
                    select(key, state)
                    check_rows({i: mark})
                select(key, "")
            select("image", "present")
            select("xrefs", "missing")
            check_rows({2: "+", 1: "-"})
            page.select_option("#record-sort", "label-desc")
            bookmark = page.url
            assert "from=browser" in bookmark and bookmark.endswith("#record-table")
            page.reload()
            check_rows({2: "+", 1: "-"})
            rows.first.locator("a").first.click()
            expect(page.locator("main img").first).to_be_visible()
            page.go_back()
            check_rows({2: "+", 1: "-"})
            page.fill("#record-query", "no-such-structure")
            expect(page.locator("#record-empty")).to_be_visible()
            page.locator("#record-filters [type=reset]").click()
            check_rows({})
            page.goto(url + "?content-image=unassessed")
            expect(page.locator("#record-empty")).to_be_visible()
            expect(page.locator('[name="content-image"]')).to_have_value("unassessed")
            page.locator("#record-filters [type=reset]").click()
            check_rows({})
            expect(page.locator('[name="content-image"] option[value="unassessed"]')).to_have_count(0)
            page.goto(url + "?content-image=unassessed")
            select("image", "present")
            check_rows({2: "+"})
            expect(page.locator('[name="content-image"] option[value="unassessed"]')).to_have_count(0)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            for route in ("grounded.html", "category/envelope.html"):
                page.goto(urljoin(url, route) + "?content-image=present")
                all_scoped = page.locator("#record-table tbody tr").evaluate_all(
                    "rows => rows.map(r => r.dataset.id)")
                with_image = {key.lower() for key, vector in expected.items() if vector[2] == "+"}
                wanted = with_image.intersection(all_scoped)
                assert set(rows.evaluate_all("rows => rows.map(r => r.dataset.id)")) == wanted
            assert not errors, errors
            page.close()
        degraded = browser.new_page()
        degraded.route("**/record-facets.js", lambda route: route.abort())
        degraded.goto(url + "?content-image=present&from=retry")
        expect(degraded.locator("#content-unavailable")).to_be_visible()
        expect(degraded.locator("#record-count")).to_contain_text("Results unavailable")
        expect(degraded.locator("#record-table tbody tr:visible")).to_have_count(0)
        degraded.fill("#record-query", "no-such-structure")
        expect(degraded.locator("#record-count")).to_contain_text("Results unavailable")
        assert "content-image=present" in degraded.url
        degraded.locator("#record-filters [type=reset]").click()
        expect(degraded.locator("#record-table tbody tr:visible")).to_have_count(len(expected))
        expect(degraded.locator("#record-empty")).to_be_hidden()
        assert "content-image" not in degraded.url and "from=retry" in degraded.url
        degraded.fill("#record-query", "no-such-structure")
        expect(degraded.locator("#record-empty")).to_be_visible()
        degraded.locator("#record-filters [type=reset]").click()
        def interfere(before, after, route):
            response = route.fetch()
            markup = response.text()
            assert before in markup
            route.fulfill(response=response, body=markup.replace(before, after, 1))

        profile_open = 'id="content-profile" type="application/json">'
        for selector, old, new in [
            ("profile", profile_open, profile_open + "bad"),
            ("control", 'data-content-filter="image"', 'data-unavailable-filter="image"'),
            ("vector", 'data-content-vector="', 'data-content-vector="invalid'),
        ]:
            broken = browser.new_page()
            broken.route("**/browse.html*", partial(interfere, old, new))
            broken.goto(url + "?content-image=present&from=" + selector)
            expect(broken.locator("#record-count")).to_contain_text("Results unavailable")
            expect(broken.locator("#record-table tbody tr:visible")).to_have_count(0)
            broken.locator("#record-filters [type=reset]").click()
            expect(broken.locator("#record-table tbody tr:visible")).to_have_count(len(expected))
            assert "content-image" not in broken.url and "from=" + selector in broken.url
            broken.close()
        degraded.unroute("**/record-facets.js")
        degraded.reload()
        full_count = f"{len(expected)} of {len(expected)} records shown"
        expect(degraded.locator("#record-count")).to_have_text(full_count)
        expect(degraded.locator("#content-unavailable")).to_be_hidden()
        for history_write in ("undefined", "() => { throw new DOMException('Denied', 'SecurityError'); }"):
            restricted = browser.new_page()
            errors = []
            restricted.on("pageerror", lambda error, seen=errors: seen.append(str(error)))
            restricted.add_init_script("history.replaceState = " + history_write)
            restricted.route("**/record-facets.js", lambda route: route.abort())
            restricted.goto(url + "?content-image=present")
            visible = restricted.locator("#record-table tbody tr:visible")
            expect(restricted.locator("#record-count")).to_contain_text("Results unavailable")
            expect(visible).to_have_count(0)
            restricted.locator("#record-filters [type=reset]").click()
            expect(visible).to_have_count(len(expected))
            restricted.fill("#record-query", "no-such-structure")
            expect(restricted.locator("#record-empty")).to_be_visible()
            assert not errors, errors
            restricted.close()
        offline = browser.new_page(java_script_enabled=False)
        offline.goto(url)
        strips = offline.locator("tr[data-content-vector] .mech-content-strip[aria-label]")
        assert strips.count() == len(expected)
        first = offline.locator("#record-table tbody tr a").first
        target = urljoin(url, first.get_attribute("href"))
        first.click()
        expect(offline).to_have_url(target)
        browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts-only', action='store_true')
    parser.add_argument('--url', help='Also exercise the served browse.html in Chrome')
    args = parser.parse_args()
    expected = source_rows()
    print(len(expected), 'records')
    for i, key in enumerate(KEYS):
        print(key, dict(Counter(v[i] for v in expected.values())))
    if args.counts_only:
        return
    catalogue = Cells()
    catalogue.feed((ROOT / 'pages/browse.html').read_text())
    assert len(catalogue.rows) == len(expected)
    for record in json.loads((ROOT / 'pages/index.json').read_text()):
        identifier = record['identifier']
        vector, cells = catalogue.rows[identifier.lower()]
        assert vector == expected[identifier], identifier
        signed = {k: 'present' if v == '+' else 'missing' for k, v in zip(KEYS, vector, strict=True)}
        assert cells == signed, identifier
        detail_path = ROOT / 'pages' / record['page']
        detail = detail_path.read_text()
        assert ('<strong>Synonyms:</strong>' in detail) == (vector[0] == '+'), identifier
        assert ('<strong>Xrefs:</strong>' in detail) == (vector[1] == '+'), identifier
        assert ('<img src=' in detail) == (vector[2] == '+'), identifier
    if args.url:
        check_browser(args.url, expected)


if __name__ == '__main__':
    main()
