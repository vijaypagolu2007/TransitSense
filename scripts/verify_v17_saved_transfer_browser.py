"""Actual Chromium verification of saved mapped transfer profile and foreground watch."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from test_v17_integration import saved_transfer_fixture
from test_v16_transfer_qa import verify_journey
from test_v12_point_qa import AT

def run(browser,out,size,first=False):
    stem=f'{size[0]}x{size[1]}'
    with saved_transfer_fixture() as (svc,f,c,calls,state),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            select_journey_type(page, 'multimodal')
            for side,name in [('origin','Fixture West Hall'),('destination','Fixture East Hall')]:
                page.locator('#'+side+'-query').fill(name)
                response=wait_action(page,'#search-'+side,'places')
                assert response['status']=='ok'
                page.locator('#search-results .place-choice').filter(has_text=name).first.click()
            for side,name in [('origin','Fixture West Hall'),('destination','Fixture East Hall')]:
                response=wait_action(page,'#access-'+side,'access-points')
                assert response['status']=='ok' and response['candidates'],response
                assert page.locator('#'+side+'-query').input_value()==name
                if side=='origin':
                    page.locator('#search-results .access-preview-button').first.click()
                    page.wait_for_function("()=>document.querySelector('.ts-map-access-preview')!==null")
                    page.screenshot(path=str(out/(stem+'-mapped-preview.png')))
                    page.locator('#toggle-search').click()
                page.locator('#search-results .access-choice').first.click()
            assert page.locator('#point-network').is_disabled()
            assert page.locator('#swap-stops').is_disabled()
            page.locator('#trip-options summary').click()
            page.locator('#bus-transfer-opt-in').check()
            page.locator('#depart-at').fill(AT[:16])
            page.locator('#arrive-by').fill('09:15')
            page.locator('#trip-options summary').click()
            result=wait_action(page,'#check-button','multimodal')
            assert result['status']=='ok',result
            verify_journey(result['journeys'][0])
            assert not calls and not svc.memory_db.exists()
            page.locator('#saved-tab').click()
            page.locator('#commute-name').fill('Fixture Transfer')
            page.locator('#default-depart').fill('08:00')
            page.locator('#save-arrive-by').fill('09:15')
            assert page.locator('#save-button').is_enabled()
            page.locator('#save-selection-caption').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-save-scope.png')))
            saved=wait_action(page,'#save-button','save-point-commute')
            assert saved['status']=='ok',saved
            p=saved['commute'];memory=svc.memory_db.read_bytes()
            assert p['network']=='bus_only' and p['bus_transfers']==1
            assert len(p['access_points'])==2
            page.wait_for_function("()=>document.querySelector('#commute-select').value.includes('Fixture Transfer')")
            text=page.locator('#commute-summary').inner_text()
            for required in ('Fixture West Hall','Fixture East Hall','gap excluded','bus change'):
                assert required in text,text
            assert not calls
            page.locator('#commute-summary').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-saved-profile.png')))
            before=len(posted)
            page.locator('#open-commute').click()
            assert not [x for x in posted[before:] if x[0] in ('check-point-commute','multimodal','watch-start','watch-refresh','save-point-commute')]
            assert page.locator('#point-network').input_value()=='bus_only'
            assert page.locator('#point-network').is_disabled() and page.locator('#swap-stops').is_disabled()
            assert page.locator('#bus-transfer-opt-in').is_checked()
            assert 'Fixture West Hall' in page.locator('#selection-summary').inner_text()
            assert 'Fixture East Hall' in page.locator('#selection-summary').inner_text()
            assert page.locator('#origin-query').input_value()==p['origin']['name']
            assert page.locator('#destination-query').input_value()==p['destination']['name']
            page.screenshot(path=str(out/(stem+'-reopened-scope.png')))
            read=wait_action(page,'#check-button','check-point-commute')
            assert read['status']=='ok',read
            verify_journey(read['journeys'][0])
            assert not calls and svc.memory_db.read_bytes()==memory
            assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-reopened-map.png')))
            page.locator('#saved-tab').click()
            page.locator('#commute-select').select_option('point:Fixture Transfer')
            page.locator('#watch-panel').wait_for(state='visible')
            page.clock.install(time=c.wall)
            page.locator('#watch-depart-at').fill(AT[:16])
            assert page.locator('#watch-start').is_enabled()
            with page.expect_response(lambda r:r.url.endswith('/api/watch-refresh'),timeout=25000) as initial:
                page.locator('#watch-start').click()
            a=initial.value.json();assert a['status']=='ok',a
            assert a['result']['decision']['recommended_index']==0
            verify_journey(a['result']['journeys'][0])
            page.locator('#watch-current').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-watch-first.png')))
            state['cancel']=('FIRST','route1','08:05:00') if first else ('SECOND','route2','08:25:00')
            c.advance(60)
            with page.expect_response(lambda r:r.url.endswith('/api/watch-refresh'),timeout=25000) as second:
                page.clock.fast_forward(61000)
            b=second.value.json();assert b['status']=='ok',b
            assert b['result']['decision']['recommended_index'] is None,b['result']['decision']
            page.wait_for_function("()=>/disruption|cancel/i.test(document.querySelector('#watch-timeline').textContent)")
            no_overflow(page,stem);navbar_visible(page,stem);touch_targets(page,['#watch-stop'])
            page.locator('#watch-current').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-watch-cancellation.png')))
            count=len(calls)
            with page.expect_response(lambda r:r.url.endswith('/api/watch-stop'),timeout=10000):
                page.locator('#watch-stop').click()
            c.advance(120);page.clock.fast_forward(121000)
            assert len(calls)==count
            assert svc.memory_db.read_bytes()==memory
            assert svc.dispatch('point-history',{'name':p['name']})['history']==[]
            if size[0]==375:
                # Only this deliberate action may write a history record.
                page.locator('#open-commute').click()
                verified=wait_action(page,'#check-button','check-point-commute')
                assert verified['status']=='ok'
                page.locator('#view-evidence').click()
                assert page.locator('#remember-button').is_enabled()
                remembered=wait_action(page,'#remember-button','check-point-commute')
                assert remembered['remember_result']['recorded'],remembered
                assert len(svc.dispatch('point-history',{'name':p['name']})['history'])==1
                if page.locator('#journey-sheet').get_attribute('data-expanded')!='true':page.locator('#view-evidence').click()
                page.locator('#memory-output').scroll_into_view_if_needed()
                text=page.locator('#memory-output').inner_text()
                assert remembered['observation_change']['reason'] in text,text
                assert 'historical' in text.casefold()
                page.screenshot(path=str(out/(stem+'-explicit-history.png')))
                page.locator('#toggle-search').click()
                compared=wait_action(page,'#check-button','check-point-commute')
                assert compared['observation_change']['reason']
                page.locator('#view-evidence').click()
                page.locator('#memory-output').scroll_into_view_if_needed()
                text=page.locator('#memory-output').inner_text()
                assert compared['observation_change']['reason'] in text,text
                assert len(svc.dispatch('point-history',{'name':p['name']})['history'])==1
                page.screenshot(path=str(out/(stem+'-history-comparison.png')))
            assert not attempted and not errors,(attempted,errors)
            print('PASS',stem,'explicit mapped save, exact restored profile and route, explicit watch, cancelled leg, stopped; no implicit writes/model or external calls',flush=True)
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
            for i,size in enumerate(sizes):run(b,args.output,size,i==1)
        finally:b.close()
if __name__=='__main__':main()
