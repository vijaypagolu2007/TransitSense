"""Rendered Chromium layout/accessibility gate; no provider/model requests.

Responsive dimensions are simulated, not actual iOS/Windows device results.
Delegates geometry, route and live scenario checks to existing browser harnesses.
"""
from __future__ import annotations
import argparse,json
from pathlib import Path
from ui_fixture import fixture_service,server_context
from verify_browser import start_page,theme,navbar_visible,toolbar_visible,no_overflow,map_credit_visible,label_density,wait_action,choose_stop
SIZES=((320,568),(375,812),(390,844),(430,932),(768,1024),(1024,768),(1440,900),(812,375))
VISIBLE='''e=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden]')'''
AUDIT=r"""() => {
  const seen=[];
  for (const el of document.querySelectorAll('button,input:not([type=hidden]),select,textarea,summary,a[href]')) {
    if (!el.getClientRects().length||getComputedStyle(el).visibility==='hidden'||el.closest('[hidden]')) continue;
    const name=(el.getAttribute('aria-label')||[...(el.labels||[])].map(l=>l.textContent).join(' ')||((el.tagName==='BUTTON'||el.tagName==='A'||el.tagName==='SUMMARY')?el.textContent:'' )||'').trim();
    if (!name) seen.push({tag:el.tagName,id:el.id,kind:'missing_accessible_name'});
    if(el.tagName==='BUTTON'&&el.querySelector('svg')&&!el.textContent.trim()&&!el.getAttribute('aria-label')) seen.push({tag:el.tagName,id:el.id,kind:'unnamed_icon'});
  }
  return seen;
}"""
CONTRAST=r"""() => {
 const items=[];
 function rgba(s){const m=s.match(/rgba?\(([^)]+)\)/);if(!m)return null;const a=m[1].split(',').map(Number);return a.length>=3?[a[0],a[1],a[2],a[3]??1]:null;}
 function blend(f,b){return [0,1,2].map(i=>f[i]*f[3]+b[i]*(1-f[3])).concat(1);}
 function lrgb(x){x/=255;return x<=.04045?x/12.92:Math.pow((x+.055)/1.055,2.4);}
 function lum(c){return .2126*lrgb(c[0])+.7152*lrgb(c[1])+.0722*lrgb(c[2]);}
 function ratio(a,b){const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);}
 for(const el of document.querySelectorAll('#search-panel label,#search-panel p,#search-panel button,#search-panel input,#search-panel select,.bottom-nav button,.page-heading h1,.surface p,.surface label,.surface button,.surface input,.surface select,#settings-dialog p,#settings-dialog label,#settings-dialog button,#settings-dialog select')){
   const r=el.getBoundingClientRect();if(!r.width||!r.height||el.disabled||el.closest('[hidden]')||getComputedStyle(el).visibility==='hidden'||(!el.textContent.trim()&&!['INPUT','SELECT'].includes(el.tagName)))continue;
   if(el.tagName==='INPUT'&&el.type==='checkbox')continue;
   const st=getComputedStyle(el);let fg=rgba(st.color),layers=[],node=el,opaque=false;
   if(!fg)continue;
   while(node){const c=rgba(getComputedStyle(node).backgroundColor);if(c&&c[3]>0)layers.push(c);if(c&&c[3]===1){opaque=true;break;}node=node.parentElement;}
   if(!opaque)continue; // map/transparent surfaces audited separately by screenshot and attribution.
   let bg=layers.pop();for(const c of layers.reverse())bg=blend(c,bg);
   const val=ratio(blend(fg,bg),bg),font=parseFloat(st.fontSize),weight=parseInt(st.fontWeight)||400,minimum=(font>=24||(font>=18.66&&weight>=700))?3:4.5;
   if(val+.02<minimum)items.push({id:el.id,tag:el.tagName,text:el.textContent.trim().slice(0,45),ratio:Math.round(val*100)/100,minimum});
 }
 return items;
}"""
def gate(page,tag):
    d=no_overflow(page,tag);navbar_visible(page,tag)
    names=page.evaluate(AUDIT);contrast=page.evaluate(CONTRAST)
    assert not names,(tag,'accessible names',names)
    assert not contrast,(tag,'text contrast minimum',contrast)
    return d

def keyboard_nav(page,tag):
    page.locator('#live-tab').focus()
    page.keyboard.press('Tab')
    page.wait_for_function("()=>document.activeElement.id==='saved-tab'")
    focus=page.locator('#saved-tab').evaluate("""e=>{const s=getComputedStyle(e);return {width:parseFloat(s.outlineWidth),style:s.outlineStyle,visible:e.matches(':focus-visible')}}""")
    assert focus['visible'] and focus['width']>=2 and focus['style']!='none',(tag,'keyboard focus not visible',focus)
    page.keyboard.press('Enter')
    page.locator('#saved-panel').wait_for(state='visible')
    page.locator('#live-tab').click()

def exposed_map(page,tag):
    result=page.evaluate("""()=>{const mr=document.querySelector('#map').getBoundingClientRect();let overlay=0;for(const id of ['#search-panel','#settings-live','#live-opt-in','.map-actions','.map-legend','.journey-sheet:not([hidden])']){const e=document.querySelector(id);if(!e||!e.getClientRects().length)continue;const r=e.getBoundingClientRect(),w=Math.max(0,Math.min(r.right,mr.right)-Math.max(r.left,mr.left)),h=Math.max(0,Math.min(r.bottom,mr.bottom)-Math.max(r.top,mr.top));overlay+=w*h;}return {map:mr.width*mr.height,estimatedExposed:1-overlay/(mr.width*mr.height)}}""")
    assert result['estimatedExposed']>=.55,(tag,'collapsed view conceals most map',result)
    return round(result['estimatedExposed'],3)

def mobile_font(page,tag):
    if page.viewport_size['width']>840:return
    small=page.evaluate("""()=>[...document.querySelectorAll('input:not([type=checkbox]):not([type=hidden]),select,textarea')].filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&!e.closest('[hidden]')).filter(e=>parseFloat(getComputedStyle(e).fontSize)<15.99).map(e=>({id:e.id,px:getComputedStyle(e).fontSize}))""")
    assert not small,(tag,'mobile text controls smaller than 16px',small)

def first_last(page,selectors,tag):
    for selector in selectors:
        e=page.locator(selector)
        if not e.is_visible():continue
        e.scroll_into_view_if_needed()
        hit=e.evaluate("""e=>{const r=e.getBoundingClientRect();const h=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return h&&(h===e||e.contains(h));}""")
        assert hit,(tag,'not reachable after scroll',selector)

def run(browser,out,size):
    stem=f'{size[0]}x{size[1]}'
    states=[]
    with fixture_service('indexed',shape=True) as (svc,counters),server_context(svc) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,size)
        try:
            toolbar_visible(page,stem);map_credit_visible(page,stem);label_density(page,stem)
            # Start with local real geographic map; provider remains disabled.
            assert page.locator('#map').get_attribute('data-map-theme')=='light'
            assert page.locator('#live-opt-in').is_disabled()
            keyboard_nav(page,stem)
            for mode in ('light','dark'):
                theme(page,mode,escape=True)
                states.append({'state':mode+'-explore',**gate(page,stem+mode)})
                mobile_font(page,stem+mode)
                page.screenshot(path=str(out/(stem+'-'+mode+'-explore.png')))
                # Compact map mode, no empty dashboard overlays.
                page.locator('#toggle-search').click()
                toolbar_visible(page,stem);map_credit_visible(page,stem)
                assert page.locator('#search-panel').evaluate("e=>e.dataset.collapsed==='true'")
                states.append({'state':mode+'-map',**gate(page,stem+mode+'-map'),'minimum_map_exposed_fraction':exposed_map(page,stem+mode+'-map')})
                page.screenshot(path=str(out/(stem+'-'+mode+'-map.png')))
                page.locator('#toggle-search').click()
                for tab,panel in (('saved-tab','saved-panel'),('agent-tab','agent-panel')):
                    page.locator('#'+tab).click();page.locator('#'+panel).wait_for(state='visible')
                    states.append({'state':mode+'-'+panel,**gate(page,stem+mode+panel)})
                    mobile_font(page,stem+mode+panel)
                    page.screenshot(path=str(out/(stem+'-'+mode+'-'+panel+'.png')))
                page.locator('#live-tab').click()
            theme(page,'system',escape=True)
            assert page.locator('#map').get_attribute('data-map-theme')=='light'
            # Separate high-text-scale check, not simulated physical iOS.
            if size in ((320,568),(375,812),(1440,900),(812,375)):
                page.evaluate("()=>{const s=[...document.styleSheets].find(x=>x.href&&x.href.endsWith('/style.css'));s.insertRule(':root{font-size:30px!important}',s.cssRules.length);}")
                states.append({'state':'200%-text-explore',**gate(page,stem+'-200%-text')})
                first_last(page,['#toggle-search','#origin-query','#destination-query','#check-button'],stem+'-200%-text')
                page.screenshot(path=str(out/(stem+'-200%-text.png')))
                page.locator('#saved-tab').click()
                states.append({'state':'200%-text-saved',**gate(page,stem+'-200%-saved')})
                page.locator('#agent-tab').click()
                states.append({'state':'200%-text-agent',**gate(page,stem+'-200%-agent')})
            assert not attempted and not errors,(attempted,errors)
            assert not counters['model_calls'] and not counters['live_calls'] and not svc.memory_db.exists()
            print('PASS',stem,len(states),'rendered layout/theme/contrast/name states',flush=True)
            return {'viewport':list(size),'states':states,'external_requests':len(attempted),'model_calls':counters['model_calls'],'provider_calls':counters['live_calls']}
        except Exception:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel',default='msedge');p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[])
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        config={'headless':True,'args':['--disable-webgl']}
        config.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
        browser=pw.chromium.launch(**config)
        try:
            results=[run(browser,args.output,size) for size in ([tuple(map(int,x.split('x'))) for x in args.viewport] or SIZES)]
        finally:browser.close()
    report={'label':'SIMULATED Chromium viewports, not physical devices','viewports':results,'states_checked':sum(len(x['states']) for x in results)}
    (args.output/'ui-gate.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
if __name__=='__main__':main()
