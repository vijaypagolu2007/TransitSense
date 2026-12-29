"""Actual pointer hit-test for visible live markers using fictional positions.
The live-info list is not used for selecting markers. No real provider calls.
"""
import argparse
from pathlib import Path
from ui_fixture import fixture_service,server_context
from verify_browser import start_page,select_journey_type,choose_stop,wait_action,route_visible,toolbar_visible

def visible_marker_target(page):
    # A rendered marker is not enough: choose a genuinely hit-testable
    # viewport point rather than click through a floating panel.
    # The map replaces SVG nodes on resize. Query and hit-test in one frame
    # and allow the planner collapse to finish before reading coordinates.
    return page.wait_for_function("""()=>{
      const points=[...document.querySelectorAll('.ts-map-marker')].map(e=>{
      const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);
      return {x,y,hit:h===e||!!h?.closest('.ts-map-grid'),association:e.dataset.association};
      }).filter(p=>p.x>0&&p.x<innerWidth&&p.y>0&&p.y<innerHeight&&p.hit);
      return points.length ? points : false;
    }""",timeout=2500).json_value()

def tap_visible(page,stem,association=None,near=False):
    positions=visible_marker_target(page)
    assert positions,(stem,'no unobscured live marker',page.locator('.ts-map-marker').count())
    # Route-marked observations take priority if visible.
    if association:
        target=next((x for x in positions if x['association']==association),None)
        assert target is not None,(stem,'requested visible association missing',positions)
    else:target=next((x for x in positions if x['association']=='selected_route'),positions[0])
    x,y=target['x'],target['y']
    if near:
        options=[(x+16,y),(x-16,y),(x,y+16),(x,y-16)]
        point=next(((a,b) for a,b in options if
            page.evaluate("p=>!!document.elementFromPoint(p[0],p[1])?.closest('.ts-map-grid')",[a,b])
            and all((a-p['x'])**2+(b-p['y'])**2>16**2 for p in positions if p is not target)),None)
        assert point,(stem,'no clean 16px marker near-tap target',positions)
        x,y=point
    page.mouse.click(x,y)
    page.locator('#marker-info').wait_for(state='visible')
    page.wait_for_function("""()=>{const e=document.querySelector('#marker-info'),r=e.getBoundingClientRect(), hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return r.width>0&&r.height>=28&&r.y>=0&&r.bottom<=innerHeight&&!!hit&&e.contains(hit)}""",timeout=8000)
    assert page.locator('#live-feed-details').is_hidden(),'full live list obscures selected marker'
    text=page.locator('#marker-info').inner_text().casefold()
    assert 'route ' in text and 'not a confirmed arrival' in text,text
    if target['association']=='selected_route':
        assert 'route 10' in text and 'fixture route' in text,text
    if target['association']=='route_unknown':
        assert 'route unknown' in text and 'fixture route' not in text and 'route 10' not in text and 'route 11' not in text,text
    return text

def run(browser,output,size,with_route):
    w,h=size;stem=f'{w}x{h}-'+('route' if with_route else 'no-route')
    with fixture_service('indexed',extra_marker=True) as (service,counters),server_context(service) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        try:
            if with_route:
                select_journey_type(page, "bus")
                choose_stop(page,'origin','Beta');choose_stop(page,'destination','Gamma')
                page.locator('#trip-options summary').click()
                page.locator('#depart-at').fill('2026-12-25T08:00')
                page.locator('#arrive-by').fill('08:20')
                page.locator('#max-transfers').select_option('0')
                page.locator('#trip-options summary').click()
                r=wait_action(page,'#check-button','plan')
                assert r['status']=='ok'
                page.wait_for_function("()=>Number(document.querySelector('#map').dataset.routePoints)>=2")
                route_visible(page,stem)
            else:
                assert page.locator('#search-panel').get_attribute('data-collapsed')=='false'
                assert page.locator('#live-opt-in').is_disabled()
                assert not counters['source_calls'] and not any(path=='/api/map-snapshot' for _,path in traffic)
                assert int(page.locator('#map').get_attribute('data-live-markers') or 0)==0
                print('PASS',stem,'No route: live layer disabled, no provider call',flush=True)
                return
            snapshot=wait_action(page,'#live-opt-in','map-snapshot')
            assert snapshot['status']=='fresh_observations'
            page.wait_for_function("()=>Number(document.querySelector('#map').dataset.liveMarkers)>0")
            if with_route:page.locator('#live-info').wait_for(state='visible')
            before=len([x for x in traffic if x[1]=='/api/nearby'])
            assert page.locator('.ts-map-marker:not([data-association=selected_route])').count()==0
            detail=tap_visible(page,stem,association="selected_route")
            assert len([x for x in traffic if x[1]=='/api/nearby'])==before
            assert page.locator('#search-panel').get_attribute('data-collapsed')=='true'
            if with_route:
                assert page.locator('#origin-query').input_value()=='Beta' and page.locator('#destination-query').input_value()=='Gamma'
            page.screenshot(path=str(output/(stem+'-marker-detail.png')))
            # A live tap in map-pin mode must select the bus, never a coordinate.
            page.locator('#marker-info button[aria-label="Close bus observation"]').click()
            assert page.locator('#marker-info').is_hidden()
            if page.locator('#live-info-toggle').get_attribute('aria-expanded')=='true':
                page.locator('#live-info-toggle').click()
            if page.locator('#search-panel').get_attribute('data-collapsed')=='true':
                page.locator('#toggle-search').click()
            page.locator('#origin-query').focus()
            page.locator('#pick-point').click()
            assert page.locator('#journey-sheet').is_hidden()
            assert page.locator('#pick-banner').is_visible()
            before=len([x for x in traffic if x[1]=='/api/nearby'])
            detail=tap_visible(page,stem+' pin-mode',near=True)
            assert len([x for x in traffic if x[1]=='/api/nearby'])==before
            assert page.locator('#cancel-pick').is_hidden(),'bus tap should exit pick mode without choosing a stop'
            page.locator('#marker-info button[aria-label="Close bus observation"]').click()
            if page.locator('#live-info-toggle').get_attribute('aria-expanded')=='true':page.locator('#live-info-toggle').click()
            points=visible_marker_target(page)
            assert page.locator('#journey-sheet').is_visible()
            assert points
            pt=points[0]
            page.mouse.move(pt['x'],pt['y']);page.mouse.down();page.mouse.move(pt['x']+35,pt['y']+10,steps=5);page.mouse.up()
            assert page.locator('#marker-info').is_hidden(),'map drag must not pick marker'
            page.locator('#live-opt-in').click()
            page.wait_for_function("()=>Number(document.querySelector('#map').dataset.liveMarkers)===0")
            assert not attempted and not errors,(attempted,errors)
            assert not service.memory_db.exists()
            print('PASS',stem,'actual marker hit; visible detail; no accidental nearby action; pause clears',flush=True)
        except Exception:
            page.screenshot(path=str(output/(stem+'-failure.png')))
            raise
        finally:ctx.close()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--executable')
    ap.add_argument('--channel',default='msedge')
    ap.add_argument('--output',type=Path,default=Path('browser-qa/marker-tap'))
    args=ap.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    config={'headless':True,'args':['--disable-webgl']}
    config.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    with sync_playwright() as p:
        b=p.chromium.launch(**config)
        try:
            for size in [(375,812),(320,568)]:
                for with_route in (True,False):run(b,args.output,size,with_route)
        finally:b.close()

if __name__=='__main__':main()
