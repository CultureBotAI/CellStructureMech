"""CellStructureMech #3165, 2026-12-28. Check the built or live map in Chrome.

Input URL or local pages directory and width. Save a preview and JSON under .temp.
"""

import argparse
import json
from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright


def check(browser, url, width, out):
    page = browser.new_page(viewport={"width": width, "height": 875})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    circles = page.locator("#embedding-map a circle")
    circles.first.wait_for()
    page.locator("#embedding-map").evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
    page.wait_for_timeout(250)
    positions = circles.evaluate_all("""nodes => nodes.flatMap((n, i) => {
      const r = n.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width/2, r.y + r.height/2) === n ? [i] : [];
    })""")
    assert len(positions) >= 3
    tip = page.locator("#structure-tip")
    result = {"width": width, "markers": circles.count(), "labels": []}
    # #3167. Force a previous short label's right-edge position, then verify
    # a long label still occupies its intrinsic width up to the viewport cap.
    labels = circles.evaluate_all("nodes => nodes.map(n => n.parentElement.getAttribute('aria-label'))")
    long_index = max(positions, key=lambda i: len(labels[i]))
    assert len(labels[long_index]) > 50
    for index in dict.fromkeys([long_index, positions[0], positions[len(positions)//2], positions[-1]]):
        point = circles.nth(index)
        link = point.locator("..")
        label = link.get_attribute("aria-label")
        tip.evaluate("el => el.style.left = (innerWidth - 65) + 'px'")
        point.hover()
        tip.wait_for()
        assert tip.text_content() == label
        if index == long_index:
            assert tip.bounding_box()["width"] > min(200, width - 40)
        assert tip.evaluate("""n => {
          const r = n.getBoundingClientRect();
          return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight
            && getComputedStyle(n).pointerEvents==='none';
        }""")
        result["labels"].append(label)
        if len(result["labels"]) == 1:
            page.screenshot(path=out.with_suffix(".png"))
        page.mouse.move(1, 1)
        assert tip.is_hidden()
        link.focus()
        tip.wait_for()
        assert tip.text_content() == label
        page.keyboard.press("Escape")
        assert tip.is_hidden()
    point.click()
    # Selection redraws a marker under the stationary pointer.
    page.mouse.move(1, 1)
    assert tip.is_hidden()
    assert label.split(" · ")[0] in page.locator("#map-details").inner_text()
    page.locator("#map-query").fill("nomatchingstructurexxx")
    assert tip.is_hidden() and circles.count() == 0
    page.locator("#map-query").fill("")
    assert circles.count() == result["markers"] and not errors, errors
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    out = Path(".temp") / f"hover-{'live' if args.url else 'local'}-{args.width}.json"
    out.parent.mkdir(exist_ok=True)
    with ExitStack() as stack:
        url = args.url
        if not url:
            handler = partial(SimpleHTTPRequestHandler, directory="pages")
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), handler))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/embedding-map.html"
        chrome = stack.enter_context(sync_playwright()).chromium.launch(channel="chrome")
        stack.callback(chrome.close)
        check(chrome, url, args.width, out)


if __name__ == "__main__":
    main()
