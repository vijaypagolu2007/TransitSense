"""Actual Chromium QA: explicit public mapped access-point selection.

Fictional landmark anchors and directed/indexed bus+metro data.
No external or real provider/model calls. No implicit memory.
"""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page,no_overflow,navbar_visible,map_credit_visible,touch_targets,wait_action
from test_v15_access_qa import access_fixture,LANDMARKS


def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    with access_fixture() as (svc,f,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            select_journey_type(page, 'multimodal')
            for side,name in [('origin','Fixture West Hall'),('destination','Fixture East Hall')]:
                page.locator('#'+side+'-query').fill(name)
                result=wait_action(page,'#search-'+side,'places')
                assert result['status']=='ok',result
                page.locator('#search-results .place-choice').filter(has_text=name).first.click()
                assert page.locator('#'+side+'-query').input_value()==name
            assert not any(a=='access-points' for a,_ in posted),'Named selection alone silently requested replacement candidates'
            assert not any(a=='multimodal' for a,_ in posted),'Named selection silently planned a journey'
            page.locator('#trip-options summary').click()
            page.locator('#point-network').select_option('bus_only')
            page.locator('#depart-at').fill('2026-12-25T08:00')
            page.locator('#arrive-by').fill('09:15')
            page.locator('#trip-options summary').click()
            baseline=wait_action(page,'#check-button','multimodal')
            assert baseline['status']=='no_route' and baseline['journeys']==[],baseline
            first_payload=[v for a,v in posted if a=='multimodal'][-1]
            assert first_payload['origin']['lat']==LANDMARKS['Fixture West Hall']['lat']
            assert first_payload['destination']['lat']==LANDMARKS['Fixture East Hall']['lat']
            page.screenshot(path=str(out/(stem+'-original-no-route.png')))
            chosen={}
            page.locator('#toggle-search').click()
            for side,name in [('origin','Fixture West Hall'),('destination','Fixture East Hall')]:
                control='#access-'+side
                page.locator(control).scroll_into_view_if_needed()
                touch_targets(page,[control])
                preplans=sum(a=='multimodal' for a,_ in posted)
                reply=wait_action(page,control,'access-points')
                assert reply['status']=='ok' and reply['candidates'],reply
                assert sum(a=='multimodal' for a,_ in posted)==preplans,'Suggestions silently replanned'
                selected_request=[v for a,v in posted if a=='access-points'][-1]
                assert selected_request['landmark']['name']==name and selected_request['side']==side and selected_request['eligible_screening'] is True
                assert reply['coverage']['eligible_screening'] is True
                assert page.locator('#'+side+'-query').input_value()==name,'Suggestion silently replaced selected point'
                choice=page.locator('#search-results .access-choice').first
                chosen[side]=reply['candidates'][0]
                choice.scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-'+side+'-choices.png')))
                if side=='origin':
                    preview=page.locator('#search-results .access-preview-button').first
                    preview.click()
                    page.wait_for_function("()=>document.querySelector('.ts-map-access-preview')!==null")
                    assert page.locator('#origin-query').input_value()==name
                    assert sum(a=='multimodal' for a,_ in posted)==preplans
                    assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
                    page.screenshot(path=str(out/(stem+'-preview-unselected.png')))
                    page.locator('#toggle-search').click()
                choice.click()
                assert page.locator('.ts-map-access-preview').count()==0
                assert page.locator('#point-network').is_disabled()
                assert page.locator('#swap-stops').is_disabled()
                assert sum(a=='multimodal' for a,_ in posted)==preplans,'Selecting point should not auto-plan'
                assert name in page.locator('#selection-summary').inner_text(),'Original landmark label lost'
                assert page.locator('#'+side+'-query').input_value()!=name,'Selected mapped point mislabeled as original landmark'
            no_overflow(page,stem);navbar_visible(page,stem)
            page.locator('#selection-summary').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-explicit-selection.png')))
            result=wait_action(page,'#check-button','multimodal')
            assert result['status']=='ok' and result['journeys'],result
            latest=[v for a,v in posted if a=='multimodal'][-1]
            assert latest['network']=='bus_only',latest
            assert page.locator('#save-trip-shortcut').is_enabled() # v1.7 explicitly supports complete point scope
            assert page.locator('#remember-button').is_hidden() or page.locator('#remember-button').is_disabled()
            for side in ('origin','destination'):
                assert (latest[side]['lat'],latest[side]['lon'])==(chosen[side]['lat'],chosen[side]['lon'])
            assert all(j['mode']=='bus' and all(l['mode']=='bus' for l in j['legs']) for j in result['journeys'])
            assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
            assert page.locator('#map').get_attribute('data-route-shape-legs')=='0'
            assert int(page.locator('#map').get_attribute('data-walk-legs'))>=1
            for j in result['journeys']:
                for w in j['walks']:
                    assert all((p['lat'],p['lon'])!=(v['lat'],v['lon']) for v in LANDMARKS.values() for p in w['path'])
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-selected-access-route.png')))
            page.locator('#view-evidence').click()
            page.locator('#decision-output').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-selected-access-details.png')))
            assert not attempted and not errors,(attempted,errors)
            assert calls==[] and not svc.memory_db.exists()
            print('PASS',stem,'original no route, explicit access choices, bus-only plan, no invented gap, no provider/model/memory/external traffic',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-access-failure.png')))
            raise
        finally:ctx.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,default=Path('browser-qa/v15'))
    parser.add_argument('--viewport',action='append',default=[])
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    config={'headless':True,'args':['--disable-webgl']}
    config.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
    sizes=[tuple(map(int,s.split('x'))) for s in args.viewport] or [(375,812),(320,568),(1440,900)]
    with sync_playwright() as p:
        browser=p.chromium.launch(**config)
        try:
            for size in sizes:run(browser,args.output,size)
        finally:browser.close()
if __name__=='__main__':main()
