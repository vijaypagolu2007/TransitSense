"""Actual Chromium/Edge scoped commute assistant gate; fully controlled data.

Uses an isolated synthetic schedule and derived local memory, simulated
model actions/429 response, and controlled fixed-source fixtures. No actual
Gemini or transit provider requests. Real local map asset only. Screenshots
are engineering controls, not evidence of real-world transit service.
"""
from contextlib import closing
from pathlib import Path
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from copy import deepcopy
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from unittest.mock import patch
from types import SimpleNamespace
import argparse,json,os,sqlite3

from ui_fixture import server_context
from evaluate_auto_decision import fixture,feeds,BASE,FIX_IDS
from verify_browser import start_page,wait_action,no_overflow,navbar_visible
from test_v80_commute_agent import ScriptedModel
from test_agent import ScriptedModel as LegacyModel,action,plan,finish_found
from transitsense import evidence
from transitsense.console import ConsoleService
from transitsense.gemini import GeminiModel

PROFILE='Morning commute (fixture)'
SECOND='Second commute (fixture)'
LEGACY='Older exact-stop trip (fixture)'

@contextmanager
def service(configured=True):
    with TemporaryDirectory() as d:
        root=Path(d)/'fixture';fixture(root)
        now=BASE-timedelta(minutes=5)
        calls=[];models=[];requests=[];ctrl={'mode':'scripted'}
        with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:
            version=c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]
            c.execute('UPDATE stops SET name=? WHERE stop_id=?',('Fixture origin',FIX_IDS[0]))
            c.execute('UPDATE stops SET name=? WHERE stop_id=?',('Fixture destination',FIX_IDS[-1]))
        def fetch(url):
            assert url in (evidence.POSITIONS,evidence.UPDATES)
            calls.append(url)
            return deepcopy(feeds('first_cancel',int(now.timestamp()),version)[url])
        def factory():
            assert configured,'unconfigured UI must never invoke the model'
            if ctrl['mode']=='quota':
                def transport(req,timeout):
                    requests.append(json.loads(req.data))
                    raise HTTPError(req.full_url,429,'controlled',{},None)
                model=GeminiModel(api_key='fixture-not-a-real-secret',model='gemini-test',transport=transport)
            elif ctrl['mode']=='legacy':
                model=LegacyModel([action('get_commute',name=LEGACY),
                                   plan(FIX_IDS[0],FIX_IDS[-1],mode='bus',depart=BASE.isoformat()),
                                   finish_found])
            else:model=ScriptedModel(['get_current','get_preferences','finish'])
            models.append(model)
            return model
        svc=ConsoleService(root,root/'memory.sqlite3',walk_dir=root/'walk',clock=lambda:now,model_factory=factory)
        key={'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],'depart_time':'14:00','arrive_by':'18:00'}
        env={'GEMINI_API_KEY':'NOT_A_REAL_BROWSER_KEY' if configured else '',
             'GEMINI_MODEL':'fixture-model' if configured else ''}
        with patch.dict(os.environ,env),patch('transitsense.console.get_json',side_effect=fetch):
            for name in (PROFILE,SECOND):
                saved=svc.dispatch('save-auto-commute',{'name':name,**key})
                assert saved['status']=='ok',saved
                if name==PROFILE:
                    revision=saved['profile']['revision']
                    seeded=svc.dispatch('check-auto-commute',{'name':name,'revision':revision,'live':False,'remember':True})
                    assert seeded.get('remember_requested') is True,seeded
            legacy=svc.dispatch('save',{'name':LEGACY,'mode':'bus','origin_id':FIX_IDS[0],
                'destination_id':FIX_IDS[-1],'depart_time':'14:00','max_transfers':0})
            assert legacy['status']=='ok',legacy
            before=sha256(svc.memory_db.read_bytes()).hexdigest()
            yield svc,calls,models,requests,ctrl,revision
            assert sha256(svc.memory_db.read_bytes()).hexdigest()==before,'Agent browser must not write memory'

def assert_off(page):
    assert not page.locator('#auto-agent-live').is_checked()
    assert not page.locator('#auto-agent-model').is_checked()

def answer(page):
    r=wait_action(page,'#auto-agent-run','auto-commute-agent')
    page.wait_for_function("()=>document.querySelector('#auto-agent-output').getAttribute('aria-busy')==='false'")
    assert r['status'] in ('ok','partial'),r
    assert r['memory_written'] is False
    return r

def evidence_ids(r):return {v['id'] for v in r['evidence']}

def check_drawer(page,stem):
    no_overflow(page,stem)
    dialog=page.locator('#chat-dialog')
    assert dialog.is_visible() and dialog.evaluate("e=>e.scrollWidth<=e.clientWidth+2"),stem
    assert page.locator('#chat-close').evaluate("""e=>{
        const r=e.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
        return r.width>=44&&r.height>=44&&(e===hit||e.contains(hit))
    }"""),(stem,"assistant close control obscured")

def open_agent(page):
    navbar_visible(page,'before opening assistant')
    page.locator('#chat-open').click()
    assert page.locator('#chat-dialog').is_visible()
    assert page.locator('#auto-agent-run').is_disabled()
    page.locator('#auto-agent-refresh').click()
    page.wait_for_function("()=>!document.querySelector('#auto-agent-profile').disabled")
    assert page.locator('#auto-agent-run').is_disabled()
    assert_off(page)
    page.locator('#auto-agent-profile').select_option(PROFILE)
    assert_off(page)
    assert page.locator('#auto-agent-depart').input_value()=='2026-12-25T14:00'

def check(browser,out,size,scheme,configured=True):
    stem=f'{size[0]}x{size[1]}-{scheme}'+('' if configured else '-no-gemini')
    with service(configured) as (svc,calls,models,requests,ctrl,revision),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,color_scheme=scheme)
        posted=[]
        page.on('request',lambda q:posted.append((q.url.rsplit('/',1)[-1],q.post_data_json))
                if q.method=='POST' and '/api/' in q.url else None)
        try:
            assert not calls and not models
            open_agent(page)
            assert not calls and not models
            assert [a for a,_ in posted]==['list-auto-commutes'],posted
            assert page.locator('#auto-agent-focus-note').inner_text()=='Current check only; no history.'
            assert 'no names, IDs, dates, places or exact times' in page.locator('#auto-agent-privacy').inner_text()
            assert page.locator('#auto-agent-model').is_disabled() is (not configured)
            if not configured:assert 'Local answer works' in page.locator('#auto-agent-model-indicator').inner_text()
            check_drawer(page,stem)
            button=page.locator('#auto-agent-run')
            button.scroll_into_view_if_needed()
            if size[0]>=375:
                b,n=button.bounding_box(),page.locator('#chat-dialog').bounding_box()
                assert b and n and b['y']+b['height']<=n['y']+n['height']+1,(stem,'primary check button clipped',b,n)
            page.screenshot(path=str(out/(stem+'-profile.png')),animations='disabled')
            assert button.evaluate("e=>{const r=e.getBoundingClientRect(),h=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return h===e||e.contains(h)}"),stem
            result=answer(page)
            assert result['model_status']=='not_requested'
            assert evidence_ids(result)=={'P1','D1'}
            output=page.locator('#auto-agent-output')
            assert 'Local answer' in output.inner_text() and 'Schedule only' in output.inner_text()
            assert not calls and not models
            assert 'Estimated final arrival' in output.inner_text()
            check_drawer(page,stem)
            page.screenshot(path=str(out/(stem+'-schedule.png')),animations='disabled')
            output.locator('summary').click()
            assert '[D1]' in output.inner_text() and 'Check current options' in output.inner_text()
            assert '[H1]' not in output.inner_text()
            if configured:
                page.locator('#auto-agent-live').check()
                assert not models and not calls
                live=answer(page);assert evidence_ids(live)=={'P1','D1'}
                d=next(r['data'] for r in live['evidence'] if r['id']=='D1')
                assert d['state']=='alternative_recommended' and d['recommended_option']==2
                assert len(calls)==2 and set(calls)=={evidence.POSITIONS,evidence.UPDATES}
                assert not models
                assert 'Consider an alternative' in output.inner_text() and 'Alternative service is unverified' in output.inner_text()
                check_drawer(page,stem)
                page.screenshot(path=str(out/(stem+'-controlled-disruption.png')),animations='disabled')

                page.locator('#auto-agent-focus').select_option('changes')
                assert_off(page)
                assert 'remembered checks' in page.locator('#auto-agent-focus-note').inner_text()
                changes=answer(page)
                assert evidence_ids(changes)=={'P1','D1','H1'}
                assert 'Remembered checks' in output.inner_text() and '1 valid remembered check' in output.inner_text()
                assert len(calls)==2 and not models
                page.screenshot(path=str(out/(stem+'-changes.png')),animations='disabled')
                page.locator('#auto-agent-focus').select_option('history')
                assert_off(page)
                assert page.locator('#auto-agent-date-fields').is_hidden() and page.locator('#auto-agent-live-fields').is_hidden()
                past=answer(page);assert evidence_ids(past)=={'P1','H1'}
                assert 'Historical checks do not establish current service' in output.inner_text()
                assert len(calls)==2 and not models
                page.screenshot(path=str(out/(stem+'-history.png')),animations='disabled')

                page.locator('#auto-agent-focus').select_option('overview')
                assert_off(page)
                page.locator('#auto-agent-model').check()
                assert not models
                modeled=answer(page);assert modeled['model_status']=='completed',modeled
                assert evidence_ids(modeled)=={'P1','D1'}
                assert len(models)==1 and len(calls)==2
                private=json.dumps(models[0].requests)
                for secret in (PROFILE,revision,*FIX_IDS,'Fixture origin','Fixture destination','2026-12-25','14:00','18:00','17.412345','78.512345'):
                    assert secret not in private,secret
                assert 'Gemini selected evidence' in output.inner_text()
                ctrl['mode']='quota'
                quota=answer(page);assert quota['model_status']=='quota_fallback',quota
                assert len(models)==2 and len(requests)==1 and len(calls)==2 and quota['model_calls']==1
                assert 'Gemini quota reached' in output.inner_text() and 'Local answer' in output.inner_text()
                assert 'Estimated final arrival' in output.inner_text()
                page.screenshot(path=str(out/(stem+'-quota-fallback.png')),animations='disabled')
                # Profile, focus, departure and page change invalidate pending
                # results from real private-loopback HTTP requests.
                page.locator('#auto-agent-model').uncheck()
                for kind in ('profile','focus','departure','page'):
                    page.locator('#auto-agent-profile').select_option(PROFILE)
                    page.locator('#auto-agent-focus').select_option('overview')
                    page.locator('#auto-agent-depart').fill('2026-12-25T14:00')
                    assert_off(page)
                    held=[];pattern='**/api/auto-commute-agent'
                    def pause(route):held.append(route)
                    page.route(pattern,pause)
                    try:
                        page.locator('#auto-agent-run').click()
                        for _ in range(40):
                            if held:break
                            page.wait_for_timeout(50)
                        assert len(held)==1
                        if kind=='profile':page.locator('#auto-agent-profile').select_option(SECOND)
                        elif kind=='focus':page.locator('#auto-agent-focus').select_option('history')
                        elif kind=='departure':page.locator('#auto-agent-depart').fill('2026-12-25T14:01')
                        else:
                            page.locator('#chat-close').click()
                            page.locator('#agent-tab').click()
                        with page.expect_response(lambda r:r.url.endswith('/api/auto-commute-agent'),timeout=15000):
                            held[0].continue_()
                        page.wait_for_function("()=>document.querySelector('#auto-agent-output').getAttribute('aria-busy')==='false'")
                        assert output.locator('article.assistant-result').count()==0,(kind,output.text_content())
                    finally:page.unroute(pattern,pause)
                    if kind=='page':open_agent(page)
                    assert len(calls)==2 and len(models)==2
            # Legacy exact-stop tool remains a separate explicit disclosure.
            page.locator('.assistant-legacy > summary').click()
            assert page.locator('#agent-commute').is_visible()
            page.locator('#agent-commute').select_option(LEGACY)
            page.locator('#agent-depart-at').fill('2026-12-25T14:00')
            assert page.locator('#ask-button').is_disabled() is (not configured)
            if configured:
                ctrl['mode']='legacy'
                page.locator('#ask-question').fill('Check saved fixture commute')
                legacy=wait_action(page,'#ask-button','ask')
                assert legacy['status'] in ('ok','partial'),legacy
                assert 'get commute' in page.locator('#ask-output').inner_text().lower()
                assert len(models)==3 and len(calls)==2
            page.locator('.assistant-legacy > summary').click()
            page.locator('#chat-close').click()
            page.locator('#agent-tab').click()
            page.locator('#scenario').select_option('cancellation')
            replay=wait_action(page,'#replay-button','replay')
            assert replay['status']=='ok' and 'simulat' in page.locator('#replay-output').inner_text().lower()
            no_overflow(page,stem);navbar_visible(page,stem)
            assert not attempted and not errors,(attempted,errors)
            assert all(a not in ('save','save-auto-commute','check-auto-commute','forget','watch-start') for a,_ in posted),posted
            for a,p in posted:
                if a=='auto-commute-agent':
                    assert set(p)<= {'name','revision','focus','live','use_model','depart_at'}
                    assert type(p['live']) is bool and type(p['use_model']) is bool
            print('PASS',stem,'local-only default, scoped evidence, privacy, fallback, stale rejection, legacy disclosure and simulation',flush=True)
            return {'viewport':stem,'configured_fixture':configured,'provider_fixture_calls':len(calls),
                    'model_fixture_factories':len(models),'quota_transport_calls':len(requests),
                    'external_attempts':len(attempted),'page_errors':len(errors),'memory_read_only':True}
        except BaseException:
            page.screenshot(path=str(out/(stem+'-failure.png')));raise
        finally:ctx.close()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel',default='msedge')
    p.add_argument('--output',type=Path,required=True);p.add_argument('--viewport',action='append',default=[])
    p.add_argument('--no-gemini',action='store_true',help='Only the unconfigured local fallback test')
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    cases=[((320,568),'light'),((375,812),'dark'),((1440,900),'light')]
    if a.viewport:
        cases=[]
        for entry in a.viewport:
            dim,_,scheme=entry.partition(':');cases.append((tuple(map(int,dim.split('x'))),scheme or 'light'))
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        opts={'headless':True,'args':['--disable-webgl']}
        opts.update({'executable_path':a.executable} if a.executable else {'channel':a.channel})
        browser=pw.chromium.launch(**opts)
        try:rows=[check(browser,a.output,size,scheme,not a.no_gemini) for size,scheme in cases]
        finally:browser.close()
    (a.output/'report.json').write_text(json.dumps({'label':'Simulated viewports and controlled fixtures; no real model or transit provider','checks':rows},indent=2)+'\n',encoding='utf-8')
if __name__=='__main__':main()
