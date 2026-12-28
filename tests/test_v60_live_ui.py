"""Optional offline Node VM regression gate for the V6 live panel.

Run explicitly: python tests/test_v60_live_ui.py
No browser or provider calls. Uses production live-panel functions, mocked
DOM elements and a controllable API promise. Browser layout and accessibility
tree are covered separately; this gate does not require Node for the Python
release suite.
"""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "transitsense" / "web" / "app.js"

NODE_TEST = r"""
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const script=fs.readFileSync(process.argv[1],'utf8');
function fragment(start,end){
  const a=script.indexOf(start),b=script.indexOf(end,a+start.length);
  assert.ok(a>=0&&b>a);
  return script.slice(a,b);
}
const prefix=`
class Element{
  constructor(){this.hidden=false;this.dataset={};this.children=[];this.textContent="";this.attrs={};}
  replaceChildren(){this.children=[];this.textContent="";}
  append(child){this.children.push(child);}
  focus(){document.activeElement=this;}
  contains(child){return child===this||this.children.some(x=>x.contains(child));}
  setAttribute(k,v){this.attrs[k]=v;}
  removeAttribute(k){delete this.attrs[k];}
  addEventListener(){}
}
const elements={};
const $=id=>elements[id]||(elements[id]=new Element());
const document={activeElement:null,hidden:false};
$("marker-info").hidden=true;
const list=v=>Array.isArray(v)?v:[];
const obj=v=>v&&typeof v==="object"&&!Array.isArray(v)?v:{};
const txt=(v,f)=>typeof v==="string"&&v?v:f;
const dateTime=v=>String(v)+" IST";
const human=v=>String(v);
const add=(el,tag,text)=>{const child=new Element();child.textContent=text;el.append(child);return child;};
const clear=id=>{const el=$(id);el.replaceChildren();return el;};
let drawn=[],pending=null,requests=0,scheduled=0;
const MAP={setMarkers(rows){drawn=rows.slice();},reset(){}};
const notify=()=>{},updateControls=()=>{},collapseForMap=()=>{},setPickSide=()=>{};
const app={displayedJourney:{legs:[{route_id:"R"}]},displayedJourneyMode:"bus",lastCheck:{},page:"live",live:true,liveGeneration:1,liveStarted:Date.now(),liveTimer:null,scopeVersion:0,markerPage:0,liveSnapshot:null};
const api=()=>{requests++;return new Promise(resolve=>{pending=resolve;});};
const setTimeout=()=>{scheduled++;return 1;};
const clearTimeout=()=>{};
`;
const test=String.raw`
(async()=>{
  const now=1700000000;
  const marker={lat:17.4,lon:78.5,age_seconds:12,route_id:"R",association:"selected_route"};
  const unknown={lat:17.5,lon:78.6,age_seconds:15,association:"route_unknown"};
  const other={lat:17.6,lon:78.7,age_seconds:18,route_id:"T",association:"other_indexed_route"};
  const health={status:"healthy",provider:{state:"accepted",route_id:"PRIVATE-DO-NOT-ECHO"},positions:{state:"accepted",entity_counts:{total:9999},extra:"PRIVATE-DO-NOT-ECHO"},scope_note:"PRIVATE-DO-NOT-ECHO"};
  const clean={status:"fresh_observations",static_version_match:true,checked_at:now,age_seconds:10,observed_count:3,unknown_route_count:1,route_identity_counts:{reported_route:1,indexed_trip_route:1,unknown:1},observations:[marker,unknown,other],route_catalog:{R:{route_number:"10"}},source_health:health};
  showSnapshot(clean);
  let text=$("live-info-body").textContent;
  assert.match(text,/Feed timestamp fresh/);
  assert.match($("live-source-context").textContent,/Provider status fresh/);
  assert.match(text,/2 of 3 fresh area observations linked to the schedule/);
  assert.match($("live-source-context").textContent,/1 reported route ID, 1 exact indexed-trip lookup/);
  assert.match(text,/1 of 3 fresh observations had no indexed route association/);
  assert.match(text,/not service or arrival confirmation/);
  assert.doesNotMatch(text+$("live-source-context").textContent,/PRIVATE-|9999/);
  assert.equal(drawn.length,1);
  assert.equal(drawn[0].route_id,"R");
  assert.equal($("marker-list").children.length,1);
  assert.equal($("live-info").dataset.live,"fresh");
  displayMarker(marker);
  assert.equal($("marker-info").hidden,false);
  // During the poll, not even the last snapshot's aggregate evidence survives.
  const p=liveTick(1);
  assert.equal(requests,1);
  assert.equal(drawn.length,0);
  assert.equal($("marker-list").children.length,1); // empty-state paragraph
  assert.equal($("marker-info").hidden,true);
  assert.match($("live-info-body").textContent,/cleared while awaiting/);
  assert.doesNotMatch($("live-info-body").textContent,/2 of 3|Provider status fresh/);
  assert.equal($("live-source-context").textContent,"");
  pending({status:"stale_or_unavailable",checked_at:now+30,reason:"Current service is unknown.",source_health:{status:"unavailable",provider:{state:"stale"},positions:{state:"provider_rejected"}}});
  await p;
  assert.equal(app.live,false);
  assert.equal(drawn.length,0);
  assert.equal(scheduled,0);
  assert.match($("live-info-title").textContent,/Live source unavailable/);
  assert.match($("live-info-body").textContent,/Provider status stale/);
  assert.doesNotMatch($("live-info-body").textContent,/2 of 3/);
  assert.doesNotMatch($("live-source-context").textContent,/Identity basis|Provider status fresh/);
  resetLiveScope();
  assert.equal($("live-info").hidden,true);
  assert.doesNotMatch($("live-info-body").textContent,/Provider status stale/);
  assert.equal($("live-source-context").textContent,"");
  // A fresh snapshot may carry no matched vehicles. Never say none are running.
  showSnapshot({...clean,observations:[unknown,other],observed_count:2,route_identity_counts:{reported_route:0,indexed_trip_route:1,unknown:1}});
  assert.match($("live-info-title").textContent,/No route matches/);
  assert.match($("live-info-body").textContent,/Feed timestamp fresh/);
  assert.match($("live-info-body").textContent,/does not mean buses are not running/);
  assert.equal(drawn.length,0);
  displayMarker(marker);
  assert.equal($("marker-info").hidden,true);
  // Fresh feed / unavailable schedule associations is distinct from stale feed.
  showSnapshot({...clean,static_version_match:false,source_health:{status:"degraded",provider:{state:"accepted"},positions:{state:"version_mismatch"}}});
  assert.match($("live-info-title").textContent,/Route matching unavailable/);
  assert.match($("live-info-body").textContent,/Feed timestamp fresh/);
  assert.match($("live-info-body").textContent,/current service is unknown/);
  assert.match($("live-source-context").textContent,/version differs from the local schedule/);
  assert.doesNotMatch($("live-source-context").textContent,/Identity basis:/);
  assert.equal(drawn.length,0);
  // No bogus coverage or provider text from malformed optional fields.
  showSnapshot({...clean,route_identity_counts:{reported_route:4,indexed_trip_route:0,unknown:1},source_health:{status:"degraded",provider:{state:"__proto__"},positions:{state:"PRIVATE-UNRECOGNIZED"}}});
  assert.doesNotMatch($("live-info-body").textContent+$("live-source-context").textContent,/Identity basis:|PRIVATE-|\[object Object\]/);
  showSnapshot({...clean,route_identity_counts:{reported_route:1,indexed_trip_route:-1,unknown:1}});
  assert.doesNotMatch($("live-source-context").textContent,/Identity basis:/);
  const current={...marker,age_seconds:17};
  showSnapshot({...clean,observations:[current,unknown,other],age_seconds:-3});
  assert.match($("live-info-body").textContent,/timestamp 3s ahead at check/);
  displayMarker(marker);
  assert.equal($("marker-info").hidden,true);
  displayMarker(current);
  assert.equal($("marker-info").hidden,false);
  clearLivePanel();
  assert.equal(drawn.length,0);
  assert.equal($("marker-info").hidden,true);
  assert.equal($("live-info").hidden,true);
  assert.doesNotMatch($("live-source-context").textContent,/Identity basis:/);
  console.log("PASS V6 actual live-panel functions: fresh coverage, no matches, mismatch, stale refresh, safe diagnostics, marker scope and clearing; synthetic DOM only");
})().catch(e=>{console.error(e);process.exitCode=1;});
`;
const context=vm.createContext({console,assert,process});
vm.runInContext(prefix+fragment('function resetLiveScope(){','function clearPlan(){')+fragment('function expandLiveInfo(','const themeMedia=')+test,context);
"""


class LivePanelStaticContract(unittest.TestCase):
    def test_diagnostic_code_has_no_new_provider_request_or_raw_provider_fields(self):
        source = APP.read_text(encoding="utf-8")
        block = source[source.index("function liveHealthDetail("):source.index("function markerAge(")]
        self.assertNotIn("scope_note", block)
        self.assertNotIn("entity_counts", block)
        self.assertNotIn("fetch(", block)
        self.assertNotIn("api(", block)
        self.assertEqual(source.count('api("map-snapshot",'), 1)
        self.assertIn("Object.hasOwn(dict,key)", block)


if __name__ == "__main__":
    subprocess.run(["node", "-e", NODE_TEST, str(APP)], cwd=ROOT, check=True, timeout=20)
    unittest.main()
