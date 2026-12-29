"""Actual Chromium v1.0 shape and offline landmark workflow, private fixture.
No real model/provider calls, no persisted location or commute memory.
"""
from __future__ import annotations
import argparse
from pathlib import Path
from ui_fixture import fixture_service,server_context
from verify_browser import (start_page,select_journey_type,choose_stop,wait_action,route_visible,
                            no_overflow,toolbar_visible,map_credit_visible,
                            street_integrity,theme)

def run(browser,output,width,height,shaped):
    stem=f'{width}x{height}-'+('shape' if shaped else 'fallback')
    with fixture_service('indexed',shape=shaped) as (service,counters),server_context(service) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,(width,height))
        try:
            theme(page,'dark' if width<500 else 'light')
            select_journey_type(page, 'bus')
            choose_stop(page,'destination','Gamma')
            page.locator('#search-kind').select_option('places')
            assert page.locator('#origin-query').get_attribute('placeholder')=='Search named place'
            page.locator('#origin-query').fill('Hussain Sagar')
            r=wait_action(page,'#search-origin','places')
            assert r['status']=='ok' and r['candidates'],r
            match=page.locator('.place-choice').filter(has_text='Hussain Sagar').first
            match.wait_for(state='visible')
            page.screenshot(path=str(output/(stem+'-place-results.png')))
            with page.expect_response(lambda x:x.url.endswith('/api/nearby')) as response:
                match.click()
            near=response.value.json()
            assert near['status']=='ok',near
            assert any(x['stop_id']=='beta' for x in near['candidates']),near
            assert page.locator('#check-button').is_disabled(), 'named place cannot silently select a transit stop'
            assert 'walking route not verified' in page.locator('#search-results').inner_text().casefold()
            assert page.locator('#destination-query').input_value()=='Gamma'
            page.screenshot(path=str(output/(stem+'-nearest-stops.png')))
            page.locator('#search-results .stop-choice').filter(has_text='ID beta').first.click()
            assert page.locator('#origin-query').input_value()=='Beta'
            summary=page.locator('#selection-summary').inner_text().casefold()
            assert 'hussain sagar' in summary and 'walking not verified' in summary,summary
            page.locator('#trip-options summary').click()
            page.locator('#depart-at').fill('2026-12-25T08:00')
            page.locator('#arrive-by').fill('08:20')
            page.locator('#max-transfers').select_option('0')
            page.locator('#trip-options summary').click()
            result=wait_action(page,'#check-button','plan')
            assert result['status']=='ok',result
            leg=result['journeys'][0]['legs'][0];geo=leg['geometry']
            expected='gtfs_shape' if shaped else 'stop_sequence_schematic'
            assert geo['type']==expected,geo
            assert len(geo['points'])==2
            page.wait_for_function("()=>Number(document.querySelector('#map').dataset.routePoints)===2")
            maproot=page.locator('#map')
            assert int(maproot.get_attribute('data-route-shape-legs'))==int(shaped)
            assert int(maproot.get_attribute('data-route-schematic-legs'))==0
            if shaped:
                route=page.locator('.ts-map-route[data-geometry-type=gtfs_shape]').first
                path_points=route.get_attribute('points').strip().split()
                assert len(path_points)==len(geo['path']) and len(path_points)>len(geo['points']),(path_points,geo)
                assert route.evaluate('(e)=>getComputedStyle(e).strokeDasharray')=='none'
            else:
                assert page.locator('.ts-map-route').count()==0, 'Never draw inferred straight transit connectors'
                assert page.locator('.ts-map-endpoint').count()>=2
            assert int(maproot.get_attribute('data-route-points'))==len(geo['points'])
            assert 'live unverified' in page.locator('#journey-caption').inner_text().casefold()
            route_visible(page,stem);toolbar_visible(page,stem);map_credit_visible(page,stem);no_overflow(page,stem)
            page.screenshot(path=str(output/(stem+'-street.png')))
            # Explicit live fixture remains independent of shape source.
            snapshot=wait_action(page,'#live-opt-in','map-snapshot')
            assert snapshot['status']=='fresh_observations'
            page.wait_for_function("()=>Number(document.querySelector('#map').dataset.liveMarkers)>0")
            markers=int(maproot.get_attribute('data-live-markers'))
            assert int(maproot.get_attribute('data-route-shape-legs'))==int(shaped)
            street_integrity(page,output,stem,len(geo['points']),markers)
            assert int(maproot.get_attribute('data-route-shape-legs'))==int(shaped)
            assert not attempted and not errors,(attempted,errors)
            assert not counters['model_calls'] and not counters['live_calls']
            assert not service.memory_db.exists()
            assert all(path in {'/api/state','/api/search','/api/places','/api/nearby','/api/plan','/api/map-snapshot'} for _,path in traffic),traffic
            print('PASS',stem,'real Chromium, offline place choice, route shape/fallback, live fixtures, map settings',flush=True)
        except Exception:
            page.screenshot(path=str(output/(stem+'-failure.png')))
            raise
        finally:ctx.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,default=Path('browser-qa/v10'))
    parser.add_argument('--viewport',action='append',default=[])
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    config={'headless':True,'args':['--disable-webgl']}
    config.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    sizes=[tuple(map(int,s.split('x'))) for s in args.viewport] or [(375,812),(320,568),(1440,900)]
    with sync_playwright() as p:
        browser=p.chromium.launch(**config)
        try:
            for (w,h) in sizes:run(browser,args.output,w,h,True)
            run(browser,args.output,*sizes[0],False)
        finally:browser.close()

if __name__=='__main__':main()
