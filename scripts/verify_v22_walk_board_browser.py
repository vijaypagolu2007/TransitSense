"""Actual Chromium map-pin to bus-stop walking path; fictional local indexed data."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import click_pin, start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from test_v22_integration import board_walk_fixture,ORIGIN,NO_PATH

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
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,has_touch=size[0]<=375)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            page.locator('#origin-query').fill('NoSuchLocalPoint')
            wait_action(page, '#search-origin', 'point-catalog')
            page.locator('#search-results').get_by_text('No matching local point.',exact=False).wait_for()
            prepare_pick(page)
            # A synthetic mouse click after a tap must not hit the panel
            # that is restored by the map's pointerup handler.
            page.evaluate("""() => {
                window.panelClicks = 0;
                document.querySelector('#search-panel').addEventListener('click', () => window.panelClicks++);
            }""")
            with page.expect_response(lambda r:r.url.endswith('/api/nearby')) as response:click_pin(page,ORIGIN)
            r=response.value.json();assert r['status']=='ok',r
            assert posted[-1] == ('nearby', dict(mode='bus', lat=r['lat'], lon=r['lon'], limit=10, include_walk=True))
            assert r['walking_status']=='ok' and page.locator('#search-results').is_hidden()
            stop=r['candidates'][0];walk=stop['walk']
            assert stop['stop_id']=='B0'
            assert walk['origin_snap_m']>0 and walk['destination_snap_m']>0
            assert walk['path'][0]!={'lat':r['lat'],'lon':r['lon']}
            assert not any(a=='stop-board' for a,_ in posted)
            assert page.locator('#map').get_attribute('data-board-walk-active')=='false'
            choice=page.locator('.board-walk-choice').first
            choice.wait_for()
            assert page.evaluate("window.panelClicks") == 0, (stem, 'Map tap also clicked the search panel')
            assert choice.evaluate('''button => {
                const b=button.getBoundingClientRect();
                return button.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
            }'''), (stem, 'First nearby result is off screen')
            text=choice.inner_text()
            for term in ('straight line','mapped walk','estimated','Pin gap','stop gap','unverified','View departures'):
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
            print('PASS',stem,'actual graph-only path and exact stop board; separate gaps, vertex count, no provider/model/memory; clear and re-open scope',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()

def fallback(browser,out):
    with board_walk_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            prepare_pick(page)
            with page.expect_response(lambda r:r.url.endswith('/api/nearby')) as response:click_pin(page,NO_PATH)
            r=response.value.json()
            assert r['walking_status']=='no_pin_snap' and r['candidates'], r
            page.locator('#stop-board-results .stop-choice').first.wait_for()
            text=page.locator('#stop-board-results').inner_text()
            assert 'straight line' in text and 'walking access unverified' in text and '60 m' in text
            assert page.locator('.board-walk-choice').count()==0
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            page.screenshot(path=str(out/'375x812-distance-only.png'))
            assert not calls and not svc.memory_db.exists() and not attempted and not errors
            print('PASS no-path geographic matches, no walking line',flush=True)
        finally:ctx.close()

def missing_graph(browser,out):
    with board_walk_fixture(graph_available=False) as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            prepare_pick(page);click_pin(page,ORIGIN)
            page.locator('#stop-board-results .stop-choice').first.wait_for()
            assert 'Walking index unavailable' in page.locator('#stop-board-results').inner_text()
            assert not page.locator('.board-walk-choice').count()
            result=wait_action(page,'#stop-board-results .stop-choice >> nth=0','stop-board')
            assert result['live_status']=='not_evaluated' and page.locator('#stop-board-walk').is_hidden()
            assert traffic.count(('POST','/api/nearby'))==1
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            page.screenshot(path=str(out/'375x812-missing-graph.png'))
            assert not calls and not svc.memory_db.exists() and not attempted and not errors
            print('PASS missing graph keeps selectable stops',flush=True)
        finally:ctx.close()

def invalid_path(browser,out):
    with board_walk_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,(375,812))
        try:
            def corrupt(route):
                response=route.fetch();data=response.json()
                for item in data.get('candidates',[]):
                    if 'walk' in item:
                        item['walk']['path']=item['walk']['path'][:1]
                        item['walk']['mapped_distance_m']=0
                route.fulfill(response=response,json=data)
            page.route('**/api/nearby',corrupt,times=1)
            prepare_pick(page)
            with page.expect_response(lambda r:r.url.endswith('/api/nearby')):click_pin(page,ORIGIN)
            page.locator('#stop-board-results .stop-choice').first.wait_for()
            assert page.locator('.board-walk-choice').count()==0
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            assert traffic.count(('POST','/api/nearby'))==1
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
