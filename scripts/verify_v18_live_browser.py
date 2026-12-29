"""Actual Chromium route-only map with changing fictional provider snapshots."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page,wait_action,no_overflow,navbar_visible,map_credit_visible
from verify_v11_browser import select_coordinate
from test_v16_transfer_qa import transfer_fixture,verify_journey
from test_v18_integration import provider_snapshot,observation
from test_v12_point_qa import NOW

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with transfer_fixture() as (svc,f,calls,up),server_context(svc) as url:
        provider_snapshot(up)
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            assert page.locator('#live-opt-in').is_disabled() and not calls
            select_journey_type(page, 'multimodal')
            select_coordinate(page,'origin',f.origin);select_coordinate(page,'destination',f.destination)
            if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is not None:page.locator('.location-options:not(#stop-board-panel) summary').click()
            page.locator('#trip-options summary').click()
            page.locator('#point-network').select_option('bus_only')
            page.locator('#bus-transfer-opt-in').check()
            page.locator('#depart-at').fill('2026-12-25T08:00');page.locator('#arrive-by').fill('09:15')
            page.locator('#trip-options summary').click()
            route=wait_action(page,'#check-button','multimodal');verify_journey(route['journeys'][0])
            assert not calls and not svc.memory_db.exists()
            page.clock.install(time=NOW)
            r=wait_action(page,'#live-opt-in','map-snapshot')
            assert r['status']=='fresh_observations' and r['static_version_match'] is True
            assert set(x['route_id'] for x in r['observations'])=={'route1','route2'}
            assert set([v for a,v in posted if a=='map-snapshot'][-1]['route_ids'])=={'route1','route2'}
            page.wait_for_function("()=>document.querySelector('#map').dataset.liveMarkers==='2'")
            assert '2 route observations' in page.locator('#live-info-title').inner_text()
            assert page.locator('#live-info').get_attribute('data-live')=='fresh'
            assert 'not service or arrival confirmation' in page.locator('#live-info-body').inner_text()
            assert '1 of 4 fresh observations had no indexed route association' in page.locator('#live-info-body').inner_text()
            assert page.locator('.ts-map-marker:not([data-association=selected_route])').count()==0
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-selected-route-observations.png')))
            # Public route label, not opaque provider identifiers.
            page.locator('#live-info-toggle').click()
            page.screenshot(path=str(out/(stem+'-coverage-details.png')))
            details=page.locator('#marker-list-details')
            if details.get_attribute('open') is None:details.locator('summary').click()
            assert page.locator('#marker-list .marker-choice').count()==2
            choice=page.locator('#marker-list .marker-choice').first
            choice.click()
            text=page.locator('#marker-info').inner_text()
            assert any(x in text for x in ('Route 101','Route 202')) and 'Not a confirmed arrival' in text,text
            assert 'PRIVATE-' not in text and 'route1' not in text and 'route2' not in text
            page.screenshot(path=str(out/(stem+'-public-route-marker.png')))
            page.locator('#marker-info button[aria-label="Close bus observation"]').click()
            # Deliberate evidence refresh checks route observation ≠ dated trip.
            page.locator('#toggle-search').click()
            live=wait_action(page,'#check-button','multimodal')
            assert live['status']=='ok' and live['decision']['recommended_index'] is not None
            assert all(x['evidence']['status'] not in ('provider_matched_trip','leg_prediction_available','board_prediction_available') for x in live['candidate_evidence'])
            page.locator('#view-evidence').click()
            panel=page.locator('#live-output')
            panel.scroll_into_view_if_needed()
            evidence_text=panel.inner_text()
            assert 'PRIVATE-' not in evidence_text and 'route1' not in evidence_text and 'route2' not in evidence_text,evidence_text
            page.screenshot(path=str(out/(stem+'-dated-trip-evidence.png')))
            page.locator('#view-evidence').click()
            # Every timer refresh must clear prior markers and reflect only
            # current fixture data. Clear synthetic source cache to simulate a
            # new upstream generation, not to add real requests.
            # The selected observation can expire before the next 30s poll.
            provider_snapshot(up,rows=[observation('expiring','route1',age=80)])
            svc._source_cache.clear()
            with page.expect_response(lambda r:r.url.endswith('/api/map-snapshot')):
                page.clock.fast_forward(31000)
            page.wait_for_function("()=>document.querySelector('#map').dataset.liveMarkers==='1'")
            before=len(calls)
            page.clock.fast_forward(11000)
            assert page.locator('#map').get_attribute('data-live-markers')=='0'
            assert 'expired' in page.locator('#live-info-title').inner_text()
            assert not page.locator('#marker-list .marker-choice').count() and len(calls)==before
            page.screenshot(path=str(out/(stem+'-expired.png')))
            for status in ('empty','mismatch','stale'):
                if status=='empty':
                    provider_snapshot(up,rows=[observation('unrelated','other',lat=17.401,lon=78.521)])
                    title='No route matches'
                elif status=='mismatch':
                    provider_snapshot(up,version='wrong-version');title='Route matching unavailable'
                else:
                    provider_snapshot(up,status_age=120);title='Live source unavailable'
                svc._source_cache.clear()
                with page.expect_response(lambda r:r.url.endswith('/api/map-snapshot'),timeout=15000):
                    page.clock.fast_forward(31000)
                page.wait_for_function("(title)=>document.querySelector('#live-info-title').textContent.includes(title)",arg=title)
                assert page.locator('#map').get_attribute('data-live-markers')=='0'
                assert page.locator('#live-info').get_attribute('data-live')=='unavailable'
                assert 'unknown' in page.locator('#live-info-body').inner_text().lower()
                assert page.locator('#marker-info').is_hidden()
                page.screenshot(path=str(out/(stem+'-'+status+'.png')))
                if page.locator('#live-info-toggle').get_attribute('aria-expanded')!='true':page.locator('#live-info-toggle').click()
                page.screenshot(path=str(out/(stem+'-'+status+'-details.png')))
                if page.locator('#live-info-toggle').get_attribute('aria-expanded')=='true':page.locator('#live-info-toggle').click()
            assert page.locator('#live-state').inner_text()=='Off'
            assert not attempted and not errors,(attempted,errors)
            assert not svc.memory_db.exists()
            print('PASS',stem,'selected-route public markers, dated trip distinct, empty/version/stale clear, no citywide dots or external/model/memory',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel',default='msedge');p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[])
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    opts={'headless':True,'args':['--disable-webgl']};opts.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    sizes=[tuple(map(int,s.split('x'))) for s in args.viewport] or [(375,812),(320,568),(1440,900)]
    with sync_playwright() as pw:
        b=pw.chromium.launch(**opts)
        try:
            for size in sizes:run(b,args.output,size)
        finally:b.close()
if __name__=='__main__':main()
