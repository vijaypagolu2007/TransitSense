"""Actual Chromium fixture for v1.2 saved point journeys and deliberate history.
Uses local fictional schedules, graph and feed. No real GPS or external calls.
"""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page,wait_action,no_overflow,navbar_visible,toolbar_visible,map_credit_visible
from verify_v11_browser import select_coordinate
from test_v12_point_qa import service_fixture
from transitsense import evidence

def run(browser,out,size):
    w,h=size; stem=f'{w}x{h}'
    with service_fixture() as (svc,f,calls,upstream),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        try:
            select_journey_type(page, 'multimodal')
            select_coordinate(page,'origin',f.origin);select_coordinate(page,'destination',f.destination)
            if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is not None:
                page.locator('.location-options:not(#stop-board-panel) summary').click()
            initial=wait_action(page,'#check-button','multimodal')
            assert initial['status']=='ok' and len(initial['journeys'])==3,initial
            assert not svc.memory_db.exists() and not calls
            page.locator('#saved-tab').click()
            page.locator('#commute-name').fill('Fixture Campus')
            page.locator('#default-depart').fill('08:00')
            page.locator('#save-arrive-by').fill('09:15')
            saved=wait_action(page,'#save-button','save-point-commute')
            assert saved['status']=='ok',saved
            page.wait_for_function("()=>document.querySelector('#commute-select').value.includes('Fixture Campus')")
            assert 'Bus + Metro' in page.locator('#commute-summary').inner_text()
            assert '09:15' in page.locator('#commute-summary').inner_text()
            no_overflow(page,stem);navbar_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-saved-profile.png')))
            assert len(svc.state()['point_commutes'])==1
            assert svc.dispatch('point-history',{'name':'Fixture Campus'})['history']==[]
            page.locator('#chat-open').click()
            assert 'Fixture Campus' not in page.locator('#agent-commute').inner_text()
            page.locator('#chat-close').click()
            page.locator('#saved-tab').click()
            prev=traffic.count(('POST','/api/check-point-commute'))
            page.locator('#open-commute').click()
            page.locator('#live-panel').wait_for(state='visible')
            assert traffic.count(('POST','/api/check-point-commute'))==prev
            assert page.locator('#commute-mode').input_value()=='multimodal'
            assert page.locator('#arrive-by').input_value()=='09:15'
            # Route-only layer cannot run before a displayed supported bus
            # journey. First run an explicit schedule-only saved check.
            assert page.locator('#live-opt-in').is_disabled()
            prereq=wait_action(page,'#check-button','check-point-commute')
            assert prereq['status']=='ok' and not prereq['live_requested']
            assert not calls
            snapshot=wait_action(page,'#live-opt-in','map-snapshot')
            assert snapshot['status']=='fresh_observations',snapshot
            page.wait_for_function("()=>document.querySelector('#live-state').textContent==='On'")
            if page.locator('#search-body').is_hidden():
                page.locator('#toggle-search').click()
            result=wait_action(page,'#check-button','check-point-commute')
            assert result['saved_profile'] and result['decision']['schedule_best_index']==0,result
            assert result['decision']['recommended_index']==1,result['decision']
            assert result['point_history']==[] and result['remember_result'] is None
            assert len(set(calls))==len(calls),calls
            assert set(evidence.SOURCES)<=set(calls),calls
            toolbar_visible(page,stem);no_overflow(page,stem);map_credit_visible(page,stem)
            assert 'Recommended · Option 2' in page.locator('#journey-caption').inner_text()
            page.screenshot(path=str(out/(stem+'-recommended-map.png')))
            page.locator('#view-evidence').click()
            page.locator('#decision-output').scroll_into_view_if_needed()
            text=page.locator('#decision-output').inner_text().casefold()
            assert 'schedule best' in text and 'recommended' in text and 'option 1' in text and 'option 2' in text,text
            assert page.locator('.multimodal-option').nth(0).get_by_text('SCHEDULE BEST',exact=True).count()==1
            assert page.locator('.multimodal-option').nth(1).get_by_text('RECOMMENDED',exact=True).count()==1
            page.screenshot(path=str(out/(stem+'-decision.png')))
            assert not page.locator('#remember-button').is_disabled()
            remembered=wait_action(page,'#remember-button','check-point-commute')
            assert remembered['remember_result']['recorded'],remembered
            assert len(remembered['point_history'])==1
            # Remaining explicit checks may still use the short shared cache,
            # not a provider call per candidate.
            assert len(set(calls))==len(calls),calls
            page.locator('#view-evidence').click()
            text=page.locator('#memory-output').inner_text().casefold()
            assert 'histor' in text and ('remember' in text or 'recorded' in text),text
            page.locator('#memory-output').scroll_into_view_if_needed()
            summaries=page.locator('#memory-output details summary')
            if summaries.count():summaries.first.click()
            page.screenshot(path=str(out/(stem+'-history.png')))
            page.locator('#saved-tab').click()
            hist=wait_action(page,'#point-history-button','point-history')
            assert len(hist['history'])==1,hist
            page.locator('#point-history-output').scroll_into_view_if_needed()
            assert 'histor' in page.locator('#point-history-output').inner_text().casefold()
            page.screenshot(path=str(out/(stem+'-saved-history.png')))
            page.on('dialog',lambda d:d.accept())
            removed=wait_action(page,'#forget-button','forget-point-commute')
            assert removed['forgotten'],removed
            assert not svc.state()['point_commutes']
            assert not attempted and not errors,(attempted,errors)
            no_overflow(page,stem);navbar_visible(page,stem)
            print('PASS',stem,'explicit save/open/check/remember/history/forget, cancellation alternative, no external browser/model traffic',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')))
            raise
        finally:ctx.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,default=Path('browser-qa/v12'))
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
