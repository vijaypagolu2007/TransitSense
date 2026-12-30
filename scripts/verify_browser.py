"""Optional *actual browser* QA gate for the map-first console (synthetic data).

Windows Command Prompt, from the project folder:
    python -m pip install playwright
    python scripts/verify_browser.py --channel msedge

No downloaded Playwright browser is needed when Microsoft Edge is installed.
The script creates temporary synthetic indexes, a private loopback HTTP server,
and fake model/live providers. It never uses a real API key, real GPS, commute
memory, or the user's normal browser profile. External requests are blocked.
The real bundled street data is exercised locally; no map fixtures or network tiles.
Screenshots and a small JSON report go to browser-qa/ (or --output).

This tests actual DOM, layout, navigation and interactions; it does not certify
visual appeal, all accessibility requirements, real provider responses, or
network basemap styling. Review the images manually before accepting a design.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import json
import sys
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
from ui_fixture import fixture_service, server_context
VIEWPORTS = [(1440, 900), (768, 1024), (375, 812), (320, 568)]


def no_overflow(page, tag):
    dimensions = page.evaluate('''() => ({width: innerWidth, height: innerHeight,
      scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight,
      bodyWidth: document.body.scrollWidth, bodyHeight: document.body.scrollHeight})''')
    assert dimensions['scrollWidth'] <= dimensions['width'] + 2, (tag, 'document horizontal overflow', dimensions)
    assert dimensions['scrollHeight'] <= dimensions['height'] + 2, (tag, 'document vertical overflow', dimensions)
    return dimensions


def screenshot(page, output, stem):
    path = output / (stem + '.png')
    page.screenshot(path=str(path), animations='disabled')
    return path.name


def start_page(browser, origin, size, color_scheme='light', missing_streets=False, *, has_touch=False):
    ctx = browser.new_context(viewport={'width': size[0], 'height': size[1]},
        device_scale_factor=1, color_scheme=color_scheme, reduced_motion='reduce', has_touch=has_touch,
        locale='en-IN', timezone_id='Asia/Kolkata', service_workers='block')
    # Fresh profiles must stay local without a seeded preference.
    page = ctx.new_page()
    traffic, attempted, errors, local_assets = [], [], [], []
    def protect(route):
        url = route.request.url
        if missing_streets and url==origin+'/basemap/hyderabad.geojson':
            route.fulfill(status=404,body='Missing OSM map')
        elif url.startswith(origin + '/'):
            route.continue_()
        else:
            # Block any non-loopback request; log host only, no URL/payload.
            attempted.append(urlparse(url).scheme + '://' + (urlparse(url).hostname or ''))
            route.abort()
    ctx.route('**/*', protect)
    page.on('pageerror', lambda ex: errors.append(str(ex)))
    page.on('request', lambda req: traffic.append((req.method, urlparse(req.url).path)) if req.url.startswith(origin+'/api/') else None)
    page.on('response', lambda res: local_assets.append((urlparse(res.url).path,res.status)) if res.url.startswith(origin+'/basemap/') else None)
    page.goto(origin + '/', wait_until='domcontentloaded')
    page.wait_for_function("() => document.readyState === 'complete'")
    page.wait_for_function("() => performance.getEntriesByType('resource').some(r=>r.name.endsWith('/api/state'))")
    if missing_streets:
        page.wait_for_function("()=>document.querySelector('#map').dataset.basemap==='coordinate'")
    else:
        wait_local_map(page)
        assert ('/basemap/hyderabad.geojson',200) in local_assets, ('real map asset was not served',local_assets)
    return ctx, page, traffic, attempted, errors


def wait_local_map(page):
    page.wait_for_function("() => document.querySelector('#map').dataset.basemap === 'local' && Number(document.querySelector('#map').dataset.basemapFeatures)>1000", timeout=60000)
    page.wait_for_timeout(1000)
    # Merely showing a canvas is insufficient; renderer identifies the
    # non-empty, validated local FeatureCollection after actual rendering.
    renderer=page.locator('#map').get_attribute('data-renderer')
    assert renderer in {'webgl','canvas'}, renderer
    assert page.locator('.maplibregl-canvas,canvas').filter(visible=True).count() > 0
    attribution=page.locator('.ts-map-attribution').inner_text()
    assert 'OpenStreetMap' in attribution, attribution
    return renderer


def wait_action(page, selector, endpoint):
    with page.expect_response(lambda response: response.url.endswith('/api/'+endpoint)) as info:
        page.locator(selector).click()
    response = info.value
    assert response.ok, (endpoint, response.status, response.text()[:250])
    return response.json()


def select_journey_type(page, mode):
    if page.locator('#advanced').get_attribute('open') is None:
        page.locator('#advanced > summary').click()
    page.locator('#commute-mode').select_option(mode)


def click_pin(page, p):
    """Click a fixture location in the actual Mercator map, panning past overlays."""
    def northing(lat):
        return math.asinh(math.tan(math.radians(lat)))

    x = (p["lon"] - 78.2) / (78.7 - 78.2)
    y = (northing(17.7) - northing(p["lat"])) / (northing(17.7) - northing(17.2))
    for _ in range(12):
        bounds = page.locator(".ts-map-coverage").bounding_box()
        target = (bounds["x"] + x * bounds["width"], bounds["y"] + y * bounds["height"])
        if page.evaluate("p=>!!document.elementFromPoint(...p)?.closest('#map')", target):
            if page.evaluate("navigator.maxTouchPoints > 0"):
                page.touchscreen.tap(*target)
            else:
                page.mouse.click(*target)
            return
        size = page.locator("#map").bounding_box()
        dx, dy = target[0] - size["width"]/2, target[1] - size["height"]/2
        key = ("Right" if dx > 0 else "Left") if abs(dx) > abs(dy) else ("Down" if dy > 0 else "Up")
        page.locator("#map").press("Arrow" + key)
        page.wait_for_function("""before => {
            const b = document.querySelector('.ts-map-coverage').getBoundingClientRect();
            return Math.abs(b.x-before.x)>1 || Math.abs(b.y-before.y)>1;
        }""", arg=bounds)
    raise AssertionError(("Fixture pin not in visible map", target))


def select_pin(page, side, point):
    page.locator("#" + side + "-query").focus()
    page.locator("#pick-point").click()
    click_pin(page, point)
    page.wait_for_function("side=>document.querySelector('#'+side+'-query').value.includes('pin')", arg=side)


def choose_stop(page, field, query):
    page.locator('#'+field+'-query').fill(query)
    result = wait_action(page, '#search-'+field, 'search')
    assert result.get('status') == 'ok', result
    choices = page.locator('#search-results .stop-choice')
    choices.first.wait_for(state='visible')
    choice = choices.filter(has_text=query).first
    choice.click()
    assert query.casefold() in page.locator('#'+field+'-query').input_value().casefold()


def settings_button(page):
    return page.locator('#settings-live:visible,#settings-saved:visible,#settings-agent:visible')

def theme(page, mode, *, escape=False, capture=None):
    opener=settings_button(page)
    assert opener.count()==1
    trigger=opener.get_attribute('id')
    opener.click()
    page.locator('#settings-dialog').wait_for(state='visible')
    assert page.locator('#settings-dialog').evaluate('(e)=>e.open')
    touch_targets(page,['#settings-close','#theme-select'])
    page.locator('#theme-select').select_option(mode)
    expected = page.evaluate("()=>matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'") if mode == 'system' else mode
    page.wait_for_function("(mode) => document.documentElement.dataset.theme === mode", arg=expected)
    if capture:page.screenshot(path=str(capture),animations='disabled')
    if escape:page.keyboard.press('Escape')
    else:page.locator('#settings-close').click()
    page.locator('#settings-dialog').wait_for(state='hidden')
    page.wait_for_function("(id)=>document.activeElement.id===id",arg=trigger)

def navbar_visible(page,tag):
    boxes=page.locator('.bottom-nav button').evaluate_all("""els=>els.map(e=>{const r=e.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return {w:r.width,h:r.height,x:r.x,y:r.y,clickable:e===hit||e.contains(hit)}})""")
    assert len(boxes)==3 and max(b['w'] for b in boxes)-min(b['w'] for b in boxes)<2,(tag,'not 3 equal tabs',boxes)
    assert all(b['w']>=44 and b['h']>=44 and b['clickable'] for b in boxes),(tag,'nav clipped or small',boxes)
    assert page.locator('.bottom-nav #theme-select').count()==0


def theme_surfaces(page, output, stem):
    # Each navigation panel remains themed; cartography stays independent.
    for tab,panel,surface in [('live-tab','live-panel','#search-panel'),('saved-tab','saved-panel','#saved-panel .surface'),('agent-tab','agent-panel','#agent-panel .surface')]:
        page.locator('#'+tab).click()
        page.locator('#'+panel).wait_for(state='visible')
        colors=[]
        for mode in ('light','dark'):
            theme(page,mode,escape=(mode=='dark'),capture=output/(stem+'-'+tab+'-'+mode+'-settings.png'))
            assert settings_button(page).is_visible(),(stem,tab,mode)
            touch_targets(page,['#settings-'+tab.split('-')[0],'#live-tab','#saved-tab','#agent-tab'])
            navbar_visible(page,stem+tab+mode)
            colors.append(page.evaluate("(selector)=>[getComputedStyle(document.querySelector(selector)).backgroundColor,getComputedStyle(document.querySelector('.bottom-nav')).backgroundColor,getComputedStyle(document.body).backgroundColor]",arg=surface))
            no_overflow(page,stem+tab+mode)
            screenshot(page,output,stem+'-'+tab+'-'+mode)
        assert all(a!=b for a,b in zip(colors[0],colors[1])),(stem,tab,colors)
    page.locator('#live-tab').click()
    theme(page,'system')
    assert page.locator('#map').get_attribute('data-map-theme')=='light'

def ensure_visible(page, selector):
    target = page.locator(selector)
    target.wait_for(state='visible')
    # A control may live in a scrollable sheet; explicitly scroll it into view
    # instead of assuming that it appears in the currently collapsed view.
    target.scroll_into_view_if_needed()
    return target


def touch_targets(page, selectors):
    if page.viewport_size["width"] > 768:
        return
    for selector in selectors:
        node = page.locator(selector)
        if not node.is_visible():
            continue
        box = node.bounding_box()
        assert box and box['height'] >= 43 and box['width'] >= 43, (selector, 'small target', box)


def toolbar_visible(page, tag):
    result=page.evaluate("""() => [...document.querySelectorAll('#live-opt-in,#settings-live')].map(el=>{
      const r=el.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
      const hit=document.elementFromPoint(x,y);
      return {id:el.id,x:r.left,y:r.top,w:r.width,h:r.height,right:r.right,bottom:r.bottom,
        inView:r.left>=-1&&r.top>=-1&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1,
        clickable:hit===el||el.contains(hit)};
    })""")
    assert len(result)==2 and all(r['inView'] and r['clickable'] and r['w']>=43 and r['h']>=43 for r in result),(tag,'toolbar clipped or blocked',result)
    assert page.locator('#settings-live').evaluate("e=>!e.closest('#search-panel')"),(tag,'gear remains in brand header')
    assert all(r['w']<=48 and r['h']<=48 for r in result if r['id'] in ('live-opt-in','settings-live')),(tag,'not compact square controls',result)


def label_density(page, stem):
    labels=page.locator('.ts-map-place-label').filter(visible=True)
    count=labels.count()
    maximum=8 if page.viewport_size['width']<650 else 15
    assert count<=maximum,(stem,'contextual label overload',count)
    boxes=labels.evaluate_all("""els=>els.map(e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,text:e.textContent}})""")
    assert len({b['text'].casefold() for b in boxes})==len(boxes),(stem,'duplicate contextual labels',boxes)
    for i,a in enumerate(boxes):
        for b in boxes[i+1:]:
            assert not (a['x']<b['x']+b['w'] and a['x']+a['w']>b['x'] and a['y']<b['y']+b['h'] and a['y']+a['h']>b['y']),(stem,'overlapping contextual labels',a,b)
    return count

def map_settings(page, *, escape=False, capture=None):
    opener=settings_button(page)
    trigger=opener.get_attribute('id')
    opener.click()
    page.locator('#settings-dialog').wait_for(state='visible')
    touch_targets(page,['#settings-close'])
    assert page.locator('#street-online').is_visible()
    assert not page.locator('#street-online').is_checked()
    assert page.locator('#street-map-status').inner_text().strip()
    if capture:page.screenshot(path=str(capture),animations='disabled')
    if escape:page.keyboard.press('Escape')
    else:page.locator('#settings-close').click()
    page.locator('#settings-dialog').wait_for(state='hidden')
    page.wait_for_function("(id)=>document.activeElement.id===id",arg=trigger)

def map_credit_visible(page,stem):
    credit=page.locator('.ts-map-attribution')
    assert credit.is_visible()
    assert 'OpenStreetMap contributors' in credit.inner_text()
    box=credit.bounding_box()
    m=page.locator('#map').bounding_box()
    assert box and m and abs(box['x']-m['x'])<=6 and 0<=m['y']+m['height']-box['y']-box['height']<=6,(stem,'credit not fixed to map bottom-left',box,m)
    assert credit.get_attribute('data-credit-dock')=='map',(stem,'credit not on map')
    assert credit.evaluate("e=>e.closest('#map')!==null")
    assert box['height']<50,(stem,'credit takes too much vertical space',box)
    for link in credit.locator('a').all():
        assert link.is_visible()
        clickable=link.evaluate("""e=>[...e.getClientRects()].some(r=>{const h=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return h===e||e.contains(h)})""")
        assert clickable,(stem,'credit link occluded',link.inner_text())
    return credit

def street_integrity(page,output,stem,expected_points,expected_markers=None):
    root=page.locator('#map')
    assert int(root.get_attribute('data-route-points') or 0)==expected_points
    if expected_markers is not None:
        assert int(root.get_attribute('data-live-markers'))==expected_markers
    map_credit_visible(page,stem)
    if expected_points:route_visible(page,stem)
    map_settings(page,escape=True,capture=output/(stem+'-map-settings.png'))
    before=page.locator('#map canvas').first.evaluate("(canvas)=>canvas.toDataURL()")
    original=page.evaluate("()=>document.documentElement.dataset.theme")
    theme(page,'light' if original=='dark' else 'dark')
    assert page.locator('#map canvas').first.evaluate("(canvas)=>canvas.toDataURL()")==before
    assert root.get_attribute('data-map-theme')=='light'
    screenshot(page,output,stem+'-alternate-ui-theme')
    theme(page,original)
    if expected_points and page.viewport_size['width']<=840:
        page.locator('#view-evidence').click()
        page.locator('#sheet-detail').wait_for(state='visible')
        map_credit_visible(page,stem+' expanded')
        screenshot(page,output,stem+'-expanded')
        page.locator('#expand-sheet').click()
        page.locator('#sheet-detail').wait_for(state='hidden')
    assert int(root.get_attribute('data-route-points') or 0)==expected_points
    if expected_markers is not None:
        assert int(root.get_attribute('data-live-markers'))==expected_markers

def route_visible(page, stem):
    # Actual rendered endpoint bounding boxes should sit in the available map
    # region, not underneath floating controls or the collapsed result sheet.
    result = page.evaluate("""() => {
      const map=document.querySelector('#map').getBoundingClientRect();
      const covers=[...document.querySelectorAll('#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#live-info,.bottom-nav,.ts-map-attribution')].map(e=>({id:e.id||e.className,r:e.getBoundingClientRect(),visible:!!e.getClientRects().length})).filter(x=>x.visible&&x.r.width&&x.r.height);
      const endpoints=[...document.querySelectorAll('.ts-map-endpoint,.ts-map-end-label')].filter(e=>e.getClientRects().length && e.getBoundingClientRect().width>0 && e.getBoundingClientRect().height>0).map(e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
        return {x,y,occluded:covers.filter(c=>x>c.r.left&&x<c.r.right&&y>c.r.top&&y<c.r.bottom).map(c=>c.id),
                inMap:x>=map.left&&x<=map.right&&y>=map.top&&y<=map.bottom};
      }); return endpoints;
    }""")
    assert len(result) >= 2, (stem,'missing route endpoints',result)
    assert all(p['inMap'] and not p['occluded'] for p in result), (stem,'obscured route endpoints',result)


def run_flow(page, traffic, counters, service, output, stem):
    images = []
    # Test keyboard access before pointer flow. The first focusable target
    # should be a visible skip link; activation reaches the search landmark.
    page.keyboard.press('Tab')
    focused = page.evaluate("document.activeElement && document.activeElement.textContent.trim()")
    assert 'skip' in focused.casefold(), (stem, 'missing initial skip link', focused)
    page.keyboard.press('Enter')
    assert page.evaluate("document.activeElement.id") == 'search-title', (stem,'skip did not move focus')
    touch_targets(page, ['#toggle-search','#search-origin','#search-destination','#check-button',
        '#live-opt-in','#zoom-in','#zoom-out','#map-reset','#live-tab','#saved-tab','#agent-tab'])
    assert page.locator('#live-opt-in').get_attribute('aria-pressed') == 'false'
    assert page.locator('#live-opt-in').is_disabled(), 'Live markers require a supported displayed bus journey'
    assert not page.locator('#street-online').is_checked()
    assert not counters['source_calls'] and not counters['model_calls']
    toolbar_visible(page,stem+' startup')
    label_density(page,stem+' startup')
    theme(page, 'dark')
    images.append(screenshot(page, output, stem+'-dark-startup'))
    no_overflow(page, stem+' dark')
    theme(page, 'light')
    images.append(screenshot(page, output, stem+'-light-startup'))
    theme(page, 'system')
    theme_surfaces(page,output,stem)
    select_journey_type(page, "bus")

    if page.viewport_size['width'] == 320:
        # Narrow viewport pin selection still requires an exact indexed stop.
        page.locator('#origin-query').focus()
        page.locator('#pick-point').press('Enter')
        with page.expect_response(lambda r: r.url.endswith('/api/nearby')) as response:
            click_pin(page, {'lat': 17.42, 'lon': 78.52})
        near = response.value.json()
        assert near['status']=='ok' and near['candidates'][0]['stop_id']=='beta',near
        assert 'straight-line' in page.locator('#search-results').inner_text().casefold()
        page.locator('#search-results .stop-choice').filter(has_text='Beta').first.click()
        assert 'beta' in page.locator('#origin-query').input_value().casefold()
        images.append(screenshot(page,output,stem+'-map-pick'))

    # Ad-hoc planning: select exact fixture stops via search. No profile or
    # model request is required and a memory file must not be created.
    choose_stop(page, 'origin', 'Beta')
    choose_stop(page, 'destination', 'Gamma')
    page.locator('#trip-options summary').click()
    page.locator('#depart-at').fill('2026-12-25T08:00')
    page.locator('#arrive-by').fill('08:20')
    page.locator('#max-transfers').select_option('0')
    # Close the options sheet; the browser should still expose Check journey.
    page.locator('#trip-options summary').click()
    result = wait_action(page, '#check-button', 'plan')
    assert result['status'] == 'ok' and result['saved_profile'] is False, result
    assert result['live_requested'] is False and result['previous_observation'] is None
    assert not service.memory_db.exists()
    assert not counters['source_calls'] and not counters['model_calls'] and not counters['live_calls']
    leg = result['journeys'][0]['legs'][0]
    assert leg['geometry']['type'] == 'stop_sequence_schematic', leg
    points = leg['geometry']['points']
    assert points[0]['stop_id'] == 'beta' and points[-1]['stop_id'] == 'gamma', points
    page.wait_for_function("() => Number(document.querySelector('#map').dataset.routePoints)>=2")
    page.locator('.ts-map-endpoint').filter(visible=True).first.wait_for(state='visible')
    assert page.locator('#journey-summary').inner_text().strip()
    assert page.locator('#map').get_attribute('data-route-schematic-legs')=='0'
    assert page.locator('.ts-map-route').count()==0
    images.append(screenshot(page, output, stem+'-planned'))
    no_overflow(page, stem+' route')
    route_visible(page, stem)
    toolbar_visible(page,stem+' route')
    page.locator('#view-evidence').click()
    page.locator('#sheet-detail').wait_for(state='visible')
    # Scrollable container must expose detail content; verify actual sheet
    # viewport instead of assuming scrollability from CSS declaration.
    # On narrow screens the summary and evidence share a scrollable sheet.
    page.locator("#schedule-output").scroll_into_view_if_needed()
    exposed=page.evaluate("""() => {const sheet=document.querySelector('#journey-sheet').getBoundingClientRect(),detail=document.querySelector('#sheet-detail').getBoundingClientRect(); return Math.min(sheet.bottom,detail.bottom)-Math.max(sheet.top,detail.top)}""")
    assert exposed >= 75, (stem,'expanded evidence has no readable viewport',exposed)
    assert 'gamma' in page.locator('#schedule-output').inner_text().casefold()
    assert 'beta' in page.locator('#schedule-output').inner_text().casefold()
    images.append(screenshot(page, output, stem+'-evidence'))
    no_overflow(page, stem+' evidence')
    # Explicit close control - there must be an accessible alternative to drag.
    page.locator('#expand-sheet').click()
    page.locator('#sheet-detail').wait_for(state='hidden')

    # Live layer is opt-in. It must expose a real map snapshot via local
    # service, not leak raw GPS record identifiers to the browser.
    snapshot = wait_action(page, '#live-opt-in', 'map-snapshot')
    assert snapshot['status'] == 'fresh_observations', snapshot
    assert len(snapshot['observations']) == 1, snapshot
    assert all('id' not in point and 'vehicle_id' not in point for point in snapshot['observations'])
    assert page.locator('#live-opt-in').get_attribute('aria-pressed') == 'true'
    page.locator('#live-info').wait_for(state='visible')
    page.wait_for_function("() => Number(document.querySelector('#map').dataset.liveMarkers)>0")
    visible_svg=page.locator('.ts-map-marker').filter(visible=True)
    if visible_svg.count():
        assert 0 < visible_svg.count() <= snapshot['displayed_count']
        assert page.locator('.ts-map-marker:not([data-association=selected_route])').count()==0
        assert page.locator('.ts-map-marker[data-association=selected_route]').count() > 0
    route_visible(page, stem+' live map')
    street_integrity(page,output,stem+'-live',len(points),int(page.locator('#map').get_attribute('data-live-markers')))
    page.locator('#live-info-toggle').click()
    page.locator('#live-info-content').wait_for(state='visible')
    live_text = page.locator('#live-info').inner_text().casefold()
    assert 'unverified' in live_text or 'not' in live_text or 'unknown' in live_text, live_text
    page.locator('#marker-list-details summary').click()
    choice=page.locator('#marker-list .marker-choice').first
    choice.focus()
    page.keyboard.press('Enter')
    page.locator('#marker-info').wait_for(state='visible')
    assert 'not a confirmed arrival' in page.locator('#marker-info').inner_text().casefold()
    images.append(screenshot(page, output, stem+'-live-expanded'))
    # Selecting an observation replaces the list with its detail view.
    page.locator('#marker-info .marker-detail-close').press('Enter')
    page.locator('#marker-info').wait_for(state='hidden')
    choice.wait_for(state='visible')
    page.locator('#marker-list-details summary').click()
    page.locator('#live-info-toggle').click()
    images.append(screenshot(page, output, stem+'-live'))
    page.locator('#live-opt-in').click()
    assert page.locator('#live-opt-in').get_attribute('aria-pressed') == 'false'
    page.wait_for_function("() => Number(document.querySelector('#map').dataset.liveMarkers)===0")
    assert not counters['model_calls']

    # Save only via explicit shortcut and named form, then inspect assistant
    # with an isolated replay (no provider or model calls from replay).
    page.locator('#save-trip-shortcut').click()
    page.locator('#saved-panel').wait_for(state='visible')
    page.locator('#commute-name').fill('morning')
    saved = wait_action(page, '#save-button', 'save')
    assert saved.get('status') == 'ok', saved
    assert service.memory_db.exists()
    images.append(screenshot(page, output, stem+'-saved'))
    assert not counters['model_calls']
    page.locator('#agent-tab').click()
    page.locator('#agent-panel').wait_for(state='visible')
    page.locator('#scenario').select_option('cancellation')
    replay = wait_action(page, '#replay-button', 'replay')
    assert replay.get('status') == 'ok', replay
    assert 'simulat' in page.locator('#replay-output').inner_text().casefold()
    assert not counters['model_calls']
    images.append(screenshot(page, output, stem+'-scenario'))
    no_overflow(page, stem+' scenario')
    page.locator('#live-tab').click()
    page.locator('#live-panel').wait_for(state='visible')
    theme(page, 'dark')
    before = len(traffic)
    page.reload(wait_until='load')
    page.wait_for_function("() => document.documentElement.dataset.theme === 'dark'")
    wait_local_map(page)
    assert page.locator('#theme-select').input_value() == 'dark'
    assert page.locator('#settings-dialog').is_hidden()
    assert page.locator('#live-opt-in').get_attribute('aria-pressed') == 'false'
    assert not page.locator('#street-online').is_checked()
    assert traffic[before:] == [('GET','/api/state')], traffic[before:]
    assert not counters['model_calls']
    images.append(screenshot(page, output, stem+'-persisted-dark'))
    return images


def local_basemap_gate(browser, output):
    """Verify explicitly local source, stable map pixels and missing-data fallback."""
    with fixture_service('indexed') as (service,counters), server_context(service) as origin:
        ctx,page,traffic,attempted,errors=start_page(browser,origin,(1440,900))
        try:
            assert traffic == [('GET','/api/state')]
            assert not attempted and not errors
            street=lambda:page.locator('#map canvas').first.evaluate("(canvas)=>canvas.toDataURL()")
            pixels=street()
            screenshot(page,output,'local-street-map-light')
            theme(page,'dark')
            wait_local_map(page)
            assert page.locator('#map').get_attribute('data-map-theme')=='light'
            assert street()==pixels
            screenshot(page,output,'local-street-map-dark-ui')
            map_settings(page)
            assert not attempted and not errors
            assert not counters['model_calls'] and not counters['source_calls']
        finally:ctx.close()
        ctx,page,traffic,attempted,errors=start_page(browser,origin,(375,812),missing_streets=True)
        try:
            assert page.locator('#map').get_attribute('data-basemap')=='coordinate'
            assert not attempted and not errors,(attempted,errors)
        finally:ctx.close()
        ctx,page,traffic,attempted,errors=start_page(browser,origin,(320,568))
        try:
            theme(page,'dark')
            page.locator('#toggle-search').click()
            toolbar_visible(page,'320 collapsed no journey')
            map_credit_visible(page,'320 collapsed no journey')
            screenshot(page,output,'320-collapsed-no-route-street')
            theme(page,'light',escape=True)
            assert not attempted and not errors,(attempted,errors)
        finally:ctx.close()
    print('PASS local street independent of app appearance; missing assets and collapsed search handled')
    return 'passed: local street, theme independence and no external traffic'

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--channel', default='msedge' if sys.platform == 'win32' else 'chromium',
        help='Installed Playwright Chromium channel (default: msedge on Windows)')
    parser.add_argument('--executable', default=None, help='Optional installed browser executable instead of channel')
    parser.add_argument('--output', type=Path, default=ROOT / 'browser-qa', help='Screenshot/report destination')
    parser.add_argument('--viewport', action='append', help='Run specific WIDTHxHEIGHT (repeatable); default four views')
    parser.add_argument('--local-basemap', action='store_true', help='Additional real local street-map and toggle gate')
    parser.add_argument('--canvas-only',action='store_true',help='Use local deterministic canvas renderer')
    parser.add_argument('--software-gl', action='store_true', help='Use Chromium SwiftShader for isolated headless QA only')
    args = parser.parse_args()
    sizes = VIEWPORTS if not args.viewport else [tuple(map(int, v.lower().split('x'))) for v in args.viewport]
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        parser.exit(2, 'Playwright is optional: python -m pip install playwright\n')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    reports = []
    map_gate = 'not requested'
    with sync_playwright() as p:
        launch = {'headless': True}
        if args.software_gl:
            launch['args']=['--enable-unsafe-swiftshader','--use-gl=angle','--use-angle=swiftshader']
        if args.canvas_only:launch['args']=['--disable-webgl']
        if args.executable:
            launch['executable_path'] = args.executable
        elif args.channel:
            launch['channel'] = args.channel
        try:
            browser = p.chromium.launch(**launch)
        except Exception as exc:
            parser.exit(2, f'Browser unavailable ({args.channel}): {str(exc).splitlines()[0]}\n'
                'Install Edge, then run with --channel msedge on Windows. No browser was tested.\n')
        try:
            for width, height in sizes:
                stem = f'{width}x{height}'
                with fixture_service('indexed') as (service, counters), server_context(service) as origin:
                    ctx, page, traffic, attempted, errors = start_page(browser, origin, (width,height))
                    try:
                        assert traffic == [('GET','/api/state')], (stem, traffic)
                        assert not attempted, (stem, 'startup contacted external service', attempted)
                        assert not errors, (stem, errors)
                        metrics = no_overflow(page, stem+' startup')
                        images = [screenshot(page, output, stem+'-startup')]
                        images.extend(run_flow(page, traffic, counters, service, output, stem))
                        assert not errors, (stem, errors)
                        assert not attempted, (stem, attempted)
                        reports.append({'viewport': stem, 'metrics': metrics, 'requests': traffic,
                                        'screenshots': images})
                        print('PASS', stem, len(traffic), 'same-origin API requests')
                    except Exception:
                        screenshot(page, output, stem+'-failure')
                        raise
                    finally:
                        ctx.close()
            if args.local_basemap:
                map_gate=local_basemap_gate(browser,output)
        finally:
            browser.close()
    (output / 'report.json').write_text(json.dumps({'viewports': reports, 'maplibre': map_gate,
        'scope': 'Actual local geographic map with synthetic transit/live fixtures; manually review screenshots.'}, indent=2), encoding='utf-8')
    print('Browser QA screenshots and JSON report:', output)


if __name__ == '__main__':
    main()
