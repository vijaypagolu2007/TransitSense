"""v1.0.1 offline smoke test. Run with python -B scripts/verify_101_browser.py.

Requires Playwright and installed Chrome and Edge, not a browser download.
Synthetic schedules only. All browser requests except the fixture are blocked.
Outputs stay in .review/browser-qa, not the release source.
"""
import argparse
from contextlib import contextmanager
from unittest.mock import patch
import json
import os
import tempfile
from time import perf_counter

from ui_fixture import ROOT, fixture_service, server_context
from verify_browser import map_credit_visible, no_overflow, screenshot
from verify_v90_layout import hit

OUT = ROOT / ".review" / "browser-qa"
SIZES = {320: 568, 375: 812, 768: 1024, 1024: 768, 1440: 900, 1920: 1080}


def target(page, selector, tag):
    box = hit(page, selector, tag, scroll=True)
    assert min(box["w"], box["h"]) >= 43, (tag, selector, box)


def layout(page, tag):
    no_overflow(page, tag)
    assert page.locator(".bottom-nav button").count() == 3
    for selector in ("#live-tab", "#saved-tab", "#agent-tab", "#check-button", "#chat-open", "#settings-live",
                     "#origin-query", "#destination-query", "#pick-point", "#swap-stops"):
        target(page, selector, tag)
    overflow = page.evaluate("""() => [...document.querySelectorAll(
      '#search-panel,#search-body,#plan-form,.route-inputs,.pin-row,.bottom-nav')]
      .filter(e=>e.scrollWidth > e.clientWidth + 2).map(e=>e.id||e.className)""")
    assert not overflow, (tag, overflow)


def contrast(page):
    # Computed sRGB text on opaque surfaces, not a full WCAG audit.
    ratios = page.evaluate(r"""() => {
      function lum(rgb) {
        const [r,g,b] = rgb.match(/[0-9.]+/g).slice(0,3).map(n=>n/255)
          .map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
        return r*.2126+g*.7152+b*.0722;
      }
      return Object.fromEntries(['.brand','#pick-point','#origin-query','#destination-query',
        '#saved-tab','#live-tab'].map(sel=>{
        const el=document.querySelector(sel);
        let surface=el;
        while(getComputedStyle(surface).backgroundColor.startsWith('rgba(') && surface.parentElement)
          surface=surface.parentElement;
        const a=lum(getComputedStyle(el).color),b=lum(getComputedStyle(surface).backgroundColor);
        return [sel,(Math.max(a,b)+.05)/(Math.min(a,b)+.05)];
      }));
    }""")
    assert min(ratios.values()) >= 4.5, ratios
    return round(min(ratios.values()), 2)


def exercise(page, tag, traffic, capture):
    assert page.locator("#commute-mode").input_value() == "recommend"
    assert page.locator("#commute-mode").is_hidden()
    assert page.locator("#pin-lat, #pin-lon, #coords-origin, #coords-destination").count() == 0
    assert not page.locator("#street-online").is_checked()
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    assert page.locator("#map").get_attribute("data-map-theme") == "light"
    assert "Offline" in map_credit_visible(page, tag).inner_text()
    assert "reset" in page.locator("#map-reset").get_attribute("title").lower()
    if capture:
        screenshot(page, OUT, "after-" + tag)
    layout(page, tag)
    ratio = contrast(page)
    opener = page.locator("#chat-open")
    before = traffic.copy()
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#chat-dialog")
    dialog.wait_for(state="visible")
    assert dialog.evaluate("e=>e.contains(document.activeElement) && e.scrollWidth<=e.clientWidth+2")
    target(page, "#chat-close", tag)
    page.keyboard.press("Tab")
    assert dialog.evaluate("e=>e.contains(document.activeElement)")
    if capture:
        screenshot(page, OUT, "assistant-" + tag)
    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden")
    assert opener.evaluate("e=>e===document.activeElement") and traffic == before, traffic
    opener.click()
    with page.expect_response(lambda r: r.url.endswith("/api/list-auto-commutes")) as loading:
        page.locator("#auto-agent-refresh").click()
    assert loading.value.ok and traffic == before + ["list-auto-commutes"]
    page.locator("#chat-close").click()
    dialog.wait_for(state="hidden")

    page.locator("#agent-tab").click()
    assert page.locator("#agent-panel").is_visible()
    no_overflow(page, tag)
    page.locator("#live-tab").click()
    for key in ("Escape", "Enter"):
        page.locator("#destination-query").focus()
        page.locator("#pick-point").press("Enter")
        target(page, "#cancel-pick", tag)
        assert page.evaluate("document.activeElement.id") == "map"
        page.keyboard.press("ArrowLeft")
        page.keyboard.press(key)
        page.locator("#pick-banner").wait_for(state="hidden")
        assert bool(page.locator("#destination-query").input_value()) == (key == "Enter")
        assert not page.locator("#origin-query").input_value()
    page.locator("#swap-stops").press("Enter")
    assert page.locator("#origin-query").input_value()
    assert not page.locator("#destination-query").input_value()
    assert page.locator("#origin-query").input_value() != "To pin"
    assert "Bus + Walk only" not in page.locator("#selection-summary").inner_text()

    # Simulate 200% text via stylesheet CSSOM, then 2x visual/pinch zoom.
    page.evaluate("""() => {
      const s=[...document.styleSheets].find(s=>s.href.endsWith('/style.css'));
      const fs=2*parseFloat(getComputedStyle(document.documentElement).fontSize);
      s.insertRule(':root{font-size:'+fs+'px!important}',s.cssRules.length);
    }""")
    layout(page, tag + " text x2")
    if capture:
        screenshot(page, OUT, "text200-" + tag)
    page.evaluate("""() => {
      const s=[...document.styleSheets].find(s=>s.href.endsWith('/style.css'));
      s.deleteRule(s.cssRules.length-1);
    }""")
    cdp = page.context.new_cdp_session(page)
    for scale in (2, 1):
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": scale})
        page.wait_for_function("scale=>Math.abs(visualViewport.scale-scale)<.01", arg=scale)
        no_overflow(page, tag)
    cdp.detach()

    for side, name in (("origin", "Beta"), ("destination", "Gamma")):
        field = page.locator("#" + side + "-query")
        field.fill(name)
        field.press("Enter")
        rows = page.locator("#search-results .stop-choice").filter(has_text=name)
        rows.filter(has_text="Metro station").first.wait_for()
        choice = rows.filter(has_text="Indexed bus stop").first
        choice.wait_for(state="visible")
        choice.press("Enter")
        assert field.input_value() == name
    # Session draft only: tab changes and transport filters retain chosen identities.
    page.locator("#agent-tab").click()
    page.locator("#live-tab").click()
    page.locator("#advanced > summary").click()
    for value in ("recommend_bus", "recommend_metro", "recommend"):
        page.locator("#commute-mode").select_option(value)
        assert page.locator("#origin-query").input_value() == "Beta"
        assert page.locator("#destination-query").input_value() == "Gamma"
    page.locator("#advanced > summary").click()
    start = perf_counter()
    page.locator("#check-button").press("Enter")
    page.locator("#journey-summary").get_by_text("08:20", exact=False).first.wait_for()
    elapsed = round((perf_counter() - start) * 1000)
    no_overflow(page, tag)
    if capture:
        screenshot(page, OUT, "route-" + tag)
    target(page, "#view-evidence", tag)
    page.locator("#view-evidence").click()
    page.locator("#sheet-detail").wait_for()
    map_credit_visible(page, tag)
    assert "Fastest supported option" in page.locator("#decision-output").inner_text()
    if capture:
        screenshot(page, OUT, "journey-" + tag)
    page.locator("#toggle-search").click()
    page.locator("#trip-options summary").first.click()
    page.locator("#arrive-by").fill("08:15")
    with page.expect_response(lambda r: r.url.endswith("/api/recommend")) as reply:
        page.locator("#check-button").click()
    assert reply.value.json()["recommended_index"] is None
    page.locator("#journey-sheet").wait_for()
    assert "Fastest supported" not in page.locator("#journey-caption").inner_text()
    assert "5 min past deadline" in page.locator("#journey-summary").inner_text()
    page.locator("#toggle-search").click()
    page.locator("#arrive-by").fill("")
    page.locator("#depart-at").fill("2026-12-25T08:02")
    with page.expect_response(lambda r: r.url.endswith("/api/recommend")) as failure:
        page.locator("#check-button").click()
    result = failure.value.json()
    assert result["status"] == "no_route" and result["recommended_index"] is None
    page.get_by_role("button", name="Change departure time").wait_for()
    if capture:
        screenshot(page, OUT, "no-route-" + tag)
    page.get_by_role("button", name="Change departure time").click()
    assert page.locator("#depart-at").evaluate("e=>e===document.activeElement")
    return ratio, elapsed


def run(browser, channel, origin, width, scheme):
    tag = f"{channel}-{width}-{scheme}"
    ctx = browser.new_context(viewport={"width": width, "height": SIZES[width]},
                              has_touch=width <= 768, locale="en-IN", timezone_id="Asia/Kolkata",
                              color_scheme=scheme, reduced_motion="reduce", service_workers="block")
    attempted, errors, traffic = [], [], []

    def guard(route):
        if not route.request.url.startswith(origin + "/"):
            attempted.append(route.request.resource_type)
            route.abort()
        else:
            if route.request.url.startswith(origin + "/api/"):
                traffic.append(route.request.url.split("/")[-1])
            route.continue_()

    ctx.route("**/*", guard)
    ctx.add_init_script("""
      window.geoAttempts=0;
      for(const key of ['getCurrentPosition','watchPosition'])
        navigator.geolocation[key]=()=>{window.geoAttempts++};
    """)
    page = ctx.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    try:
        start = perf_counter()
        page.goto(origin, wait_until="domcontentloaded")
        page.wait_for_function("""() => document.querySelector('#map').dataset.basemap==='local'
          && Number(document.querySelector('#map').dataset.basemapFeatures)>1000
          && performance.getEntriesByType('resource').some(r=>r.name.endsWith('/api/state'))""",
                               timeout=30000)
        ready = round((perf_counter() - start) * 1000)
        assert page.evaluate("document.documentElement.dataset.theme") == scheme
        ratio, elapsed = exercise(page, tag, traffic, width in (375, 1440) and channel == "chrome")
        assert not attempted and not errors and not page.evaluate("window.geoAttempts"), (attempted, errors)
        print("PASS", tag, ready, elapsed, ratio, flush=True)
        return dict(case=tag, map_and_state_ms=ready, submit_to_summary_ms=elapsed,
                    sampled_min_contrast=ratio, external_requests=len(attempted))
    except Exception:
        screenshot(page, OUT, "FAIL-" + tag)
        print("FAIL", tag, attempted, errors, traffic, flush=True)
        raise
    finally:
        ctx.close()


@contextmanager
def places_demo():
    """Two public fixture anchors, a real directed test graph and fictional stop pair."""
    from test_v12_point_qa import service_fixture
    from transitsense import multimodal, places

    # Use the normal file validator instead of the legacy fixture's direct stub.
    loader = multimodal._load_interchanges
    with service_fixture() as (svc, fixture, calls, _):
        def lookup(query, limit):
            anchors = [("West Hall", fixture.origin), ("East Court", fixture.destination)]
            return [dict(point, name=name, kind="landmark", coordinate_basis="representative_point",
                         source="Synthetic demo") for name, point in anchors
                    if query.casefold() in name.casefold()][:limit]

        with (patch.object(multimodal, "INTERCHANGE_FILE", ROOT / "interchanges.example.json"),
              patch.object(multimodal, "_load_interchanges", loader),
              patch.object(places, "search_places", lookup),
              patch.dict(os.environ, {"GEMINI_MODEL": "", "GEMINI_API_KEY": ""})):
            yield svc, calls


def compare_places(browser, channel):
    from verify_browser import start_page, wait_action, route_visible
    with places_demo() as (svc, calls), server_context(svc) as origin:
        ctx, page, _, external, errors = start_page(browser, origin, (1440, 900))
        try:
            for side, name in (("origin", "West Hall"), ("destination", "East Court")):
                field = page.locator("#" + side + "-query")
                field.fill(name)
                field.press("Enter")
                page.locator(".place-choice").filter(has_text=name).first.click()
            result = wait_action(page, "#check-button", "recommend")
            assert [j["mode"] for j in result["journeys"]] == ["bus", "bus", "mixed"]
            assert result["recommended_index"] == 0
            assert page.locator("#journey-choice option").count() == 3
            page.locator("#view-evidence").click()
            assert page.locator(".option-comparison li").count() == 3
            route_visible(page, channel + " expanded alternatives")
            assert "08:27" in page.locator("#journey-summary").inner_text()
            page.locator(".option-comparison").evaluate("e=>e.scrollIntoView({block:'center'})")
            screenshot(page, OUT, "alternatives-" + channel)
            page.locator("#journey-choice").select_option("2")
            assert "Bus + Metro" in page.locator("#journey-title").inner_text()
            assert "Alternative" in page.locator("#journey-caption").inner_text()
            assert not any((external, errors, calls, svc.memory_db.exists()))
            print("PASS", channel, "two named places and three supported alternatives", flush=True)
        finally:
            ctx.close()


def cancel_lookup(page, service, size, endpoint):
    """Abort a real in-flight loopback request, then allow a normal retry."""
    from threading import Event
    received, release = Event(), Event()
    dispatch = service.dispatch

    def hold(action, payload):
        if action == endpoint:
            received.set()
            if not release.wait(15):
                raise AssertionError("Cancel did not return control to the page")
        return dispatch(action, payload)

    with patch.object(service, "dispatch", hold):
        try:
            with page.expect_request("**/api/" + endpoint) as pending:
                if endpoint == "nearby":
                    page.locator("#stop-board-panel > summary").click()
                    page.locator("#stop-board-pin").click()
                    page.locator("#map").press("Enter")
                else:
                    page.locator("#check-button").click()
            assert pending.value.headers.get("x-transitsense-cancel-on-close") == "1"
            assert received.wait(5)
            target(page, "#cancel-search", str(size))
            if size[0] == 375:
                page.locator("#cancel-search").tap()
            else:
                page.locator("#cancel-search").focus()
                page.keyboard.press("Escape")
            page.wait_for_function("""() => document.getElementById('cancel-search').hidden &&
                !document.getElementById('check-button').disabled &&
                document.getElementById('global-status').textContent === 'Search cancelled.' """)
            retry = "#stop-board-pin" if endpoint == "nearby" else "#check-button"
            assert page.locator(retry).evaluate("e=>e===document.activeElement")
            if endpoint == "nearby":
                assert "Search cancelled" in page.locator("#stop-board-results").inner_text()
                assert not page.locator("#stop-board-results .stop-choice").count()
                page.locator("#stop-board-panel > summary").click()
            assert page.locator("#journey-sheet").is_hidden()
            assert page.locator("#global-error").is_hidden()
        finally:
            release.set()


def check_pin_journeys(browser, channel, size):
    """Exercise Automatic with real map clicks, fictional bus shapes and no metro."""
    from contextlib import closing
    import sqlite3
    from test_v11_walk_multimodal import point
    from test_v70_point_api import fixture
    from verify_browser import select_pin, start_page, wait_action

    with fixture() as (svc, calls), server_context(svc) as origin:
        # The fixture is temporary. Real schedule files stay read-only.
        with closing(sqlite3.connect(svc.index_dir / "bus.sqlite3")) as db, db:
            db.execute("UPDATE stop_times SET timepoint=0 WHERE sequence=1")
        ctx, page, traffic, external, errors = start_page(browser, origin, size, has_touch=size[0] <= 375)
        try:
            select_pin(page, "origin", point(0, 0))
            select_pin(page, "destination", point(42, 0))
            cancel_lookup(page, svc, size, "nearby")
            cancel_lookup(page, svc, size, "recommend")
            if size[0] == 375:
                # Reproduce a tab being hidden after submission. Keep the
                # genuine local response and all request scope checks intact.
                def background_tab(route):
                    page.evaluate("""() => {
                        Object.defineProperty(document, 'hidden', {value:true, configurable:true});
                        document.dispatchEvent(new Event('visibilitychange'));
                    }""")
                    route.continue_()

                page.route(origin + "/api/recommend", background_tab, times=1)
            r = wait_action(page, "#check-button", "recommend")
            assert r["recommended_index"] == 0, r
            trip = r["journeys"][0]
            assert [w["kind"] for w in trip["walks"]] == ["access", "egress"]
            assert trip["legs"][0]["geometry"]["type"] == "gtfs_shape"
            page.locator('#map[data-walk-legs="2"][data-route-shape-legs="1"]').wait_for()
            if size[0] == 375:
                assert page.evaluate("document.hidden")
                page.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
            summary = page.locator("#journey-summary").text_content()
            assert summary.count("Walk ·") == 2 and "km" in summary and "min total" in summary, summary
            assert "Approx." in summary and "approximate timetable" in page.locator("#schedule-output").text_content()
            no_overflow(page, channel + " two pin journey")
            page.locator("#toggle-search").click()
            page.locator("#destination-query").fill("B0")
            wait_action(page, "#search-destination", "point-catalog")
            page.locator("#search-results button").filter(has_text="Indexed bus stop B0").first.click()
            for reverse in (False, True):
                if reverse:
                    page.locator("#toggle-search").click()
                    page.locator("#swap-stops").click()
                r = wait_action(page, "#check-button", "recommend")
                assert r["journeys"][0]["mode"] == "walk", r
                page.locator('#map[data-walk-legs="1"][data-route-shape-legs="0"]').wait_for()
                assert page.locator("#journey-title").inner_text() == "Walk only"
                assert "Board Bus" not in page.locator("#journey-summary").inner_text()
                no_overflow(page, channel + " direct walk")
            assert traffic.count(("POST", "/api/nearby")) == 1
            assert traffic.count(("POST", "/api/recommend")) == 4
            assert not any((external, errors, calls, svc.memory_db.exists())), (external, errors, calls)
            print("PASS", channel, size, "mapped access, scheduled bus shape, egress and two-way direct walk", flush=True)
        finally:
            ctx.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo-places", action="store_true", help="Serve the mapped walking and mixed fixture.")
    parser.add_argument("--demo", action="store_true", help="Serve the synthetic fixture until Ctrl+C; no Playwright needed.")
    parser.add_argument("--channel", action="append", choices=("chrome", "msedge"))
    parser.add_argument("--width", type=int, action="append", choices=SIZES)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(OUT)
    os.environ.update(TMP=str(OUT), TEMP=str(OUT), TMPDIR=str(OUT))
    if args.demo or args.demo_places:
        from threading import Event
        demo = places_demo() if args.demo_places else fixture_service(shape=True)
        with demo as (svc, _), server_context(svc) as origin:
            print(f"Open {origin} in a fresh private window. Leave online tiles off.")
            if args.demo_places:
                print("Synthetic: West Hall to East Court, 25 Dec 2026 at 08:00 IST. Compare three options.")
            else:
                print("Synthetic: Beta to Gamma, 25 Dec 2026 at 08:00 IST. Try an 08:15 deadline.")
            print("Fixture providers only. Ctrl+C stops the demo and removes its temporary data.", flush=True)
            try:
                stop = Event()
                while not stop.wait(0.5):
                    pass
            except KeyboardInterrupt:
                pass
        return

    from playwright.sync_api import sync_playwright
    results = []
    with sync_playwright() as pw, fixture_service(shape=True) as (svc, calls), server_context(svc) as origin:
        for channel in args.channel or ("chrome", "msedge"):
            browser = pw.chromium.launch(channel=channel, args=["--disable-webgl"])
            try:
                compare_places(browser, channel)
                for width in (375, 1440):
                    if not args.width or width in args.width:
                        check_pin_journeys(browser, channel, (width, SIZES[width]))
                for width in args.width or SIZES:
                    for scheme in ("light", "dark"):
                        results.append(run(browser, channel, origin, width, scheme))
            finally:
                browser.close()
        assert not any(calls[key] for key in ("source_calls", "live_calls", "model_calls"))
        assert not svc.memory_db.exists(), "Read-only journey search must not create commute memory"
    (OUT / "matrix.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
