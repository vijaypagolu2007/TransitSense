"""Marker accessibility contract plus explicit Node test of actual JS functions.

Run explicitly: python -B tests/test_v370_marker_access.py
Uses synthetic DOM only; no rendering/browser, model, provider or memory calls.
"""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'transitsense/web/app.js'
MAP = ROOT / 'transitsense/web/map.js'

NODE = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const appSrc=fs.readFileSync(process.argv[1],'utf8'),mapSrc=fs.readFileSync(process.argv[2],'utf8');
function fragment(src,a,b){const i=src.indexOf(a),j=src.indexOf(b,i+a.length);assert.ok(i>=0&&j>i);return src.slice(i,j);}
const setup=`
class E {
 constructor(){this.attrs={};this.children=[];this.hidden=false;this.listeners={};this.dataset={};}
 contains(x){return x===this||this.children.some(c=>c.contains(x));}
 setAttribute(k,v){this.attrs[k]=v;}
 removeAttribute(k){delete this.attrs[k];}
 replaceChildren(){this.children=[];}
 focus(){document.activeElement=this;}
 addEventListener(k,f){this.listeners[k]=f;}
 click(){if(!this.disabled)this.listeners.click?.();}
}
const elements={},document={activeElement:null};
const $=id=>elements[id]??(elements[id]=new E());
const clear=id=>{$(id).replaceChildren();return $(id);};
const add=(parent,tag,text,cls)=>{const e=new E();e.tag=tag;e.textContent=text;e.cls=cls;parent.children.push(e);return e;};
const list=v=>Array.isArray(v)?v:[];
const obj=v=>v&&typeof v==="object"&&!Array.isArray(v)?v:{};
const human=v=>v;
const selectedBusRoutes=()=>["R", "L".repeat(200)];
const app={markerPage:0,liveSnapshot:null};
let draws=0,drawn=[];
const MAP={setMarkers(rows){draws++;drawn=rows;}};
function expandLiveInfo(expanded){$("live-info-content").hidden=!expanded;}
function setSearchCollapsed(){}
function setPickSide(){}
$("marker-info").hidden=true;
const clean=(rows)=>({status:"fresh_observations",static_version_match:true,observations:rows,route_catalog:{R:{route_number:"10"}}});
const m={route_id:"R",association:"selected_route",lat:17.4,lon:78.5,age_seconds:12};
function snapshot(rows){app.liveSnapshot=clean(rows);app.markerPage=0;renderMarkers();}
`;
const test=`
const rows=Array.from({length:31},(_,i)=>({...m,lat:17.4+i/10000}));
snapshot(rows);
const first=$("marker-list").children[0],second=$("marker-list").children[1];
assert.notEqual(first.attrs["aria-label"],second.attrs["aria-label"]);
assert.match(first.attrs["aria-label"],/^Observation 1 /);
assert.match(second.attrs["aria-label"],/^Observation 2 /);
assert.doesNotMatch(first.attrs["aria-label"],/17\\.4|78\\.5/);
$("marker-next").focus();const before=draws;changeMarkerPage(1);
assert.equal(draws,before);assert.equal(document.activeElement,$("marker-list").children[0]);
assert.match(document.activeElement.attrs["aria-label"],/^Observation 16 /);
$("marker-next").focus();changeMarkerPage(1);
assert.equal($("marker-next").disabled,true);
assert.equal(document.activeElement,$("marker-list").children[0]);
assert.match(document.activeElement.attrs["aria-label"],/^Observation 31 /);
first.click();assert.equal($("marker-info").hidden,true);
const invoker=$("marker-list").children[0];invoker.focus();invoker.click();
assert.equal($("marker-info").hidden,false);
const close=$("marker-info").children[0].children[1];close.click();
assert.equal($("marker-info").hidden,true);assert.equal(document.activeElement,invoker);
$("marker-prev").focus();snapshot([m]);
assert.equal($("marker-prev").disabled,true);assert.equal(document.activeElement,$("live-info-toggle"));
invoker.click();assert.equal($("marker-info").hidden,true);
const malformed=[{...m,lat:20},{...m,lon:80},{...m,age_seconds:1.5},{...m,age_seconds:91},{...m,age_seconds:-31},{...m,lat:NaN},null,{...m,route_id:"X"},{...m,association:"other_indexed_route"},{...m,route_id:"L".repeat(200)}];
snapshot([m,...malformed]);assert.equal(drawn.length,2);assert.equal($("marker-list").children.length,2);
assert.equal(drawn[1].route_id,"L".repeat(200));
assert.equal(cleanMarkers([m,...malformed.filter(p=>p?.route_id!=="X")]).length,2);
assert.equal(cleanMarkers([malformed.at(-1)])[0].route_id,"L".repeat(200));
app.liveSnapshot={...clean([m]),static_version_match:false};renderMarkers();assert.equal(drawn.length,0);
console.log("PASS 6 focused actual app/map controls: distinct names, pagination, detached handlers, close restore, refresh focus, validation parity and long exact ID");
`;
const mapFuncs=fragment(mapSrc,'  const valid=','  const normalize=')+fragment(mapSrc,'  function cleanMarkers(','  function pointLabel(');
vm.runInNewContext(setup+fragment(appSrc,'function markerAge(','function clearLivePanel(')+mapFuncs+test,{assert,console});
"""

class MarkerContract(unittest.TestCase):
    def test_snapshot_ordinals_not_identity(self):
        text=APP.read_text(encoding='utf8')
        self.assertIn('b.setAttribute("aria-label","Observation "+(app.markerPage*15+offset+1)',text)
        self.assertIn('generation!==app.markerListGeneration',text)
        self.assertIn('if(!pageOnly)MAP?.setMarkers(markers)',text)
        self.assertIn('clearMarkerInfo(true)',text)
    def test_map_list_scope_and_freshness(self):
        for source in (APP,MAP):
            text=source.read_text(encoding='utf8')
            for term in ('p.route_id.length<=256','p.lat>=17.2','p.lat<=17.7','p.lon>=78.2','p.lon<=78.7','Number.isInteger(p.age_seconds)','p.age_seconds>=-30','p.age_seconds<=90'):
                self.assertIn(term,text)
        self.assertIn('routes.has(p.route_id)',APP.read_text(encoding='utf8'))

if __name__=='__main__':
    subprocess.run(['node','-e',NODE,str(APP),str(MAP)],check=True,cwd=ROOT,timeout=20)
    unittest.main()
