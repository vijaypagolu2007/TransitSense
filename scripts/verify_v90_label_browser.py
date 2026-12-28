"""Actual Chromium map-label collision gate (controlled routes, real local OSM).

No external provider/model calls or writes to private commute memory. A
controlled walking-transfer fixture is shown through the normal UI entrypoint.
This is simulated browser geometry, not physical device or online-tile QA.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path

from ui_fixture import server_context
from verify_browser import start_page, wait_action, no_overflow, navbar_visible, map_credit_visible
from verify_v23_walk_transfer_browser import select_main
from test_v30_integration import change_fixture

SIZES=((320,568),(375,812),(812,375),(1440,900))
AUDIT=r'''() => {
 const map=document.querySelector('#map'),bounds=map.getBoundingClientRect();
 const visible=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&!e.closest('[hidden]')&&getComputedStyle(e).visibility!=='hidden';};
 const box=e=>{const r=e.getBoundingClientRect();return {l:r.left,r:r.right,t:r.top,b:r.bottom,text:e.textContent.trim(),role:e.getAttribute('data-label-role'),id:e.id||e.classList?.[0]||''};};
 const labels=[...map.querySelectorAll('[data-route-label=true]')].filter(visible).map(box),places=[...map.querySelectorAll('.ts-map-place-label')].filter(visible).map(box);
 const overlays=[...map.parentElement.querySelectorAll('#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#settings-live,#live-info,.map-legend,.ts-map-attribution,#pick-banner')].filter(visible).map(box);
 const problems=[];const collide=(a,b,p=0)=>a.l<b.r+p&&a.r>b.l-p&&a.t<b.b+p&&a.b>b.t-p;
 for(const [i,a] of labels.entries()){
   if(a.l<bounds.left||a.r>bounds.right||a.t<bounds.top||a.b>bounds.bottom)problems.push(['bounds',a]);
   for(const b of labels.slice(i+1))if(collide(a,b,4))problems.push(['route',a,b]);
   for(const b of places)if(collide(a,b,2))problems.push(['context',a,b]);
   for(const b of overlays)if(collide(a,b,4))problems.push(['overlay',a,b]);
 }
 const markers=[...map.querySelectorAll('.ts-map-grid .ts-map-endpoint')].map(e=>({x:Number(e.getAttribute('cx')),y:Number(e.getAttribute('cy')),title:e.querySelector('title')?.textContent}));
 const shapeLines=[...map.querySelectorAll('polyline.ts-map-route[data-geometry-type=gtfs_shape]')].map(e=>e.getAttribute('points').split(' ').map(p=>p.split(',').map(Number)));
 const paths=[...map.querySelectorAll('polyline.ts-map-route[data-geometry-type=osm_pedestrian_path]')].map(e=>e.getAttribute('points').split(' ').length);
 return {problems,labels,markers,shapeLines,paths,suppressed:Number(map.dataset.suppressedRouteLabels),visible:Number(map.dataset.visibleRouteLabels),routePoints:Number(map.dataset.routePoints)};
}'''

def audit(page,tag,expected_walk_count,require_all=False):
    # Overlay resize labels are recomputed on the next animation frame.
    page.wait_for_timeout(180)
    data=page.evaluate(AUDIT)
    assert not data['problems'],(tag,data['problems'])
    assert data['visible']==len(data['labels']),data
    assert all(x['text'] in ('Board','Alight','Change bus','Transfer','Bus stop','Preview only') for x in data['labels']),data['labels']
    assert data['routePoints']==4,(tag,data['routePoints'])
    if require_all:assert len(data['markers'])==4,(tag,data['markers'])
    assert len(data['shapeLines'])==2 and data['paths']==[expected_walk_count],(tag,data['paths'])
    if require_all:assert data['visible']+data['suppressed']==4,(tag,data)
    # Exact indexed points coincide with the first and last vertices of
    # the controlled shape lines; label layout must not displace them.
    endpoints=[v for line in data['shapeLines'] for v in (line[0],line[-1])]
    by_name=dict(zip(('Origin Terminal','Alight Stop','Board Stop','Destination Terminal'),endpoints))
    for marker in data['markers']:
        p=by_name[marker['title']]
        assert abs(marker['x']-p[0])<=.011 and abs(marker['y']-p[1])<=.011,(tag,marker,p)
    if require_all:assert {m['title'] for m in data['markers']}==set(by_name)
    a,b=by_name['Alight Stop'],by_name['Board Stop']
    return {'labels':data['visible'],'suppressed':data['suppressed'],'transfer_marker_separation_px':round(((a[0]-b[0])**2+(a[1]-b[1])**2)**.5,3)}

def run(browser,out,size,scheme):
    tag=f'{size[0]}x{size[1]}-{scheme}'
    with change_fixture() as (svc,_,calls),server_context(svc) as url:
        ctx,page,_,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        try:
            select_main(page)
            result=wait_action(page,'#walk-transfer-auto','auto-bus-walk-transfer')
            j=next(j for j in result['journeys'] if j['transfers']==1)
            n=len(j['walks'][0]['path'])
            card=page.locator('.walk-transfer-option[data-option-kind=walking_change] .walk-transfer-view').first
            card.scroll_into_view_if_needed();card.click()
            report={'viewport':size,'scheme':scheme,'overview':audit(page,tag,n,True)}
            # The transfer is close enough in the overview to exercise label
            # placement instead of relying on geographic separation.
            page.screenshot(path=str(out/(tag+'-overview.png')),animations='disabled')
            no_overflow(page,tag);navbar_visible(page,tag);map_credit_visible(page,tag)
            page.locator('#map').focus()
            for key in ('ArrowRight','ArrowDown','+'):
                page.keyboard.press(key)
            report['pan_zoom']=audit(page,tag+'-pan-zoom',n)
            page.screenshot(path=str(out/(tag+'-pan-zoom.png')),animations='disabled')
            page.locator('#toggle-search').click()
            report['expanded_search']=audit(page,tag+'-expanded-search',n)
            page.locator('#toggle-search').click()
            report['restored']=audit(page,tag+'-restored',n)
            assert not attempted and not errors and not calls and not svc.memory_db.exists(),(attempted,errors,calls)
            return report
        except Exception:
            page.screenshot(path=str(out/(tag+'-failure.png')));raise
        finally:ctx.close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable',required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[])
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    sizes=[tuple(map(int,s.split('x'))) for s in a.viewport] or SIZES
    reports=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=a.executable,args=['--disable-webgl'])
        try:
            for i,size in enumerate(sizes):
                report=run(browser,a.output,size,'dark' if i%2 else 'light');reports.append(report);print('PASS',report,flush=True)
        finally:browser.close()
    (a.output/'label-gate.json').write_text(json.dumps({'controlled_fixture':True,'reports':reports,'external_requests':0,'actual_physical_device':False},indent=2)+'\n',encoding='utf-8')

if __name__=='__main__':main()
