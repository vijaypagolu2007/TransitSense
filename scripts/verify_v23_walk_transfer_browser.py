"""Actual Chromium walking bus change on fictional local schedules/shapes/graph."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import start_page,select_journey_type,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets,choose_stop
from test_v23_integration import change_fixture
from test_v12_point_qa import AT

def select_main(page):
    select_journey_type(page, 'bus')
    if page.locator('#search-kind').input_value()!='stops':page.locator('#search-kind').select_option('stops')
    choose_stop(page,'origin','Origin Terminal')
    choose_stop(page,'destination','Destination Terminal')
    if page.locator('#trip-options').get_attribute('open') is None:page.locator('#trip-options summary').click()
    page.locator('#depart-at').fill(AT[:16]);page.locator('#arrive-by').fill('09:15')
    page.locator('#trip-options summary').click()
    page.locator('#walk-transfer-panel > summary').click()

def transfer_choice(page,side,name):
    page.locator('#transfer-'+side+'-query').fill(name)
    r=wait_action(page,'#transfer-'+side+'-search','search')
    assert r['status']=='ok',r
    page.locator('#transfer-'+side+'-results .stop-choice').filter(has_text=name).first.click()

def run(browser,out,size,short_only=False):
    stem=f'{size[0]}x{size[1]}'+('-short' if short_only else '')
    with change_fixture(short_only=short_only) as (svc,root,calls),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            assert page.locator('#walk-transfer-panel').is_hidden()
            select_main(page)
            page.locator("#walk-transfer-manual summary").click()
            assert page.locator('#walk-transfer-check').is_disabled()
            transfer_choice(page,'from','Alight Stop')
            assert page.locator('#walk-transfer-check').is_disabled()
            # An identical transfer stop cannot be selected.
            page.locator('#transfer-to-query').fill('Alight Stop')
            wait_action(page,'#transfer-to-search','search')
            assert page.locator('#transfer-to-results .stop-choice').count()==0
            assert page.locator('#walk-transfer-check').is_disabled()
            transfer_choice(page,'to','Board Stop')
            assert page.locator('#walk-transfer-check').is_enabled()
            assert not calls and not svc.memory_db.exists()
            assert not any(a=='bus-walk-transfer' for a,_ in posted)
            touch_targets(page,['#walk-transfer-check']);no_overflow(page,stem);navbar_visible(page,stem)
            page.locator('#walk-transfer-check').scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-four-exact-stops.png')))
            r=wait_action(page,'#walk-transfer-check','bus-walk-transfer')
            payload=[v for a,v in posted if a=='bus-walk-transfer'][-1]
            assert payload=={'origin_id':'A','transfer_from_id':'X','transfer_to_id':'Y','destination_id':'B','depart_at':AT[:16]+'+05:30','arrive_by':'09:15'},payload
            assert not calls and not svc.memory_db.exists()
            if short_only:
                assert r['status'] in ('no_route','partial_no_option'),r
                assert page.locator('.walk-transfer-view').count()==0
                assert page.locator('#map').get_attribute('data-walk-legs')=='0'
                page.locator('#walk-transfer-output').scroll_into_view_if_needed()
                page.screenshot(path=str(out/(stem+'-no-connection.png')))
                print('PASS',stem,'short connection rejected; no fake path',flush=True)
                return
            assert r['status']=='ok' and len(r['journeys'])>=1,r
            j=r['journeys'][0]
            assert [l['trip_id'] for l in j['legs']]==['PRIVATE-FIRST','PRIVATE-CONNECTION']
            assert len(j['walks'])==1 and j['walks'][0]['kind']=='transfer'
            text=page.locator('#walk-transfer-output').inner_text()
            for term in ('SCHEDULE ONLY','Walk to selected boarding stop','Unverified endpoint gaps','planning buffer','Scheduled connection interval','remaining scheduled wait'):
                assert term in text,text
            assert 'PRIVATE-' not in text
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            assert page.locator('.walk-transfer-view').count()>=1
            card=page.locator('.walk-transfer-option').first;card.scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-walking-transfer-details.png')))
            n=len(posted)
            page.locator('.walk-transfer-view').first.click()
            assert len(posted)==n
            assert page.locator('#map').get_attribute('data-route-shape-legs')=='2'
            assert page.locator('#map').get_attribute('data-walk-legs')=='1'
            assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
            assert page.locator('#map').get_attribute('data-live-markers')=='0'
            roles=[page.locator('#map [data-transfer-role='+x+']') for x in ('alight','board')]
            assert [x.text_content() for x in roles]==['Alight','Board']
            a,b=[x.bounding_box() for x in roles]
            assert not (a['x']<b['x']+b['width'] and a['x']+a['width']>b['x'] and a['y']<b['y']+b['height'] and a['y']+a['height']>b['y']),(a,b)
            assert 'Alight Stop' in text and 'Board Stop' in text
            lines=page.locator('#map polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]')
            assert lines.count()==1
            assert len(lines.first.get_attribute('points').split())==len(j['walks'][0]['path'])
            assert page.locator('#live-opt-in').is_disabled()
            assert page.locator('#journey-sheet').is_hidden()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-walking-transfer-map.png')))
            # Whole route overview can make the short transfer tiny. A close
            # zoom shows the actual directed bent graph path and exact stops.
            if size[0]==375:
                vertices=[[float(c) for c in pair.split(',')] for pair in lines.first.get_attribute('points').split()]
                box=page.locator('#map').bounding_box()
                target=(box['x']+sum(v[0] for v in vertices)/len(vertices),box['y']+sum(v[1] for v in vertices)/len(vertices))
                center=(box['x']+box['width']/2,box['y']+box['height']/2)
                page.mouse.move(*target);page.mouse.down();page.mouse.move(*center,steps=8);page.mouse.up()
                for _ in range(4):page.locator('#zoom-in').click()
                assert page.locator('#map').get_attribute('data-walk-legs')=='1'
                assert len(lines.first.get_attribute('points').split())==len(j['walks'][0]['path'])
                page.screenshot(path=str(out/(stem+'-walking-transfer-closeup.png')))
            # Date modification drops pilot result/map without querying.
            page.locator('#toggle-search').click()
            if page.locator('#trip-options').get_attribute('open') is None:page.locator('#trip-options summary').click()
            page.locator('#depart-at').fill('2026-12-25T08:01')
            page.locator('#depart-at').dispatch_event('change')
            assert page.locator('#map').get_attribute('data-walk-legs')=='0'
            assert page.locator('.walk-transfer-view').count()==0
            assert len(posted)==n
            assert not calls and not svc.memory_db.exists() and not attempted and not errors,(calls,attempted,errors)
            print('PASS',stem,'four exact stops, actual two shape legs plus directed mapped walk, no implicit provider/model/memory, map clear on time edit',flush=True)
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
            run(b,args.output,(375,812),True)
        finally:b.close()
if __name__=='__main__':main()
