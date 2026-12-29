"""Optional actual Chromium stress UI visual/keyboard gate.
Controlled local fixtures only; no actual provider/model or memory writes.
This gate is distinct from the Node real-app/HTTP gate. Requires Chromium.
"""
from pathlib import Path
import argparse,json
from playwright.sync_api import sync_playwright
from verify_v70_point_browser import service as point_service,select_point,prefs,expand_search
from verify_v80_agent_browser import service as exact_service,PROFILE
from verify_browser import start_page,select_journey_type,wait_action,choose_stop,no_overflow,navbar_visible,touch_targets
from ui_fixture import server_context


def keyboard_action(page,ident,endpoint):
    button=page.locator('#'+ident);button.scroll_into_view_if_needed();button.focus()
    with page.expect_response(lambda r:r.url.endswith('/api/'+endpoint)) as response:page.keyboard.press('Enter')
    result=response.value.json();page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
    assert result['schedule_stress']['status']=='ok',result
    return result


def report(page,ident):
    out=page.locator('#'+ident);assert out.is_visible();assert out.locator('.stress-scenario').count()==4
    assert 'not a forecast, ETA or probability' in out.inner_text()
    assert '+15 min hypothetical' in out.inner_text();out.scroll_into_view_if_needed()
    return out


def gate(browser,out,size,scheme):
    stem=f'{size[0]}x{size[1]}-{scheme}'
    with point_service() as (svc,calls),server_context(svc) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,size,scheme)
        try:
            select_journey_type(page, 'auto_point_bus')
            select_point(page,'origin','Origin Terminal','public_place');select_point(page,'destination','Destination Terminal','public_place')
            prefs(page,True,'15:00');base=wait_action(page,'#check-button','auto-point-bus');assert 'schedule_stress' not in base
            expand_search(page);page.locator('#trip-options summary').click()
            touch_targets(page,['#point-stress-check']);keyboard_action(page,'point-stress-check','auto-point-bus')
            if page.locator('#sheet-detail').is_hidden():
                assert page.locator('#view-evidence').inner_text()=='View delay comparison';page.locator('#view-evidence').click()
            report(page,'point-stress-output');no_overflow(page,stem);navbar_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-point.png')),animations='disabled')
            assert not calls and not attempted and not errors and not svc.memory_db.exists()
        finally:ctx.close()
    with exact_service(False) as (svc,calls,models,requests,ctrl,revision),server_context(svc) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,size,scheme)
        try:
            select_journey_type(page, 'bus')
            choose_stop(page,'origin','Fixture origin');choose_stop(page,'destination','Fixture destination')
            page.locator('#trip-options summary').click();page.locator('#depart-at').fill('2026-12-25T14:00');page.locator('#arrive-by').fill('18:00');page.locator('#trip-options summary').click()
            page.locator('#walk-transfer-panel > summary').click();page.locator('#walk-transfer-panel .stress-action summary').click()
            touch_targets(page,['#walk-transfer-stress']);keyboard_action(page,'walk-transfer-stress','auto-bus-decision');report(page,'walk-transfer-stress-output')
            assert page.evaluate('()=>document.activeElement.id')=='walk-transfer-stress-output'
            no_overflow(page,stem);navbar_visible(page,stem);page.screenshot(path=str(out/(stem+'-exact.png')),animations='disabled')
            page.locator('#saved-tab').click();page.locator('#auto-profile-panel > summary').click();wait_action(page,'#auto-profile-refresh','list-auto-commutes');page.locator('#auto-profile-select').select_option(PROFILE)
            page.locator('#auto-profile-stress-panel > summary').click();page.locator('#auto-profile-remember').check();assert page.locator('#auto-profile-stress').is_disabled();page.locator('#auto-profile-remember').uncheck()
            touch_targets(page,['#auto-profile-stress']);keyboard_action(page,'auto-profile-stress','check-auto-commute');report(page,'auto-profile-stress-output')
            assert page.evaluate('()=>document.activeElement.id')=='auto-profile-stress-output'
            no_overflow(page,stem);navbar_visible(page,stem);page.screenshot(path=str(out/(stem+'-saved.png')),animations='disabled')
            assert not calls and not models and not requests and not attempted and not errors
        finally:ctx.close()
    print('PASS',stem,flush=True);return {'viewport':size,'scheme':scheme,'status':'pass','provider_calls':0,'model_calls':0,'external_requests':0,'page_errors':0,'memory_unchanged':True}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel');p.add_argument('--output',type=Path,default=Path('browser-qa/v280'));a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        opts={'args':['--disable-webgl']};opts.update({'executable_path':a.executable} if a.executable else {'channel':a.channel} if a.channel else {})
        browser=pw.chromium.launch(**opts)
        try:rows=[gate(browser,a.output,size,scheme) for size,scheme in [((320,568),'light'),((375,812),'dark'),((1440,900),'light')]]
        finally:browser.close()
    (a.output/'report.json').write_text(json.dumps(rows,indent=2))
