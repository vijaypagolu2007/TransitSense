"""Actual Chromium with fictional schedule, directed paths and route-scoped provider fixtures."""
from pathlib import Path
import argparse
from ui_fixture import server_context
from verify_browser import select_journey_type, start_page,wait_action,no_overflow,navbar_visible,map_credit_visible,touch_targets
from verify_v11_browser import select_coordinate
from test_v16_transfer_qa import transfer_fixture,verify_journey,positions,cancel
from test_v12_point_qa import snapshot
from transitsense import evidence

def run(browser,out,size,cancel_first=False):
    stem=f'{size[0]}x{size[1]}'
    with transfer_fixture() as (svc,f,calls,up),server_context(svc) as url:
        positions(up)
        row=cancel('FIRST','route1','08:05:00') if cancel_first else cancel('SECOND','route2','08:25:00')
        up[evidence.UPDATES]=snapshot([row],'bus')
        ctx,page,traffic,attempted,errors=start_page(browser,url,size)
        posted=[]
        page.on('request',lambda r:posted.append((r.url.split('/api/')[-1],r.post_data_json)) if r.method=='POST' and '/api/' in r.url else None)
        try:
            select_journey_type(page, 'multimodal')
            assert page.locator("#bus-transfer-label").is_hidden()
            select_coordinate(page,'origin',f.origin);select_coordinate(page,'destination',f.destination)
            if page.locator('.location-options:not(#stop-board-panel)').get_attribute('open') is not None:page.locator('.location-options:not(#stop-board-panel) summary').click()
            page.locator('#trip-options summary').click()
            page.locator('#point-network').select_option('bus_only')
            assert page.locator('#bus-transfer-label').is_visible()
            assert not page.locator('#bus-transfer-opt-in').is_checked()
            page.locator('#depart-at').fill('2026-12-25T08:00')
            page.locator('#arrive-by').fill('09:15')
            assert not calls and not svc.memory_db.exists()
            page.locator('#trip-options summary').click()
            baseline=wait_action(page,'#check-button','multimodal')
            assert baseline['status']=='no_route',baseline
            assert [v for a,v in posted if a=='multimodal'][-1].get('bus_transfers',0)==0
            assert page.locator('#live-opt-in').is_disabled()
            page.screenshot(path=str(out/(stem+'-direct-default.png')))
            page.locator('#toggle-search').click()
            if page.locator('#trip-options').get_attribute('open') is None:page.locator('#trip-options summary').click()
            # UI transfer selector added in v16.
            transfer=page.locator('#bus-transfer-opt-in')
            transfer.check()
            page.screenshot(path=str(out/(stem+'-transfer-opt-in.png')))
            page.locator('#trip-options summary').click()
            result=wait_action(page,'#check-button','multimodal')
            assert result['status']=='ok',result
            verify_journey(result['journeys'][0])
            assert [v for a,v in posted if a=='multimodal'][-1]['bus_transfers']==1
            assert page.locator('#save-trip-shortcut').is_enabled() # v1.7 explicitly supports complete point scope
            assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
            assert page.locator('#map').get_attribute('data-route-shape-legs')=='0'
            assert int(page.locator('#map').get_attribute('data-route-points'))==3
            assert page.locator('#map').get_attribute('data-walk-legs')=='2'
            assert not calls and not svc.memory_db.exists()
            no_overflow(page,stem);navbar_visible(page,stem);map_credit_visible(page,stem)
            page.screenshot(path=str(out/(stem+'-two-bus-map.png')))
            page.locator('#view-evidence').click()
            card=page.locator('.multimodal-option').first
            text=card.inner_text().casefold()
            assert '101' in text and '202' in text and '5 min' in text and 'wait' in text,text
            assert card.locator('.bus-transfer-wait').count()==1
            assert card.locator('.multimodal-step[data-mode=walk]').count()==2
            card.scroll_into_view_if_needed()
            page.screenshot(path=str(out/(stem+'-same-stop-details.png')))
            page.locator('#view-evidence').click()
            snap=wait_action(page,'#live-opt-in','map-snapshot')
            assert snap['status']=='fresh_observations',snap
            assert {v['route_id'] for v in snap['observations']}=={'route1','route2'},snap
            assert set([v for a,v in posted if a=='map-snapshot'][-1]['route_ids'])=={'route1','route2'}
            assert page.locator('#map').get_attribute('data-live-markers')=='2'
            page.screenshot(path=str(out/(stem+'-route-scoped-bus-icons.png')))
            # Explicit refreshed check after live layer; either leg cancellation blocks.
            page.locator('#toggle-search').click()
            live=wait_action(page,'#check-button','multimodal')
            assert live['decision']['recommended_index'] is None,live['decision']
            assert any(x['evidence']['status']=='provider_cancellation_reported' for x in live['candidate_evidence'])
            assert not svc.memory_db.exists() and not errors and not attempted,(errors,attempted)
            assert len(calls)==len(set(calls)),calls
            page.screenshot(path=str(out/(stem+'-cancelled-leg.png')))
            print('PASS',stem,'direct default, explicit same-stop transfer, 2 walks, 2 exact route markers, cancelled',row['tripUpdate']['trip']['tripId'],'no model/memory/external calls',flush=True)
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')))
            raise
        finally:ctx.close()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--executable');p.add_argument('--channel',default='msedge');p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[])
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
