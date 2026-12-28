"""Actual Chromium and loopback API, fixture-only provider."""
from pathlib import Path
from playwright.sync_api import expect
import argparse
from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from verify_v23_walk_transfer_browser import select_main
from test_v40_integration_qa import decision_fixture
from transitsense import evidence

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with decision_fixture() as (svc,c,calls,state),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size);posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            select_main(page);assert page.locator('#walk-transfer-live').is_enabled()
            touch_targets(page,['#walk-transfer-auto','#walk-transfer-live','#walk-transfer-save']);no_overflow(page,stem)
            schedule=wait_action(page,'#walk-transfer-auto','auto-bus-walk-transfer')
            assert schedule['status']=='ok' and not calls and not svc.memory_db.exists()
            r=wait_action(page,'#walk-transfer-live','auto-bus-decision')
            assert r['decision']['state']=='alternative_recommended',r
            assert r['decision']['schedule_best_index']==0 and r['decision']['recommended_index']==1
            assert len(calls)==2 and set(calls)=={evidence.POSITIONS,evidence.UPDATES}
            assert not svc.memory_db.exists()
            text=page.locator('#walk-transfer-output').inner_text()
            assert 'PRIVATE-' not in text and 'Provider reports cancellation' in text and 'Schedule choice' in text and 'Evidence-backed choice' in text and 'Alternative service unverified' in text,text
            page.locator('.auto-decision-summary').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-decision.png')))
            # Both visual choices remain explicit schedule geometries.
            page.locator('.walk-transfer-option[data-option-kind=walking_change] .walk-transfer-view').first.click()
            m=page.locator('#map')
            assert (m.get_attribute('data-route-shape-legs'),m.get_attribute('data-walk-legs'),m.get_attribute('data-live-markers'))==('2','1','0')
            assert m.get_attribute('data-route-schematic-legs')=='0'
            assert set(m.locator('[data-transfer-role]').all_text_contents())=={'Alight','Board'}
            roles=m.locator('[data-transfer-role]').all()
            a,b=[x.bounding_box() for x in roles]
            assert not (a['x']<b['x']+b['width'] and a['x']+a['width']>b['x'] and a['y']<b['y']+b['height'] and a['y']+a['height']>b['y'])
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-walking-map.png')))
            page.locator('#toggle-search').click()
            page.locator('.walk-transfer-option[data-option-kind=direct] .walk-transfer-view').first.click()
            assert (m.get_attribute('data-route-shape-legs'),m.get_attribute('data-walk-legs'),m.get_attribute('data-live-markers'))==('1','0','0')
            page.locator('#toggle-search').click()
            n=len(posted)
            page.locator('#walk-transfer-save').click()
            assert page.locator('#auto-save-name').is_visible() and not svc.memory_db.exists()
            assert not any(a in ('list-auto-commutes','save-auto-commute','check-auto-commute') for a,_ in posted[n:])
            assert page.locator('#auto-save-depart').input_value()=='08:00'
            page.locator('#auto-save-name').fill('Fixture commute')
            touch_targets(page,['#auto-save-button','#auto-profile-refresh'])
            saved=wait_action(page,'#auto-save-button','save-auto-commute');p=saved['profile']
            expect(page.locator("#auto-profile-select")).to_have_value("Fixture commute")
            assert svc.memory_db.exists()
            assert not page.locator('#auto-profile-remember').is_checked()
            n=len(calls)
            s=wait_action(page,'#auto-profile-check','check-auto-commute')
            assert s['decision']['state']=='schedule_only',s
            assert len(calls)==n
            assert [v for a,v in posted if a=='check-auto-commute'][-1]['remember'] is False
            h=wait_action(page,'#auto-profile-history','auto-commute-history');assert h['history']==[]
            page.locator('#auto-profile-remember').check()
            d=wait_action(page,'#auto-profile-live','check-auto-commute')
            assert d['decision']['state']=='alternative_recommended',d
            assert [v for a,v in posted if a=='check-auto-commute'][-1]['remember'] is True
            assert not page.locator('#auto-profile-remember').is_checked()
            page.locator('#auto-profile-output').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-saved-decision.png')))
            h=wait_action(page,'#auto-profile-history','auto-commute-history');assert len(h['history'])==1,h
            hist=page.locator('#auto-profile-history-output').inner_text()
            assert 'Historical only' in hist and 'PRIVATE-' not in hist,hist
            page.locator('#auto-profile-history-output').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-history.png')))
            # Direct external revision replacement simulates second local tab; stale UI must not fetch.
            new=svc.dispatch('save-auto-commute',{'name':p['name'],'expected_revision':p['revision'],'origin_id':'A','destination_id':'B','depart_time':'08:01','arrive_by':'09:15'})['profile']
            assert new['revision']!=p['revision']
            n=len(calls);bad=wait_action(page,'#auto-profile-live','check-auto-commute')
            assert bad['status']=='invalid_request' and len(calls)==n,bad
            r=wait_action(page,'#auto-profile-refresh','list-auto-commutes');assert r['profiles'][0]['revision']==new['revision']
            page.once('dialog',lambda d:d.accept());f=wait_action(page,'#auto-profile-forget','forget-auto-commute');assert f['forgotten']
            expect(page.locator("#auto-profile-select")).to_have_value("")
            assert svc.dispatch('list-auto-commutes',{})['profiles']==[]
            assert not attempted and not errors,(attempted,errors)
            no_overflow(page,stem);navbar_visible(page,stem)
            print('PASS',stem,'schedule vs live choice, exact disruption, real shapes+walk, explicit save/remember/history/revision/forget, no external traffic',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable',required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[]);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path=a.executable,headless=True,args=['--disable-webgl'])
        try:
            for size in [tuple(map(int,s.split('x'))) for s in a.viewport] or [(375,812),(320,568),(1440,900)]:run(b,a.output,size)
        finally:b.close()
