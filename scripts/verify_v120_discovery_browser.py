"""Actual Chromium explicit spelling suggestions; fictional public names,
local map, simulated viewports, no external providers/model or memory."""
from pathlib import Path
import argparse
import json
from ui_fixture import server_context
from verify_browser import start_page,select_journey_type, wait_action, no_overflow, navbar_visible, map_credit_visible
from test_v120_discovery_api import discovery_fixture


def search(page, query, side="origin"):
    if page.locator("#search-body").is_hidden():page.locator("#toggle-search").click()
    page.locator("#"+side+"-query").fill(query)
    reply=wait_action(page,"#search-"+side,"point-catalog")
    page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
    return reply


def check(browser,out,size,scheme):
    stem=f'{size[0]}x{size[1]}-{scheme}'
    with discovery_fixture() as (svc,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        requests=[]
        page.on("request",lambda r:requests.append(r.post_data_json) if r.method=="POST" and r.url.endswith("/api/point-catalog") else None)
        root=page.locator("#search-results")
        check_button=root.get_by_role("button",name="Check possible spellings")
        try:
            select_journey_type(page, "auto_point_bus")
            reply=search(page,"Harbour Gardne")
            assert reply["candidates"]==[] and "suggestions" not in reply
            assert check_button.is_visible() and requests==[{"query":"Harbour Gardne","limit":8}],requests
            assert page.locator("#origin-query").input_value()=="Harbour Gardne"
            assert page.locator("#check-button").is_disabled()
            assert check_button.bounding_box()["height"]>=44
            assert page.evaluate("()=>document.activeElement.textContent")== "Check possible spellings"
            page.screenshot(path=str(out/(stem+"-literal-empty.png")),animations="disabled")
            with page.expect_response(lambda r:r.url.endswith("/api/point-catalog")) as info:
                page.keyboard.press("Enter")
            assert info.value.ok
            reply=info.value.json()
            page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
            assert requests[-1]=={"query":"Harbour Gardne","limit":8,"suggestions":True}
            assert root.get_by_role("heading",name="Possible spellings").is_visible()
            suggestion=root.locator("button.point-spelling-choice")
            assert suggestion.count()==1 and suggestion.bounding_box()["height"]>=44
            assert "Not confirmed matches" in root.inner_text()
            assert "OpenStreetMap" in suggestion.inner_text()
            assert page.locator("#origin-query").input_value()=="Harbour Gardne"
            assert page.locator("#check-button").is_disabled()
            assert page.evaluate("()=>document.activeElement.classList.contains('point-spelling-choice')")
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+"-suggestions.png")),animations="disabled")
            suggestion.click()
            assert page.locator("#origin-query").input_value()=="Harbour Garden" and root.is_hidden()
            assert page.locator("#selection-summary").inner_text().find("public place anchor")>=0
            assert page.evaluate("()=>app.origin.lat===17.44&&app.origin.lon===78.44")
            # Bus spelling remains exact original indexed point, not a geocode.
            search(page,"Meadwo Station","destination")
            reply=wait_action(page,".point-discovery-action","point-catalog")
            assert reply["suggestions"][0]["stop_id"]=="Stop-Valid"
            suggestion=root.locator("button.point-spelling-choice")
            suggestion.wait_for(state="visible")
            assert "Indexed bus stop" in suggestion.inner_text()
            suggestion.click()
            assert page.locator("#destination-query").input_value()=="Meadow Station"
            assert page.evaluate("()=>app.destination.lat===17.46&&app.destination.lon===78.46")
            # Unrelated query still requires explicit request, and no results.
            search(page,"zzzzzzzz")
            reply=wait_action(page,".point-discovery-action","point-catalog")
            assert reply["suggestions"]==[]
            page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
            assert "No possible spelling found" in root.inner_text()
            assert root.locator("button").count()==0
            assert page.evaluate("()=>app.origin===null")
            search(page,"12-3 Harbour Gardne")
            assert check_button.count()==0
            search(page,"Harbour Garden")
            assert root.locator("button.place-choice").count()==1 and check_button.count()==0
            assert not root.locator("button.point-spelling-choice").count()

            # Deliberately pause response, change scope while request is pending.
            for invalidate in ("page","query"):
                search(page,"Harbour Gardne")
                held=[];pattern="**/api/point-catalog"
                def pause(route):held.append(route)
                page.route(pattern,pause)
                try:
                    check_button.click()
                    for _ in range(40):
                        if held:break
                        page.wait_for_timeout(50)
                    assert len(held)==1
                    if invalidate=="page":
                        page.locator("#saved-tab").click()
                        page.locator("#live-tab").click()
                    else:
                        # Disabled while pending by design; dispatch a change
                        # to exercise the stale-generation guard independently.
                        page.evaluate("""()=>{const e=document.getElementById('origin-query');e.value='Changed point';e.dispatchEvent(new Event('input',{bubbles:true}));e.value='Harbour Gardne';e.dispatchEvent(new Event('input',{bubbles:true}));}""")
                    with page.expect_response(lambda r:r.url.endswith("/api/point-catalog")):
                        held[0].continue_()
                    page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
                    assert root.is_hidden() and page.evaluate("()=>app.origin===null")
                finally:page.unroute(pattern,pause)
            # Local transport failure may be retried explicitly, with no
            # automatic fallback result or hidden automatic retry.
            search(page,"Harbour Gardne")
            pattern="**/api/point-catalog"
            def reject(route):route.fulfill(status=503,content_type="application/json",body='{"error":"Controlled unavailable"}')
            page.route(pattern,reject)
            try:
                with page.expect_response(lambda r:r.url.endswith("/api/point-catalog")):
                    check_button.click()
                page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
                assert check_button.is_visible() and check_button.is_enabled() and page.evaluate("()=>app.origin===null")
            finally:page.unroute(pattern,reject)
            reply=wait_action(page,".point-discovery-action","point-catalog")
            assert len(reply["suggestions"])==1
            assert not calls and not attempted and not errors and not svc.memory_db.exists(),(calls,attempted,errors)
            assert sum(p.get("suggestions") is True for p in requests)==7,requests
            return {"viewport":stem,"local_catalog_requests":len(requests),
                    "explicit_spelling_requests":7,"stale_responses_discarded":2,"transport_retry_verified":True,
                    "external_requests":0,"memory_file_created":False}
        except BaseException:
            page.screenshot(path=str(out/(stem+"-failure.png")));raise
        finally:ctx.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--executable")
    p.add_argument("--channel",default="msedge")
    p.add_argument("--viewport",action="append",default=[])
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    cases=[((320,568),"light"),((375,812),"dark"),((1440,900),"light")]
    if a.viewport:
        cases=[(tuple(map(int,x.split(":")[0].split("x"))),x.partition(":")[2] or "light") for x in a.viewport]
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        opts={"headless":True,"args":["--disable-webgl"]}
        opts.update({"executable_path":a.executable} if a.executable else {"channel":a.channel})
        browser=pw.chromium.launch(**opts)
        try:rows=[check(browser,a.output,size,scheme) for size,scheme in cases]
        finally:browser.close()
    (a.output/"report.json").write_text(json.dumps({"label":"Controlled local name fixtures; simulated viewports","viewports":rows},indent=2)+"\n")

if __name__=="__main__":main()
