"""Actual local Chromium/Edge live-source panel regression with synthetic data.

No real provider, model, memory or external network calls. Uses controlled
fixture indexes and a localhost HTTP service, with the bundled map geography.
Checks expanded details and map attribution remain simultaneously accessible.
Optional browser gate; not a physical-device or comprehensive WCAG audit.
"""
from pathlib import Path
import sys
import json
import argparse

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts'),str(ROOT/'tests')]
from ui_fixture import server_context
from verify_browser import start_page,select_journey_type,wait_action,no_overflow,navbar_visible,map_credit_visible
from verify_v11_browser import select_coordinate
from test_v16_transfer_qa import transfer_fixture,verify_journey
from test_v18_integration import provider_snapshot,observation
from test_v12_point_qa import NOW
from transitsense import map_snapshot
def check(browser,size,scheme,out):
    stem=f'{size[0]}x{size[1]}-{scheme}'
    with transfer_fixture() as (svc,f,calls,up),server_context(svc) as url:
        rows=[observation('reported','route1',lat=17.4,lon=78.501),
              observation('trip-lookup',None,trip='SECOND',lat=17.4,lon=78.52)]
        rows += [observation(f'unknown-{i}',None,lat=17.40+i*.001,lon=78.53+i*.001) for i in range(4)]
        provider_snapshot(up,rows=rows)
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        try:
            select_journey_type(page, 'multimodal')
            select_coordinate(page,'origin',f.origin);select_coordinate(page,'destination',f.destination)
            if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is not None:
                page.locator('.location-options:not(#stop-board-panel) summary').click()
            page.locator('#trip-options summary').click()
            page.locator('#point-network').select_option('bus_only')
            page.locator('#bus-transfer-opt-in').check()
            page.locator('#depart-at').fill('2026-12-25T08:00')
            page.locator('#arrive-by').fill('09:15')
            page.locator('#trip-options summary').click()
            route=wait_action(page,'#check-button','multimodal')
            verify_journey(route['journeys'][0])
            assert not calls
            page.clock.install(time=NOW)
            r=wait_action(page,'#live-opt-in','map-snapshot')
            expected={'reported_route':1,'indexed_trip_route':1,'unknown':4}
            assert r['route_identity_counts']==expected,r['route_identity_counts']
            assert r['source_health']['provider']['state']=='accepted'
            assert r['source_health']['positions']['state']=='accepted'
            page.wait_for_function("()=>document.querySelector('#map').dataset.liveMarkers==='2'")
            page.locator('#live-info-toggle').click()
            body=page.locator('#live-info-body');text=body.inner_text()
            assert 'Feed timestamp fresh' in text
            assert '2 of 6 fresh area observations linked to the schedule' in text
            assert 'Identity basis' not in text
            assert '4 of 6 fresh observations had no indexed route association' in text and 'not service or arrival confirmation' in text
            assert 'PRIVATE-' not in text and 'SECOND' not in text
            assert body.is_visible()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-fresh-coverage.png')),animations='disabled')
            # Expanded diagnostic content must be scrollable without obscuring
            # the fixed attribution, including short mobile views. Keep the
            # disclosure accessible after scrolling it to the bottom.
            panel=page.locator('#live-info')
            page.locator('#marker-list-details summary').click()
            context=page.locator('#live-source-context');assert context.is_visible()
            detail=context.inner_text()
            assert 'Provider status fresh' in detail and '1 reported route ID, 1 exact indexed-trip lookup' in detail
            assert 'PRIVATE-' not in detail and 'SECOND' not in detail
            panel.evaluate("e=>{e.scrollTop=e.scrollHeight}")
            assert page.locator('#live-info-toggle').is_visible()
            map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-coverage-scrolled.png')),animations='disabled')
            page.locator('#marker-list-details summary').click()
            panel.evaluate("e=>{e.scrollTop=0}")
            # Fresh source but zero identified routes. No source/model calls except
            # fixed patched status + positions. No live-service conclusion.
            provider_snapshot(up,rows=[observation(f'unidentified-{i}',None,lat=17.4+i*.001,lon=78.54+i*.001) for i in range(5)])
            svc._source_cache.clear()
            with page.expect_response(lambda r:r.url.endswith('/api/map-snapshot'),timeout=15000) as reply:
                page.clock.fast_forward(31000)
            sparse=reply.value.json();assert sparse['route_identity_counts']=={'reported_route':0,'indexed_trip_route':0,'unknown':5},sparse
            page.wait_for_function("()=>document.querySelector('#map').dataset.liveMarkers==='0'&&document.querySelector('#live-info-title').textContent.includes('No route matches')")
            if page.locator('#live-info-toggle').get_attribute('aria-expanded')!='true':page.locator('#live-info-toggle').click()
            text=body.inner_text()
            assert 'Feed timestamp fresh' in text and '5 of 5 fresh observations had no indexed route association' in text
            assert 'does not mean buses are not running' in text and '2 of 6' not in text
            assert page.locator('#marker-info').is_hidden()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-fresh-sparse.png')),animations='disabled')
            # Unavailable provider must clear coverage and show failure state.
            provider_snapshot(up,status_age=120)
            svc._source_cache.clear()
            with page.expect_response(lambda r:r.url.endswith('/api/map-snapshot'),timeout=15000):
                page.clock.fast_forward(31000)
            page.wait_for_function("()=>document.querySelector('#live-state').textContent==='Off'&&document.querySelector('#live-info-title').textContent.includes('unavailable')")
            page.locator('#live-info-toggle').click()
            text=body.inner_text()
            assert 'Provider status stale' in text and 'current service is unknown' in text
            assert '5 of 5' not in text and 'linked to the schedule' not in text
            assert 'Identity basis' not in page.locator('#live-source-context').inner_text()
            assert page.locator('#map').get_attribute('data-live-markers')=='0'
            no_overflow(page,stem)
            page.screenshot(path=str(out/(stem+'-stale-cleared.png')),animations='disabled')
            assert not attempted and not errors,(attempted,errors)
            assert not svc.memory_db.exists()
            assert len(calls)==5 and set(calls)==set(map_snapshot.SOURCES),calls
            result={'viewport':stem,'source':'controlled fixture, no real provider', 'fresh_route_identity':expected,'sparse_route_identity':sparse['route_identity_counts'],'provider_calls_to_fixture':len(calls),'external_attempts':len(attempted),'page_errors':len(errors),'memory_file_created':svc.memory_db.exists(),'snapshots':['fresh-coverage','coverage-scrolled','fresh-sparse','stale-cleared']}
            print('PASS',stem,'actual renderer+source diagnostic coverage (fresh/unknown, stale clearing), no external/model/memory',flush=True)
            return result
        except BaseException:
            page.screenshot(path=str(out/(stem+'-failure.png')))
            raise
        finally:ctx.close()
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--viewport',action='append',default=[],help='WIDTHxHEIGHT with optional :light or :dark')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    sizes=[]
    for entry in args.viewport:
        dim,_,scheme=entry.partition(':')
        size=tuple(map(int,dim.split('x')))
        if len(size)!=2 or min(size)<240 or scheme not in ('','light','dark'):
            parser.error('Invalid viewport or color scheme')
        sizes.append((size,scheme or 'light'))
    sizes=sizes or [((320,568),'light'),((375,812),'dark'),((1440,900),'light'),((812,375),'dark')]
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        options={'headless':True,'args':['--disable-webgl']}
        options.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
        browser=pw.chromium.launch(**options)
        try:
            results=[check(browser,size,scheme,args.output) for size,scheme in sizes]
        finally:browser.close()
    report={'label':'SIMULATED Chromium viewports and synthetic live payloads; local bundled street map', 'viewports':results}
    (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
if __name__=='__main__':main()
