"""Actual Chromium tests of explicit saved departure advisor; fictional data only."""
from pathlib import Path
from unittest.mock import patch
import argparse
from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,touch_targets
from test_v21_integration import advisor_fixture,save_profile
from test_v12_point_qa import AT

def open_advisor(page,name,date=AT[:16]):
    page.locator('#commute-select').select_option('point:'+name)
    panel=page.locator('#advisor-panel')
    assert panel.is_visible()
    if panel.get_attribute('open') is None:panel.locator('summary').click()
    page.locator('#advisor-depart-at').fill(date)

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with advisor_fixture() as (svc,f,calls):
        p=save_profile(svc,f)
        p2=save_profile(svc,f,name='Later deadline',deadline='09:00')
        legacy=save_profile(svc,f,name='Mixed fixture',network='mixed')
        memory=svc.memory_db.read_bytes()
        with server_context(svc) as url:
            ctx,page,traffic,attempted,errors=start_page(browser,url,size)
            posted=[]
            page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
            try:
                page.locator('#saved-tab').click()
                page.locator('#commute-select').select_option('point:'+legacy['name'])
                assert page.locator('#advisor-panel').is_hidden()
                open_advisor(page,p['name'])
                assert not posted and not calls
                touch_targets(page,['#advisor-compare']);no_overflow(page,stem);navbar_visible(page,stem)
                page.locator('#advisor-compare').scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-advisor-before.png')))
                r=wait_action(page,'#advisor-compare','departure-advisor')
                assert r['status']=='ok',r
                assert posted[-1]==('departure-advisor',{'name':p['name'],'revision':p['revision'],'depart_at':AT[:16]+'+05:30'})
                assert r['latest_sampled_fit_index']==1
                assert [x['status'] for x in r['slots']]==['fits_schedule','fits_schedule','estimated_late']
                assert page.locator('.advisor-slot').count()==3
                assert page.locator('#advisor-use-time').count()==1
                text=page.locator('#advisor-output').inner_text()
                for term in ('Fixed deadline','08:50','Schedule fits deadline','Estimated late','Latest sampled schedule fit','not live arrivals'):
                    assert term.lower() in text.lower(),text
                assert 'PRIVATE-' not in text
                no_overflow(page,stem);navbar_visible(page,stem)
                page.locator('.advisor-slot').nth(1).scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-advisor-comparison.png')))
                # Edited date invalidates visible result without planner call.
                n=len(posted);page.locator('#advisor-depart-at').fill('2026-12-25T08:01')
                assert page.locator('.advisor-slot').count()==0 and page.locator('#advisor-use-time').count()==0
                assert len(posted)==n
                # Another profile has no service in the sampled window and
                # remaining samples at/after deadline must not be checked.
                open_advisor(page,p2['name'],'2026-12-25T08:45')
                no=wait_action(page,'#advisor-compare','departure-advisor')
                assert no['status']=='ok' and no['latest_sampled_fit_index'] is None,no
                assert no['slots'][0]['status']=='no_supported_option'
                assert all(x['status']=='not_checked_after_deadline' for x in no['slots'][1:])
                assert page.locator('#advisor-use-time').count()==0
                page.locator('#advisor-output').scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-advisor-no-option.png')))
                if size[0]==375:
                    # Same real synthetic search, explicit work-limit flag.
                    original=svc._multimodal
                    def partial(args,**kw):
                        local=original(args,**kw);local['coverage']['search_truncated']=True;return local
                    with patch.object(svc,'_multimodal',side_effect=partial):
                        limited=wait_action(page,'#advisor-compare','departure-advisor')
                    assert limited['coverage_partial'] and limited['slots'][0]['status']=='partial_no_option'
                    assert 'No option found in partial search' in page.locator('#advisor-output').inner_text()
                    assert page.locator('#advisor-use-time').count()==0
                    page.screenshot(path=str(out/(stem+'-advisor-partial.png')))
                open_advisor(page,p['name'])
                # Hidden in-flight response cannot resurrect recommendation.
                def late(route):
                    response=route.fetch()
                    page.evaluate("()=>{Object.defineProperty(document,'hidden',{configurable:true,value:true});document.dispatchEvent(new Event('visibilitychange'));}")
                    route.fulfill(response=response)
                page.route('**/api/departure-advisor',late,times=1)
                with page.expect_response(lambda r:r.url.endswith('/api/departure-advisor')):
                    page.locator('#advisor-compare').click()
                page.wait_for_function("()=>document.querySelectorAll('.advisor-slot').length===0")
                assert page.locator('#advisor-use-time').count()==0
                page.evaluate("()=>{Object.defineProperty(document,'hidden',{configurable:true,value:false});document.dispatchEvent(new Event('visibilitychange'));}")
                page.wait_for_function("()=>!document.querySelector('#advisor-compare').disabled")
                # Explicit second compare, then use only the sampled departure.
                result=wait_action(page,'#advisor-compare','departure-advisor')
                assert result['status']=='ok'
                page.locator('#advisor-use-time').scroll_into_view_if_needed()
                touch_targets(page,['#advisor-use-time'])
                n=len(posted);page.locator('#advisor-use-time').click()
                page.locator('#live-panel').wait_for(state='visible')
                assert page.locator('#depart-at').input_value()=='2026-12-25T08:15'
                assert page.locator('#point-network').input_value()=='bus_only'
                assert page.locator('#arrive-by').input_value()=='08:50'
                assert page.locator('#origin-query').input_value()==p['origin']['name']
                assert page.locator('#destination-query').input_value()==p['destination']['name']
                assert len(posted)==n,posted
                page.screenshot(path=str(out/(stem+'-advisor-use-time.png')))
                assert not calls and not attempted and not errors,(calls,attempted,errors)
                assert svc.memory_db.read_bytes()==memory
                assert svc.dispatch('point-history',{'name':p['name']})['history']==[]
                print('PASS',stem,'three fixed deadline samples, latest fit time opens exact saved profile, no auto calls/writes, no-option/untested, hidden clears',flush=True)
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
