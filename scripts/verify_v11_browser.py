"""Actual Chromium QA for v1.1 point-to-point mixed-mode flow.
Uses fictional graph/schedules from independent fixtures; no provider/model calls.
"""
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
import argparse
from unittest.mock import patch
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page, wait_action, toolbar_visible, no_overflow, map_credit_visible
from test_v11_walk_multimodal import MixedTemporalQATests,NOW
from transitsense.console import ConsoleService

@contextmanager
def service_fixture():
    fixture=MixedTemporalQATests();fixture.setUp()
    def fail(*args,**kwargs):raise AssertionError('Network/model not authorized')
    service=ConsoleService(fixture.root,fixture.root/'memory.sqlite3',
        walk_dir=fixture.root/'walk',shape_dir=fixture.root/'missing-shapes',
        clock=lambda:NOW,model_factory=fail,live_factory=fail)
    try:
        with patch('transitsense.multimodal._load_interchanges', return_value=fixture.transfers), patch('transitsense.console.get_json',side_effect=fail):
            yield service,fixture.origin,fixture.destination
    finally:fixture.doCleanups()

def select_coordinate(page,side,p):
    if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is None:
        page.locator('.location-options:not(#stop-board-panel) summary').click()
    page.locator('#pin-lat').fill(str(p['lat']))
    page.locator('#pin-lon').fill(str(p['lon']))
    page.locator('#coords-'+side).click()
    page.wait_for_function("(side)=>document.querySelector('#'+side+'-query').value.includes('pin')",arg=side)

def run(browser,out,size):
    w,h=size;stem=f'{w}x{h}'
    with service_fixture() as (svc,origin,dest),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        try:
            select_journey_type(page, 'multimodal')
            assert page.locator('#search-kind').input_value()=='places'
            assert page.locator('#search-kind').is_disabled()
            select_coordinate(page,'origin',origin);select_coordinate(page,'destination',dest)
            if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is not None:page.locator('.location-options:not(#stop-board-panel) summary').click()
            assert not page.locator('#check-button').is_disabled()
            page.locator('#trip-options summary').click()
            page.locator('#depart-at').fill('2026-12-25T08:00')
            page.locator('#arrive-by').fill('09:15')
            page.locator('#trip-options summary').click()
            page.screenshot(path=str(out/(stem+'-selected-points.png')))
            result=wait_action(page,'#check-button','multimodal')
            assert result['status']=='ok',result
            j=next((j for j in result['journeys'] if len(j['legs'])==2),None)
            assert j is not None,result
            assert [l['mode'] for l in j['legs']]==['bus','metro']
            assert [x['kind'] for x in j['walks']]==['access','transfer','egress']
            assert j['transfer']['facility']=='Fixture interchange'
            assert j['walks'][1]['station_access_allowance_seconds']==480
            assert not result['live_requested'] and result['live_evidence']['status']=='not_evaluated'
            page.wait_for_function("()=>Number(document.querySelector('#map').dataset.walkLegs)===3")
            assert page.locator('.ts-map-route[data-travel-mode=walk]').count()==3
            assert page.locator('.ts-map-route[data-travel-mode=bus]').count()==0
            assert page.locator('.ts-map-route[data-travel-mode=metro]').count()==0
            assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
            assert int(page.locator('#map').get_attribute('data-route-points'))>=4
            # Every walking polyline follows only the returned graph's actual
            # path points, no extra snap or invented geometric connection.
            polylines=page.locator('.ts-map-route[data-travel-mode=walk]').all()
            assert sorted(len(p.get_attribute('points').split()) for p in polylines)==sorted(len(w['path']) for w in j['walks'])
            toolbar_visible(page,stem);no_overflow(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-mixed-route.png')))
            page.locator('#view-evidence').click()
            page.locator('.multimodal-option').first.wait_for(state='visible')
            text=page.locator('#schedule-output').inner_text().casefold()
            for value in ('access walk','transfer walk','egress walk','bus','metro','station entry/exit unverified','8 min','transfer buffer'):
                assert value in text,(value,text)
            assert 'access' in text and 'not verified' in text
            # v1.2 now offers explicit point saving; this unremembered
            # v1.1 route check must still make no persistence write.
            assert page.locator('#save-trip-shortcut').is_enabled()
            assert page.locator('#compare-mode').is_disabled() or page.locator('#compare-mode').is_hidden()
            page.screenshot(path=str(out/(stem+'-mixed-details.png')))
            page.locator('.multimodal-view-map').first.click()
            page.locator('#sheet-detail').wait_for(state='hidden')
            assert int(page.locator('#map').get_attribute('data-walk-legs'))==3
            assert not attempted and not errors,(attempted,errors)
            assert not svc.memory_db.exists()
            assert traffic.count(('POST','/api/multimodal'))==1 and all(path in ('/api/state','/api/multimodal') for _,path in traffic),traffic
            print('PASS',stem,'actual point pins, mixed walk/bus/metro map, 8-minute station allowance, no persistence or provider traffic',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')))
            raise
        finally:ctx.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,default=Path('browser-qa/v11'))
    parser.add_argument('--viewport',action='append',default=[])
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    opts={'headless':True,'args':['--disable-webgl']}
    opts.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    sizes=[tuple(map(int,s.split('x'))) for s in args.viewport] or [(375,812),(320,568),(1440,900)]
    with sync_playwright() as p:
        browser=p.chromium.launch(**opts)
        try:
            for size in sizes:run(browser,args.output,size)
        finally:browser.close()

if __name__=='__main__':main()
