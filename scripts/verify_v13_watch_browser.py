"""Actual Chromium QA: watch startup, timed decision change and stop lifecycle.
No external provider/model requests; fictional indexed data with mutable server clock.
"""
from pathlib import Path
import argparse

from ui_fixture import server_context
from verify_browser import start_page, no_overflow, navbar_visible, touch_targets, wait_action, map_credit_visible
from test_v13_watch_qa import watch_fixture, save_profile
from test_v12_point_qa import AT
from transitsense import evidence


def post_count(traffic, endpoint):return traffic.count(('POST','/api/'+endpoint))


def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with watch_fixture() as (svc,f,c,calls,provider):
        p=save_profile(svc,f);memory=svc.memory_db.read_bytes()
        with server_context(svc) as url:
            ctx,page,traffic,attempted,errors=start_page(browser,url,size)
            try:
                page.clock.install(time=c.wall)
                page.locator('#saved-tab').click()
                page.locator('#commute-select').select_option(value='point:'+p['name'])
                page.locator('#watch-panel').wait_for(state='visible')
                assert not calls,(stem,'watch provider called before consent',calls)
                assert post_count(traffic,'watch-start')==0 and post_count(traffic,'watch-refresh')==0
                page.locator('#watch-depart-at').fill(AT[:16])
                page.locator('#watch-start').scroll_into_view_if_needed()
                no_overflow(page,stem);navbar_visible(page,stem);touch_targets(page,['#watch-start'])
                page.screenshot(path=str(out/(stem+'-watch-before.png')))
                with page.expect_response(lambda res:res.url.endswith('/api/watch-refresh'),timeout=25000) as initial:
                    page.locator('#watch-start').click()
                first=initial.value.json()
                assert first['status']=='ok',first
                assert first['result']['decision']['recommended_index']==0,first['result']['decision']
                page.locator('#watch-stop').wait_for(state='visible')
                assert len(calls)==4 and set(calls)==set(evidence.SOURCES),(stem,calls)
                page.locator('#watch-current').scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-watch-first.png')))
                c.advance(60);provider['cancel']=True
                with page.expect_response(lambda res:res.url.endswith('/api/watch-refresh'),timeout=25000) as changed:
                    page.clock.fast_forward(61000)
                result=changed.value.json()
                assert result['status']=='ok',result
                assert result['result']['decision']['recommended_index']==1,result['result']['decision']
                page.wait_for_function("()=>/disruption|cancel|alternative|option 2/i.test(document.querySelector('#watch-timeline').textContent)")
                page.locator('#watch-current').scroll_into_view_if_needed()
                no_overflow(page,stem);navbar_visible(page,stem);touch_targets(page,['#watch-stop'])
                page.screenshot(path=str(out/(stem+'-watch-changed.png')))
                if page.locator('#watch-history').get_attribute('open') is None:page.locator('#watch-history > summary').click()
                page.locator('#watch-timeline').scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-watch-timeline.png')))
                if size[0]==375:
                    c.advance(60)
                    with page.expect_response(lambda res:res.url.endswith('/api/watch-refresh'),timeout=25000) as duplicate:
                        page.clock.fast_forward(61000)
                    rep=duplicate.value.json()
                    assert rep['status']=='ok',rep
                    assert rep['watch']['events']==result['watch']['events'],(stem,'timestamp duplicate',rep['watch']['events'])
                c0=post_count(traffic,'watch-refresh');u0=len(calls)
                # Hide tab through browser DOM visibility event. Native hidden
                # tab behavior in headless varies, so this explicitly triggers
                # the real handler and verifies no fresh request is scheduled.
                with page.expect_response(lambda res:res.url.endswith('/api/watch-stop'),timeout=10000) as stopped:
                    page.evaluate("""()=>{Object.defineProperty(document,'visibilityState',{configurable:true,value:'hidden'});Object.defineProperty(document,'hidden',{configurable:true,value:true});document.dispatchEvent(new Event('visibilitychange'));}""")
                assert stopped.value.json()['status']=='ok'
                c.advance(120);page.clock.fast_forward(121000)
                assert post_count(traffic,'watch-refresh')==c0 and len(calls)==u0,(stem,'hidden polling continued',traffic)
                page.evaluate("""()=>{Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});Object.defineProperty(document,'hidden',{configurable:true,value:false});document.dispatchEvent(new Event('visibilitychange'));}""")
                assert post_count(traffic,'watch-refresh')==c0
                if size[0]==375:
                    # A fresh explicit restart is allowed; manual Stop
                    # must cancel every future browser timer.
                    with page.expect_response(lambda res:res.url.endswith('/api/watch-refresh'),timeout=25000):
                        page.locator('#watch-start').click()
                    with page.expect_response(lambda res:res.url.endswith('/api/watch-stop'),timeout=10000) as manual:
                        page.locator('#watch-stop').click()
                    assert manual.value.json()['status']=='ok'
                    manual_count=post_count(traffic,'watch-refresh')
                    u0=len(calls)
                    c.advance(120);page.clock.fast_forward(121000)
                    assert post_count(traffic,'watch-refresh')==manual_count and len(calls)==u0
                    # A navigation away must stop the active foreground watch.
                    with page.expect_response(lambda res:res.url.endswith('/api/watch-refresh'),timeout=25000):
                        page.locator('#watch-start').click()
                    with page.expect_response(lambda res:res.url.endswith('/api/watch-stop'),timeout=10000):
                        page.locator('#agent-tab').click()
                    nav_count=post_count(traffic,'watch-refresh');u0=len(calls)
                    c.advance(120);page.clock.fast_forward(121000)
                    assert post_count(traffic,'watch-refresh')==nav_count and len(calls)==u0
                    page.locator('#saved-tab').click()
                    assert post_count(traffic,'watch-refresh')==nav_count
                # Missing GTFS shape must show only actual mapped walking
                # lines plus indexed stop/endpoint markers, never fabricated
                # straight bus/metro connectors.
                page.locator('#open-commute').click()
                page.locator('#live-panel').wait_for(state='visible')
                result=wait_action(page,'#check-button','check-point-commute')
                assert result['status']=='ok',result
                page.wait_for_function("()=>Number(document.querySelector('#map').getAttribute('data-route-points'))>0")
                assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
                assert page.locator('#map').get_attribute('data-route-shape-legs')=='0'
                assert page.locator('#map').locator('[data-geometry-type="stop_sequence_schematic"]').count()==0
                assert int(page.locator('#map').get_attribute('data-walk-legs'))>0
                map_credit_visible(page,stem)
                page.screenshot(path=str(out/(stem+'-unavailable-shape-markers.png')))
                assert len(calls)==u0
                # Independent bus-stop departure board (schedule only); must
                # not turn on route watch or use guessed stop associations.
                if size[0]==375:
                    if page.locator('#search-panel').get_attribute('data-collapsed')=='true':
                        page.locator('#toggle-search').click()
                    board=page.locator('#stop-board-panel')
                    if board.get_attribute('open') is None:board.locator('summary').click()
                    page.locator('#stop-board-query').fill('B0')
                    with page.expect_response(lambda res:res.url.endswith('/api/search')) as lookup:
                        page.locator('#stop-board-query').press('Enter')
                    assert lookup.value.json()['status']=='ok'
                    choice=page.locator('#stop-board-results .stop-choice').filter(has_text='B0').first
                    with page.expect_response(lambda res:res.url.endswith('/api/stop-board')) as fetched:
                        choice.click()
                    response=fetched.value.json()
                    assert response['status']=='ok',response
                    assert len(response['departures'])>=1 and response['live_status']=='not_evaluated'
                    assert 'schedule' in page.locator('#stop-board-output').inner_text().casefold()
                    no_overflow(page,stem);navbar_visible(page,stem)
                    page.locator('#stop-board-output').scroll_into_view_if_needed()
                    page.screenshot(path=str(out/(stem+'-schedule-stop-board.png')))
                    assert len(calls)==u0
                assert svc.dispatch('point-history',{'name':p['name']})['history']==[]
                assert svc.memory_db.read_bytes()==memory
                assert not attempted and not errors,(stem,attempted,errors)
                print('PASS',stem,'foreground opt-in, timed cancellation, no duplicate memory, hidden stop/no resume; no external calls',flush=True)
            except Exception:
                page.screenshot(path=str(out/(stem+'-watch-failure.png')))
                raise
            finally:ctx.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,default=Path('browser-qa/v13'))
    parser.add_argument('--viewport',action='append',default=[])
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    launch={'headless':True,'args':['--disable-webgl']}
    launch.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    sizes=[tuple(map(int,x.split('x'))) for x in args.viewport] or [(375,812),(320,568),(1440,900)]
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(**launch)
        try:
            for s in sizes:run(browser,args.output,s)
        finally:browser.close()

if __name__=='__main__':main()
