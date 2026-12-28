"""Actual local Chromium/Edge acceptance of V7 automatic place-to-point UI.

Synthetic schedule, catalog and directed walking graph fixtures only. Bundled
real geographic map; no external requests/model calls/memory writes. Explicit
live layer uses controlled payloads, never a real transit authority.
"""
from contextlib import closing
from pathlib import Path
from contextlib import contextmanager
import argparse
import json
import sqlite3
import tempfile
from unittest.mock import patch

from ui_fixture import server_context
from verify_browser import start_page,wait_action,no_overflow,navbar_visible,map_credit_visible
from test_v70_point_bus_auto import PointAutoTests, AT, ORIGIN, DEST, STOPS, seconds
from transitsense.console import ConsoleService
from transitsense import map_snapshot

@contextmanager
def service():
    f=PointAutoTests();f.setUp()
    try:
        f.trip('DIRECT','R3',[('O',seconds(14,6)),('D',seconds(15,10))])
        f.conn.execute("UPDATE stops SET name='Origin Terminal' WHERE stop_id='O'")
        f.conn.execute("UPDATE stops SET name='Destination Terminal' WHERE stop_id='D'")
        f.conn.commit()
        with tempfile.TemporaryDirectory() as root:
            work=Path(root);index=work/'index';index.mkdir()
            with closing(sqlite3.connect(index/'bus.sqlite3')) as file, file:f.conn.backup(file)
            calls=[]
            epoch=int(AT.timestamp())
            def fetch(url):
                calls.append(url)
                if url==map_snapshot.BUS_STATUS:return {'ok':True,'feed_time':epoch-5}
                if url==map_snapshot.POSITIONS:
                    return {'header':{'timestamp':epoch-5,'feedVersion':'fixture-v70'},'entity':[
                       {'id':'CONTROLLED-BUS','vehicle':{'timestamp':epoch-5,'position':{'latitude':17.395,'longitude':78.5},'trip':{'routeId':'R1'}}}]}
                raise AssertionError('Unexpected provider request')
            def model(*a,**kw):raise AssertionError('Unexpected model call')
            svc=ConsoleService(index,work/'memory.sqlite3',walk_dir=Path(f.tmp.name),
                               shape_dir=work/'absent-shapes',clock=lambda:AT,model_factory=model)
            entries=[
                {'name':'Origin Terminal','lat':ORIGIN['lat'],'lon':ORIGIN['lon']},
                {'name':'Destination Terminal','lat':DEST['lat'],'lon':DEST['lon']},
                {'name':'Disconnected Place','lat':17.55,'lon':78.6}]
            def places_search(query,limit):
                return [{**p,'kind':'landmark','coordinate_basis':'representative_point','source':'Controlled public point catalog','source_date':'2026-12-25'}
                        for p in entries if query.casefold() in p['name'].casefold()][:limit]
            with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.places.search_places',side_effect=places_search):
                yield svc,calls
            assert not svc.memory_db.exists()
    finally:f.doCleanups()


def expand_search(page):
    if page.locator('#search-body').is_hidden():page.locator('#toggle-search').click()

def select_point(page,side,name,kind):
    expand_search(page)
    page.locator('#'+side+'-query').fill(name)
    reply=wait_action(page,'#search-'+side,'point-catalog')
    assert reply['status']=='ok'
    choices=page.locator('#search-results button.place-choice')
    candidates=choices.filter(has_text='Public place' if kind=='public_place' else 'Indexed bus stop')
    assert candidates.count()==1,(name,kind,candidates.count(),reply)
    candidates.first.click()
    assert page.locator('#'+side+'-query').input_value()==name
    return reply

def prefs(page,transfer,deadline='15:00'):
    expand_search(page)
    if page.locator('#trip-options').get_attribute('open') is None:page.locator('#trip-options summary').click()
    page.locator('#depart-at').fill('2026-12-25T14:00')
    page.locator('#arrive-by').fill(deadline)
    page.locator('#bus-transfer-opt-in').set_checked(transfer)
    page.locator('#trip-options summary').click()


def check(browser,out,size,scheme):
    stem=f'{size[0]}x{size[1]}-{scheme}'
    with service() as (svc,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        reqs=[]
        page.on('request',lambda req:reqs.append((req.url.rsplit('/',1)[-1],req.post_data_json))
                if req.method=='POST' and '/api/' in req.url else None)
        try:
            page.locator('#commute-mode').select_option('auto_point_bus')
            assert page.locator('#search-kind').is_hidden() and page.locator('#point-network-label').is_hidden()
            assert not page.locator('#bus-transfer-opt-in').is_checked()
            assert 'schedule' in page.locator('#index-indicator').inner_text().lower()
            page.screenshot(path=str(out/(stem+'-mode.png')),animations='disabled')
            cat=select_point(page,'origin','Origin Terminal','public_place')
            assert {c['entry_type'] for c in cat['candidates']}=={'public_place','indexed_bus_stop'}
            select_point(page,'destination','Destination Terminal','public_place')
            prefs(page,False)
            assert page.locator('#check-button').is_visible() and page.locator('#check-button').is_enabled()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-place-planner.png')),animations='disabled')
            direct=wait_action(page,'#check-button','auto-point-bus')
            assert direct['status']=='ok' and direct['recommended_index'] is None,direct
            assert not direct['live_requested'] and not direct['saved_profile'] and direct['allow_transfer'] is False
            assert not calls, calls
            assert page.locator('#save-trip-shortcut').is_hidden()
            page.locator('#view-evidence').click()
            assert 'No checked journey fits deadline' in page.locator('#decision-output').inner_text()
            assert page.locator('#remember-button').is_hidden() and page.locator('#refresh-evidence').is_hidden()
            assert 'Temporary schedule check' in page.locator('#memory-output').inner_text()
            page.locator('#expand-sheet').click()
            prefs(page,True)
            result=wait_action(page,'#check-button','auto-point-bus')
            assert result['status']=='ok' and result['recommended_index'] is not None,result
            assert result['allow_transfer'] is True and not result['live_requested']
            j=result['journeys'][result['recommended_index']]
            assert len(j['legs'])==2 and [x['kind'] for x in j['walks']]==['access','transfer','egress']
            assert all(x['type']=='osm_pedestrian_path' for x in j['walks'])
            assert not calls, calls
            page.wait_for_function("()=>document.querySelector('#journey-title').textContent.includes('1 bus change')")
            assert 'Change on foot' in page.locator('#journey-summary').inner_text()
            assert page.locator('polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]').count()==3
            assert page.locator('polyline.ts-map-route[data-geometry-type=gtfs_shape]').count()==0
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-mapped-transfer.png')),animations='disabled')
            page.locator('#view-evidence').click()
            schedule=page.locator('#schedule-output')
            for label in ('Access walk','Transfer walk','Egress walk','Estimated wait after mapped transfer'):
                assert label in schedule.inner_text(),label
            page.screenshot(path=str(out/(stem+'-journey-details.png')),animations='disabled')
            page.locator('#expand-sheet').click()
            # Live marker opt-in is separate from all schedule checks, only
            # the two explicitly selected route IDs cross the map API.
            live=wait_action(page,'#live-opt-in','map-snapshot')
            assert calls==list(map_snapshot.SOURCES),calls
            assert {v['route_id'] for v in live['observations']}=={'R1'}
            sent=[v for a,v in reqs if a=='map-snapshot'][-1]
            assert set(sent['route_ids'])=={'R1','R2'} and sent['live'] is True
            page.locator('#live-opt-in').click()
            assert page.locator('#map').get_attribute('data-live-markers')=='0'
            # Same catalog names, distinct stop results: no fabricated zero walk.
            select_point(page,'origin','Origin Terminal','indexed_bus_stop')
            select_point(page,'destination','Destination Terminal','indexed_bus_stop')
            prefs(page,True)
            exact=wait_action(page,'#check-button','auto-point-bus')
            assert exact['status']=='ok'
            j=exact['journeys'][exact['recommended_index']]
            assert j['walks'][0]['type']==j['walks'][-1]['type']=='exact_indexed_stop'
            assert j['walks'][0]['path']==j['walks'][-1]['path']==[]
            assert 'At boarding stop' in page.locator('#journey-summary').inner_text()
            assert page.locator('polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]').count()==1
            page.locator('#view-evidence').click()
            assert 'Boarding point' in schedule.inner_text() and 'Alighting point' in schedule.inner_text()
            assert 'No walking path' in schedule.inner_text()
            page.screenshot(path=str(out/(stem+'-exact-stop-details.png')),animations='disabled')
            page.locator('#expand-sheet').click()
            page.locator('#saved-tab').click();assert page.locator('#save-button').is_disabled()
            page.locator('#save-form').evaluate("e=>e.dispatchEvent(new Event('submit',{cancelable:true,bubbles:true}))")
            assert not any(a in ('save','save-point-commute','watch-start','ask') for a,_ in reqs),reqs
            page.locator('#live-tab').click()
            select_point(page,'destination','Disconnected Place','public_place')
            prefs(page,True)
            absent=wait_action(page,'#check-button','auto-point-bus')
            assert absent['status'] in ('no_route','partial_no_option') and not absent['journeys'],absent
            assert page.locator('#live-opt-in').is_disabled()
            assert page.locator('#map').get_attribute('data-live-markers')=='0'
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-unsupported.png')),animations='disabled')
            expand_search(page);page.locator('#commute-mode').select_option('bus')
            assert page.locator('#search-kind').is_visible()
            page.locator('#origin-query').fill('Origin Terminal')
            legacy=wait_action(page,'#search-origin','search');assert any(x['name']=='Origin Terminal' for x in legacy['candidates'])
            # Deliberately dispatch a scope change while a real loopback
            # response is withheld; disabled controls normally prevent this,
            # but the client must still discard stale async work.
            for field in ('commute-mode','origin-query','depart-at'):
                page.locator('#commute-mode').select_option('auto_point_bus')
                assert not page.locator('#bus-transfer-opt-in').is_checked()
                select_point(page,'origin','Origin Terminal','public_place')
                select_point(page,'destination','Destination Terminal','public_place')
                prefs(page,True)
                held=[]
                pattern='**/api/auto-point-bus'
                def pause(route):held.append(route)
                page.route(pattern,pause)
                try:
                    page.locator('#check-button').click()
                    for _ in range(40):
                        if held:break
                        page.wait_for_timeout(50)
                    assert len(held)==1
                    value={'commute-mode':'bus','origin-query':'Changed point','depart-at':'2026-12-25T14:10'}[field]
                    page.evaluate("""([id,value])=>{const e=document.getElementById(id);e.value=value;e.dispatchEvent(new Event(id==='origin-query'?'input':'change',{bubbles:true}));}""",[field,value])
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-point-bus'),timeout=15000):
                        held[0].continue_()
                    page.wait_for_function("()=>document.querySelector('#main').getAttribute('aria-busy')==='false'")
                    assert page.locator('#journey-sheet').is_hidden() and page.locator('#live-opt-in').is_disabled()
                    assert page.locator('#map').get_attribute('data-live-markers')=='0'
                finally:page.unroute(pattern,pause)
                if page.locator('#commute-mode').input_value()=='auto_point_bus':
                    page.locator('#commute-mode').select_option('bus')
            assert calls==list(map_snapshot.SOURCES)
            assert not attempted and not errors and not svc.memory_db.exists(),(attempted,errors)
            for action,payload in reqs:
                if action=='auto-point-bus':
                    assert set(payload)<= {'origin','destination','depart_at','arrive_by','allow_transfer','snap_screening'},payload
                    assert payload.get('snap_screening') is True,payload
                    assert all(set(payload[k])=={'lat','lon','name'} for k in ('origin','destination'))
            print('PASS',stem,'typed local catalog, direct late, walking change, exact indexed endpoints, unsupported route, transient guard, explicit route-only live layer, legacy mode',flush=True)
            return {'viewport':stem,'auto_point_requests':sum(a=='auto-point-bus' for a,_ in reqs),
                    'explicit_map_fixture_requests':len(calls),'external_requests':len(attempted),'memory_file_created':svc.memory_db.exists()}
        except BaseException:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable');parser.add_argument('--channel',default='msedge')
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--viewport',action='append',default=[])
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    cases=[((320,568),'light'),((375,812),'dark'),((1440,900),'light')]
    if args.viewport:
        cases=[]
        for value in args.viewport:
            size,_,scheme=value.partition(':')
            cases.append((tuple(map(int,size.split('x'))),scheme or 'light'))
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        opts={'headless':True,'args':['--disable-webgl']}
        opts.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
        browser=pw.chromium.launch(**opts)
        try:rows=[check(browser,args.output,size,scheme) for size,scheme in cases]
        finally:browser.close()
    (args.output/'report.json').write_text(json.dumps({'label':'Simulated viewports, controlled fixture routes, local bundled street map', 'viewports':rows},indent=2)+'\n',encoding='utf-8')

if __name__=='__main__':main()
