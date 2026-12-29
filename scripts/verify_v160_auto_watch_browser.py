"""Actual Chromium foreground automatic profile watch gate (controlled data).

No real provider/model requests, memory writes, or physical-device claims.
From project root: python scripts/verify_v160_auto_watch_browser.py --channel msedge
"""
from contextlib import closing
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import argparse,json,sqlite3,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from evaluate_auto_decision import fixture, feeds, BASE, FIX_IDS
from transitsense.console import ConsoleService
from transitsense import evidence
from ui_fixture import server_context
from verify_browser import start_page,no_overflow,navbar_visible,touch_targets

PROFILE='Morning commute (fixture)'
SECOND='Second commute (fixture)'

@contextmanager
def service():
    with TemporaryDirectory() as d:
        root=Path(d)/'fixture';fixture(root)
        clock={'now':BASE-timedelta(minutes=5),'mono':0,'scenario':'first_cancel'}
        calls=[];models=[]
        with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:
            version=c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]
            c.execute('UPDATE stops SET name=? WHERE stop_id=?',('Fixture origin',FIX_IDS[0]))
            c.execute('UPDATE stops SET name=? WHERE stop_id=?',('Fixture destination',FIX_IDS[-1]))
        def fetch(url):
            assert url in (evidence.POSITIONS,evidence.UPDATES)
            calls.append(url);return deepcopy(feeds(clock['scenario'],int(clock['now'].timestamp()),version)[url])
        def deny(*args,**kwargs):models.append(True);raise AssertionError('Model must not run')
        svc=ConsoleService(root,root/'memory.sqlite3',walk_dir=root/'walk',clock=lambda:clock['now'],model_factory=deny,watch_clock=lambda:clock['mono'])
        keys={'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],'depart_time':'14:00','arrive_by':'18:00'}
        for name in (PROFILE,SECOND):assert svc.dispatch('save-auto-commute',{'name':name,**keys})['status']=='ok'
        before=sha256(svc.memory_db.read_bytes()).hexdigest()
        with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.console.time',SimpleNamespace(monotonic=lambda:clock['mono'])):
            yield svc,clock,calls,models
        assert sha256(svc.memory_db.read_bytes()).hexdigest()==before


def count(traffic,action):return traffic.count(('POST','/api/'+action))
def advance(page,clock,secs):
    clock['now']+=timedelta(seconds=secs);clock['mono']+=secs;page.clock.fast_forward(secs*1000)
def hide(page,hidden):
    page.evaluate('''hidden=>{Object.defineProperty(document,'visibilityState',{configurable:true,value:hidden?'hidden':'visible'});Object.defineProperty(document,'hidden',{configurable:true,value:hidden});document.dispatchEvent(new Event('visibilitychange'));}''',hidden)
def wait_off(page):page.wait_for_function("()=>document.querySelector('#auto-watch-indicator').textContent==='Off'&&document.querySelector('#auto-watch-current').textContent==='' ")
def ready(page):page.wait_for_function("()=>!document.querySelector('#auto-watch-start').disabled")

def gate(browser,out,size,scheme):
    stem=f'{size[0]}x{size[1]}-{scheme}'
    with service() as (svc,clock,calls,models),server_context(svc) as url:
        ctx,page,traffic,attempted,errors=start_page(browser,url,size,scheme)
        try:
            page.clock.install(time=clock['now'])
            page.locator('#saved-tab').click();page.locator('#auto-profile-panel > summary').click()
            with page.expect_response(lambda r:r.url.endswith('/api/list-auto-commutes')):page.locator('#auto-profile-refresh').click()
            page.locator('#auto-profile-select').select_option(PROFILE)
            page.locator('#auto-watch-panel > summary').click();ready(page)
            assert not calls and count(traffic,'auto-watch-start')==0 and count(traffic,'auto-watch-refresh')==0
            no_overflow(page,stem);navbar_visible(page,stem);touch_targets(page,['#auto-watch-start'])
            page.locator('#auto-watch-start').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-before.png')))
            held=[];pattern='**/api/auto-watch-refresh'
            def pause(route):held.append(route)
            page.route(pattern,pause)
            try:
                with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-start')) as start:
                    page.locator('#auto-watch-start').focus();page.keyboard.press('Enter')
                assert page.evaluate('()=>document.activeElement.id')=='auto-watch-stop'
                initial=start.value.json();assert initial['status']=='active' and initial['current'] is None
                for _ in range(80):
                    if held:break
                    page.wait_for_timeout(50)
                assert len(held)==1 and not calls,(len(held),calls)
                with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-refresh')) as reply:held[0].continue_()
                first=reply.value.json();assert first['status']=='active' and first['current']['state']=='alternative_recommended',first
            finally:page.unroute(pattern,pause)
            page.wait_for_function("()=>document.querySelector('#auto-watch-current').textContent.includes('alternative schedule option')")
            assert len(calls)==2 and count(traffic,'auto-watch-refresh')==1
            assert 'Actual service and arrival unverified' in page.locator('#auto-watch-current').inner_text()
            page.locator('#auto-watch-current').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-first.png')))
            advance(page,clock,30);assert count(traffic,'auto-watch-refresh')==1 and len(calls)==2
            advance(page,clock,29);assert count(traffic,'auto-watch-refresh')==1 and len(calls)==2
            assert page.locator('#auto-watch-current').text_content()==''  # expires before next refresh
            clock['scenario']='missing'
            with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-refresh')) as changed:advance(page,clock,2)
            data=changed.value.json();assert data['status'] in ('active','evidence_unavailable'),data
            page.wait_for_function("()=>!document.querySelector('#auto-watch-current').textContent.includes('alternative schedule option')")
            assert len(calls)==4 and count(traffic,'auto-watch-refresh')==2
            page.locator('#auto-watch-status').scroll_into_view_if_needed();page.screenshot(path=str(out/(stem+'-unknown.png')))
            with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):hide(page,True)
            wait_off(page);before=count(traffic,'auto-watch-refresh');source_count=len(calls)
            hide(page,False);ready(page)
            # Explicit restart during the cross-session cooldown does not
            # fetch until the server's remaining delay; stop immediately.
            with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-start')) as restart:page.locator('#auto-watch-start').click()
            delay=restart.value.json()['next_poll_after_seconds'];assert delay>=55,delay
            assert count(traffic,'auto-watch-refresh')==before and len(calls)==source_count
            with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):
                page.locator('#auto-watch-stop').focus();page.keyboard.press('Enter')
            wait_off(page);ready(page);assert page.evaluate('()=>document.activeElement.id')=='auto-watch-start'
            advance(page,clock,61);ready(page)
            assert count(traffic,'auto-watch-refresh')==before and len(calls)==source_count
            if size[0]==375:
                # Hold a start response, then change profile. Late successful
                # token must be explicitly stopped and never refreshed.
                pending=[];pattern='**/api/auto-watch-start'
                def delay_start(route):pending.append(route)
                page.route(pattern,delay_start)
                try:
                    page.locator('#auto-watch-start').click()
                    for _ in range(80):
                        if pending:break
                        page.wait_for_timeout(50)
                    assert len(pending)==1
                    page.locator('#auto-profile-select').select_option(SECOND);wait_off(page)
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):pending[0].continue_()
                    ready(page);assert count(traffic,'auto-watch-refresh')==before and len(calls)==source_count
                finally:page.unroute(pattern,delay_start)
                # Successful restart with current profile, held refresh and
                # navigation away. Arriving stale response must not repopulate.
                pending=[];pattern='**/api/auto-watch-refresh'
                def delay_refresh(route):pending.append(route)
                page.route(pattern,delay_refresh)
                try:
                    page.locator('#auto-watch-start').click()
                    for _ in range(80):
                        if pending:break
                        page.wait_for_timeout(50)
                    assert len(pending)==1
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):page.locator('#agent-tab').click()
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-refresh')):pending[0].continue_()
                    page.locator('#saved-tab').click();wait_off(page)
                    assert len(calls)==source_count
                finally:page.unroute(pattern,delay_refresh)
                ready(page)
                # Manual stop on explicit restart; use later departure
                # to stay in today's future window.
                page.locator('#auto-profile-depart').fill('2026-12-25T14:20')
                with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-start')):page.locator('#auto-watch-start').click()
                pending=[];pattern='**/api/auto-watch-stop'
                def delayed_stop(route):pending.append(route)
                page.route(pattern,delayed_stop)
                try:
                    page.locator('#auto-watch-stop').focus();page.keyboard.press('Enter')
                    for _ in range(80):
                        if pending:break
                        page.wait_for_timeout(50)
                    assert len(pending)==1
                    page.locator('#agent-tab').click()
                    with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):pending[0].continue_()
                    assert page.evaluate('()=>document.activeElement.id')=='agent-title'
                finally:page.unroute(pattern,delayed_stop)
                page.locator('#saved-tab').click();wait_off(page);before=count(traffic,'auto-watch-refresh')
                advance(page,clock,61);assert count(traffic,'auto-watch-refresh')==before
                # A short remaining departure window expires independently
                # of the next polling interval and clears current content.
                ready(page);departure=(clock['now']+timedelta(minutes=1)).replace(second=0,microsecond=0)
                page.locator('#auto-profile-depart').fill(departure.strftime('%Y-%m-%dT%H:%M'))
                with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-refresh')):page.locator('#auto-watch-start').click()
                with page.expect_response(lambda r:r.url.endswith('/api/auto-watch-stop')):advance(page,clock,61)
                wait_off(page);last=count(traffic,'auto-watch-refresh');advance(page,clock,61);assert count(traffic,'auto-watch-refresh')==last
            # Activity reads the selected revision only on request. It never starts a watch.
            page.locator("#agent-tab").click()
            assert "Off" in page.locator("#activity-watch").inner_text()
            assert count(traffic, "auto-commute-history") == 0
            with page.expect_response(lambda r: r.url.endswith("/api/auto-commute-history")):
                page.get_by_role("button", name="Read bus commute history").click()
            page.locator("#activity-auto-history").get_by_text("No derived checks remembered.").wait_for()
            assert count(traffic, "auto-commute-history") == 1
            page.screenshot(path=str(out/(stem+"-activity.png")))
            assert not attempted and not errors and not models,(attempted,errors,models)
            assert all(a[1] not in ('/api/check-auto-commute','/api/auto-commute-agent') for a in traffic)
            print('PASS',stem,flush=True);return {'viewport':size,'scheme':scheme,'status':'pass','provider_fixture_calls':len(calls),'model_calls':len(models),'external_requests':len(attempted),'page_errors':len(errors),'memory_unchanged':True,'stale_responses_discarded':2 if size[0]==375 else 0,'entry_provider_calls':0,'cooldown_restart_no_fetch':True,'hidden_no_resume':True,'current_expiry_pass':True,'manual_stop_no_poll':True,'departure_expiry_pass':size[0]==375,'manual_profile_check_calls':0,'keyboard_start_stop_focus':True,'manual_stop_start_focus':True,'manual_stop_navigation_focus_preserved':size[0]==375}
        finally:ctx.close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--executable');p.add_argument('--channel');p.add_argument('--output',type=Path,default=Path('browser-qa/v160'));a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        args={'headless':True,'args':['--disable-webgl']}
        if a.executable:args['executable_path']=a.executable
        elif a.channel:args['channel']=a.channel
        browser=pw.chromium.launch(**args)
        reports=[gate(browser,a.output,size,scheme) for size,scheme in [((320,568),'light'),((375,812),'dark'),((1440,900),'light')]]
        browser.close()
    (a.output/'report.json').write_text(json.dumps(reports,indent=2))
if __name__=='__main__':main()
