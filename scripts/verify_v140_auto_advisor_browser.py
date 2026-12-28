"""Actual local Chromium: explicit saved automatic departure samples.

Fictional exact-stop schedule, directed graph and local geographic map.
No actual provider/model requests or memory mutation. Viewports simulated.
"""
from pathlib import Path
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from tempfile import TemporaryDirectory
from unittest.mock import patch
import argparse
import json

from ui_fixture import server_context
from evaluate_auto_decision import fixture, BASE, FIX_IDS
from verify_browser import start_page, wait_action, no_overflow, navbar_visible
from transitsense.console import ConsoleService

PROFILE="Morning commute (fixture)"
OTHER="Other commute (fixture)"
NO_DEADLINE="No deadline (fixture)"
OVERNIGHT="Overnight commute (fixture)"

@contextmanager
def service():
    with TemporaryDirectory() as folder:
        root=Path(folder)/"fixture";fixture(root)
        external=[]
        def deny(*a,**kw):
            external.append(True)
            raise AssertionError("External request not allowed")
        svc=ConsoleService(root,root/"memory.sqlite3",walk_dir=root/"walk",
                           clock=lambda:BASE-timedelta(minutes=5),model_factory=deny,live_factory=deny)
        common={"origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1]}
        revisions={}
        for name,depart,deadline in [(PROFILE,"14:00","18:00"),(OTHER,"14:00","14:40"),
                                     (NO_DEADLINE,"14:00",None),(OVERNIGHT,"23:50","01:00")]:
            payload={**common,"name":name,"depart_time":depart}
            if deadline:payload["arrive_by"]=deadline
            response=svc.dispatch("save-auto-commute",payload)
            assert response["status"]=="ok",response
            revisions[name]=response["profile"]["revision"]
        before=sha256(svc.memory_db.read_bytes()).hexdigest()
        with patch("transitsense.console.get_json",side_effect=deny):
            yield svc,revisions,external
        assert not external
        assert sha256(svc.memory_db.read_bytes()).hexdigest()==before


def ready(page):
    page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")

def compare(page):
    result=wait_action(page,"#auto-profile-advisor","auto-departure-advisor")
    ready(page)
    return result


def check(browser,out,size,scheme):
    stem=f"{size[0]}x{size[1]}-{scheme}"
    with service() as (svc,revisions,external),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        requests=[]
        page.on("request",lambda r:requests.append((r.url.rsplit("/",1)[-1],r.post_data_json)) if r.method=="POST" and "/api/" in r.url else None)
        region=page.locator("#auto-profile-advisor-output")
        button=page.locator("#auto-profile-advisor")
        panel=page.locator("#auto-profile-panel")
        select=page.locator("#auto-profile-select")
        date=page.locator("#auto-profile-depart")
        try:
            page.locator("#saved-tab").click()
            panel.locator(":scope > summary").click()
            assert not button.is_visible()
            wait_action(page,"#auto-profile-refresh","list-auto-commutes");ready(page)
            select.select_option(NO_DEADLINE)
            assert not button.is_visible()
            select.select_option(PROFILE)
            assert button.is_enabled() and date.input_value()=="2026-12-25T14:00"
            assert not any(a=="auto-departure-advisor" for a,_ in requests)
            button.scroll_into_view_if_needed()
            assert button.bounding_box()["height"]>=44
            assert button.evaluate("e=>{const r=e.getBoundingClientRect(),h=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return h===e||e.contains(h)}")
            no_overflow(page,stem);navbar_visible(page,stem)
            page.screenshot(path=str(out/(stem+"-button.png")),animations="disabled")
            r=compare(page)
            assert r["status"]=="ok" and r["latest_sampled_fit_index"]==0,r
            assert requests[-1]==("auto-departure-advisor",{"name":PROFILE,"revision":revisions[PROFILE],"depart_at":"2026-12-25T14:00+05:30"})
            assert [s["status"] for s in r["slots"]]==["fits_schedule","no_supported_option","no_supported_option"]
            assert region.locator(".advisor-slot").count()==3
            assert "Latest sampled schedule fit" in region.inner_text()
            assert "3 h 20 min scheduled margin before deadline" in region.inner_text()
            assert "Allow a nonzero buffer" in region.inner_text()
            assert "Fixed arrival deadline" in region.inner_text()
            assert region.locator("button").count()==0 and date.input_value()=="2026-12-25T14:00"
            region.locator(".advisor-slot").first.scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+"-samples.png")),animations="disabled")
            # A zero-margin sample is not promoted to a safe departure.
            select.select_option(OTHER);r=compare(page)
            assert r["slots"][0]["buffer_seconds"]==0
            assert "0 min margin · no buffer" in region.inner_text()
            # Crossing midnight is comparison-only: no time apply or write.
            select.select_option(OVERNIGHT);r=compare(page)
            assert r["arrive_by"].startswith("2026-12-26T01:00")
            assert "26 Dec" in region.inner_text() and region.locator("button").count()==0
            assert date.input_value()=="2026-12-25T23:50"
            # Inject only returned projection to exercise separate partial and
            # unknown rendering; the actual route proof remains backend tested.
            select.select_option(PROFILE)
            partial=json.loads(json.dumps(r))
            partial.update({"revision":revisions[PROFILE],"depart_at":"2026-12-25T14:00:00+05:30","arrive_by":"2026-12-25T18:00:00+05:30",
                            "coverage_partial":True,"latest_sampled_fit_index":None,
                            "slots":[{"offset_minutes":i*15,"depart_at":f"2026-12-25T14:{i*15:02d}:00+05:30","status":status,"search_partial":True}
                                     for i,status in enumerate(["partial_no_option","unknown","not_checked_budget"])]})
            pattern="**/api/auto-departure-advisor"
            def inject(route):route.fulfill(status=200,content_type="application/json",body=json.dumps(partial))
            page.route(pattern,inject)
            try:
                compare(page)
                assert "Partial search · no option found" in region.inner_text()
                assert "Unknown" in region.inner_text() and "Not checked · search budget" in region.inner_text()
                assert "Latest sampled schedule fit" not in region.inner_text()
                region.locator(".advisor-slot").first.scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+"-partial.png")),animations="disabled")
                partial["revision"]="wrong"
                compare(page)
                assert region.locator(".advisor-slot").count()==0 and "Comparison unavailable" in region.inner_text()
            finally:page.unroute(pattern,inject)
            # Stale requests must not repopulate after profile/date/page changes.
            for invalidation in ("profile","date","page"):
                select.select_option(PROFILE);date.fill("2026-12-25T14:00")
                held=[]
                def pause(route):held.append(route)
                page.route(pattern,pause)
                try:
                    button.click()
                    for _ in range(60):
                        if held:break
                        page.wait_for_timeout(50)
                    assert len(held)==1
                    if invalidation=="page":
                        page.locator("#live-tab").click()
                        page.locator("#saved-tab").click()
                    else:
                        field="auto-profile-select" if invalidation=="profile" else "auto-profile-depart"
                        value=OTHER if invalidation=="profile" else "2026-12-25T14:01"
                        page.evaluate("""([id,value])=>{const e=document.getElementById(id);e.value=value;e.dispatchEvent(new Event('change',{bubbles:true}));}""",[field,value])
                    with page.expect_response(lambda q:q.url.endswith("/api/auto-departure-advisor"),timeout=35000):
                        held[0].continue_()
                    ready(page);assert region.inner_text()=="" and region.locator(".advisor-slot").count()==0
                finally:page.unroute(pattern,pause)
            assert not external and not attempted and not errors,(external,attempted,errors)
            assert {a for a,_ in requests}=={"list-auto-commutes","auto-departure-advisor"},requests
            no_overflow(page,stem);navbar_visible(page,stem)
            return {"viewport":stem,"comparison_requests":sum(a=="auto-departure-advisor" for a,_ in requests),
                    "stale_responses_discarded":3,"external_requests":0,"memory_unchanged":True}
        except BaseException:
            page.screenshot(path=str(out/(stem+"-failure.png")));raise
        finally:ctx.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True);p.add_argument("--executable")
    p.add_argument("--channel",default="msedge");p.add_argument("--viewport",action="append",default=[])
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    cases=[((320,568),"light"),((375,812),"dark"),((1440,900),"light")]
    if a.viewport:cases=[(tuple(map(int,x.split(":")[0].split("x"))),x.partition(":")[2] or "light") for x in a.viewport]
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        opts={"headless":True,"args":["--disable-webgl"]}
        opts.update({"executable_path":a.executable} if a.executable else {"channel":a.channel})
        browser=pw.chromium.launch(**opts)
        try:rows=[check(browser,a.output,size,scheme) for size,scheme in cases]
        finally:browser.close()
    (a.output/"report.json").write_text(json.dumps({"label":"Fictional schedule controls; simulated viewports","viewports":rows},indent=2)+"\n")

if __name__=="__main__":main()
