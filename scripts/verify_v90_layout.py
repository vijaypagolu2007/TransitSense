"""V9 actual Chromium layout gate. Simulated dimensions/text and safe-area insets.

Local fixture data only; no external provider/model calls or memory writes.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path

from ui_fixture import fixture_service, server_context
from verify_browser import start_page, select_journey_type, choose_stop, wait_action, map_credit_visible, no_overflow, theme

SIZES=((320,568),(375,812),(812,375),(1440,900))


def hit(page, selector, tag, scroll=False):
    el=page.locator(selector)
    assert el.is_visible(),(tag,selector,"not visible")
    if scroll:el.scroll_into_view_if_needed()
    result=el.evaluate("""e=>{const r=e.getBoundingClientRect();const h=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return {hit:!!h&&(h===e||e.contains(h)),w:r.width,h:r.height,x:r.x,y:r.y,target:h?.id||h?.className?.baseVal||h?.className}}""")
    assert result['hit'],(tag,selector,result)
    return result


def overlap(page,a,b):
    a=page.locator(a).bounding_box();b=page.locator(b).bounding_box()
    return bool(a and b and max(a["x"],b["x"])<min(a["x"]+a["width"],b["x"]+b["width"]) and
                max(a["y"],b["y"])<min(a["y"]+a["height"],b["y"]+b["height"]))


def safe_areas(page, size):
    # CSSOM models platform-provided env() values without changing production
    # CSP and without claiming physical iOS device/safe-area verification.
    top,bottom,left,right=(24,34,0,0) if size[0] < 541 else ((0,21,44,44) if size[1]<431 else (0,0,0,0))
    page.evaluate("""v=>{const s=[...document.styleSheets].find(x=>x.href&&x.href.endsWith('/style.css'));
      s.insertRule(':root{--safe-area-top:'+v[0]+'px!important;--safe-area-bottom:'+v[1]+'px!important;--safe-area-left:'+v[2]+'px!important;--safe-area-right:'+v[3]+'px!important}',s.cssRules.length);}""",[top,bottom,left,right])
    return top,bottom,left,right


def nav_gate(page,size,insets,tag):
    no_overflow(page,tag)
    nav=page.locator('.bottom-nav').bounding_box()
    assert nav and nav['y']+nav['height']<=size[1]+.1,(tag,nav)
    assert page.locator('.bottom-nav button').count()==3
    for selector in ('#live-tab','#saved-tab','#agent-tab'):
        r=hit(page,selector,tag)
        assert r['h']>=44 and r['w']>=44,(tag,selector,r)
        assert r['y']+r['h']<=size[1]-insets[1]+.1,(tag,'safe bottom',r,insets)
        assert r['x']>=insets[2] and r['x']+r['w']<=size[0]-insets[3]+.1,(tag,'safe inline',r,insets)


def run(browser,out,size):
    tag=f"{size[0]}x{size[1]}"
    with fixture_service("indexed",shape=True,extra_marker=True) as (svc,counters),server_context(svc) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,size)
        try:
            insets=safe_areas(page,size)
            nav_gate(page,size,insets,tag+' search')
            hit(page,'#live-opt-in',tag+' search live control')
            hit(page,'#settings-live',tag+' search settings')
            c=hit(page,'#check-button',tag+' search')
            assert c['h']>=44,(tag,c)
            map_credit_visible(page,tag)
            page.screenshot(path=str(out/(tag+'-safe-search.png')))
            select_journey_type(page,'bus')
            choose_stop(page,'origin','Beta')
            choose_stop(page,'destination','Gamma')
            hit(page,'#check-button',tag+' selected')
            # The form-owned footer action is outside the scrolling form but
            # must still submit the actual planner.
            result=wait_action(page,'#check-button','plan')
            assert result['status']=='ok'
            page.locator('#journey-sheet').wait_for(state='visible')
            hit(page,'#view-evidence',tag+' collapsed')
            assert 'Estimated arrival' in page.locator('#journey-summary').inner_text()
            assert not page.locator('#journey-summary .summary-technical').first.is_visible()
            page.screenshot(path=str(out/(tag+'-journey.png')))
            page.locator('#view-evidence').click()
            assert page.locator('#sheet-detail').is_visible()
            page.locator('#live-opt-in').click()
            page.wait_for_function("()=>document.querySelector('#live-info-title').textContent.includes('route observations')")
            hit(page,'#live-info-toggle',tag+' live collapsed')
            assert not overlap(page,'#journey-sheet','#live-info'),(tag,'sheet overlap before live expand')
            page.locator('#live-info-toggle').click()
            assert page.locator('#live-info-content').is_visible()
            if size[0]<=840:assert page.locator('#journey-sheet').is_hidden()
            else:assert not overlap(page,'#journey-sheet','#live-info')
            page.screenshot(path=str(out/(tag+'-live-sheet.png')))
            page.keyboard.press('Escape')
            assert page.locator('#live-info-content').is_hidden()
            assert page.locator('#journey-sheet').is_visible()
            assert page.locator('#sheet-detail').is_visible(),(tag,'prior journey expansion lost')
            assert page.evaluate("()=>document.activeElement.id")== 'live-info-toggle'
            # Marker inspection closes/restores the same prior journey state.
            page.locator('#live-info-toggle').click()
            page.locator('#marker-list-details summary').click()
            page.locator('#marker-list .marker-choice').first.click()
            assert page.locator('#marker-info').is_visible()
            if size[0]<=840:assert page.locator('#journey-sheet').is_hidden()
            page.locator('#marker-info button[aria-label="Close bus observation"]').click()
            assert page.locator('#journey-sheet').is_visible()
            assert page.locator('#sheet-detail').is_visible()
            page.locator('#live-opt-in').click()
            if page.locator('#sheet-detail').is_visible():
                page.locator('#expand-sheet').click()
            # Toast may be visible but never intercept a navigation/action hit.
            page.evaluate("""()=>{const e=document.querySelector('#global-status');e.textContent='Status message';e.hidden=false;}""")
            assert page.locator('#global-status').evaluate('e=>getComputedStyle(e).pointerEvents')=='none'
            nav_gate(page,size,insets,tag+' toast')
            hit(page,'#view-evidence',tag+' after live')
            map_credit_visible(page,tag)
            page.evaluate("()=>{const e=document.querySelector('#global-status');e.hidden=true;e.textContent='';}")
            page.locator('#toggle-search').click()
            # Verify selected planner remains accessible at 200% text.
            page.evaluate("""()=>{const s=[...document.styleSheets].find(x=>x.href&&x.href.endsWith('/style.css'));s.insertRule(':root{font-size:30px!important}',s.cssRules.length);}""")
            nav_gate(page,size,insets,tag+' enlarged')
            hit(page,'#check-button',tag+' enlarged primary')
            for sel in ('#origin-query','#destination-query'):hit(page,sel,tag+' enlarged',scroll=True)
            hit(page,'#check-button',tag+' enlarged after scroll')
            page.screenshot(path=str(out/(tag+'-200-percent.png')))
            assert not attempted and not errors,(tag,attempted,errors)
            assert not counters['model_calls'] and not counters['live_calls'] and not svc.memory_db.exists()
            assert all(url.endswith(('status.json','vehicle_positions.json')) for url in counters['source_calls'])
            print('PASS',tag,flush=True)
            return {'viewport':list(size),'safe_area_simulated':list(insets),'external_browser_requests':len(attempted),
                    'model_calls':len(counters['model_calls']),'live_decision_calls':len(counters['live_calls']),
                    'fixture_source_calls':len(counters['source_calls'])}
        except Exception:
            page.screenshot(path=str(out/(tag+'-FAIL.png')))
            raise
        finally:ctx.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--executable',required=True)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--viewport',action='append',default=[])
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=args.executable,args=['--disable-webgl'])
        try:report=[run(browser,args.output,size) for size in ([tuple(map(int,v.split('x'))) for v in args.viewport] or SIZES)]
        finally:browser.close()
    (args.output/'layout-report.json').write_text(json.dumps({'label':'Actual Chromium, simulated viewports, text scaling and safe areas; not physical devices','results':report},indent=2)+'\n',encoding='utf-8')

if __name__=='__main__':main()
