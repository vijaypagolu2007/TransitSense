"""Optional actual Chromium keyboard/ARIA gate, isolated local fixture.

No live/model calls, no real transit claim, no physical screen reader claim.
Run from project root: python scripts/verify_v180_keyboard_browser.py --channel msedge
"""
import argparse,json
from pathlib import Path
from playwright.sync_api import sync_playwright
from verify_v80_agent_browser import service,open_agent
from verify_browser import start_page,select_journey_type,wait_action,choose_stop,no_overflow
from ui_fixture import server_context


def active(page):return page.evaluate('()=>document.activeElement.id')
def skip(page,target):
    page.locator('#skip-main').focus();page.keyboard.press('Enter')
    assert active(page)==target,(target,active(page))
def gate(browser,out,size,scheme):
    stem=f'{size[0]}x{size[1]}-{scheme}';phone=size[0]<=540
    with service(False) as (svc,calls,models,requests,ctrl,revision),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,scheme)
        try:
            assert page.evaluate("()=>matchMedia('(prefers-reduced-motion: reduce)').matches")
            assert page.get_by_role('region',name='Geographical transit map').count()==1
            assert page.locator('#map').get_attribute('aria-describedby')=='map-keyboard-help'
            assert 'Arrow keys pan' in page.locator('#map-keyboard-help').text_content()
            assert page.locator('#map').get_attribute('tabindex')==('-1' if phone else '0')
            assert page.locator('.map-actions').is_visible() is (not phone)
            page.keyboard.press('Tab');assert active(page)=='skip-main'
            if phone:
                # Complete sequential traversal: no covered map controls,
                # even when focus wraps around to the top.
                for _ in range(30):
                    page.keyboard.press('Tab')
                    assert active(page) not in {'map','zoom-in','zoom-out','map-reset'},active(page)
                page.locator('#skip-main').focus()
            page.keyboard.press('Enter');assert active(page)=='search-title'
            page.locator('#toggle-search').focus();page.keyboard.press('Enter')
            assert page.locator('.map-actions').is_visible() and page.locator('#map').get_attribute('tabindex')=='0'
            page.locator('#skip-main').focus();page.keyboard.press('Tab');assert active(page)=='map'
            for ident in ('zoom-in','zoom-out','map-reset'):
                assert page.locator('#'+ident).evaluate('e=>{const r=e.getBoundingClientRect(),h=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return h===e||e.contains(h)}'),ident
            skip(page,'search-title');assert not page.locator('#search-body').is_hidden()
            assert page.locator('.map-actions').is_visible() is (not phone)
            page.locator('#saved-tab').click();assert active(page)=='saved-title';assert page.locator('#skip-main').inner_text()=='Skip to saved trips';skip(page,'saved-title')
            page.locator('#live-tab').click();assert active(page)=='search-title';skip(page,'search-title')
            select_journey_type(page, 'bus')
            # Keyboard search focuses the first result, then exact selection.
            page.locator('#origin-query').fill('Fixture origin');page.locator('#origin-query').focus()
            with page.expect_response(lambda r:r.url.endswith('/api/search')):page.keyboard.press('Enter')
            page.wait_for_function("()=>document.activeElement.classList.contains('stop-choice')")
            page.keyboard.press('Enter');assert active(page)=='origin-query'
            choose_stop(page,'destination','Fixture destination')
            button=page.locator('#check-button');button.focus()
            with page.expect_response(lambda r:r.url.endswith('/api/plan')):page.keyboard.press('Enter')
            page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
            assert page.evaluate("()=>document.activeElement.classList.contains('sheet-summary')"),(stem,'journey focus',active(page))
            # Modal is native; don't regress focus return, close, or semantic names.
            page.locator('#settings-live').click();assert active(page)=='settings-close'
            assert page.get_by_role('dialog',name='Settings').count()==1
            page.keyboard.press('Escape');assert active(page)=='settings-live'
            page.screenshot(path=str(out/(stem+'-journey.png')),animations='disabled')
            page.locator('#agent-tab').click()
            assert page.locator('#skip-main').inner_text()=='Skip to journey updates';skip(page,'agent-title')
            open_agent(page)
            page.locator('#auto-agent-run').focus()
            with page.expect_response(lambda r:r.url.endswith('/api/auto-commute-agent')):page.keyboard.press('Enter')
            page.wait_for_function("()=>document.querySelector('#auto-agent-output').getAttribute('aria-busy')==='false'")
            assert active(page)=='auto-agent-output',(stem,'answer focus',active(page))
            assert page.get_by_role('region',name='Commute answer').count()==1
            page.screenshot(path=str(out/(stem+'-agent.png')),animations='disabled')
            # While the response is withheld, move focus without changing the
            # request scope. The answer can render but must not steal focus.
            for redirect in ('focus','page'):
                held=[];pattern='**/api/auto-commute-agent'
                def pause(route):held.append(route)
                page.route(pattern,pause)
                try:
                    page.locator('#auto-agent-run').click()
                    for _ in range(40):
                        if held:break
                        page.wait_for_timeout(50)
                    assert len(held)==1
                    if redirect=='focus':page.locator('#auto-agent-focus').focus();expected='auto-agent-focus'
                    else:
                        page.keyboard.press('Escape')
                        page.locator('#saved-tab').click();expected='saved-title'
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-commute-agent')):held[0].continue_()
                    page.wait_for_function("()=>document.querySelector('#auto-agent-output').getAttribute('aria-busy')==='false'")
                    assert active(page)==expected,(redirect,active(page),expected)
                    if redirect=='page':assert page.locator('#auto-agent-output article.assistant-result').count()==0
                finally:page.unroute(pattern,pause)
            no_overflow(page,stem)
            assert not calls and not models and not attempted and not errors,(calls,models,attempted,errors)
            (out/(stem+'-saved.aria.txt')).write_text(page.locator('body').aria_snapshot(),encoding='utf-8')
            print('PASS',stem,flush=True);return {'viewport':size,'scheme':scheme,'status':'pass','provider_fixture_calls':len(calls),'model_calls':len(models),'external_requests':len(attempted),'page_errors':len(errors),'memory_unchanged':True,'stale_responses_discarded':1,'focus_redirects_preserved':2,'reduced_motion':True,'hidden_map_controls_unreachable':phone,'map_controls_restored':True,'keyboard_search_pass':True,'journey_result_focus':True,'agent_result_focus':True,'settings_focus_restored':True}
        finally:ctx.close()


def main():
    p=argparse.ArgumentParser();p.add_argument('--executable');p.add_argument('--channel');p.add_argument('--output',type=Path,default=Path('browser-qa/v180'));a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        kwargs={'headless':True,'args':['--disable-webgl']}
        if a.executable:kwargs['executable_path']=a.executable
        elif a.channel:kwargs['channel']=a.channel
        browser=pw.chromium.launch(**kwargs)
        reports=[gate(browser,a.output,size,scheme) for size,scheme in [((320,568),'light'),((375,812),'dark'),((1440,900),'light')]]
        browser.close()
    (a.output/'report.json').write_text(json.dumps(reports,indent=2))

if __name__=='__main__':main()
