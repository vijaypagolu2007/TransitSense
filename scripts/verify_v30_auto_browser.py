"""Actual Chromium, fictional schedule+directed walking graph; no provider."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from verify_v23_walk_transfer_browser import select_main
from test_v30_integration import change_fixture

def run(browser,out,size,negative=False):
    stem=f'{size[0]}x{size[1]}'+('-no-option' if negative else '')
    with change_fixture(short_only=negative,direct=not negative) as (svc,root,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            select_main(page)
            assert page.locator('#walk-transfer-check').is_disabled()
            assert page.locator('#walk-transfer-auto').is_enabled()
            assert not any(a=='auto-bus-walk-transfer' for a,_ in posted)
            touch_targets(page,['#walk-transfer-auto']);no_overflow(page,stem);navbar_visible(page,stem)
            r=wait_action(page,'#walk-transfer-auto','auto-bus-walk-transfer')
            requests=[v for a,v in posted if a=='auto-bus-walk-transfer']
            assert requests==[{'origin_id':'A','destination_id':'B','depart_at':'2026-12-25T08:00+05:30','arrive_by':'09:15'}],requests
            assert not calls and not svc.memory_db.exists()
            content=page.locator('#walk-transfer-output')
            if negative:
                assert r['status'] in ('no_route','partial_no_option'),r
                assert page.locator('.walk-transfer-view').count()==0
                assert page.locator('#map').get_attribute('data-walk-legs')=='0'
                assert not calls and not svc.memory_db.exists()
                content.scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'.png')))
                print('PASS',stem,'no supported connection; no fabricated line',flush=True);return
            assert r['status']=='ok',r
            direct=page.locator('.walk-transfer-option[data-option-kind=direct]').first
            walk=page.locator('.walk-transfer-option[data-option-kind=walking_change]').first
            assert direct.count() and walk.count(),r
            assert 'PRIVATE-' not in content.inner_text()
            assert 'not an exhaustive' in content.inner_text()
            assert page.locator('#map').get_attribute('data-route-shape-legs')=='0'
            n=len(posted)
            direct.scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-direct-details.png')))
            direct.locator('.walk-transfer-view').click()
            m=page.locator('#map')
            assert (m.get_attribute('data-route-shape-legs'),m.get_attribute('data-walk-legs'),m.get_attribute('data-live-markers'))==('1','0','0')
            assert m.get_attribute('data-route-schematic-legs')=='0'
            page.screenshot(path=str(out/(stem+'-direct-map.png')))
            page.locator('#toggle-search').click()
            walk.locator('.walk-transfer-view').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-walking-details.png')))
            walk.locator('.walk-transfer-view').click()
            assert (m.get_attribute('data-route-shape-legs'),m.get_attribute('data-walk-legs'),m.get_attribute('data-live-markers'))==('2','1','0')
            assert m.get_attribute('data-route-schematic-legs')=='0'
            w=[j for j in r['journeys'] if j['transfers']==1][0]['walks'][0]
            line=m.locator('polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]')
            assert line.count()==1 and len(line.get_attribute('points').split())==len(w['path'])
            roles=m.locator('[data-transfer-role]')
            assert set(roles.all_text_contents())=={'Alight','Board'}
            boxes=[(e.get_attribute('data-transfer-role'),e.bounding_box()) for e in m.locator('.ts-map-label').all() if e.is_visible()]
            for i,(role,a) in enumerate(boxes):
                if not role:continue
                for k,(_,b) in enumerate(boxes):
                    if i==k or not a or not b:continue
                    overlap=max(0,min(a['x']+a['width'],b['x']+b['width'])-max(a['x'],b['x']))*max(0,min(a['y']+a['height'],b['y']+b['height'])-max(a['y'],b['y']))
                    assert overlap<=1,(role,a,b,overlap)
            assert page.locator('#live-opt-in').is_disabled()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-walking-map.png')))
            page.locator('#toggle-search').click()
            if page.locator('#trip-options').get_attribute('open') is None:page.locator('#trip-options summary').click()
            page.locator('#depart-at').fill('2026-12-25T08:01');page.locator('#depart-at').dispatch_event('change')
            assert content.inner_text()=='' and m.get_attribute('data-walk-legs')=='0'
            assert len(posted)==n
            assert not calls and not svc.memory_db.exists() and not attempted and not errors,(calls,attempted,errors)
            print('PASS',stem,'explicit auto, direct + mapped transfer, selected map only, no implicit network/model/memory, scope reset',flush=True)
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
            run(b,a.output,(375,812),True)
        finally:b.close()
