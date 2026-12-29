"""Independent high-text-scale and short landscape assistant browser checks.

Uses the V8 controlled local fixture. Simulated root text scale and viewport
only; no public data, actual model calls or physical device claims.
"""
import sys
from pathlib import Path
import json
import argparse
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'tests'),str(ROOT)]
from verify_v80_agent_browser import service,open_agent,answer,PROFILE,check_drawer
from ui_fixture import server_context
from verify_browser import start_page
from playwright.sync_api import sync_playwright

def check(browser,size,scale,scheme,out):
    stem=f'{size[0]}x{size[1]}-{scale}percent-{scheme}'
    with service(True) as (svc,calls,models,requests,ctrl,revision),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        try:
            open_agent(page)
            if scale==200:
                page.evaluate("""()=>{const s=[...document.styleSheets].find(x=>x.href&&x.href.endsWith('/style.css'));s.insertRule(':root{font-size:32px!important}',s.cssRules.length);}""")
            check_drawer(page,stem)
            date=page.locator('#auto-agent-depart')
            readout=page.locator('#auto-agent-depart-readable')
            assert 'auto-agent-depart-readable' in date.get_attribute('aria-describedby')
            assert readout.text_content()=='Selected departure: 2026-12-25 14:00 IST'
            # An increased font narrows available content in rem units, so the
            # native control gets a separate wrapping readout only if needed.
            width=readout.evaluate("e=>e.parentElement.getBoundingClientRect().width")
            rem=page.evaluate("()=>parseFloat(getComputedStyle(document.documentElement).fontSize)")
            narrow=width<14*rem
            assert readout.is_visible() is narrow,(stem,width,rem,readout.is_visible())
            if scale==200 and size[0]<=375:assert narrow
            if scale==100 and size[0]>=375:assert not narrow
            if scale==100 and size==(375,812):
                page.locator('#auto-agent-run').scroll_into_view_if_needed()
                b=page.locator('#auto-agent-run').bounding_box();n=page.locator('#chat-dialog').bounding_box()
                assert b['y']+b['height']<=n['height']+1,(stem,'regression: primary check clipped',b,n)
            date.fill('2026-12-25T14:07')
            assert readout.text_content()=='Selected departure: 2026-12-25 14:07 IST'
            date.fill('')
            assert 'Choose a valid departure date and time' in readout.text_content()
            assert page.locator('#auto-agent-run').is_disabled()
            date.fill('2026-12-25T14:00')
            assert readout.text_content()=='Selected departure: 2026-12-25 14:00 IST'
            if narrow:
                readout.scroll_into_view_if_needed()
                rb=readout.bounding_box();nb=page.locator('#chat-dialog').bounding_box()
                assert rb['x']>=0 and rb['x']+rb['width']<=size[0]+1
                assert rb['y']>=0 and rb['y']+rb['height']<=nb['height']+2
                page.screenshot(path=str(out/(stem+'-date-readout.png')),animations='disabled')
            controls=['#auto-agent-profile','#auto-agent-refresh','#auto-agent-focus','#auto-agent-depart','label[for=auto-agent-live]','label[for=auto-agent-model]','#auto-agent-run']
            passed=[]
            for sel in controls:
                el=page.locator(sel)
                assert el.is_visible(),(stem,'not visible',sel)
                el.scroll_into_view_if_needed()
                dims=el.evaluate("""e=>{const r=e.getBoundingClientRect(),drawer=document.querySelector('#chat-dialog').getBoundingClientRect();const h=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return {w:r.width,h:r.height,x:r.x,y:r.y,right:r.right,bottom:r.bottom,drawerEnd:drawer.bottom,hit:h===e||e.contains(h),vw:innerWidth,scroll:document.querySelector('.commute-assistant-layout').scrollTop}}""")
                assert dims['hit'],(stem,'not reachable after scroll',sel,dims)
                assert dims['x']>=-1 and dims['right']<=dims['vw']+1,(stem,'horizontal clipping',sel,dims)
                assert dims['h']>=43,(stem,'touch target too short',sel,dims)
                # On a very tall scaled label, center must remain inside the drawer;
                # controls shorter than visible panel height must fit in full.
                if dims['h']<dims['drawerEnd']-5:
                    assert dims['y']>=-2 and dims['bottom']<=dims['drawerEnd']+2,(stem,'vertical clipping after scroll',sel,dims)
                passed.append(sel)
                if sel=='#auto-agent-depart':page.screenshot(path=str(out/(stem+'-date-control.png')),animations='disabled')
                if sel=='#auto-agent-run':page.screenshot(path=str(out/(stem+'-check-button.png')),animations='disabled')
            assert not page.locator('#auto-agent-live').is_checked() and not page.locator('#auto-agent-model').is_checked()
            assert not calls and not models
            result=answer(page)
            assert result['model_status']=='not_requested' and result['memory_written'] is False
            assert 'Local answer' in page.locator('#auto-agent-output').inner_text()
            assert not calls and not models and not requests and not attempted and not errors,(attempted,errors)
            check_drawer(page,stem)
            page.screenshot(path=str(out/(stem+'-local-answer.png')),animations='disabled')
            result={'viewport':stem,'simulated_root_text_scale':scale,'reachable_controls':passed,'wrapping_date_readout_visible':narrow,'provider_calls':0,'model_calls':0,'page_errors':0,'memory_read_only':True}
            print('PASS',stem,len(passed),'touch targets reachable after scroll; full departure readout',('visible' if narrow else 'wide; no extra text'),'; local-only assistant result',flush=True)
            return result
        except BaseException:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel',default='msedge')
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        config={'headless':True,'args':['--disable-webgl']}
        config.update({'executable_path':args.executable} if args.executable else {'channel':args.channel})
        browser=pw.chromium.launch(**config)
        try:
            rows=[check(browser,size,scale,scheme,args.output) for size,scale,scheme in [
                ((320,568),200,'light'),((375,812),200,'dark'),((375,812),100,'light'),((812,375),100,'dark'),((812,375),200,'light')]]
        finally:browser.close()
    (args.output/'report.json').write_text(json.dumps({'label':'Simulated text-scale/viewport only; controlled fixtures','checks':rows},indent=2)+'\n',encoding='utf-8')
if __name__=='__main__':main()
