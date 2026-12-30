/* Minimal DOM/event adapter for actual shipped UI code. No CSS, layout,
 * native form validation, accessibility tree or browser rendering claims. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const p = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const calls = [];
const confirmations = [];
let document, failNext = false, pending = 0;
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
class ClassList {
  constructor(el){this.el=el;}
  get values(){return this.el.className.split(/\s+/).filter(Boolean);}
  contains(t){return this.values.includes(t);}
  add(...args){this.el.className=[...new Set([...this.values,...args])].join(' ');}
  remove(...args){this.el.className=this.values.filter(x=>!args.includes(x)).join(' ');}
  toggle(t,force){const next=force===undefined?!this.contains(t):Boolean(force);next?this.add(t):this.remove(t);return next;}
}
class TextNode {
  constructor(text){this.nodeType=3;this.textContent=String(text);this.parentNode=null;}
  remove(){this.parentNode?.removeChild(this);}
}
function selectorMatch(el,s){
  if(!el || el.nodeType!==1)return false;
  return s.split(',').some(sel=>{
    const parts=sel.trim().split(/\s+(?![^\[]*\])/);let q=parts.pop();
    if(!single(el,q))return false;
    let parent=el.parentNode;
    while(parts.length){q=parts.pop();while(parent&&!single(parent,q))parent=parent.parentNode;if(!parent)return false;parent=parent.parentNode;}
    return true;
  });
}
function single(el,sel){
  if(!el||el.nodeType!==1)return false;
  if(sel==='*')return true;
  const attrs=[...sel.matchAll(/\[([^\]=]+)(?:=['"]?([^'"\]]+)['"]?)?\]/g)];
  const core=sel.replace(/\[[^\]]*\]/g,'');
  const tag=core.match(/^[\w-]+/)?.[0];
  if(tag&&el.tagName.toLowerCase()!==tag.toLowerCase())return false;
  for(const m of core.matchAll(/#([\w-]+)/g))if(el.id!==m[1])return false;
  for(const m of core.matchAll(/\.([\w-]+)/g))if(!el.classList.contains(m[1]))return false;
  for(const [,key,value] of attrs){if(value===undefined?!el.hasAttribute(key):el.getAttribute(key)!==value)return false;}
  return true;
}
class Elem {
  constructor(tag,attrs={}){
    this.nodeType=1;this.tagName=tag.toUpperCase();this.localName=tag;this.attributes={...attrs};
    this.childNodes=[];this.parentNode=null;this.listeners=new Map();this.classList=new ClassList(this);
    this.style={setProperty(k,v){this[k]=String(v);},getPropertyValue(k){return this[k]??'';},removeProperty(k){delete this[k];}};
    this.dataset=new Proxy({}, {get:(_,k)=>this.getAttribute('data-'+String(k).replace(/[A-Z]/g,x=>'-'+x.toLowerCase()))??undefined,set:(_,k,v)=>(this.setAttribute('data-'+String(k).replace(/[A-Z]/g,x=>'-'+x.toLowerCase()),v),true)});
    this._value=undefined;this._checked=attrs.checked!==undefined;this._disabled=attrs.disabled!==undefined;
  }
  get children(){return this.childNodes.filter(x=>x.nodeType===1);}
  get childElementCount(){return this.children.length;}
  get firstChild(){return this.childNodes[0]??null;}
  get firstElementChild(){return this.children[0]??null;}
  get lastElementChild(){return this.children.at(-1)??null;}
  get nextElementSibling(){const siblings=this.parentNode?.children??[];return siblings[siblings.indexOf(this)+1]??null;}
  get outerWidth(){return 800;}
  get parentElement(){return this.parentNode?.nodeType===1?this.parentNode:null;}
  get textContent(){return this.childNodes.map(x=>x.textContent).join('');}
  set textContent(v){this.replaceChildren(new TextNode(v??''));}
  set innerHTML(v){throw Error('Unsafe/unmodelled innerHTML mutation: '+String(v).slice(0,100));}
  get id(){return this.getAttribute('id')??'';}
  set id(v){this.setAttribute('id',v);}
  get className(){return this.getAttribute('class')??'';}
  set className(v){this.setAttribute('class',v);}
  get type(){return this.getAttribute('type')??(this.tagName==='BUTTON'?'submit':'text');}
  set type(v){this.setAttribute('type',v);}
  get content(){return this.getAttribute('content')??'';}
  get name(){return this.getAttribute('name')??'';}
  get title(){return this.getAttribute('title')??'';}
  set title(v){this.setAttribute('title',v);}
  get href(){return this.getAttribute('href')??'';}
  set href(v){this.setAttribute('href',v);}
  set target(v){this.setAttribute('target',v);}
  set rel(v){this.setAttribute('rel',v);}
  get disabled(){return this._disabled;}
  set disabled(v){this._disabled=Boolean(v);this.toggleAttribute('disabled',v);}
  get checked(){return this._checked;}
  set checked(v){this._checked=Boolean(v);}
  get hidden(){return this.hasAttribute('hidden');}
  set hidden(v){this.toggleAttribute('hidden',v);}
  showModal(){this.open=true;document.activeElement=this;}
  close(){this.open=false;this.dispatchEvent(new Evt('close'));}
  get open(){return this.hasAttribute('open');}
  set open(v){this.toggleAttribute('open',v);}
  get options(){return this.querySelectorAll('option');}
  get selectedOptions(){return this.options.filter(x=>x.value===this.value);}
  get selectedIndex(){return this.options.findIndex(x=>x.value===this.value);}
  set selectedIndex(i){this.value=this.options[i]?.value??'';}
  get value(){
    if(this.tagName==='SELECT'){
      let options=this.options;
      if(this._value!==undefined)return options.some(x=>x.value===this._value)?this._value:'';
      return (options.find(x=>x.hasAttribute('selected'))||options[0])?.value??'';
    }
    if(this._value!==undefined)return this._value;
    if(this.tagName==='OPTION')return this.getAttribute('value')??this.textContent.trim();
    return this.getAttribute('value')??'';
  }
  set value(v){this._value=String(v);}
  getAttribute(k){return Object.hasOwn(this.attributes,k)?String(this.attributes[k]??''):null;}
  hasAttribute(k){return Object.hasOwn(this.attributes,k);}
  setAttribute(k,v){this.attributes[k]=String(v);}
  removeAttribute(k){delete this.attributes[k];}
  toggleAttribute(k,v){const next=v===undefined?!this.hasAttribute(k):Boolean(v);if(next)this.setAttribute(k,'');else this.removeAttribute(k);return next;}
  append(...nodes){for(let n of nodes){if(typeof n==='string')n=new TextNode(n);n.parentNode=this;this.childNodes.push(n);}}
  appendChild(n){if(n.parentNode)n.parentNode.removeChild(n);this.append(n);return n;}
  insertBefore(node,ref){if(node.parentNode)node.parentNode.removeChild(node);let i=this.childNodes.indexOf(ref);if(i<0)i=this.childNodes.length;node.parentNode=this;this.childNodes.splice(i,0,node);return node;}
  after(...nodes){const parent=this.parentNode;if(!parent)return;let index=parent.childNodes.indexOf(this)+1;for(let n of nodes){if(typeof n==='string')n=new TextNode(n);n.parentNode=parent;parent.childNodes.splice(index++,0,n);}}
  replaceChildren(...nodes){this.childNodes.forEach(n=>n.parentNode=null);this.childNodes=[];if(this.tagName==='SELECT')this._value=undefined;this.append(...nodes);}
  removeChild(n){this.childNodes.splice(this.childNodes.indexOf(n),1);n.parentNode=null;return n;}
  remove(){this.parentNode?.removeChild(this);}
  contains(node){if(node===this)return true;return this.children.some(x=>x.contains(node));}
  matches(s){return selectorMatch(this,s);}
  closest(s){for(let e=this;e;e=e.parentElement)if(e.matches(s))return e;return null;}
  querySelectorAll(s){const result=[];const visit=e=>{for(const x of e.children){if(x.matches(s))result.push(x);visit(x);}};visit(this);return result;}
  querySelector(s){for(const x of this.children){if(x.matches(s))return x;const found=x.querySelector(s);if(found)return found;}return null;}
  addEventListener(type,fn){if(!this.listeners.has(type))this.listeners.set(type,[]);this.listeners.get(type).push(fn);}
  dispatchEvent(e){if(!e.target)e.target=this;e.currentTarget=this;for(const fn of this.listeners.get(e.type)||[])fn.call(this,e);return !e.defaultPrevented;}
  click(){if(!this.disabled){if(this.tagName==='INPUT'&&this.type==='checkbox')this.checked=!this.checked;this.dispatchEvent(new Evt('click'));if(this.tagName==='INPUT'&&this.type==='checkbox')this.dispatchEvent(new Evt('change'));}}
  focus(){document.activeElement=this;}
  blur(){document.activeElement=null;}
  scrollIntoView(){}
  // Node VM has no GPU or canvas pixel surface. A recording/no-op 2D
  // context exercises projection and drawing logic only; real browser QA
  // separately verifies visible streets and route overlays.
  getContext(kind){if(kind!=='2d')return null;const dummy={canvas:this,measureText:t=>({width:String(t).length*7})};return new Proxy(dummy,{get:(o,k)=>k in o?o[k]:(()=>{}),set:(o,k,v)=>{o[k]=v;return true;}});}
  getBoundingClientRect(){return {left:0,top:0,right:800,bottom:600,width:800,height:600};}
  removeEventListener(type,fn){this.listeners.set(type,(this.listeners.get(type)||[]).filter(f=>f!==fn));}
  get offsetHeight(){return 600;}
  get clientWidth(){return 800;}
  get clientHeight(){return 600;}
}
class Evt {constructor(type,opts={}){this.type=type;this.defaultPrevented=false;Object.assign(this,opts);}preventDefault(){this.defaultPrevented=true;}stopPropagation(){}}
class Doc extends Elem {
  constructor(){super('document');this.nodeType=9;this.activeElement=null;this.hidden=false;this.visibilityState='visible';}
  createElement(tag){return new Elem(tag);}
  createElementNS(ns,tag){return new Elem(tag);}
  createTextNode(t){return new TextNode(t);}
  getElementById(id){const visit=e=>{for(const x of e.children){if(x.id===id)return x;const match=visit(x);if(match)return match;}return null;};return visit(this);}
  get body(){return this.querySelector('body');}
  get documentElement(){return this.querySelector('html');}
}
function importNode(x){if(typeof x==='string')return new TextNode(x);const el=x.tag==='document'?new Doc():new Elem(x.tag,x.attrs);for(const child of x.children)el.append(importNode(child));return el;}
document=importNode(p.tree);
const $=id=>{const e=document.getElementById(id);assert.ok(e,'Missing HTML ID #'+id);return e;};
const token=document.querySelector('meta[name="transitsense-token"]').content;
assert.ok(token.length>24&&token!=='__TRANSITSENSE_TOKEN__');
let nextConfirm=true, darkSystem=false;
const storage=new Map(), longTimers=new Map();
let timerId=10000;
const mqListeners=[];
const windowListeners=new Map();
const context={document,URL,Intl,Date,Event:Evt,CustomEvent:Evt,console,AbortController,
  setTimeout(fn,ms=0){if(ms>=1000){const id=++timerId;longTimers.set(id,{fn,ms});return id;}return setTimeout(fn,ms);},
  clearTimeout(id){if(!longTimers.delete(id))clearTimeout(id);},
  setInterval(fn,ms=0){const id=++timerId;longTimers.set(id,{fn,ms,interval:true});return id;},
  clearInterval(id){longTimers.delete(id);},
  confirm(message){confirmations.push(message);return nextConfirm;},
  matchMedia(){return {get matches(){return darkSystem;},addEventListener(_,fn){mqListeners.push(fn);},removeEventListener(){},addListener(fn){mqListeners.push(fn);},removeListener(){}};},
  addEventListener(type,fn){if(!windowListeners.has(type))windowListeners.set(type,[]);windowListeners.get(type).push(fn);},
  removeEventListener(){},
  navigator:{onLine:true},innerWidth:1440,innerHeight:900,
  async fetch(path,init={}){
    // The default map loads actual local OSM GeoJSON, never a live tile
    // service. Keep asset traffic distinct from authenticated API traffic.
    if(path==='/basemap/hyderabad.geojson'){
      pending++;
      try{return await fetch(p.origin+path,init);}finally{pending--;}
    }
    const fixtureAction=(p.mode==='indexed'&&path==='/api/point-catalog')||
      (p.mode.startsWith('board-')&&path==='/api/stop-board')||
      (p.mode==='access-screening'&&path==='/api/access-points')||
      (p.mode.startsWith('stress-')&&['/api/point-catalog','/api/auto-point-bus','/api/auto-bus-walk-transfer',
        '/api/auto-bus-decision','/api/check-auto-commute'].includes(path));
    if(!fixtureAction)assert.match(path,/^\/api\/(state|search|places|save|forget|check|ask|replay|plan|nearby|map-snapshot|list-auto-commutes)$/);
    assert.equal(init.headers['X-TransitSense-Token'],token);
    assert.equal(init.credentials,'same-origin');assert.equal(init.cache,'no-store');
    const body=init.body?JSON.parse(init.body):undefined;
    calls.push({path,method:init.method,body});pending++;
    try{
      if(failNext){failNext=false;return {ok:false,status:503,json:async()=>({error:'Fixture service temporarily unavailable'})};}
      return await fetch(p.origin+path,init);
    }finally{pending--;}
  }
};
context.window=context;
context.requestAnimationFrame=callback=>setTimeout(callback,0);
context.cancelAnimationFrame=id=>clearTimeout(id);
context.localStorage={
  getItem:key=>storage.has(key)?storage.get(key):null,
  setItem:(key,value)=>storage.set(key,String(value)),
  removeItem:key=>storage.delete(key)
};
vm.createContext(context);
const texts=id=>$(id).textContent.replace(/\s+/g,' ').trim();
const click=id=>$(id).click();
const set=(id,v)=>{$(id).value=v;};
const change=(id,v)=>{set(id,v);$(id).dispatchEvent(new Evt('change'));};
const input=(id,v)=>{set(id,v);$(id).dispatchEvent(new Evt('input'));};
const submit=id=>$(id).dispatchEvent(new Evt('submit'));
const counts=()=>calls.length;
const last=()=>calls.at(-1);
const has=(id,re)=>assert.match(texts(id),re,id+': '+texts(id));
const apiCalls=path=>calls.filter(c=>c.path==='/api/'+path);
async function idle(){
  let stable=0,lastCount=-1;
  for(let i=0;i<700;i++){
    await delay(15);
    if(pending===0&&lastCount===counts()&&$('main').getAttribute('aria-busy')!=='true'){
      if(++stable>=5)return;
    }else stable=0;
    lastCount=counts();
  }
  throw Error('UI never settled');
}
async function action(id,expectedPath,{form=false}={}){
  const before=counts();
  assert.ok(!$(id).disabled,id+' unexpectedly disabled');
  form?submit(id):click(id);await idle();
  assert.ok(calls.slice(before).some(c=>c.path==='/api/'+expectedPath),'Expected '+expectedPath+' from '+id+'; got '+JSON.stringify(calls.slice(before)));
  assert.ok($('global-error').hidden,'Unexpected '+texts('global-error'));
  return calls.slice(before);
}
let groups=0;
function pass(message){groups++;console.log('PASS '+message);}
function findChoice(pattern){
  const buttons=$('search-results').querySelectorAll('button');
  const found=buttons.find(b=>pattern.test(b.textContent));
  assert.ok(found,'Missing stop choice '+pattern+' in '+texts('search-results'));
  found.click();
}
async function findStop(side,name){
  input(side+'-query',name);
  await action('search-'+side,'search');
  findChoice(new RegExp(name,'i'));
  await idle();
}
async function main(){
  vm.runInContext(p.mapJS,context,{filename:'actual-map.js'});
  vm.runInContext(p.js,context,{filename:'actual-app.js'});
  await idle();
  assert.deepEqual(calls.map(x=>x.path),['/api/state']);
  assert.equal($('street-online').checked,false);
  assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
  assert.equal($('agent-live').checked,false);
  assert.equal($('map').getAttribute('data-basemap'),'local','Missing local basemap');
  assert.ok(Number($('map').getAttribute('data-basemap-features'))>1000,'Missing real geographic features');
  assert.ok($('global-error').hidden);pass('startup state and local OSM map only, no provider / Gemini calls');
  click('settings-live');assert.ok($('settings-dialog').open);
  change('theme-select','dark');await idle();
  click('settings-close');assert.ok(!$('settings-dialog').open);assert.equal(document.activeElement.id,'settings-live');
  assert.equal(document.documentElement.getAttribute('data-theme'),'dark');
  assert.equal($('map').getAttribute('data-map-theme'),'light');
  assert.equal($('map').getAttribute('data-app-map-theme'),'dark');
  change('theme-select','light');await idle();
  assert.equal(document.documentElement.getAttribute('data-theme'),'light');
  assert.equal($('map').getAttribute('data-map-theme'),'light');
  change('theme-select','system');await idle();
  darkSystem=true;for(const fn of mqListeners)fn({matches:true});
  await idle();
  assert.equal(document.documentElement.getAttribute('data-theme'),'dark');
  assert.equal($('map').getAttribute('data-map-theme'),'light');
  assert.equal($('map').getAttribute('data-app-map-theme'),'dark');
  assert.equal(counts(),1);
  pass('light, dark and system themes update UI without altering street map or calling providers');
  if(p.mode==='stress-point'){
    assert.ok($('point-stress-action').hidden);change('commute-mode','auto_point_bus');assert.ok(!$('point-stress-action').hidden);
    for(const [side,name] of [['origin','Origin Terminal'],['destination','Destination Terminal']]){
      input(side+'-query',name);await action('search-'+side,'point-catalog');const c=$('search-results').querySelectorAll('button').find(b=>/Public place/.test(b.textContent)&&b.textContent.includes(name));assert.ok(c);c.click();await idle();
    }
    change('depart-at','2026-12-25T14:00');change('arrive-by','15:00');$('bus-transfer-opt-in').checked=true;$('bus-transfer-opt-in').dispatchEvent(new Evt('change'));
    await action('plan-form','auto-point-bus',{form:true});assert.ok(!Object.hasOwn(apiCalls('auto-point-bus').at(-1).body,'stress'));assert.ok($('point-stress-output').hidden);
    click('toggle-search');$('trip-options').open=true;
    // An active live layer (state-only test control; never start provider) disables stress.
    vm.runInContext('app.live=true;updateControls()',context);assert.ok($('point-stress-check').disabled);const before=counts();click('point-stress-check');await idle();assert.equal(counts(),before);vm.runInContext('app.live=false;updateControls()',context);
    await action('point-stress-check','auto-point-bus');const req=apiCalls('auto-point-bus').at(-1).body;assert.equal(req.stress,true);assert.equal(req.snap_screening,true);assert.ok(!Object.hasOwn(req,'live'));assert.ok(!Object.hasOwn(req,'remember'));
    assert.ok(!$('point-stress-output').hidden);assert.equal($('point-stress-output').querySelectorAll('.stress-scenario').length,4);has('point-stress-output',/not a forecast, ETA or probability/);has('point-stress-output',/\+15 min hypothetical/);has('point-stress-output',/Connection requirement not met|Estimated late/);
    assert.ok(vm.runInContext('app.displayedJourney===app.lastCheck.journeys[app.lastCheck.recommended_index??app.lastCheck.selected]',context));
    // A delayed response after leaving and returning to Explore must not
    // restore the hypothetical report even if From/To stayed the same.
    click('toggle-search');$('trip-options').open=true;const realFetch=context.fetch;let release=null;
    context.fetch=async(path,init)=>{const response=await realFetch(path,init);if(path==='/api/auto-point-bus'&&JSON.parse(init.body).stress===true)return new Promise(resolve=>release=()=>resolve(response));return response;};
    try{click('point-stress-check');for(let i=0;i<100&&!release;i++)await delay(20);assert.ok(release,'Stress response not held');click('saved-tab');click('live-tab');release();await idle();assert.ok($('point-stress-output').hidden);assert.equal($('point-stress-output').textContent,'');}finally{context.fetch=realFetch;}
    change('arrive-by','15:20');assert.ok($('point-stress-output').hidden);assert.equal($('point-stress-output').textContent,'');
    assert.equal(apiCalls('map-snapshot').length,0);assert.equal(apiCalls('ask').length,0);
    pass('point stress explicit schedule-only, four conditional rows, default unchanged, live disabled, scope clears');
    console.log(p.mode+': '+groups+' integration groups passed, '+calls.length+' localhost API calls monitored');return;
  }
  if(p.mode==='stress-exact'){
    change('commute-mode','bus');
    assert.ok($('point-stress-action').hidden);await findStop('origin','Fixture origin');await findStop('destination','Fixture destination');change('depart-at','2026-12-25T14:00');change('arrive-by','18:00');$('walk-transfer-panel').open=true;
    await action('walk-transfer-auto','auto-bus-walk-transfer');assert.ok(!Object.hasOwn(apiCalls('auto-bus-walk-transfer').at(-1).body,'stress'));assert.ok($('walk-transfer-stress-output').hidden);
    await action('walk-transfer-stress','auto-bus-decision');assert.equal(apiCalls('auto-bus-decision').at(-1).body.stress,true);assert.equal(apiCalls('auto-bus-decision').at(-1).body.live,false);
    assert.equal($('walk-transfer-stress-output').querySelectorAll('.stress-scenario').length,4);has('walk-transfer-stress-output',/Connection requirement not met/);has('walk-transfer-stress-output',/Option 2 earliest conditionally/);
    change('arrive-by','17:55');assert.ok($('walk-transfer-stress-output').hidden);
    click('saved-tab');$('auto-profile-panel').open=true;await action('auto-profile-refresh','list-auto-commutes');change('auto-profile-select','Morning commute (fixture)');
    await action('auto-profile-check','check-auto-commute');assert.ok(!Object.hasOwn(apiCalls('check-auto-commute').at(-1).body,'stress'));assert.ok($('auto-profile-stress-output').hidden);
    click('auto-profile-remember');assert.ok($('auto-profile-stress').disabled);const before=counts();click('auto-profile-stress');await idle();assert.equal(counts(),before);click('auto-profile-remember');
    vm.runInContext('autoWatch.active=true;updateAutoWatchControls()',context);assert.ok($('auto-profile-stress').disabled);vm.runInContext('autoWatch.active=false;updateAutoWatchControls()',context);
    await action('auto-profile-stress','check-auto-commute');const req=apiCalls('check-auto-commute').at(-1).body;assert.equal(req.stress,true);assert.equal(req.live,false);assert.equal(req.remember,false);
    assert.equal($('auto-profile-stress-output').querySelectorAll('.stress-scenario').length,4);has('auto-profile-stress-output',/Connection requirement not met/);
    // Hold an actual HTTP response and invalidate the saved profile before
    // delivery; the old conditional report must never reappear.
    const realFetch=context.fetch;let release=null;context.fetch=async(path,init)=>{const response=await realFetch(path,init);if(path==='/api/check-auto-commute'&&JSON.parse(init.body).stress===true)return new Promise(resolve=>release=()=>resolve(response));return response;};
    try{click('auto-profile-stress');for(let i=0;i<100&&!release;i++)await delay(20);assert.ok(release,'Saved stress response not held');change('auto-profile-select','Second commute (fixture)');release();await idle();assert.ok($('auto-profile-stress-output').hidden);assert.equal($('auto-profile-stress-output').textContent,'');}finally{context.fetch=realFetch;}
    // Tamper only the UI's received ordinal; local result must fail closed.
    context.fetch=async(path,init)=>{const response=await realFetch(path,init);if(path==='/api/check-auto-commute'&&JSON.parse(init.body).stress===true){const data=await response.json();data.schedule_stress.scenarios[0].options[0].option=99;return {ok:true,status:200,json:async()=>data};}return response;};
    try{await action('auto-profile-stress','check-auto-commute');assert.equal($('auto-profile-stress-output').querySelectorAll('.stress-scenario').length,0);has('auto-profile-stress-output',/Comparison unavailable/);}finally{context.fetch=realFetch;}
    assert.equal(apiCalls('map-snapshot').length,0);assert.equal(apiCalls('ask').length,0);assert.equal(apiCalls('check-auto-commute').length,4);
    pass('exact-stop and saved stress explicit, four conditional rows, default unchanged, remember/watch disabled, scope clears');
    console.log(p.mode+': '+groups+' integration groups passed, '+calls.length+' localhost API calls monitored');return;
  }
  if(p.mode==='access-screening'){
    change('commute-mode','multimodal');input('origin-query','Fixture West Hall');
    await action('search-origin','places');const place=$('search-results').querySelectorAll('button').find(b=>/Fixture West Hall/.test(b.textContent));assert.ok(place);place.click();await idle();
    assert.equal($('origin-query').value,'Fixture West Hall');assert.equal(apiCalls('access-points').length,0);
    await action('access-origin','access-points');assert.equal(apiCalls('access-points').at(-1).body.eligible_screening,true);
    assert.equal(apiCalls('access-points').at(-1).body.radius_m,400);assert.equal($('origin-query').value,'Fixture West Hall');
    assert.ok($('search-results').querySelectorAll('.access-choice').length>0);has('search-results',/gap from the landmark anchor is not a walking route/);
    const wider=$('search-results').querySelectorAll('button').find(b=>/Search up to 800 m/.test(b.textContent));assert.ok(wider);wider.click();await idle();
    assert.equal(apiCalls('access-points').at(-1).body.eligible_screening,true);assert.equal(apiCalls('access-points').at(-1).body.radius_m,800);assert.equal($('origin-query').value,'Fixture West Hall');
    const choice=$('search-results').querySelector('.access-choice');assert.ok(choice);choice.click();await idle();
    assert.match($('origin-query').value,/Mapped point near/);assert.equal(apiCalls('plan').length,0);assert.equal(apiCalls('map-snapshot').length,0);assert.equal(apiCalls('ask').length,0);assert.equal(apiCalls('access-points').length,2);
    pass('explicit mapped access screening at 400/800m, original kept until selection, no implicit plan or live');
    console.log(p.mode+': '+groups+' integration groups passed, '+calls.length+' localhost API calls monitored');return;
  }
  if(p.mode.startsWith('board-')){
    $('stop-board-panel').open=true;input('stop-board-query','B0');
    await action('stop-board-search-form','search',{form:true});
    const choice=$('stop-board-results').querySelectorAll('button').find(b=>/B0/.test(b.textContent));assert.ok(choice);choice.click();await idle();
    assert.deepEqual(apiCalls('stop-board').at(-1).body,{stop_id:'B0'});
    assert.equal($('stop-board-output').querySelectorAll('.stop-board-list li').length,6);
    assert.equal($('stop-board-output').querySelectorAll('.stop-board-live-row').length,0);
    const schedule=$('stop-board-output').querySelectorAll('.stop-board-time').map(e=>e.textContent);
    await action('stop-board-live','stop-board');assert.deepEqual(apiCalls('stop-board').at(-1).body,{stop_id:'B0',live:true});
    assert.equal($('stop-board-output').querySelectorAll('.stop-board-live-row').length,6);
    assert.deepEqual($('stop-board-output').querySelectorAll('.stop-board-time').map(e=>e.textContent),schedule);
    if(p.mode==='board-fresh'){
      has('stop-board-output',/Provider departure estimate/);has('stop-board-output',/Provider reports cancellation/);has('stop-board-output',/Provider reports boarding stop skipped/);
    }else{
      has('stop-board-output',p.mode==='board-stale'?/stale or future-dated/:/malformed/);has('stop-board-output',/Live evidence unknown/);assert.doesNotMatch(texts('stop-board-output'),/Provider departure estimate|Provider reports cancellation/);
    }
    const id=vm.runInContext('boardExpiry',context),timer=longTimers.get(id);assert.ok(timer&&timer.ms>0&&timer.ms<=60000,'Missing bounded local expiry timer');
    const before=counts();longTimers.delete(id);timer.fn();await idle();
    assert.equal(counts(),before,'Expiry must not request data');assert.equal($('stop-board-output').querySelectorAll('.stop-board-live-row').length,0);
    assert.deepEqual($('stop-board-output').querySelectorAll('.stop-board-time').map(e=>e.textContent),schedule);
    has('stop-board-output',/Live check expired/);has('stop-board-output',/Actual service unknown/);
    assert.equal(vm.runInContext('boardExpiry',context),null);
    await action('stop-board-refresh','stop-board');assert.deepEqual(apiCalls('stop-board').at(-1).body,{stop_id:'B0'});
    assert.equal($('stop-board-output').querySelectorAll('.stop-board-live-row').length,0);
    await action('stop-board-live','stop-board');const secondId=vm.runInContext('boardExpiry',context);assert.ok(longTimers.has(secondId));
    document.hidden=true;document.visibilityState='hidden';document.dispatchEvent(new Evt('visibilitychange'));await idle();
    assert.equal(longTimers.has(secondId),false);assert.equal($('stop-board-output').querySelectorAll('.stop-board-live-row').length,0);
    const hiddenCount=counts();document.hidden=false;document.visibilityState='visible';document.dispatchEvent(new Evt('visibilitychange'));await idle();assert.equal(counts(),hiddenCount);
    assert.equal(apiCalls('map-snapshot').length,0);assert.equal(apiCalls('ask').length,0);
    pass('explicit stop board, exact report labels, schedule retained on local expiry, hidden cancellation, no auto refresh');
    console.log(p.mode+': '+groups+' integration groups passed, '+calls.length+' localhost API calls monitored');return;
  }
  if(p.mode==='clean'){
    assert.ok($('check-button').disabled);
    has('index-help',/index|schedule|build/i);
    click('agent-tab');await idle();assert.ok(!$('agent-panel').hidden);assert.ok($('live-panel').hidden);
    const cases={observed:/route observed/i,no_match:/insufficient live evidence/i,stale:/insufficient live evidence/i,cancellation:/do not rely/i,metro_advisory:/caution advisory/i,version_mismatch:/insufficient live evidence/i};
    for(const [scenario,pattern] of Object.entries(cases)){
      change('scenario',scenario);
      await action('replay-button','replay');
      has('replay-output',/simulat|synthetic/i);has('replay-output',pattern);
      assert.ok(!$('replay-output').querySelectorAll('a').some(a=>/^https?:/i.test(a.href)));
    }
    assert.equal(apiCalls('replay').length,6);
    assert.deepEqual(calls.map(c=>c.path),['/api/state',...Array(6).fill('/api/replay')]);
    click('chat-open');await idle();
    assert.ok($('chat-dialog').open);
    assert.equal(counts(),7,'Opening the drawer must not request data');
    await action('auto-agent-refresh','list-auto-commutes');
    assert.deepEqual(apiCalls('list-auto-commutes')[0].body,{});
    assert.equal(apiCalls('auto-commute-agent').length,0);
    assert.ok($('auto-agent-run').disabled&&!$('auto-agent-live').checked&&!$('auto-agent-model').checked);
    pass('all six controlled replay cases without real provider, model or memory request');
  }else{
    // Hold a real nearby response, leave the page, then release it. Neither
    // outdated place errors nor a previous point's choices may reappear.
    change('commute-mode','recommend');
    input('origin-query','NoSuchLocalPoint');await action('search-origin','point-catalog');
    has('search-results',/No matching local point/);
    const beforePick=context.fetch;let releasePick;
    context.fetch=async(path,init)=>{
      const response=await beforePick(path,init);
      if(path==='/api/nearby')return new Promise(resolve=>{releasePick=()=>resolve(response);});
      return response;
    };
    try{
      $('stop-board-panel').open=true;click('stop-board-pin');
      $('map').dispatchEvent(new Evt('keydown',{key:'Enter'}));
      for(let i=0;i<100&&!releasePick;i++)await delay(20);
      assert.ok(releasePick,'Nearby response not held');
      assert.equal(apiCalls('nearby').at(-1).body.include_walk,true);
      assert.ok($('search-results').hidden);assert.equal(texts('search-results'),'');
      document.hidden=true;document.dispatchEvent(new Evt('visibilitychange'));
      document.hidden=false;document.dispatchEvent(new Evt('visibilitychange'));
      releasePick();await idle();
      has('stop-board-results',/Pick a map point again/);
      assert.equal($('stop-board-results').querySelectorAll('button').length,0);
      assert.equal(apiCalls('stop-board').length,0);
    }finally{context.fetch=beforePick;}
    pass('nearby map pin clears place errors, late responses cannot restore stale choices');
    change('commute-mode','bus');
    input('origin-query','Market');await action('search-origin','search');
    has('search-results',/market-a/i);has('search-results',/market-b/i);
    findChoice(/market-a/i);
    input('origin-query','edited-id');
    assert.ok($('check-button').disabled);
    await findStop('origin','Beta');await findStop('destination','Gamma');
    set('depart-at','2026-12-25T08:00');change('arrive-by','08:25');change('max-transfers','0');
    pass('ambiguous exact stop search and user-selected origin and destination');
    await action('plan-form','plan',{form:true});
    const planned=apiCalls('plan').at(-1).body;
    assert.equal(planned.mode,'bus');assert.equal(planned.origin_id,'beta');assert.equal(planned.destination_id,'gamma');assert.equal(planned.live,false);
    assert.equal($('map').querySelectorAll('.ts-map-route').length,0,'Missing shape must not fabricate a transit line');
    assert.ok($('map').querySelectorAll('.ts-map-endpoint').length>=2);
    const summary=texts('journey-summary')+' '+texts('journey-title')+' '+texts('journey-caption');
    assert.match(summary,/Beta|Gamma|fixture|route|08:20/i);
    assert.equal(apiCalls('save').length,0);
    assert.equal(apiCalls('map-snapshot').length,0);
    click('view-evidence');await idle();assert.ok(!$('sheet-detail').hidden);
    has('schedule-output',/Beta/i);has('schedule-output',/Gamma/i);has('schedule-output',/08:20|8:20/i);
    pass('actual ad-hoc plan and rendered indexed stop markers without fabricated line; evidence opened explicitly, no memory writes');
    await action('compare-mode','nearby');
    has('compare-output',/straight-line/i);
    const compareButton=$('compare-output').querySelectorAll('button').find(b=>/Check Metro alternative/i.test(b.textContent));
    assert.ok(compareButton,'Missing explicit alternate route check');
    const beforeCompare=counts();compareButton.click();await idle();
    const compareCalls=calls.slice(beforeCompare);assert.equal(compareCalls.length,1);
    assert.equal(compareCalls[0].path,'/api/plan');assert.equal(compareCalls[0].body.mode,'metro');assert.equal(compareCalls[0].body.live,false);
    assert.ok($('compare-output').querySelectorAll('button').some(b=>/View alternative on map/i.test(b.textContent)));
    pass('explicit independent metro comparison, straight-line nearest stop caveat');
    // Pick the map center by keyboard and then choose an exact stop.
    $('origin-query').dispatchEvent(new Evt('focus'));
    click('pick-point');
    $('map').dispatchEvent(new Evt('keydown',{key:'Enter'}));
    await idle();
    const near=apiCalls('nearby').at(-1).body;assert.equal(near.mode,'bus');
    assert.ok(Number.isFinite(near.lat)&&Number.isFinite(near.lon));
    has('search-results',/straight-line/i);
    findChoice(/Beta/i);await idle();
    assert.equal(apiCalls('save').length,0);
    pass('keyboard map pin produces explicit nearest indexed stop selection');
    await action('plan-form','plan',{form:true});
    await action('live-opt-in','map-snapshot');
    assert.equal(apiCalls('map-snapshot').at(-1).body.live,true);
    assert.ok($('map').querySelectorAll('.ts-map-marker').length>0,'No live fixture markers plotted');
    has('live-info',/observ|fresh|bus/i);
    assert.equal(apiCalls('ask').length,0);
    click('live-info-toggle');$('marker-list-details').open=true;
    const markerChoice=$('marker-list').querySelectorAll('button').find(b=>/Selected route/.test(b.textContent));
    assert.ok(markerChoice,'Live marker accessible companion list lacks route match');
    markerChoice.click();has('marker-info',/Route 10/i);has('marker-info',/Fixture route/i);
    assert.equal($('live-feed-details').hidden,true);click('live-info-toggle');assert.equal($('live-feed-details').hidden,false);
    assert.deepEqual(apiCalls('map-snapshot').at(-1).body.route_ids,['R']);
    assert.equal($('marker-list').querySelectorAll('button').length,1);
    assert.equal($('map').querySelectorAll('.ts-map-marker').length,1);
    const beforeFilter=counts();
    // Changing the evidence target must stop the prior route watch.
    change('arrive-by','08:26');await idle();
    assert.equal($('map').querySelectorAll('.ts-map-marker').length,0);
    assert.equal($('marker-list').querySelectorAll('button').length,0);
    assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
    assert.equal([...longTimers.values()].filter(t=>t.ms===30000).length,0);
    assert.equal(counts(),beforeFilter);
    await action('plan-form','plan',{form:true});
    assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
    assert.equal(apiCalls('map-snapshot').length,1);
    await action('live-opt-in','map-snapshot');
    pass('keyboard-capable matched-route marker list; changed input stops, clears, requires explicit restart');
    const activePoll=[...longTimers.entries()].filter(([,timer])=>timer.ms===30000);
    assert.equal(activePoll.length,1,'Exactly one bounded 30-second map refresh should be scheduled');
    const [timerId,timer]=activePoll[0];longTimers.delete(timerId);timer.fn();await idle();
    assert.equal(apiCalls('map-snapshot').length,3);
    document.hidden=true;document.visibilityState='hidden';document.dispatchEvent(new Evt('visibilitychange'));await idle();
    assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
    assert.equal([...longTimers.values()].filter(t=>t.ms===30000).length,0);
    document.hidden=false;document.visibilityState='visible';document.dispatchEvent(new Evt('visibilitychange'));await idle();
    assert.equal(apiCalls('map-snapshot').length,3,'Visibility restore is not consent for automatic restart');
    await action('live-opt-in','map-snapshot');
    click('live-opt-in');await idle();
    assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
    assert.equal($('map').querySelectorAll('.ts-map-marker').length,0);
    pass('real snapshot explicit live layer and one timed refresh, hidden tab pauses, no automatic restart; markers cleared');
    const beforeFailure=counts();failNext=true;click('live-opt-in');await idle();
    assert.equal(counts(),beforeFailure+1);assert.equal($('live-opt-in').getAttribute('aria-pressed'),'false');
    assert.equal($('map').querySelectorAll('.ts-map-marker').length,0);
    has('live-info',/unavailable|failed/i);
    pass('live retrieval failure disables layer and keeps old markers off');
    click('save-trip-shortcut');await idle();assert.ok(!$('saved-panel').hidden);
    input('commute-name',HOSTILE_VALUE());set('default-depart','08:00');
    await action('save-form','save',{form:true});
    has('commute-select',/<img src=x onerror=alert\(1\)>/);
    assert.equal(document.querySelectorAll('img[src="x"]').length,0);
    input('commute-name','morning');
    await action('save-form','save',{form:true});
    change('commute-select','morning');
    click('open-commute');await idle();assert.ok(!$('live-panel').hidden);
    await action('plan-form','check',{form:true});
    assert.equal(apiCalls('check').at(-1).body.name,'morning');
    pass('saved profile flow, hostile name rendered as literal, separate saved check');
    await action('live-opt-in','map-snapshot');
    await action('plan-form','check',{form:true});
    assert.equal(apiCalls('check').at(-1).body.live,true);
    assert.ok(!$('remember-button').disabled,'Eligible fresh direct-bus saved check enables memory action');
    await action('remember-button','check');
    assert.equal(apiCalls('check').at(-1).body.remember,true);
    click('live-opt-in');await idle();assert.ok($('remember-button').disabled);
    pass('explicit qualifying saved commute observation; disabled on live pause');
    failNext=true;submit('plan-form');await idle();
    assert.equal($('map').querySelectorAll('.ts-map-route').length,0,'Failed recheck must not retain old planned route');
    assert.ok(!$('global-error').hidden);assert.ok(!$('check-button').disabled);
    pass('failed plan clears result and releases busy state');
    click('chat-open');await idle();
    change('agent-commute','morning');set('agent-depart-at','2026-12-25T08:00');
    input('ask-question','Show my selected commute');
    await action('ask-button','ask');
    has('ask-output',/get commute/i);has('ask-output',/plan journey/i);has('ask-output',/finish/i);
    pass('optional explicit bounded scripted model trace');
    click('chat-close');
    click('saved-tab');await idle();
    change('commute-select',HOSTILE_VALUE());nextConfirm=false;
    const before=counts();click('forget-button');await idle();assert.equal(counts(),before);
    nextConfirm=true;await action('forget-button','forget');
    assert.deepEqual(apiCalls('forget').at(-1).body,{name:HOSTILE_VALUE()});
    assert.equal($('commute-select').options.some(o=>o.value===HOSTILE_VALUE()),false);
    pass('forget requires explicit confirmation and selected exact scope');
  }
  console.log(p.mode+': '+groups+' integration groups passed, '+calls.length+' localhost API calls monitored');
}
function HOSTILE_VALUE(){return p.hostile}
main().catch(e=>{console.error(e);process.exitCode=1;});
