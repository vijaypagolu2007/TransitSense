"""Actual Chromium map-pin to bus-stop walking path; fictional local indexed data."""
from pathlib import Path
import argparse,math
from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from test_v22_integration import board_walk_fixture,ORIGIN,NO_PATH

def click_pin(page,p):
    """Simulate pointer using the actual initial SVG projection (not an API shim)."""
    # The overview camera fits the available viewport. Interpolate within
    # the projected snapshot bounds instead of assuming a fixed zoom.
    def northing(lat):
        return math.asinh(math.tan(math.radians(lat)))
    bounds = page.locator(".ts-map-coverage").bounding_box()
    x = (p["lon"] - 78.2) / (78.7 - 78.2)
    y = (northing(17.7) - northing(p["lat"])) / (northing(17.7) - northing(17.2))
    target = (bounds["x"] + x * bounds["width"], bounds["y"] + y * bounds["height"])
    assert page.evaluate("(p)=>!!document.elementFromPoint(p[0],p[1])?.closest('#map')",target),target
    page.mouse.click(*target)

def open_board(page):
    panel=page.locator('#stop-board-panel')
    if panel.get_attribute('open') is None:panel.locator('summary').click()

def prepare_pick(page):
    open_board(page);page.locator('#stop-board-pin').scroll_into_view_if_needed();page.locator('#stop-board-pin').click()

def assert_path(page,count):
    page.wait_for_function("()=>document.querySelector('#map').dataset.boardWalkActive==='true'")
    assert page.locator('#map').get_attribute('data-walk-legs')=='1'
    for a in ('data-route-shape-legs','data-route-schematic-legs','data-route-points','data-live-markers'):
        assert page.locator('#map').get_attribute(a)=='0'
    route=page.locator('#map polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]')
    assert route.count()==1
    assert len(route.get_attribute('points').split())==count
    assert page.locator('#map .ts-map-board-origin').count()==1
    assert page.locator('#live-opt-in').is_disabled()

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with board_walk_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            prepare_pick(page)
            with page.expect_response(lambda r:r.url.endswith('/api/nearby-walk')) as response:click_pin(page,ORIGIN)
            r=response.value.json();assert r['status']=='ok',r
            assert set(posted[-1][1])=={'lat','lon','limit'} and posted[-1][1]['limit']==5
            assert not any(a=='nearby' for a,_ in posted)
            stop=r['candidates'][0];walk=stop['walk']
            assert stop['stop_id']=='B0'
            assert walk['origin_snap_m']>0 and walk['destination_snap_m']>0
            assert walk['path'][0]!=r['origin']
            assert not any(a=='stop-board' for a,_ in posted)
            assert page.locator('#map').get_attribute('data-board-walk-active')=='false'
            choice=page.locator('.board-walk-choice').first;choice.scroll_into_view_if_needed()
            text=choice.inner_text()
            for term in ('mapped walk','estimated','Pin gap','stop gap','unverified'):
                assert term in text,text
            no_overflow(page,stem);navbar_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-walking-candidate.png')))
            with page.expect_response(lambda r:r.url.endswith('/api/stop-board')) as reply:choice.click()
            board=reply.value.json();assert board['status']=='ok' and board['live_status']=='not_evaluated'
            assert posted[-1]==('stop-board',{'stop_id':'B0'})
            assert_path(page,len(walk['path']))
            assert 'SCHEDULE ONLY' in page.locator('#stop-board-output').inner_text()
            assert page.locator('#stop-board-walk').is_visible()
            page.locator('#stop-board-walk').scroll_into_view_if_needed()
            touch_targets(page,['#stop-board-walk'])
            page.screenshot(path=str(out/(stem+'-selected-board.png')))
            n=len(posted)
            page.locator('#stop-board-walk').click()
            assert_path(page,len(walk['path']))
            assert page.locator('#search-panel').get_attribute('data-collapsed')=='true'
            assert len(posted)==n
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-walking-route-map.png')))
            # Explicit Show stop clears only the walking overlay, then path
            # may be shown again without another network request.
            page.locator('#toggle-search').click()
            page.locator('#stop-board-center').click()
            assert page.locator('#map').get_attribute('data-board-walk-active')=='false'
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            page.locator('#toggle-search').click();page.locator('#stop-board-walk').click()
            assert_path(page,len(walk['path']))
            assert len(posted)==n
            page.locator('#saved-tab').click()
            assert page.locator('#map').get_attribute('data-board-walk-active')=='false'
            page.locator('#live-tab').click()
            assert page.locator('#stop-board-walk').is_hidden()
            assert len(posted)==n
            # Select new explicit route inputs; no old board walking line survives.
            page.locator('#toggle-search').click()
            page.locator('#stop-board-query').fill('B1')
            assert page.locator('#map').get_attribute('data-board-walk-active')=='false'
            assert not calls and not svc.memory_db.exists() and not attempted and not errors,(calls,attempted,errors)
            print('PASS',stem,'actual graph-only path and exact stop board; separate gaps, vertex count, no automatic fallback/provider/model/memory; clear and re-open scope',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()

def fallback(browser,out):
    with board_walk_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            prepare_pick(page)
            with page.expect_response(lambda r:r.url.endswith('/api/nearby-walk')) as response:click_pin(page,NO_PATH)
            r=response.value.json();assert r['status']=='no_supported_paths',r
            assert not any(p=='/api/nearby' for _,p in traffic)
            assert page.locator('.board-distance-fallback').count()==1
            page.locator('.board-distance-fallback').scroll_into_view_if_needed()
            page.screenshot(path=str(out/'375x812-no-supported-path.png'))
            with page.expect_response(lambda r:r.url.endswith('/api/nearby')) as reply:page.locator('.board-distance-fallback').click()
            q=reply.value.json();assert q['status']=='ok' and q['candidates'],q
            text=page.locator('#stop-board-results').inner_text()
            assert 'Map distance only' in text and 'Walking route, timing, access and service unverified' in text
            assert page.locator('.board-walk-choice').count()==0
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            page.screenshot(path=str(out/'375x812-explicit-distance-only.png'))
            assert not calls and not svc.memory_db.exists() and not attempted and not errors
            print('PASS explicit no-path fallback only, no walking line',flush=True)
        finally:ctx.close()

def missing_graph(browser,out):
    with board_walk_fixture(graph_available=False) as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            prepare_pick(page);click_pin(page,ORIGIN)
            page.locator('.board-distance-fallback').wait_for()
            assert 'Mapped walking data unavailable' in page.locator('#stop-board-results').inner_text()
            assert not any(p in ('/api/nearby','/api/nearby-walk') for _,p in traffic)
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            page.screenshot(path=str(out/'375x812-missing-graph.png'))
            assert not calls and not svc.memory_db.exists() and not attempted and not errors
            print('PASS missing graph no automatic fallback',flush=True)
        finally:ctx.close()

def invalid_path(browser,out):
    with board_walk_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            def corrupt(route):
                response=route.fetch();data=response.json()
                for item in data.get('candidates',[]):item['walk']['path']=item['walk']['path'][:1];item['walk']['mapped_distance_m']=0
                route.fulfill(response=response,json=data)
            page.route('**/api/nearby-walk',corrupt,times=1)
            prepare_pick(page)
            with page.expect_response(lambda r:r.url.endswith('/api/nearby-walk')):click_pin(page,ORIGIN)
            page.locator('.board-distance-fallback').wait_for()
            assert page.locator('.board-walk-choice').count()==0
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            assert not any(p=='/api/nearby' for _,p in traffic)
            assert not calls and not svc.memory_db.exists() and not attempted and not errors
            print('PASS invalid zero-length response rejected, no walking line',flush=True)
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
            fallback(b,args.output);missing_graph(b,args.output);invalid_path(b,args.output)
        finally:b.close()
if __name__=='__main__':main()
