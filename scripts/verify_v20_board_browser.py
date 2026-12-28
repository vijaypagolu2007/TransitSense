"""Actual Chromium bounded stop board using fictional positions and trip updates."""
from pathlib import Path
import argparse,json
from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from test_v20_board_qa import board_fixture,STOP
from test_v12_point_qa import NOW

def choose(page,stop):
    page.locator('#stop-board-query').fill(stop)
    q=wait_action(page,'#stop-board-search','search')
    assert q['status']=='ok',q
    i=next(i for i,x in enumerate(q['candidates']) if x['stop_id']==stop)
    return choose_index(page,i)

def choose_index(page,i):
    with page.expect_response(lambda r:r.url.endswith('/api/stop-board')) as info:
        page.locator('#stop-board-results .stop-choice').nth(i).click()
    return info.value.json()

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with board_fixture() as (svc,up,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            page.locator('#stop-board-panel summary').click()
            assert page.locator('#stop-board-live').is_disabled()
            initial=choose(page,STOP)
            assert initial['status']=='ok' and initial['live_status']=='not_evaluated'
            assert [v for a,v in posted if a=='stop-board'][-1]=={'stop_id':STOP}
            assert not calls and not svc.memory_db.exists()
            assert len(initial['departures'])==6
            page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
            assert page.evaluate('()=>document.activeElement.id')=='stop-board-name'
            assert page.locator('.stop-board-live-row').count()==0
            assert 'SCHEDULE ONLY' in page.locator('#stop-board-output').inner_text()
            page.locator('#stop-board-live').scroll_into_view_if_needed()
            no_overflow(page,stem);navbar_visible(page,stem);touch_targets(page,['#stop-board-live'])
            page.screenshot(path=str(out/(stem+'-schedule-board.png')))
            page.clock.install(time=NOW)
            live=wait_action(page,'#stop-board-live','stop-board')
            assert live['status']=='ok' and live['live_status']=='evaluated',live
            assert live['live_checked_count']<=4
            assert 0<live['live_valid_for_seconds']<=60 and live['live_source_state']=='fresh_pair'
            page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
            assert page.evaluate('()=>document.activeElement.id')=='stop-board-output'
            assert [v for a,v in posted if a=='stop-board'][-1]=={'stop_id':STOP,'live':True}
            assert len(set(calls))==len(calls) and len(calls)<=2,calls
            labels=[x['live_evidence']['status'] for x in live['departures']]
            assert labels[:4]==['provider_departure_estimate','provider_cancellation_reported','provider_board_stop_skipped_reported','unknown'],labels
            assert labels[4:]==['not_checked','not_checked']
            assert [x['departure'] for x in initial['departures']]==[x['departure'] for x in live['departures']]
            assert page.locator('.stop-board-live-row').count()==6
            text=page.locator('#stop-board-output').inner_text()
            for term in ('Provider departure estimate','Provider reports cancellation','Provider reports boarding stop skipped','Live evidence unknown','Live not checked','community estimate'):
                assert term in text,text
            assert 'PRIVATE-' not in text and 'bus-route' not in text
            no_overflow(page,stem);navbar_visible(page,stem)
            page.locator('.stop-board-live-summary').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-live-summary.png')))
            page.locator('.stop-board-live-row').first.scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-departure-estimate.png')))
            page.locator('.stop-board-live-row').nth(2).scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-cancellation-skipped.png')))
            # No timed polling, no live map or model triggered.
            n=len(calls);count=len(posted)
            schedule=page.locator('.stop-board-time').all_text_contents()
            page.clock.fast_forward(121000)
            assert len(calls)==n and len(posted)==count
            assert page.locator('.stop-board-live-row').count()==0
            assert page.locator('.stop-board-time').all_text_contents()==schedule
            assert 'Live check expired' in page.locator('#stop-board-output').inner_text()
            page.screenshot(path=str(out/(stem+'-expired-board.png')))
            default=wait_action(page,'#stop-board-refresh','stop-board')
            assert default['live_status']=='not_evaluated'
            assert [v for a,v in posted if a=='stop-board'][-1]=={'stop_id':STOP}
            assert len(calls)==n and page.locator('.stop-board-live-row').count()==0
            # Change stop and verify old evidence does not follow.
            newer=choose(page,'B1')
            assert newer['status']=='ok' and newer['live_status']=='not_evaluated'
            assert [v for a,v in posted if a=='stop-board'][-1]=={'stop_id':'B1'}
            assert page.locator('.stop-board-live-row').count()==0 and len(calls)==n
            # Explicit fresh live check on new selected stop, then conceal it.
            next_live=wait_action(page,'#stop-board-live','stop-board')
            assert next_live['status']=='ok'
            with page.expect_response(lambda r:r.url.endswith('/api/stop-board'),timeout=10000) as pending:
                # Delay one response only at the browser network seam, then hide
                # the tab before delivery. Local scope invalidates the result.
                def late(route):
                    response=route.fetch()
                    page.evaluate("()=>{Object.defineProperty(document,'hidden',{configurable:true,value:true});document.dispatchEvent(new Event('visibilitychange'));}")
                    route.fulfill(response=response)
                page.route('**/api/stop-board',late,times=1)
                page.locator('#stop-board-live').click()
            assert pending.value.json()['status']=='ok'
            page.wait_for_function("()=>document.querySelectorAll('.stop-board-live-row').length===0")
            assert 'Previous live check cleared' in page.locator('#stop-board-output').inner_text()
            count=len(posted);page.clock.fast_forward(121000);assert len(posted)==count
            assert not svc.memory_db.exists() and not attempted and not errors,(attempted,errors)
            print('PASS',stem,'schedule default, explicit four checks, estimate/cancel/skip/unknown, refresh/selection/inflight hidden clears, no implicit poll/model/memory/external',flush=True)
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
