"use strict";
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="transitsense-token"]')?.content || "";
const app = {state:null,busy:false,origin:null,destination:null,singleSearchKind:"stops",activeSide:'origin',pickSide:null,activeSaved:null,lastCheck:null,lastRequest:null,displayedJourney:null,displayedJourneyMode:null,page:'live',theme:'system',streetOnline:false,streetStatus:null,streetRetryBusy:false,live:false,liveGeneration:0,liveTimer:null,liveStarted:0,liveSnapshot:null,compareResult:null,markerPage:0,scopeVersion:0,viewingAlternative:false,requestedPins:{origin:null,destination:null},pointLandmarks:{origin:null,destination:null},pendingPin:null};
let pointCatalogGeneration=0,pointStressGeneration=0;
let boardStop=null,boardGeneration=0,boardLive=false,boardWalkData=null,boardWalkActive=false,boardSearchOrigin=null,boardExpiry=null;
const advisor={generation:0,selection:null};
const walkTransfer={generation:0,scope:null,from:null,to:null,mapActive:false};
const autoSaved={generation:0,profiles:[]};
const autoAgent={generation:0,profiles:[],checking:null,refreshing:null,reload:false};
const autoWatch={generation:0,active:false,pending:0,id:null,scope:null,timer:null,expiry:null,currentExpiry:null,returnFocus:null};
const watch={generation:0,active:false,pending:0,id:null,timer:null,expiry:null,scope:null,selection:null};
const trustedStatuses = new Set(["route_observed", "provider_matched_trip", "board_prediction_available", "leg_prediction_available"]);
const MAP = window.TransitMap;
const requestControls=['commute-mode','search-kind','origin-query','destination-query','search-origin','search-destination','pick-point','swap-stops','depart-at','arrive-by','max-transfers','check-button','refresh-state','save-trip-shortcut','save-button','commute-name','default-depart','save-arrive-by','commute-select','open-commute','forget-button','agent-commute','agent-depart-at','agent-live','ask-question','ask-button','scenario','replay-button','remember-button','compare-mode','refresh-evidence','stop-board-query','stop-board-search','stop-board-center','stop-board-refresh','stop-board-live','stop-board-pin','stop-board-walk','point-network','access-origin','access-destination','bus-transfer-opt-in','advisor-depart-at','advisor-compare','transfer-from-query','transfer-to-query','transfer-from-search','transfer-to-search','walk-transfer-check','walk-transfer-auto','walk-transfer-live','walk-transfer-save','auto-profile-refresh','auto-profile-select','auto-profile-depart','auto-profile-check','auto-profile-live','auto-profile-remember','auto-profile-history','auto-profile-forget','auto-save-name','auto-save-depart','auto-save-deadline','auto-save-button'];
function txt(value, fallback = "Not available") {
  return typeof value === "string" && value.length ? value :
    typeof value === "number" && Number.isFinite(value) ? String(value) :
    typeof value === "boolean" ? (value ? "Yes" : "No") : fallback;
}
function human(value) {
  const s = txt(value, "Unknown").replaceAll("_", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function node(tag, text, className) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}
function add(parent, tag, text, className) {
  const el = node(tag,text,className); parent.append(el); return el;
}
function clear(id) { $(id).replaceChildren(); return $(id); }
function output(id) { const el = clear(id); el.className = ""; return el; }
function placeholder(id, message) { const el = clear(id); el.className = "empty"; el.textContent = message; }
function badge(parent, text, className = "") { return add(parent,"span",text,"chip " + className); }
function kv(parent, values) {
  const dl = node("dl", null, "kv");
  for (const [key,value] of values) {
    if (value === undefined || value === null || value === "") continue;
    add(dl,"dt",key); add(dl,"dd",txt(value));
  }
  if (dl.childElementCount) parent.append(dl);
}
function list(value) { return Array.isArray(value) ? value.filter(x=>x!==null && x!==undefined) : []; }
function obj(value) { return value && typeof value === "object" && !Array.isArray(value) ? value : {}; }

function safeURL(value) {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value)) return null;
  try {
    const u = new URL(value);
    return (u.protocol === "https:" || u.protocol === "http:") && !u.username && !u.password ? u.href : null;
  } catch { return null; }
}
function sourceLabel(url) {
  const u = new URL(url), last = u.pathname.split("/").filter(Boolean).pop() || u.hostname;
  const names = {"tgsrtc.zip":"TGSRTC schedule index", "metro.zip":"Metro schedule index",
    "vehicle_positions.json":"Vehicle positions", "trip_updates.json":"Trip updates",
    "service_alerts.json":"Service alerts", "status.json":"Feed status"};
  return (names[last] || last) + " · " + u.hostname;
}
function sourceLinks(parent, values) {
  const sources = [...new Set(values.flatMap(x => Array.isArray(x) ? x : [x]).map(safeURL).filter(Boolean))];
  if (!sources.length) return;
  const ul = add(parent,"ul",null,"source-links");
  for (const url of sources) {
    const li = add(ul,"li");
    const a = add(li,"a",sourceLabel(url));
    a.title = url; a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
  }
}
function asDate(value) {
  if (value === undefined || value === null || value === "") return null;
  const d = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isFinite(d.getTime()) ? d : null;
}
function dateTime(value) {
  const d = asDate(value);
  return d ? new Intl.DateTimeFormat("en-IN", {
    timeZone:"Asia/Kolkata", day:"2-digit", month:"short", year:"numeric",
    hour:"2-digit", minute:"2-digit", second:"2-digit", hourCycle:"h23"
  }).format(d) + " IST" : txt(value);
}
function timeLocal(value) {
  const d = asDate(value);
  return d ? new Intl.DateTimeFormat("en-IN", {
    timeZone:"Asia/Kolkata", day:"2-digit",month:"short",hour:"2-digit",minute:"2-digit",hourCycle:"h23"
  }).format(d) + " IST" : txt(value);
}
function datetimeInput(value) {
  const d = asDate(value);
  if (!d) return "";
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit",
    hour:"2-digit",minute:"2-digit",hourCycle:"h23"
  }).formatToParts(d).map(x => [x.type,x.value]));
  return p.year+"-"+p.month+"-"+p.day+"T"+p.hour+":"+p.minute;
}
function compactScheduleTime(exact,window){if(Array.isArray(window)&&window.length===2){const a=asDate(window[0]),b=asDate(window[1]);if(a&&b&&a.getTime()===b.getTime())return timeLocal(window[0]);}return scheduleTime(exact,window);}
function marginText(seconds){
  if(!Number.isSafeInteger(seconds))return "";
  if(seconds===0)return "At deadline · no buffer";
  return signedStressMargin(seconds)+(seconds>0?" before deadline":" past deadline");
}
function scheduleMargin(journey,deadline){
  const last=list(journey.legs).at(-1);
  // For walking journeys only the final arrival includes egress. Use the
  // latest bound of any frequency window, never a nominal midpoint.
  const end=(journey.arrival||journey.arrival_window||journey.walks)?journey:last;
  const window=end?.arrival_window;
  const arrival=asDate(window==null?end?.arrival:Array.isArray(window)&&window.length===2?window[1]:null);
  const due=asDate(deadline);
  if(!arrival||!due)return "";
  return (window&&window[0]!==window[1]?"Window end · ":"")+marginText((due-arrival)/1000);
}
function scheduleTime(exact, window) {
  if (Array.isArray(window) && window.length===2) {
    const first=asDate(window[0]), last=asDate(window[1]);
    if(first&&last&&first.getTime()===last.getTime())return timeLocal(window[0]);
    return timeLocal(window[0])+" – "+timeLocal(window[1])+" (window)";
  }
  if (exact) return timeLocal(exact);
  return "Timing unavailable";
}

function notify(message, error=false) {
  const target=$(error?"global-error":"global-status"), other=$(error?"global-status":"global-error");
  other.hidden=true; other.textContent="";
  target.textContent=message || ""; target.hidden=!message;
  if($("chat-dialog").open)$("chat-status").textContent=message||"";
}
async function api(endpoint, payload, options={}) {
  const init = {method: payload === undefined ? "GET" : "POST",
    headers:{"X-TransitSense-Token":token,"Accept":"application/json"},
    cache:"no-store",credentials:"same-origin",...(options.keepalive?{keepalive:true}:{})};
  if(options.signal){
    init.signal=options.signal;
    init.headers["X-TransitSense-Cancel-On-Close"]="1";
  }
  if (payload!==undefined) {
    init.headers["Content-Type"]="application/json";
    init.body=JSON.stringify(payload);
  }
  const response=await fetch("/api/"+endpoint,init);
  let data;
  try { data=await response.json(); }
  catch { throw new Error("The local service returned an invalid response ("+response.status+")."); }
  if (!response.ok || data?.error) throw new Error(txt(data?.error,txt(data?.message,txt(data?.answer,"Request failed ("+response.status+")."))).slice(0,500));
  if (!data || typeof data!=="object" || Array.isArray(data)) throw new Error("Unexpected local service response.");
  return data;
}
// Keep cancellation scoped to read-only local searches. A hidden tab can
// still receive an Automatic result, while navigation abandons the request.
let activeSearch=null, userCancel=null;
function cancelSearch(endpoint){
  if(activeSearch&&(!endpoint||activeSearch.endpoint===endpoint))activeSearch.controller.abort();
}
async function readSearch(endpoint,payload){
  if(typeof AbortController!=="function")return api(endpoint,payload);
  const controller=new AbortController(),cancel=$("cancel-search");
  activeSearch={controller,endpoint};
  $("check-button").hidden=true;
  cancel.hidden=false;
  try{
    const data=await api(endpoint,payload,{signal:controller.signal});
    return controller.signal.aborted?null:data;
  }catch(error){
    if(controller.signal.aborted)return null;
    throw error;
  }finally{
    activeSearch=null;
    cancel.hidden=true;
    $("check-button").hidden=false;
  }
}
function stopActiveSearch(){
  if(!activeSearch)return;
  userCancel={ticket:focusTicket(),retry:activeSearch.endpoint==="nearby"?"stop-board-pin":"check-button"};
  cancelSearch();
}
$("cancel-search").addEventListener("click",stopActiveSearch);
// Async actions may disable their trigger and lose browser focus. Track user
// interaction, not just BODY focus, so a delayed answer cannot move someone
// who has navigated, clicked elsewhere or continued using the keyboard.
let focusEpoch=0, runFocus=null;
for(const event of ['focusin','pointerdown','keydown'])document.addEventListener(event,()=>{focusEpoch++;},true);
function focusTicket(){const trigger=document.activeElement;return trigger&&trigger!==document.body?{trigger,epoch:focusEpoch,page:app.page}:null;}
function ownsFocus(ticket){return !!ticket&&ticket.epoch===focusEpoch&&ticket.page===app.page&&!document.hidden&&(document.activeElement===ticket.trigger||document.activeElement===document.body);}
function focusRunResult(target){if(ownsFocus(runFocus))target?.focus?.();}
async function run(label, work, resultFocus=null) {
  if (app.busy) return;
  runFocus=focusTicket();const ticket=runFocus;let success=false;
  app.busy=true; updateControls(); notify(label);
  try { await work(); success=true;notify(userCancel&&app.page==="live"?"Search cancelled.":""); }
  catch(e) { notify(e instanceof Error?e.message:"Unable to complete the request.",true); }
  finally {
    app.busy=false; updateControls();runFocus=null;
    const cancelled=userCancel;userCancel=null;
    if(cancelled){
      const retry=$(cancelled.retry);
      if(ownsFocus(cancelled.ticket)&&!retry.disabled&&retry.getClientRects().length)retry.focus();
    }else if(ownsFocus(ticket)){
      const target=success&&resultFocus?resultFocus():ticket.trigger;
      if(target&&!target.disabled&&target.isConnected!==false&&target.getClientRects?.().length)target.focus?.();
    }
  }
}

function stopTimeline(parent, stops) {
  const ul=add(parent,"ol",null,"journey-stops");
  for(const [name,timing] of stops) {
    const li=add(ul,"li",null,"journey-stop");
    add(li,"strong",name);
    if(timing) add(li,"small",timing);
  }
}
function decisionCard(parent, data, synthetic=false) {
  const d=obj(data), card=add(parent,"article",null,"decision");
  card.dataset.severity=txt(d.severity,"neutral");
  badge(card,(synthetic?"SIMULATED · ":"")+human(d.state),synthetic?"warning":"");
  add(card,"h3",txt(d.title,"Decision unavailable"));
  if(d.reason)add(card,"p",d.reason);
  kv(card,[["Live confidence",human(d.live_confidence)],["Deadline",human(d.deadline_status)],
    ["Basis",d.deadline_basis?human(d.deadline_basis):null],
    ["Scheduled arrival latest",d.scheduled_arrival_latest?dateTime(d.scheduled_arrival_latest):null],
    ["Arrive by",d.arrive_by?dateTime(d.arrive_by):null]]);
  if (d.next_step) add(card,"p","Next step: "+d.next_step,"next");
  const p=obj(d.provenance);
  if(!synthetic) {
    const detail=add(card,"details",null,"source-detail");
    add(detail,"summary","View decision provenance");
    kv(detail,[["Static version",p.static_feed_version],["Live check time",p.live_checked_at?dateTime(p.live_checked_at):null],
      ...Object.entries(obj(p.source_timestamps)).map(([key,value])=>[human(key)+" timestamp",dateTime(value)])]);
    if(typeof p.static_sha256==="string" && p.static_sha256)
      add(detail,"p","Static index SHA-256: "+p.static_sha256);
    sourceLinks(detail,[p.source_urls,p.source,p.sources,p.static_source,p.live_sources,d.sources]);
  }
  return card;
}
function showDecision(data) {
  const el=output("decision-output");
  decisionCard(el,data.decision);
  if(data.checked_at) add(el,"p","Check completed "+dateTime(data.checked_at)+". Results are a point-in-time snapshot.","tiny muted");
  if(data.note) add(el,"p",data.note,"tiny muted");
}
function scheduleCards(parent, journeys, selected, deadlineExcluded, synthetic=false) {
  if (!journeys.length) {
    add(parent,"p","No schedule candidate verified for this request.","empty");
    if(Number.isInteger(deadlineExcluded)) add(parent,"p",deadlineExcluded+" candidate(s) excluded by arrival deadline.","tiny muted");
    return;
  }
  if(!synthetic) add(parent,"p","All times are scheduled or approximate. Only the evidence-target candidate is selected for any opted-in live check.","tiny muted");
  const records=add(parent,"div",null,"record-list");
  journeys.forEach((j,i)=>{
    const card=add(records,"article",null,"record"+(selected===i?" selected":""));
    const title=add(card,"div",null,"record-title");
    add(title,"h3",synthetic?"Synthetic schedule fixture":"Option "+(i+1));
    if(i===selected) add(title,"span","EVIDENCE TARGET","tag");
    else if(!synthetic) add(title,"span","SCHEDULE ONLY","tag");
    const legs=list(j.legs);
    for(const [idx,leg] of legs.entries()) {
      if(idx) add(card,"p","↳ Transfer · leg "+(idx+1),"transfer-note");
      const part=add(card,"div",null,"leg-block");
      if(leg.route_number || leg.route_id) add(part,"span",synthetic?"SIMULATED LEG":publicRouteNumber(leg),"route-pill");
      else if(synthetic) add(part,"span","SIMULATED LEG","route-pill");
      if(leg.route_name) add(part,"p",leg.route_name,"route-name");
      stopTimeline(part,[[txt(leg.from_stop_name,txt(leg.from_stop_id,synthetic?"Synthetic departure":"Origin unavailable")),"Depart · "+scheduleTime(leg.departure,leg.departure_window)],
        [txt(leg.to_stop_name,txt(leg.to_stop_id,synthetic?"Synthetic arrival":"Destination unavailable")),"Arrive · "+scheduleTime(leg.arrival,leg.arrival_window)]]);
      if(leg.note) add(part,"p",leg.note,"timing-note");
      if(!synthetic&&leg.geometry?.type) add(part,"p",leg.geometry.type==="gtfs_shape"?txt(leg.geometry.note,"Scheduled GTFS source shape, not verified live road geometry."):"Published route shape unavailable. Indexed stops only; no route line drawn.", "timing-note");
    }
    kv(card,[["Transfers",j.transfers],["Timing",human(j.timing_basis)],
      ["Deadline",j.deadline?.status?human(j.deadline.status):j.scheduled_deadline_status?human(j.scheduled_deadline_status):null]]);
    if(j.transfer?.note) add(card,"p",j.transfer.note);
    if(j.deadline?.note) add(card,"p",j.deadline.note);
    const p=obj(j.evidence);
    if(!synthetic && (p.feed_version || p.source)) {
      const detail=add(card,"details",null,"source-detail");
      add(detail,"summary","Index provenance · "+txt(p.feed_version));
      sourceLinks(detail,[p.source]);
      if(typeof p.sha256==="string" && p.sha256) add(detail,"p","SHA-256: "+p.sha256);
      if(p.built_at) add(detail,"p","Built: "+dateTime(p.built_at));
    }
  });
  if(Number.isInteger(deadlineExcluded)) add(parent,"p",deadlineExcluded+" candidate(s) excluded by arrival deadline.","tiny muted");
}
function showSchedule(data) {
  const el=output("schedule-output");scheduleCards(el,list(data.journeys),data.selected,data.deadline_excluded);
  const mode=data.commute?.mode||selectedMode();
  if(!list(data.journeys).some(j=>j.evidence?.pinned_schedule===true)){
    add(el,"p","Local GTFS timetable. Check the original source and service date.","tiny muted");
    return;
  }
  const credit=add(el,"p",mode==="bus"?"Contains data provided by TGSRTC · community-maintained schedule via ":"Community metro schedule via ","tiny muted");
  const link=add(credit,"a","reclaim.city");link.href="https://github.com/reclaimchennai/India_GTFS/blob/main/telangana/README.md";link.target="_blank";link.rel="noopener noreferrer";
  if(mode==="metro")add(credit,"span"," · OpenStreetMap contributors");
}
function publicRouteNumber(leg){return leg?.route_number?"Route "+txt(leg.route_number):"Route number unavailable";}
function liveCards(parent,value,synthetic=false,indexedLegs=[]) {
  const e=obj(value);
  if(!e.status || e.status==="not_evaluated") {
    add(parent,"p","Live evidence was not checked. Service remains unverified.","empty");
    return;
  }
  const details=obj(e.source_details);
  const box=add(parent,"div",null,"record");
  badge(box,(synthetic?"SIMULATED · ":"")+human(e.status),"warning");
  if(e.checked_at) add(box,"p","Checked at: "+dateTime(e.checked_at));
  if(e.reason) add(box,"p",e.reason);
  kv(box,[["Static feed version",e.static_feed_version]]);
  for(const [key,raw] of Object.entries(details)) {
    const d=obj(raw), part=add(parent,"div",null,"record");
    add(part,"h3",human(key));badge(part,human(d.status),d.status==="fresh"?"":"warning");
    kv(part,[["Feed timestamp",d.timestamp?dateTime(d.timestamp):null],
      ["Age at check",typeof d.age_seconds==="number"?d.age_seconds+" s":null],
      ["Feed version",d.feed_version],
      ["Version matches",d.version_matches===null?"Unknown":d.version_matches],
      ["Upstream timestamps",Array.isArray(d.timestamps)?d.timestamps.map(dateTime).join(", "):null]]);
  }
  for(const leg of list(e.legs)) {
    const part=add(parent,"div",null,"record");
    const indexed=list(indexedLegs).find(c=>c.route_id===leg.route_id);
    add(part,"h3","Leg "+(Number.isInteger(leg.leg_index)?leg.leg_index+1:"")+" · "+(synthetic?"Simulated route":publicRouteNumber(indexed)));
    badge(part,human(leg.status),"warning");
    kv(part,[["Observed route buses",Number.isInteger(leg.matched_buses)?
      (leg.matched_buses===0?"0 — service unknown":String(leg.matched_buses)):null],
      ["Board estimate",leg.board_prediction?dateTime(leg.board_prediction)+" · community estimate":null],
      ["Alight estimate",leg.alight_prediction?dateTime(leg.alight_prediction)+" · community estimate":null],
      ["Matching advisories",leg.matching_advisories],["Unresolved advisories",leg.unresolved_advisories]]);
    if(leg.reason) add(part,"p",leg.reason);
  }
  if(!synthetic) sourceLinks(parent,[e.sources,e.source]);
  if(e.attribution) add(parent,"p",e.attribution,"tiny muted");
  add(parent,"p",txt(e.limitation,"Fresh data is not independent verification of a service or arrival."),"tiny muted");
}
function showLive(data) { const el=output("live-output"); liveCards(el,data.live_evidence,false,list(data.journeys)[data.selected]?.legs); }
function showMemory(data) {
  const el=output("memory-output"), prev=obj(data.previous_observation), s=obj(prev.summary);
  if(prev.summary) {
    const card=add(el,"div",null,"record");
    badge(card,"HISTORICAL ONLY","warning");
    kv(card,[["Observed at",prev.observed_at?dateTime(prev.observed_at):null],
      ["Checked at",prev.checked_at?dateTime(prev.checked_at):null],["Route",s.static_route_id],
      ["Static version",s.static_feed_version],["Observed route buses",s.matched_buses]]);
    const current=obj(data.live_evidence), leg=list(current.legs)[0], source=obj(current.source_details?.vehicle_positions);
    if(list(current.legs).length===1 && leg && Number.isInteger(leg.matched_buses) && leg.matched_buses>0 && source.status==="fresh" &&
      source.version_matches===true && trustedStatuses.has(leg.status)) {
      if(s.static_route_id && s.static_feed_version &&
        s.static_route_id===leg.route_id && s.static_feed_version===current.static_feed_version &&
        Number.isInteger(s.matched_buses)){
        add(card,"p","Same scope, past → current observed route count: "+s.matched_buses+" → "+leg.matched_buses+
          ". This is not a prediction of service availability.","route");
      } else add(card,"p","Scopes differ or are incomplete; counts cannot be compared.");
    }
  } else add(el,"p","No historical aggregate available for this commute.","empty");
  const change=obj(data.observation_change);
  if(change.note) add(el,"p",change.note,change.scope_changed?"notice":"tiny muted");
}
function showAsk(data) {
  const el=output("ask-output");
  badge(el,human(data.status),data.status==="ok"?"":"warning");
  add(el,"p",txt(data.answer,"No answer was returned."),"answer");
  const trace=list(data.trace);
  if(trace.length) {
    const detail=add(el,"details");add(detail,"summary","Tool trace");
    const records=add(detail,"div",null,"record-list trace");
    for (const step of trace) {
      const row=add(records,"article",null,"record");
      add(row,"strong",txt(step.step)+" · "+human(step.name));
      kv(row,[["Status",human(step.status)],["Evidence IDs",list(step.evidence_ids).map(x=>txt(x)).join(", ")]]);
    }
  }
  const evidence=list(data.evidence);
  if(evidence.length){
    add(el,"h3","Retrieved evidence","subheading");
    const records=add(el,"div",null,"record-list");
    for (const record of evidence) {
      const d=obj(record.data), card=add(records,"article",null,"record");
      add(card,"h3",txt(record.id)+" · "+human(record.kind));
      kv(card,[["Status",human(d.status)],["Mode",d.mode],["Checked at",d.checked_at?dateTime(d.checked_at):null]]);
      sourceLinks(card,[d.source,d.sources,d.evidence?.source,d.provenance?.source,
        ...list(d.journeys).map(j=>j.evidence?.source)]);
    }
  }
}
function showReplay(data) {
  const el=output("replay-output");
  const title=add(el,"div",null,"replay-result-banner");
  badge(title,"SIMULATED DATA ONLY","warning");
  add(title,"h3",txt(data.label,human(data.scenario)));
  if (data.synthetic!==true) {
    add(el,"p","Unexpected replay response. No live claim is made.","notice error");return;
  }
  if (typeof data.changed==="boolean") add(el,"p",data.changed?"The deterministic decision changed between snapshots.":"The deterministic decision did not change.","muted");
  const grid=add(el,"div",null,"evidence-grid");
  for(const [title,snapshot] of [["01 · Before · synthetic",data.previous],["02 · After · synthetic",data.current]]){
    const part=add(grid,"div",null,"record");
    add(part,"h3",title,"subheading");
    decisionCard(part,snapshot?.decision||data.decision,true);
    liveCards(part,snapshot?.evidence,true);
  }
  if(data.journey){
    add(el,"h3","Synthetic schedule fixture","subheading");
    scheduleCards(el,[data.journey],null,null,true);
  }
}


function available(mode){
  if(mode==="multimodal")return app.state?.walking_available===true&&["bus","metro"].every(m=>app.state?.indexes?.[m]?.available===true);
  return app.state?.indexes?.[mode]?.available === true;
}
function selectedMode(){ return $("commute-mode").value; }
function recommending(){return ["recommend","recommend_bus","recommend_metro"].includes(selectedMode());}
function transportFilter(){return recommending()?selectedMode().split("_")[1]:undefined;}
function isAutoPoint(){return recommending()||selectedMode()==="auto_point_bus";}
function isMultimodal(){return selectedMode()==="multimodal"||isAutoPoint();}
function busOnlyPoint(){return !recommending()&&isMultimodal()&&(isAutoPoint()||adaptedPoint()||$("point-network").value==="bus_only");}
function busTransferEnabled(){return busOnlyPoint()&&$("bus-transfer-opt-in").checked;}
function selectedPlanAvailable(){
  if(recommending())return transportFilter()?available(transportFilter()):available("bus")||available("metro");
  return busOnlyPoint()?(app.state?.walking_available===true&&available("bus")):available(selectedMode());
}
function adaptedPoint(){return isMultimodal()&&(app.origin?.access_point===true||app.destination?.access_point===true);}
function pointAccessMetadata(){
  const points={};
  for(const side of ['origin','destination'])if(app[side]?.access_point===true&&app.pointLandmarks[side])points[side]={landmark:{...app.pointLandmarks[side]},gap_m:Math.round(app[side].access_shift_m)};
  return points;
}
function pointScopePayload(){return busOnlyPoint()?{network:'bus_only',bus_transfers:busTransferEnabled()?1:0,access_points:pointAccessMetadata()}:{};}
function normalizedPointScope(profile){
  const network=profile?.network==='bus_only'?'bus_only':'mixed', access=profile?.access_points||{};
  return [network,network==='bus_only'&&profile?.bus_transfers===1?1:0,...['origin','destination'].map(side=>{const a=access[side],l=a?.landmark;return a&&l?[l.name,l.kind,l.lat,l.lon,l.coordinate_basis,a.gap_m]:null;})];
}
function samePointScope(profile){return JSON.stringify(normalizedPointScope(profile))===JSON.stringify(normalizedPointScope(pointScopePayload()));}
function profileNetworkLabel(c){return c?.network==='bus_only'?'Bus + Walk · '+(c.bus_transfers===1?'up to one bus change':'direct bus only'):'Bus + Metro · points';}
function profileAvailable(c){return c?.network==='bus_only'?(app.state?.walking_available===true&&available('bus')):available('multimodal');}
function profilePointMatch(c){return isPointProfile(c)&&samePoint(c.origin,app.origin)&&samePoint(c.destination,app.destination)&&samePointScope(c)&&(c.arrive_by||'')===$("arrive-by").value;}
function restoreProfileAccess(c){
  for(const side of ['origin','destination']){const a=c?.access_points?.[side];if(a?.landmark&&Number.isInteger(a.gap_m)){app.pointLandmarks[side]={...a.landmark};app[side].access_point=true;app[side].access_shift_m=a.gap_m;app[side].coordinate_basis='mapped_access_point';}}
}
function savedGapNote(parent,c){for(const side of ['origin','destination']){const a=c?.access_points?.[side];if(a?.landmark)add(parent,'p',(side==='origin'?'From: ':'To: ')+txt(a.landmark.name)+' → '+txt(c[side]?.name)+' ('+a.gap_m+' m straight-line gap excluded from route and timing; entrance unverified).','access-gap-note');}}
function distinctPoints(){
  const a=coord(app.origin),b=coord(app.destination);
  return !!(a&&b&&(a.lat!==b.lat||a.lon!==b.lon));
}
function distinctStops(){ return Boolean(!isMultimodal()&&app.origin?.stop_id&&app.destination?.stop_id&&app.origin.stop_id!==app.destination.stop_id);}
const pointChoices=new Map();
function isPointProfile(c){return c?.mode==="multimodal"&&!!c.origin&&!!c.destination;}
function profileList(point){return list(point?app.state?.point_commutes:app.state?.commutes);}
function selectedSaved(id="commute-select"){
  const value=$(id).value;
  if(id==="commute-select"&&pointChoices.has(value))return profileList(true).find(c=>c.name===pointChoices.get(value))||null;
  return profileList(false).find(c=>c.name===value)||null;
}
function samePoint(a,b){return !!(a&&b&&a.lat===b.lat&&a.lon===b.lon);}
function samePointInputs(){
  const c=app.activeSaved;
  return !isAutoPoint()&&isMultimodal()&&profilePointMatch(c);
}
function validDeparture(id="depart-at"){return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test($(id).value);}
function sameSavedInputs() {
  const c=app.activeSaved;
  return c && c.mode===selectedMode() && c.origin_id===app.origin?.stop_id && c.destination_id===app.destination?.stop_id &&
    (c.arrive_by||"")===$("arrive-by").value && c.max_transfers===Number($("max-transfers").value);
}
function planInputs(forceLive=false){
  if(isMultimodal()? !distinctPoints(): !distinctStops())throw new Error(isMultimodal()?"Choose two different named places or map pins.":"Select two different exact stop results.");
  if(!validDeparture())throw new Error("Choose the departure date and time (IST).");
  const mode=selectedMode(), departure=$("depart-at").value+"+05:30";
  if(!selectedPlanAvailable())throw new Error("The selected local schedule or mapped walking index is unavailable.");
  if(recommending()){
    const point=p=>({...coord(p),...(p.stop_id?{stop_id:p.stop_id}:{}),
      ...(p.metro_stop_id?{metro_stop_id:p.metro_stop_id}:{})});
    return {endpoint:"recommend",payload:{origin:point(app.origin),destination:point(app.destination),
      depart_at:departure,...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{}),
      allow_transfer:$("max-transfers").value==="1",
      ...(transportFilter()?{transport:transportFilter()}:{})}};
  }
  if(isAutoPoint())return {endpoint:"auto-point-bus",payload:{origin:coord(app.origin),destination:coord(app.destination),depart_at:departure,...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{}),allow_transfer:busTransferEnabled(),snap_screening:true}};
  const live=forceLive || app.live;
  if(isMultimodal()&&samePointInputs())return {endpoint:"check-point-commute",payload:{name:app.activeSaved.name,depart_at:departure,live,revision:app.activeSaved.revision}};
  if(isMultimodal())return {endpoint:"multimodal",payload:{origin:coord(app.origin),destination:coord(app.destination),depart_at:departure,...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{}),...(busOnlyPoint()?{network:"bus_only",...(busTransferEnabled()?{bus_transfers:1}:{})}:{}),...(live?{live:true}:{})}};
  if(sameSavedInputs())return {endpoint:"check",payload:{name:app.activeSaved.name,depart_at:departure,live}};
  return {endpoint:"plan",payload:{mode,origin_id:app.origin.stop_id,destination_id:app.destination.stop_id,
    depart_at:departure,...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{}),max_transfers:Number($("max-transfers").value),live}};
}
function canRemember(){
  if(isAutoPoint())return false;
  const r=app.lastCheck, sent=app.lastRequest;
  if(isMultimodal())return !!(r?.saved_profile===true&&app.activeSaved?.revision&&sent?.endpoint==="check-point-commute"&&samePointInputs()&&(!r.point_commute?.revision||r.point_commute.revision===app.activeSaved?.revision)&&sent.payload.name===app.activeSaved?.name&&sent.payload.depart_at===$("depart-at").value+"+05:30");
  if(!r||!sent||sent.endpoint!=="check"||!sent.payload.live||!app.live||!sameSavedInputs()||sent.payload.name!==app.activeSaved?.name||
     sent.payload.depart_at!==$("depart-at").value+"+05:30"||r.selected===null||r.selected===undefined)return false;
  const journey=list(r.journeys)[r.selected],e=obj(r.live_evidence),source=obj(e.source_details?.vehicle_positions),leg=list(e.legs)[0];
  return selectedMode()==="bus"&&list(journey?.legs).length===1&&list(e.legs).length===1&&
    source.status==="fresh"&&source.version_matches===true&&typeof e.static_feed_version==="string"&&e.static_feed_version.length>0&&
    leg?.route_id===journey.legs[0].route_id&&e.static_feed_version===journey.evidence?.feed_version&&
    typeof e.static_sha256==="string"&&e.static_sha256===journey.evidence?.sha256&&trustedStatuses.has(leg?.status)&&Number.isInteger(leg?.matched_buses)&&leg.matched_buses>0;
}
function coord(stop){return stop&&Number.isFinite(stop.lat)&&Number.isFinite(stop.lon)?{lat:stop.lat,lon:stop.lon,name:txt(stop.name,stop.stop_id)}:null;}
function updateControls(){
  for(const id of ["depart-now","depart-earlier","depart-later","journey-choice"])$(id).disabled=app.busy;
  requestControls.forEach(id=>{if($(id))$(id).disabled=app.busy});
  if(!app.busy){
    const mixed=isMultimodal(),hasIndex=selectedPlanAvailable(),chosen=mixed?distinctPoints():distinctStops(),agent=selectedSaved("agent-commute");
    for(const id of ["search-origin","search-destination"])$(id).disabled=!hasIndex&&!["places","catalog"].includes(searchKind());
    $("pick-point").disabled=!hasIndex&&!mixed;
    $("check-button").disabled=!hasIndex||!chosen||!validDeparture();
    $("refresh-evidence").disabled=!app.lastCheck||!hasIndex||!chosen||!validDeparture()||(mixed?!samePointInputs():!app.live);
    $("save-trip-shortcut").disabled=isAutoPoint()||!chosen;
    $("save-button").disabled=isAutoPoint()||!chosen||(!mixed&&!hasIndex);
    $("compare-mode").disabled=mixed||!chosen||!app.lastCheck||!coord(app.origin)||!coord(app.destination)||!available(selectedMode()==="bus"?"metro":"bus");
    $("remember-button").disabled=!canRemember();
    $("open-commute").disabled=!selectedSaved();
    $("forget-button").disabled=!selectedSaved();
    $("ask-button").disabled=!agent||!available(agent.mode)||!validDeparture("agent-depart-at")||app.state?.model_configured!==true;
    $("stop-board-search").disabled=!available("bus");$("stop-board-pin").disabled=!available("bus");$("stop-board-refresh").disabled=!available("bus")||!boardStop;$("stop-board-live").disabled=!available("bus")||!boardStop||document.hidden||app.page!=="live";$("stop-board-center").disabled=!boardStop||!coord(boardStop);$("stop-board-walk").hidden=!boardWalkData;$("stop-board-walk").disabled=!boardWalkData||app.busy;
  }
  $("point-stress-action").hidden=selectedMode()!=="auto_point_bus";$("point-stress-check").disabled=app.busy||selectedMode()!=="auto_point_bus"||app.live||!distinctPoints()||!selectedPlanAvailable()||!validDeparture()||document.hidden||app.page!=="live";
  $("search-kind").disabled=app.busy||isMultimodal();$("kind-label").hidden=$("search-kind").hidden=isMultimodal();
  $("commute-mode").closest?.(".mode-row")?.setAttribute("data-auto-point",String(isAutoPoint()));
  $("max-transfers").disabled=app.busy||(isMultimodal()&&!recommending());
  $("transfer-preference").hidden=isMultimodal()&&!recommending();
  $("point-network-label").hidden=!isMultimodal()||isAutoPoint();if(adaptedPoint())$("point-network").value="bus_only";$("point-network").disabled=app.busy||!isMultimodal()||isAutoPoint()||adaptedPoint();
  $("bus-transfer-label").hidden=recommending()||!busOnlyPoint();$("bus-transfer-opt-in").disabled=app.busy||!busOnlyPoint();if(!busOnlyPoint())$("bus-transfer-opt-in").checked=false;
  $("bus-transfer-note").textContent=isAutoPoint()?"One mapped stop change, with an assumed planning buffer. Schedule estimate only.":"Same indexed stop only; at least a 5-minute planning buffer. Timings are estimates.";
  $("swap-stops").disabled=app.busy||adaptedPoint();$("swap-stops").title=adaptedPoint()?"Mapped access is directional. Choose new points to reverse the journey.":"Swap origin and destination";
  for(const side of ["origin","destination"]){const b=$("access-"+side);b.hidden=!isMultimodal()||transportFilter()==="metro"||!app.pointLandmarks[side]||(isAutoPoint()&&(!app.lastCheck||list(app.lastCheck.journeys).length>0));b.disabled=app.busy||!available("bus")||app.state?.walking_available!==true;}
  $("access-actions").hidden=$("access-origin").hidden&&$("access-destination").hidden;
  $("multimodal-note").hidden=!isMultimodal()||recommending();
  $("multimodal-note").textContent=isAutoPoint()?"Places, bus stops or map pins. Schedule only.":"Choose named places or map pins. Find mapped access can suggest a nearby point; walking and entrances are unverified.";
  $("compare-section").hidden=isMultimodal();
  $("refresh-evidence").hidden=isMultimodal()&&!samePointInputs();
  $("refresh-evidence").textContent=isMultimodal()?"Recheck saved trip":"Refresh commute evidence";
  $("remember-button").hidden=isMultimodal()&&!samePointInputs();
  $("remember-button").textContent=isMultimodal()?"Recheck & remember this decision":"Recheck and remember observation";
  syncJourneySheetVisibility();$("view-evidence").hidden=!app.lastCheck;$("expand-sheet").hidden=!app.lastCheck;
  $("save-trip-shortcut").hidden=isAutoPoint()||(isMultimodal()?!distinctPoints():!distinctStops());
  $("index-indicator").textContent=isMultimodal()?(selectedPlanAvailable()?(isAutoPoint()?"Automatic bus + walk · schedule only":busOnlyPoint()?"Bus + Walk only · mapped paths":"Timetables + mapped walks"):app.state?.walking_available===true?(busOnlyPoint()?"Bus index missing":"Bus or metro index missing"):"Walking index missing"):available(selectedMode())?"Indexed timetable":"No local schedule index";
  $("index-help").hidden=selectedPlanAvailable();
  $("index-help").textContent=isMultimodal()?(app.state?.walking_available===true?(busOnlyPoint()?"Build or reuse the bus schedule index, then refresh.":"Build both bus and metro schedule indexes, then refresh."):"Build the local pedestrian index using the documented CMD steps, then refresh."):"Build or reuse the selected schedule index and refresh. Live bus observations require a checked, selected bus journey. The simulated scenario lab is independent.";
  if(recommending()){
    const filter=transportFilter();
    const modes=(filter?[filter]:["bus","metro"]).filter(available).map(human);
    $("index-indicator").textContent=!app.state?(app.busy?"Checking schedules…":"Schedules unavailable · refresh"):modes.length?
      (filter?human(filter)+" only":"Automatic · "+modes.join(" / "))+
      (app.state.walking_available?" · mapped walks":" · exact stops only")+
      ($("max-transfers").value==="0"?" · direct":""):filter?human(filter)+" schedule unavailable":"No local schedules";
    $("index-help").textContent="Build or restore a local bus or metro schedule, then refresh. No schedules are downloaded here.";
  }
  $("live-opt-in").disabled=boardWalkActive||(!app.live&&!selectedBusRoutes().length);
  if(!app.live)$("live-opt-in").title=selectedBusRoutes().length?"Live buses: Off":"Check and select a bus journey first";
  $("main").setAttribute("aria-busy",String(app.busy));
  updateWatchControls();updateAdvisorControls();syncWalkTransferScope();updateAutoProfileControls();updateCommuteAgentControls();
  for(const option of Array.from($("commute-mode").options||[])){
    const mode=option.value.replace("recommend_","");
    if(["bus","metro"].includes(mode))option.disabled=!available(mode);
  }
}
function walkTransferEligible(){return selectedMode()==='bus'&&distinctStops()&&available('bus')&&app.state?.walking_available===true;}
function walkTransferEndpointKey(){return walkTransferEligible()?JSON.stringify([app.origin.stop_id,app.destination.stop_id]):null;}
function walkTransferPayload(auto=false){if(auto){if(!walkTransferEligible()||!validDeparture())return null;return {origin_id:app.origin.stop_id,destination_id:app.destination.stop_id,depart_at:$("depart-at").value+"+05:30",...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{})};}const ids=[app.origin?.stop_id,walkTransfer.from?.stop_id,walkTransfer.to?.stop_id,app.destination?.stop_id];if(!walkTransferEligible()||ids.some(id=>!id)||new Set(ids).size!==4||!validDeparture())return null;return {origin_id:ids[0],transfer_from_id:ids[1],transfer_to_id:ids[2],destination_id:ids[3],depart_at:$('depart-at').value+'+05:30',...($('arrive-by').value?{arrive_by:$('arrive-by').value}:{})};}
function clearWalkTransferResults(){
  walkTransfer.generation++;clear('walk-transfer-output');clearStress('walk-transfer-stress-output');for(const side of ['from','to'])clear('transfer-'+side+'-results');
  if(walkTransfer.mapActive){walkTransfer.mapActive=false;MAP?.setPlan(null);updatePins();}
}
function clearWalkTransferChoices(){
  walkTransfer.from=walkTransfer.to=null;
  for(const side of ['from','to']){$('transfer-'+side+'-query').value='';clear('transfer-'+side+'-results');}
  clearWalkTransferResults();
}
function syncWalkTransferScope(){
  const key=walkTransferEndpointKey();if(key!==walkTransfer.scope){walkTransfer.scope=key;clearWalkTransferChoices();$('walk-transfer-panel').open=false;}
  $('walk-transfer-panel').hidden=!key;
  for(const side of ['from','to']){$('transfer-'+side+'-query').disabled=app.busy||!key;$('transfer-'+side+'-search').disabled=app.busy||!key;}
  $('walk-transfer-check').disabled=app.busy||!walkTransferPayload()||document.hidden||app.page!=='live';
  $('walk-transfer-auto').disabled=app.busy||!walkTransferPayload(true)||document.hidden||app.page!=='live';
  $('walk-transfer-stress').disabled=$('walk-transfer-auto').disabled||app.live;$('walk-transfer-live').disabled=$('walk-transfer-auto').disabled;$('walk-transfer-save').disabled=$('walk-transfer-auto').disabled;
}
function walkTransferForeground(generation,key){return generation===walkTransfer.generation&&key===walkTransferEndpointKey()&&app.page==='live'&&!document.hidden&&$('walk-transfer-panel').open;}
async function searchWalkTransferStop(side){
  if(!walkTransferEligible()||app.page!=='live'||document.hidden)return;
  const query=$('transfer-'+side+'-query').value.trim();if(!query)throw new Error('Enter an indexed bus stop name.');
  walkTransfer[side]=null;clearWalkTransferResults();const generation=walkTransfer.generation,key=walkTransfer.scope,root=clear('transfer-'+side+'-results');
  const data=await api('search',{mode:'bus',query});if(!walkTransferForeground(generation,key)||$('transfer-'+side+'-query').value.trim()!==query)return;
  const prohibited=new Set([app.origin.stop_id,app.destination.stop_id,walkTransfer[side==='from'?'to':'from']?.stop_id]);
  const rows=list(data.candidates).filter(c=>typeof c?.stop_id==='string'&&c.stop_id&&!prohibited.has(c.stop_id)).slice(0,10);
  if(!rows.length){add(root,'p','No eligible distinct indexed stop matches.','small muted');return;}
  add(root,'p','Choose an exact indexed bus stop.','tiny muted');
  for(const c of rows){const b=add(root,'button',txt(c.name,'Indexed bus stop'),'stop-choice');b.type='button';b.addEventListener('click',()=>{if(app.busy||!walkTransferForeground(generation,key)||[app.origin.stop_id,app.destination.stop_id,walkTransfer[side==='from'?'to':'from']?.stop_id].includes(c.stop_id))return;walkTransfer[side]=c;$('transfer-'+side+'-query').value=txt(c.name,'Indexed bus stop');clear('transfer-'+side+'-results');clearWalkTransferResults();syncWalkTransferScope();});}
}
// Display only the fixed, local stress simulation attached to the exact
// returned schedule. Never select a map route from a hypothetical outcome.
function clearStress(id){const root=clear(id);root.hidden=true;}
const stressLabels={fits_conditional_schedule:'Fits estimated deadline',estimated_late:'Estimated late',connection_requirement_not_met:'Connection requirement not met',no_deadline_requested:'Schedule timing only; no deadline'};
function stressReport(data){
  const r=data?.schedule_stress,journeys=list(data?.journeys);
  if(data?.live_requested!==false||data?.remember_requested===true||!r||r.timing_scope!=='hypothetical_schedule_only'||typeof r.search_partial!=='boolean'||!Array.isArray(r.options)||!Array.isArray(r.scenarios)||journeys.length>3)return null;
  if(r.status!=='ok')return ['partial_no_option','no_supported_option','invalid_static_scope'].includes(r.status)&&r.options.length===0&&r.scenarios.length===0?{status:r.status,partial:r.search_partial}:null;
  if(!journeys.length||r.options.length!==journeys.length||r.scenarios.length!==4||r.search_partial!==data.coverage?.search_truncated)return null;
  const deadline=data.arrive_by===null||data.arrive_by===undefined?null:asDate(data.arrive_by)?.getTime();
  if(deadline!==null&&!Number.isFinite(deadline))return null;
  for(const [i,o] of r.options.entries()){
    const journey=journeys[i],arrival=asDate(journey?.arrival)?.getTime(),legs=list(journey?.legs),tr=journey?.transfer;
    if(!o||o.option!==i+1||!Number.isFinite(arrival)||asDate(o.scheduled_arrival)?.getTime()!==arrival||!([1,2].includes(legs.length))||journey.transfers!==legs.length-1||o.mode!==(legs.length===1?'direct_bus':'walking_bus_change'))return null;
    const margin=deadline===null?null:(deadline-arrival)/1000;
    if(o.deadline_margin_seconds!==margin||margin!==null&&!Number.isInteger(margin))return null;
    if(legs.length===1){if(tr||o.connection_extra_seconds!==null||o.mapped_transfer_walk_seconds!==0)return null;}
    else{const extra=tr?.actual_connection_seconds-tr?.min_total_seconds;if(!Number.isInteger(extra)||extra<0||o.connection_extra_seconds!==extra||o.mapped_transfer_walk_seconds!==tr?.mapped_walk_seconds||!Number.isInteger(o.mapped_transfer_walk_seconds)||o.mapped_transfer_walk_seconds<=0)return null;}
  }
  for(const [i,s] of r.scenarios.entries()){
    if(!s||s.arrival_delay_minutes!==i*5||!Array.isArray(s.options)||s.options.length!==r.options.length)return null;
    const seconds=i*300,eligible=[];
    for(const [k,row] of s.options.entries()){
      const o=r.options[k],remaining=o.connection_extra_seconds===null?null:o.connection_extra_seconds-seconds;
      if(!row||row.option!==k+1||row.remaining_connection_extra_seconds!==remaining)return null;
      if(remaining!==null&&remaining<0){if(row.status!=='connection_requirement_not_met'||row.conditional_arrival!==null||row.remaining_deadline_margin_seconds!==null)return null;continue;}
      const arrival=asDate(o.scheduled_arrival).getTime()+seconds*1000,margin=o.deadline_margin_seconds===null?null:o.deadline_margin_seconds-seconds;
      const state=margin===null?'no_deadline_requested':margin<0?'estimated_late':'fits_conditional_schedule';
      if(row.status!==state||asDate(row.conditional_arrival)?.getTime()!==arrival||row.remaining_deadline_margin_seconds!==margin)return null;
      if(state!=='estimated_late')eligible.push([arrival,o.mode==='direct_bus'?1:2,k+1]);
    }
    eligible.sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2]-b[2]);if(s.conditional_earliest_option!==(eligible[0]?.[2]??null))return null;
  }
  return {status:'ok',partial:r.search_partial,scenarios:r.scenarios};
}
function signedStressMargin(seconds){const magnitude=Math.abs(seconds),minutes=Math.floor(magnitude/60),rest=magnitude%60;return (minutes>=60?Math.floor(minutes/60)+' h ':'')+(minutes%60)+' min'+(rest?' '+rest+' s':'');}
function renderStress(id,data){
  const out=clear(id);out.hidden=false;add(out,'h3','Hypothetical delay comparison');
  add(out,'p','What if each bus arrived 0, 5, 10 or 15 minutes late? Next bus departures and mapped walks stay fixed. This is not a forecast, ETA or probability. Actual service is unknown.','small muted');
  const report=stressReport(data);
  if(!report||report.status!=='ok'){add(out,'p',report?.status==='partial_no_option'?'No option found in the bounded partial search.':report?.status==='no_supported_option'?'No supported returned option to compare.':'Comparison unavailable; no conditional choice established.','notice');return;}
  if(report.partial)badge(out,'Partial candidate search','warning');
  add(out,'p','Only these returned schedule options are compared. No new route is selected.','tiny muted');
  const rows=add(out,'ol',null,'stress-scenarios');
  for(const scenario of report.scenarios){const row=add(rows,'li',null,'stress-scenario'),head=add(row,'header');
    add(head,'strong','+'+scenario.arrival_delay_minutes+' min hypothetical');add(head,'span',scenario.conditional_earliest_option===null?'No returned option fits':'Option '+scenario.conditional_earliest_option+' earliest conditionally','tiny muted');
    for(const option of scenario.options){let detail='';const margin=option.remaining_deadline_margin_seconds;
      if(Number.isInteger(margin))detail=' · '+signedStressMargin(margin)+(margin===0?' buffer (none)':margin>0?' margin':' late');
      else if(option.status==='connection_requirement_not_met'&&Number.isInteger(option.remaining_connection_extra_seconds))detail=' · '+signedStressMargin(option.remaining_connection_extra_seconds)+' short of required connection';
      add(row,'p','Option '+option.option+' · '+stressLabels[option.status]+detail,['connection_requirement_not_met','estimated_late'].includes(option.status)?'stress-late':'small');
    }
  }
}
function transferDuration(seconds){return Number.isFinite(seconds)&&seconds>=0?Math.floor(seconds/60)+' min'+(Math.round(seconds)%60?' '+Math.round(seconds)%60+' s':''):'Unavailable';}
function validWalkTransferJourney(j,payload,auto=false){
  const legs=list(j?.legs),walks=list(j?.walks),t=j?.transfer;
  if(j?.mode!=='bus'||!legs.every(l=>l.mode==='bus')||legs[0]?.from_stop_id!==payload.origin_id||legs.at(-1)?.to_stop_id!==payload.destination_id)return false;
  if(auto&&legs.length===1&&j.transfers===0&&walks.length===0&&!t&&j.route_validity==='static_network_supported')return true;
  if(legs.length!==2||t?.kind!=='walking_stop_change'||t.from_stop_id!==legs[0].to_stop_id||t.to_stop_id!==legs[1].from_stop_id||walks.length!==1||walks[0]?.kind!=='transfer'||!boardWalkValid(walks[0]))return false;
  const ids=[payload.origin_id,t.from_stop_id,t.to_stop_id,payload.destination_id];if(ids.some(id=>typeof id!=='string'||!id)||new Set(ids).size!==4)return false;
  return auto||(t.from_stop_id===payload.transfer_from_id&&t.to_stop_id===payload.transfer_to_id);
}
const autoLiveLabels={not_checked:'Not checked',unknown:'Evidence unknown',unknown_source:'Source unavailable',malformed_source:'Source unavailable',source_version_mismatch:'Source version mismatch',invalid_or_mismatched:'Evidence did not match',invalid_index_or_itinerary:'Journey scope unavailable',stale_or_future:'Source stale or invalid',unknown_upstream_freshness:'Source freshness unknown',no_matched_route_observed:'No route match; service unknown',route_observed:'Route observation only',provider_matched_trip:'Provider exact trip evidence',board_prediction_available:'Provider boarding evidence',leg_prediction_available:'Provider trip estimate',provider_cancellation_reported:'Provider reports cancellation',provider_stop_skipped_reported:'Provider reports stop skipped'};
function autoEvidenceLabel(status){return Object.hasOwn(autoLiveLabels,status)?autoLiveLabels[status]:'Evidence unknown';}
function renderAutoDecisionSummary(parent,data){
  const d=obj(data.decision),card=add(parent,'section',null,'record auto-decision-summary');
  card.dataset.severity=txt(d.severity,'info');add(card,'h3',txt(d.title,'No supported current decision'));
  const n=list(data.journeys).length,valid=i=>Number.isInteger(i)&&i>=0&&i<n;
  const choices=add(card,'div',null,'auto-choices');
  for(const [label,index] of [['Schedule choice',d.schedule_best_index],[data.live_requested===true?'Evidence-backed choice':'Schedule decision',d.recommended_index]]){const tile=add(choices,'div',null,'auto-choice');tile.dataset.recommended=String(valid(index)&&label!=='Schedule choice');add(tile,'span',label,'tiny muted');add(tile,'strong',valid(index)?'Option '+(index+1):'No supported choice');}
  if(d.state==='alternative_recommended'&&valid(d.schedule_best_index)&&valid(d.recommended_index)&&d.schedule_best_index!==d.recommended_index)add(card,'p','Fresh exact disruption changed the schedule choice. Alternative service unverified.','auto-outcome-note');
  else if(d.state==='confirmed_disruption_no_feasible_alternative')add(card,'p','Fresh exact disruption reported; no supported alternative found.','auto-outcome-note');
  else if(d.state==='live_evidence_unknown')add(card,'p','Live evidence is unknown; published schedule is not service confirmation.','auto-outcome-note');
  if(d.search_truncated===true||data.coverage?.search_truncated===true)badge(card,'Partial candidate search','warning');
  if(data.checked_at&&asDate(data.checked_at))add(card,'p','Checked '+dateTime(data.checked_at),'tiny muted');
  if(data.live_requested===true)add(card,'p','TGSRTC via reclaim.city · community-maintained, unofficial.','tiny muted');
  add(card,'p','Missing, stale or unmatched reports mean unknown, not cancelled. Route observations do not verify a trip or arrival.','tiny muted');
  const detail=add(card,'details',null,'auto-rationale');add(detail,'summary','Why this decision?');add(detail,'p',txt(d.reason,'No qualifying evidence for a recommendation. Current service is unknown.'),'small');
}
function renderAutoLegEvidence(parent,data,j,index){
  const d=obj(data.decision),a=list(d.candidate_assessments).find(c=>c.index===index),rows=list(a?.leg_evidence),legs=list(j?.legs);
  const box=add(parent,'div',null,'auto-leg-evidence');add(box,'strong','Community evidence');
  if(!rows.length){add(box,'p','No qualifying evidence; service unknown.','tiny muted');return;}
  const timestamps=[];
  for(const row of rows.slice(0,2)){const leg=legs[row.leg_index],title=leg?.route_number?'Bus '+txt(leg.route_number):'Bus leg '+(Number.isInteger(row.leg_index)?row.leg_index+1:'');add(box,'p',title+' · '+autoEvidenceLabel(row.status),'small');
    for(const [key,label] of [['vehicle_positions','Position feed'],['trip_updates','Trip-update feed']]){const stamp=row.source_timestamps?.[key];if(Number.isInteger(stamp)&&stamp>0)timestamps.push(title+' · '+label+': '+dateTime(stamp));}
  }
  if(timestamps.length){const detail=add(box,'details',null,'auto-rationale');add(detail,'summary','Source timestamps');for(const line of timestamps)add(detail,'p',line,'tiny muted');}
}
function showWalkTransfer(data,payload,generation,key,auto=false,live=false){
  const out=clear('walk-transfer-output');badge(out,live?'SCHEDULE + COMMUNITY EVIDENCE':'SCHEDULE ONLY · TEMPORARY','warning');
  if(live)renderAutoDecisionSummary(out,data);
  add(out,'p',live?'Bounded comparison. No automatic saving.':auto?'Temporary schedule options, not verified connections.':'Exact stop-to-stop pilot. No live evidence, saving or verified connection. Mapped walking time excludes unverified endpoint gaps.','small muted');
  if(!live&&data?.coverage?.search_truncated===true)badge(out,'Partial search','warning');
  if(auto){const c=obj(data.coverage);if(Number.isInteger(c.planning_calls))add(out,'p',c.planning_calls+' bounded schedule searches'+(Number.isInteger(c.graph_checks)?' · '+c.graph_checks+' mapped walking checks':'')+'. Other options may exist; not an exhaustive route search.','tiny muted');}
  if(data.arrive_by)add(out,'p','Fixed deadline: '+dateTime(data.arrive_by),'tiny muted');
  const labels={no_route:'No supported scheduled connection found.',partial_no_option:'No supported connection in the bounded partial search.',unsupported_walk:'No qualifying mapped path between the selected stops.',unavailable:'Local walking or schedule evidence unavailable.'};
  if(data.status!=='ok'){add(out,'p',Object.hasOwn(labels,data.status)?labels[data.status]:'Comparison unavailable. No supported connection shown.','empty');add(out,'p','This does not confirm service is absent. Choose other exact stops or check the operator.','tiny muted');return;}
  const rows=list(data.journeys).slice(0,3);let rendered=0;
  rows.forEach((j,i)=>{if(!validWalkTransferJourney(j,payload,auto))return;rendered++;const card=add(out,'article',null,'record walk-transfer-option'),t=j.transfer,w=j.walks[0],direct=j.legs.length===1;card.dataset.optionKind=direct?'direct':'walking_change';
    const head=add(card,'div',null,'stop-board-row');add(head,'strong',auto?(direct?'Direct bus':'Walking change')+' · Option '+(i+1):'Option '+(i+1));add(head,'span',j.scheduled_deadline_status==='within_schedule_only'?'Schedule fits deadline':j.scheduled_deadline_status==='after_schedule_only'?'Estimated late':'Published timing','tiny muted');
    if(live){if(i===data.decision?.schedule_best_index)badge(card,'Schedule choice');if(i===data.decision?.recommended_index)badge(card,'Evidence-backed choice');if(list(data.decision?.candidate_assessments).find(a=>a.index===i)?.disrupted===true)badge(card,'Provider disruption report','warning');}else if(i===data.recommended_index)badge(card,'Schedule-supported option');
    const legs=j.legs;const detail=auto?add(card,'details',null,'auto-option-details'):card;if(auto){add(detail,'summary','Stops, walking and timing details');const route=add(card,'p',legs.map(l=>l.route_number?'Bus '+txt(l.route_number):'Bus · route number unavailable').join(' → '),'auto-route-summary');card.insertBefore(route,detail);if(asDate(j.arrival)||Array.isArray(j.arrival_window)){const arrival=add(card,'p','Estimated arrival: '+compactScheduleTime(j.arrival,j.arrival_window),'auto-arrival-summary');card.insertBefore(arrival,detail);}if(!direct){const walkSummary=add(card,'p',Math.round(w.mapped_distance_m)+' m mapped walk · '+transferDuration(w.mapped_walk_seconds)+' estimate. Unverified gaps excluded.','tiny muted');card.insertBefore(walkSummary,detail);}}for(const [index,l] of legs.entries()){const label=l.route_number?'Bus '+txt(l.route_number):'Bus · route number unavailable';add(detail,'strong',label);if(l.route_name)add(detail,'p',l.route_name,'tiny muted');stopTimeline(detail,[[txt(l.from_stop_name,index===0?txt(app.origin?.name,'Origin stop'):auto?'Indexed boarding stop':txt(walkTransfer.to?.name,'Boarding stop')),'Depart · '+scheduleTime(l.departure,l.departure_window)],[txt(l.to_stop_name,direct||index!==0?txt(app.destination?.name,'Destination stop'):auto?'Indexed alighting stop':txt(walkTransfer.from?.name,'Alighting stop')),'Arrive · '+scheduleTime(l.arrival,l.arrival_window)]]);
      if(!direct&&index===0){
        const walkCard=add(detail,'section',null,'walk-transfer-leg');
        add(walkCard,'strong','Walk to selected boarding stop');
        add(walkCard,'p',Math.round(w.mapped_distance_m)+' m mapped · '+transferDuration(w.mapped_walk_seconds)+' estimated','walk-transfer-metric');
        add(walkCard,'p','Unverified endpoint gaps: '+Math.round(w.origin_snap_m)+' m / '+Math.round(w.destination_snap_m)+' m; excluded from mapped path and time.','tiny muted');
        kv(walkCard,[['Scheduled connection interval',transferDuration(t.actual_connection_seconds)],['remaining scheduled wait',transferDuration(t.actual_wait_seconds)],['planning buffer',transferDuration(t.buffer_seconds)],['Gap allowance (assumed)',transferDuration(t.assumed_gap_seconds)],['Required interval',transferDuration(t.min_total_seconds)]]);
        add(walkCard,'p','Separate timing assumptions; access, boarding and actual wait not verified.','tiny muted');
      }
    }
    if(!auto&&asDate(j.arrival))add(card,'p','Estimated final arrival: '+scheduleTime(j.arrival,j.arrival_window),'small');if(live)renderAutoLegEvidence(card,data,j,i);
    if(legs.some(l=>l.geometry?.type!=='gtfs_shape'))add(detail,'p','Published transit shape unavailable for one or more legs; indexed stops only, no invented transit line.','tiny muted');
    const button=add(card,'button',direct?'Show direct bus on map':'Show walking change on map','secondary walk-transfer-view');if(auto)card.insertBefore(button,detail);button.type='button';button.addEventListener('click',()=>{if(app.busy||!walkTransferForeground(generation,key)||JSON.stringify(walkTransferPayload(auto))!==JSON.stringify(payload))return;clearBoardPath();MAP?.setBoardStop?.(null);resetLiveScope();app.lastCheck=null;app.lastRequest=null;app.displayedJourney=null;app.displayedJourneyMode=null;app.activeSaved=null;walkTransfer.mapActive=true;MAP?.setPlan(j);collapseForMap();updateControls();});
  });
  if(!rendered)add(out,'p',auto?'No valid schedule option to display. Service remains unknown.':'No valid mapped transfer option to display. Service remains unknown.','empty');
  if(typeof data.note==='string'&&data.note){if(auto){const more=add(out,'details',null,'auto-rationale');add(more,'summary','Search limitations');add(more,'p',data.note,'tiny muted');}else add(out,'p',data.note,'tiny muted');}
  if(!auto)out.scrollIntoView?.({block:'nearest'});
}
async function checkWalkTransfer(auto=false,live=false,stress=false){
  if(stress&&(!auto||live||app.live))return;
  const payload=walkTransferPayload(auto);if(!payload||app.page!=='live'||document.hidden||!$('walk-transfer-panel').open)return;
  clearPlan();app.activeSaved=null;const generation=++walkTransfer.generation,key=walkTransfer.scope,out=clear('walk-transfer-output');add(out,'p',live?'Checking current evidence for bounded options…':auto?'Finding bounded direct and walking-change schedules…':'Checking selected walking change…','small muted');
  try{const data=await api(live||stress?'auto-bus-decision':auto?'auto-bus-walk-transfer':'bus-walk-transfer',stress?{...payload,live:false,stress:true}:live?{...payload,live:true}:payload);if(!walkTransferForeground(generation,key)||JSON.stringify(walkTransferPayload(auto))!==JSON.stringify(payload))return;showWalkTransfer(data,payload,generation,key,auto,live);if(stress)renderStress('walk-transfer-stress-output',data);}
  catch(e){if(!walkTransferForeground(generation,key))return;clear('walk-transfer-output');add(out,'p','No current connection result. The check could not complete.','empty');throw e;}
}
function selectedAutoProfile(){const name=$('auto-profile-select').value;return autoSaved.profiles.find(p=>p.name===name)||null;}
function usableAutoProfile(p){return !!(p&&typeof p.name==='string'&&p.name&&typeof p.revision==='string'&&p.revision&&typeof p.origin_id==='string'&&typeof p.destination_id==='string');}
function autoForeground(generation){return generation===autoSaved.generation&&app.page==='saved'&&!document.hidden&&$('auto-profile-panel').open;}
function clearAutoProfileResults(){stopAutoWatch('Watch stopped because the selected check or profile changed.');autoSaved.generation++;clear('auto-profile-output');clearStress('auto-profile-stress-output');clear('auto-profile-history-output');clear('auto-profile-advisor-output');$('auto-profile-remember').checked=false;}
function autoProfileSame(p){const c=selectedAutoProfile();return usableAutoProfile(c)&&p.name===c.name&&p.revision===c.revision;}
function updateAutoProfileControls(){
  const p=selectedAutoProfile(),ready=app.page==='saved'&&!document.hidden&&!app.busy,chosen=usableAutoProfile(p),eligible=walkTransferEligible();
  $('auto-profile-refresh').disabled=!ready;$('auto-profile-select').disabled=app.busy||!autoSaved.profiles.length;
  $('auto-profile-depart').disabled=!ready||!chosen;$('auto-profile-remember').disabled=!ready||!chosen;
  $('auto-profile-check').disabled=!ready||!chosen||!available('bus')||!validDeparture('auto-profile-depart');$('auto-profile-live').disabled=$('auto-profile-check').disabled;
  const comparison=chosen&&typeof p.arrive_by==='string'&&/^\d{2}:\d{2}$/.test(p.arrive_by);
  $('auto-profile-advisor-panel').hidden=!comparison;
  $('auto-profile-advisor').disabled=!ready||!comparison||!available('bus')||app.state?.walking_available!==true||!validDeparture('auto-profile-depart');
  $('auto-profile-history').disabled=!ready||!chosen;$('auto-profile-forget').disabled=!ready||!chosen;
  $('auto-save-caption').textContent=eligible?txt(app.origin?.name,'Origin stop')+' → '+txt(app.destination?.name,'Destination stop'):'Choose exact From and To bus stops in Explore with the local walking index available.';
  for(const id of ['auto-save-name','auto-save-depart','auto-save-deadline','auto-save-button'])$(id).disabled=!ready||!eligible;
  updateAutoWatchControls();
}
// Read-only, explicitly started foreground automatic commute watch. No
// persistent timers, model, memory or citywide tracking.
function autoWatchScope(){const p=selectedAutoProfile();return usableAutoProfile(p)&&validDeparture('auto-profile-depart')?{name:p.name,revision:p.revision,depart_at:$('auto-profile-depart').value+'+05:30'}:null;}
function autoWatchVisible(){return app.page==='saved'&&!document.hidden&&$('auto-profile-panel').open&&$('auto-watch-panel').open;}
function autoWatchForeground(generation){const now=autoWatchScope(),old=autoWatch.scope;return generation===autoWatch.generation&&autoWatch.active&&autoWatchVisible()&&now&&old&&now.name===old.name&&now.revision===old.revision&&now.depart_at===old.depart_at;}
function updateSavedStressControl(){const p=selectedAutoProfile(),chosen=usableAutoProfile(p);$('auto-profile-stress-panel').hidden=!chosen;$('auto-profile-stress').disabled=!chosen||app.page!=='saved'||document.hidden||app.busy||!available('bus')||!validDeparture('auto-profile-depart')||$('auto-profile-remember').checked||autoWatch.active||autoWatch.pending>0||watch.active||watch.pending>0;}
function updateAutoWatchControls(){updateSavedStressControl();
  const p=selectedAutoProfile(),chosen=usableAutoProfile(p);$('auto-watch-panel').hidden=!chosen;
  $('auto-watch-start').disabled=!chosen||!available('bus')||!validDeparture('auto-profile-depart')||!autoWatchVisible()||app.busy||autoWatch.active||autoWatch.pending>0;
  $('auto-watch-stop').disabled=!autoWatch.active;
  $('auto-watch-indicator').textContent=autoWatch.active?(autoWatch.id?'Watching':'Starting'):'Off';
  const intent=autoWatch.returnFocus;
  if(intent){
    if(!ownsFocus(intent.ticket)||!autoWatchVisible()||intent.generation!==autoWatch.generation||JSON.stringify(autoWatchScope())!==intent.scope)autoWatch.returnFocus=null;
    else if(!$('auto-watch-start').disabled){autoWatch.returnFocus=null;$('auto-watch-start').focus?.();}
  }
}
function autoWatchStatus(message){$('auto-watch-status').textContent=message;}
function clearAutoWatchCurrent(){if(autoWatch.currentExpiry!==null)clearTimeout(autoWatch.currentExpiry);autoWatch.currentExpiry=null;clear('auto-watch-current');}
function clearAutoWatchTimers(){for(const key of ['timer','expiry'])if(autoWatch[key]!==null){clearTimeout(autoWatch[key]);autoWatch[key]=null;}clearAutoWatchCurrent();}
function validAutoWatchToken(value){return typeof value==='string'&&/^[A-Za-z0-9_-]{16,80}$/.test(value);}
async function requestAutoWatchStop(id){if(!validAutoWatchToken(id))return;autoWatch.pending++;updateAutoWatchControls();try{await api('auto-watch-stop',{session_id:id},{keepalive:true});}catch{}finally{autoWatch.pending--;updateAutoWatchControls();}}
function stopAutoWatch(message='Watch stopped. No current evidence shown.',manual=false){
  if(!autoWatch.active)return;
  const id=autoWatch.id,scope=JSON.stringify(autoWatch.scope),ticket=manual&&document.activeElement===$('auto-watch-stop')?focusTicket():null;
  autoWatch.active=false;autoWatch.id=null;autoWatch.scope=null;autoWatch.generation++;clearAutoWatchTimers();autoWatchStatus(message);
  autoWatch.returnFocus=ticket?{ticket,scope,generation:autoWatch.generation}:null;
  if(id)void requestAutoWatchStop(id);else updateAutoWatchControls();
}
const autoWatchStates={no_supported_journey:'No supported journey found',partial_search_no_option:'Partial search, no option found',schedule_only:'Schedule only',deadline_estimated_missed:'Estimated deadline missed',live_evidence_unknown:'Live evidence unknown',route_observed:'Recent route observation only',provider_trip_evidence:'Recent provider trip evidence',alternative_recommended:'Reported disruption; alternative schedule option',confirmed_disruption_no_feasible_alternative:'Reported disruption; no feasible alternative found'};
const autoWatchDeadlines={not_requested:'No arrival deadline',unknown:'Deadline fit unknown',within_schedule_only:'Scheduled option fits deadline',after_schedule_only:'Scheduled option misses deadline'};
function showAutoWatchCurrent(data,generation,elapsed){
  clearAutoWatchCurrent();const c=data?.current;
  if(!c||!Object.hasOwn(autoWatchStates,c.state)||!Object.hasOwn(autoWatchDeadlines,c.deadline_status)||!Number.isInteger(c.checked_at)||!Number.isInteger(c.valid_until)||typeof c.recommendation_available!=='boolean'||typeof c.search_truncated!=='boolean'||!Number.isInteger(c.candidate_count)||c.candidate_count<0||c.candidate_count>3||!Number.isInteger(c.disrupted_candidates)||c.disrupted_candidates<0||c.disrupted_candidates>c.candidate_count)return;
  const seconds=Number.isInteger(c.valid_for_seconds)&&c.valid_for_seconds<=60?c.valid_for_seconds-elapsed:0;
  if(seconds<=0||c.valid_until<=c.checked_at)return;
  const out=$('auto-watch-current'),card=add(out,'article',null,'record');add(card,'strong',autoWatchStates[c.state]);
  add(card,'p',autoWatchDeadlines[c.deadline_status]+' · '+(c.recommendation_available?'Supported schedule choice':'No supported recommendation'),'small');
  add(card,'p',c.candidate_count+' sampled options · '+c.disrupted_candidates+' with reported disruption'+(c.search_truncated?' · Partial search':''),'tiny muted');
  add(card,'p','Checked '+dateTime(c.checked_at)+' · Actual service and arrival unverified. No match is not proof of absence.','tiny muted');
  autoWatch.currentExpiry=setTimeout(()=>{if(autoWatchForeground(generation)){clearAutoWatchCurrent();autoWatchStatus('Current evidence expired. Waiting for the next check. Service is unknown.');}},seconds*1000);
}
function scheduleAutoWatch(data,generation,initial=false,elapsed=0){
  if(!autoWatchForeground(generation))return;
  const rawRemaining=data?.remaining_seconds,wait=data?.next_poll_after_seconds;
  const remaining=Number.isInteger(rawRemaining)?rawRemaining-elapsed:NaN;
  if(!Number.isInteger(remaining)||remaining<=0||rawRemaining>1800||!Number.isInteger(wait)||wait<0||wait>rawRemaining){stopAutoWatch('Watch ended or could not be verified. Start again when ready.');return;}
  if(autoWatch.expiry!==null)clearTimeout(autoWatch.expiry);if(autoWatch.timer!==null)clearTimeout(autoWatch.timer);
  const delay=Math.max(initial?0:60,wait);
  autoWatch.expiry=setTimeout(()=>{if(generation===autoWatch.generation)stopAutoWatch('Watch ended at departure or its time limit. No current evidence shown.');},remaining*1000);
  if(delay>=remaining){autoWatchStatus('Watching until its time limit. No further check is scheduled.');return;}
  autoWatchStatus((data.status==='evidence_unavailable'?'Evidence unavailable; no current decision. ':data.status==='cooldown'||data.status==='checking'?'Waiting for local cooldown. ':'Watching. ')+'Next check in '+delay+'s.');
  autoWatch.timer=setTimeout(()=>void pollAutoWatch(generation),delay*1000);
}
async function pollAutoWatch(generation){
  autoWatch.timer=null;if(generation!==autoWatch.generation||!autoWatch.active)return;
  if(!autoWatchForeground(generation)){stopAutoWatch('Watch stopped because Saved is no longer visible.');return;}
  if(app.busy||autoWatch.pending){autoWatch.timer=setTimeout(()=>void pollAutoWatch(generation),1000);return;}
  const id=autoWatch.id;if(!validAutoWatchToken(id)){stopAutoWatch('Watch unavailable. Start again when ready.');return;}
  autoWatch.pending++;updateAutoWatchControls();clearAutoWatchCurrent();autoWatchStatus('Checking current evidence…');
  try{const begun=Date.now(),data=await api('auto-watch-refresh',{session_id:id});if(!autoWatchForeground(generation))return;
    const elapsed=Math.max(0,Math.ceil((Date.now()-begun)/1000));
    if(!['active','checking','cooldown','evidence_unavailable'].includes(data.status)||data.session_id!==id){stopAutoWatch(data.status==='scope_changed'?'Saved preferences or source changed. Watch stopped.':'Watch ended. Start again when ready.');return;}
    if(data.status==='active')showAutoWatchCurrent(data,generation,elapsed);scheduleAutoWatch(data,generation,false,elapsed);
  }catch{if(autoWatchForeground(generation))stopAutoWatch('Check failed. No current evidence shown. Start again when ready.');}
  finally{autoWatch.pending--;updateAutoWatchControls();}
}
async function startAutoWatch(){
  const scope=autoWatchScope();if(!scope||autoWatch.active||autoWatch.pending||app.busy||!autoWatchVisible()||!available('bus'))return;
  clearStress("auto-profile-stress-output");
  const ticket=document.activeElement===$('auto-watch-start')?focusTicket():null;
  autoWatch.returnFocus=null;autoWatch.active=true;autoWatch.scope=scope;const generation=++autoWatch.generation;autoWatch.pending++;clearAutoWatchTimers();autoWatchStatus('Starting live watch…');updateAutoWatchControls();
  if(ownsFocus(ticket))$('auto-watch-stop').focus?.();
  try{const begun=Date.now(),data=await api('auto-watch-start',{...scope,live:true});
    if(!autoWatchForeground(generation)){if(data.status==='active'&&validAutoWatchToken(data.session_id))void requestAutoWatchStop(data.session_id);return;}
    if(data.status!=='active'||!validAutoWatchToken(data.session_id)){stopAutoWatch(data.status==='watch_busy'?'Another local watch is active. Stop it or wait for it to end.':'Watch unavailable. Choose today’s future departure within two hours and try again.');return;}
    autoWatch.id=data.session_id;updateAutoWatchControls();scheduleAutoWatch(data,generation,true,Math.max(0,Math.ceil((Date.now()-begun)/1000)));
  }catch{if(autoWatchForeground(generation))stopAutoWatch('Watch could not start. Choose a valid upcoming departure and try again.');}
  finally{autoWatch.pending--;updateAutoWatchControls();}
}
function syncAutoProfile(){
  clearAutoProfileResults();const c=selectedAutoProfile(),out=clear('auto-profile-summary');
  if(c){add(out,'strong',txt(c.origin_name,'Origin stop')+' → '+txt(c.destination_name,'Destination stop'));add(out,'p','Preferred departure: '+txt(c.depart_time)+' IST'+(c.arrive_by?' · deadline '+c.arrive_by+' IST':''),'small muted');const now=datetimeInput(app.state?.now);$('auto-profile-depart').value=now?(c.depart_time?now.slice(0,10)+'T'+c.depart_time:now):'';}
  else{$('auto-profile-depart').value='';add(out,'p','Refresh profiles to choose a saved auto commute.','small muted');}
  updateAutoProfileControls();
}
function setAutoProfiles(profiles,preferred=''){
  autoSaved.profiles=list(profiles).filter(usableAutoProfile).slice(0,100);
  const el=clear('auto-profile-select'),first=add(el,'option',autoSaved.profiles.length?'Select an auto commute':'No saved auto commutes');first.value='';
  for(const p of autoSaved.profiles){const opt=add(el,'option',p.name);opt.value=p.name;}
  if(autoSaved.profiles.some(p=>p.name===preferred))el.value=preferred;else if(autoSaved.profiles.length)el.value=autoSaved.profiles[0].name;
  syncAutoProfile();
}
async function refreshAutoProfiles(preferred=''){
  clearAutoProfileResults();const generation=autoSaved.generation;
  try{const data=await api('list-auto-commutes',{});if(!autoForeground(generation))return;if(data.status!=='ok')throw new Error('Auto commute profiles unavailable.');setAutoProfiles(data.profiles,preferred);}
  catch(e){if(autoForeground(generation)){setAutoProfiles([]);add($('auto-profile-summary'),'p','Unable to refresh profiles. Try again.','notice');throw e;}}
}
function autoMemoryState(state){const names={invalid_static_scope:'Local source scope invalid',no_supported_journey:'No supported journey',partial_search_no_option:'Partial search, no option',schedule_only:'Schedule only',deadline_estimated_missed:'Estimated deadline missed',live_evidence_unknown:'Live evidence unknown',route_observed:'Route observation only',provider_trip_evidence:'Provider trip evidence',alternative_recommended:'Alternative recommended from exact disruption',confirmed_disruption_no_feasible_alternative:'Disruption report, no feasible alternative'};return Object.hasOwn(names,state)?names[state]:'Decision unknown';}
function renderAutoMemoryChange(parent,data){const m=obj(data.memory_change);if(!Object.keys(m).length)return;const box=add(parent,'div',null,'record');add(box,'strong',m.recorded===true?'Derived check remembered':'Check not recorded');if(m.note)add(box,'p',m.note,'tiny muted');if(m.comparable===true)add(box,'p',m.changed===true?'Compared with the previous compatible remembered check: '+(m.recommendation_changed?'recommendation changed.':m.evidence_changed?'evidence changed.':'decision changed.'):'Compared with previous compatible remembered check: unchanged.','small');else add(box,'p','No comparable previous check shown. Different departure, preferences or source scope may require a new baseline.','tiny muted');}
function renderSavedAutoCheck(data){const out=clear('auto-profile-output');renderAutoDecisionSummary(out,data);if(data.live_requested!==true)add(out,'p','Schedule only. Live evidence was not requested.','small muted');
  const d=obj(data.decision);list(data.journeys).slice(0,3).forEach((j,i)=>{const legs=list(j.legs),row=add(out,'article',null,'record');add(row,'h3',(legs.length===1?'Direct bus':'Walking change')+' · Option '+(i+1));if(i===d.schedule_best_index)badge(row,'Schedule choice');if(i===d.recommended_index)badge(row,data.live_requested===true?'Evidence-backed choice':'Schedule-supported option');add(row,'p',legs.map(l=>l.route_number?'Bus '+txt(l.route_number):'Bus · route number unavailable').join(' → '),'small');if(asDate(j.arrival)||Array.isArray(j.arrival_window))add(row,'p','Estimated final arrival: '+compactScheduleTime(j.arrival,j.arrival_window),'tiny muted');if(data.live_requested===true)renderAutoLegEvidence(row,data,j,i);});
  renderAutoMemoryChange(out,data);
}
async function checkSavedAuto(live=false,stress=false){if(stress&&(live||$('auto-profile-remember').checked||autoWatch.active||autoWatch.pending>0||watch.active||watch.pending>0))return;const p=selectedAutoProfile();if(!usableAutoProfile(p)||!validDeparture('auto-profile-depart')||app.page!=='saved'||document.hidden)return;const depart=$('auto-profile-depart').value+'+05:30',remember=$('auto-profile-remember').checked===true;clearAutoProfileResults();const generation=autoSaved.generation;add($('auto-profile-output'),'p',live?'Checking current community evidence…':'Checking published schedule…','small muted');
  try{const data=await api('check-auto-commute',{name:p.name,revision:p.revision,depart_at:depart,live,remember,...(stress?{stress:true}:{})});if(!autoForeground(generation)||!autoProfileSame(p)||$('auto-profile-depart').value+'+05:30'!==depart)return;if(data.profile?.revision!==p.revision||data.profile?.name!==p.name){clear('auto-profile-output');add($('auto-profile-output'),'p','Saved profile changed. Refresh profiles before checking again.','notice');return;}renderSavedAutoCheck(data);if(stress)renderStress('auto-profile-stress-output',data);}
  catch(e){if(!autoForeground(generation))return;clear('auto-profile-output');add($('auto-profile-output'),'p','No current decision. Refresh profile or check the departure time.','notice');throw e;}
}
// Saved automatic profile departure comparison: no apply action, model,
// provider or memory request. Each sample uses one fixed dated deadline.
const autoSampleLabels={
  fits_schedule:'Estimated within deadline',estimated_late:'Estimated late',
  no_supported_option:'No supported option',partial_no_option:'Partial search · no option found',
  not_checked_after_deadline:'Not checked · after deadline',not_checked_budget:'Not checked · search budget',
  unknown:'Unknown'
};
function autoDepartureScope(){
  const p=selectedAutoProfile();
  if(!usableAutoProfile(p)||typeof p.arrive_by!=='string'||!/^\d{2}:\d{2}$/.test(p.arrive_by)||!validDeparture('auto-profile-depart'))return null;
  const depart=$('auto-profile-depart').value+'+05:30',start=asDate(depart),base=asDate(depart.slice(0,10)+'T'+p.arrive_by+':00+05:30');
  if(!start||!base)return null;
  // The existing saved check rolls over only when the saved preferred
  // arrival clock time precedes the saved preferred departure clock time.
  const due=base.getTime()+(p.arrive_by<p.depart_time?86400000:0);
  if(due<=start.getTime()||due-start.getTime()>86400000)return null;
  return {name:p.name,revision:p.revision,depart_at:depart,deadline:due};
}
function autoDepartureCurrent(scope,generation){
  const current=autoDepartureScope();
  return autoForeground(generation)&&current&&JSON.stringify(scope)===JSON.stringify(current);
}
function validAutoSamples(data,scope){
  if(data.status!=='ok'||data.live_requested!==false||data.revision!==scope.revision||
     asDate(data.depart_at)?.getTime()!==asDate(scope.depart_at)?.getTime()||
     asDate(data.arrive_by)?.getTime()!==scope.deadline||typeof data.coverage_partial!=='boolean'||
     !Array.isArray(data.slots)||data.slots.length!==3)return null;
  const start=asDate(scope.depart_at).getTime(),fits=[];
  for(let i=0;i<3;i++){
    const row=data.slots[i],sample=start+i*15*60000;
    if(!row||row.offset_minutes!==i*15||asDate(row.depart_at)?.getTime()!==sample||
       !Object.hasOwn(autoSampleLabels,row.status)||typeof row.search_partial!=='boolean'||
       ((row.status==='not_checked_after_deadline')!==(sample>=scope.deadline)))return null;
    if(row.status==='fits_schedule'||row.status==='estimated_late'){
      const arrival=asDate(row.arrival_latest)?.getTime(),margin=row.buffer_seconds;
      if(!Number.isFinite(arrival)||arrival<sample||!Number.isInteger(margin)||
         margin!==Math.trunc((scope.deadline-arrival)/1000)||(row.status==='fits_schedule')!==(margin>=0))return null;
      if(row.status==='fits_schedule')fits.push(i);
    }
  }
  const latest=fits.length?fits[fits.length-1]:null;
  if(data.latest_sampled_fit_index!==latest||data.coverage_partial!==data.slots.some(row=>row.search_partial===true))return null;
  return {rows:data.slots,latest};
}
function renderAutoDepartureComparison(data,scope){
  const out=clear('auto-profile-advisor-output'),result=validAutoSamples(data,scope);
  if(!result){
    add(out,'p',data.status==='scope_changed'?'Saved profile or source scope changed. Refresh before comparing again.':'Comparison unavailable. No sampled fit can be established.','notice');return;
  }
  add(out,'h3','Three sampled departures','auto-sample-title');
  add(out,'p','Fixed arrival deadline: '+timeLocal(data.arrive_by),'small');
  add(out,'p','Schedule estimates only. Allow a nonzero buffer; these samples are not a safe or latest possible departure.','tiny muted');
  if(data.coverage_partial===true)badge(out,'Partial comparison','warning');
  const rows=add(out,'ol',null,'advisor-slots auto-sample-slots');
  result.rows.forEach((slot,i)=>{
    const row=add(rows,'li',null,'record advisor-slot'),head=add(row,'div',null,'auto-sample-head');
    add(head,'strong',timeLocal(slot.depart_at));
    add(head,'span',autoSampleLabels[slot.status],'tiny muted');
    if(i===result.latest)badge(row,'Latest sampled schedule fit');
    if(slot.search_partial===true)badge(row,'Partial search','warning');
    if(['fits_schedule','estimated_late'].includes(slot.status)){
      const arrival=asDate(slot.arrival_latest);
      add(row,'p','Estimated latest arrival: '+(arrival.getUTCSeconds()?dateTime(slot.arrival_latest):timeLocal(slot.arrival_latest)),'small');
      const sec=Math.abs(slot.buffer_seconds),mins=Math.floor(sec/60);
      const duration=(mins>=60?Math.floor(mins/60)+' h ':'')+(mins%60)+' min'+(sec%60?' '+sec%60+' s':'');
      const margin=slot.buffer_seconds===0?'0 min margin · no buffer':slot.buffer_seconds>0?duration+' scheduled margin before deadline':duration+' estimated beyond deadline';
      add(row,'p',margin,slot.buffer_seconds<=0?'small auto-sample-warning':'small');
    }else{
      add(row,'p',slot.status==='no_supported_option'?'No qualifying trip in this bounded schedule search; service remains unverified.':slot.status==='partial_no_option'?'Other options may exist. No route or arrival estimate established.':slot.status==='unknown'?'No verified sample available.':slot.status==='not_checked_budget'?'Search stopped at the comparison budget.':'Sample is at or after the fixed deadline.','tiny muted');
    }
  });
  add(out,'p',result.latest===null?'No sampled schedule fit established; this does not prove there is no service.':'Latest of these three samples only. Actual service and connections remain unverified.','small muted');
  add(out,'p','Comparison only. Change the check departure manually and use Check schedule to verify again; check the arrival date when crossing midnight.','tiny muted');
}
async function compareAutoDepartureTimes(){
  if(app.page!=='saved'||document.hidden||!$('auto-profile-panel').open)return;
  const scope=autoDepartureScope();
  clearAutoProfileResults();
  const generation=autoSaved.generation,out=$('auto-profile-advisor-output');
  if(!scope){add(out,'p','Choose a departure before the fixed saved arrival deadline.','notice');return;}
  add(out,'p','Comparing three schedule samples…','small muted');
  try{
    const {deadline,...payload}=scope,data=await api('auto-departure-advisor',payload);
    if(!autoDepartureCurrent(scope,generation))return;
    renderAutoDepartureComparison(data,scope);
  }catch(error){
    if(!autoDepartureCurrent(scope,generation))return;
    clear('auto-profile-advisor-output');add(out,'p','Comparison unavailable. No sampled fit can be established.','notice');throw error;
  }
}
async function showAutoHistory(activity=false){
  const p=selectedAutoProfile();
  if(!usableAutoProfile(p))return;
  if(!activity)clearAutoProfileResults();
  const generation=autoSaved.generation;
  const id=activity?"activity-auto-history":"auto-profile-history-output";
  const target=clear(id);
  const current=()=>autoProfileSame(p)&&$(id)===target&&(activity?
    app.page==="agent"&&!document.hidden&&generation===autoSaved.generation:autoForeground(generation));
  add(target,"p","Reading local history…","small muted");
  try{
    const data=await api("auto-commute-history",{name:p.name,revision:p.revision});
    if(!current())return;
    clear(id);
    if(data.status!=="ok"||data.profile?.revision!==p.revision){
      add(target,"p","Saved profile changed; refresh profiles.","notice");return;
    }
    add(target,"p","Previously remembered derived checks. Historical only; not current service evidence.","small muted");
    const rows=list(data.history).slice(0,20);
    if(!rows.length)add(target,"p","No derived checks remembered.","empty");
    for(const row of rows){
      const s=obj(row.summary),card=add(target,"div",null,"record");
      add(card,"strong",autoMemoryState(s.state));
      kv(card,[["Checked at",asDate(row.checked_at)?dateTime(row.checked_at):null],
        ["Depart",asDate(s.depart_at)?dateTime(s.depart_at):null],
        ["Deadline",asDate(s.arrive_by)?dateTime(s.arrive_by):null],
        ["Deadline status",s.deadline_status?human(s.deadline_status):null],
        ["Candidate count",Number.isInteger(s.candidate_count)?s.candidate_count:null],
        ["Disrupted options",Number.isInteger(s.disrupted_candidates)?s.disrupted_candidates:null],
        ["Legs checked",Number.isInteger(s.checked_legs)?s.checked_legs:null],
        ["Unknown legs",Number.isInteger(s.unknown_legs)?s.unknown_legs:null]]);
      if(s.search_truncated===true)badge(card,"Partial search","warning");
    }
  }catch(e){
    if(current()){clear(id);add(target,"p","History unavailable.","notice");throw e;}
  }
}
function openAutoSaveForm(){setPage('saved');$('auto-profile-panel').open=true;$('auto-save-details').open=true;$('auto-save-depart').value=$('depart-at').value.slice(11,16);$('auto-save-deadline').value=$('arrive-by').value;updateAutoProfileControls();$('auto-save-name').focus();}
function saveAutoProfile(){const name=$('auto-save-name').value.trim(),depart=$('auto-save-depart').value,deadline=$('auto-save-deadline').value;if(!walkTransferEligible()||!name||!/^\d{2}:\d{2}$/.test(depart)){notify('Choose exact bus endpoints, a name and preferred departure.',true);return;}const prior=autoSaved.profiles.find(p=>p.name===name);if(prior&&!window.confirm('Replace this saved auto commute and its previous history?'))return;
  const payload={name,origin_id:app.origin.stop_id,destination_id:app.destination.stop_id,depart_time:depart,...(deadline?{arrive_by:deadline}:{}),...(prior?{expected_revision:prior.revision}:{})};clearAutoProfileResults();run('Saving auto commute locally…',async()=>{const generation=autoSaved.generation,data=await api('save-auto-commute',payload);if(!autoForeground(generation))return;if(data.status!=='ok'||!usableAutoProfile(data.profile))throw new Error('Auto commute could not be saved. Refresh profiles before replacing.');$('auto-save-name').value='';await refreshAutoProfiles(data.profile.name);notify('Auto commute saved locally.');});
}
function forgetAutoProfile(){const p=selectedAutoProfile();if(!usableAutoProfile(p)||!window.confirm('Forget this auto commute and its remembered checks?'))return;clearAutoProfileResults();run('Forgetting auto commute…',async()=>{const generation=autoSaved.generation,data=await api('forget-auto-commute',{name:p.name,revision:p.revision});if(!autoForeground(generation))return;if(data.status!=='ok'||data.forgotten!==true)throw new Error('Profile was not deleted. Refresh profiles.');await refreshAutoProfiles();});}
function advisorSelected(){const c=selectedSaved();return isPointProfile(c)&&c.network==='bus_only'&&typeof c.revision==='string'&&c.revision&&typeof c.arrive_by==='string'&&/^\d{2}:\d{2}$/.test(c.arrive_by)?c:null;}
function advisorScope(){const c=advisorSelected();return c&&validDeparture('advisor-depart-at')?{name:c.name,revision:c.revision,depart_at:$('advisor-depart-at').value+'+05:30'}:null;}
function advisorScopeMatches(scope,generation){const current=advisorScope();return generation===advisor.generation&&app.page==='saved'&&!document.hidden&&$('advisor-panel').open&&scope&&current&&scope.name===current.name&&scope.revision===current.revision&&scope.depart_at===current.depart_at;}
function clearAdvisor(){advisor.generation++;clear('advisor-output');}
function updateAdvisorControls(){
  const c=advisorSelected();$('advisor-panel').hidden=!c;
  $('advisor-depart-at').disabled=!c||app.busy;
  $('advisor-compare').disabled=!c||app.busy||app.page!=='saved'||document.hidden||!profileAvailable(c)||!validDeparture('advisor-depart-at');
  const use=document.getElementById('advisor-use-time');if(use)use.disabled=app.busy||!c||app.page!=='saved'||document.hidden;
}
function syncAdvisorSelection(){
  const c=advisorSelected(),key=c?JSON.stringify([c.name,c.revision]):null;
  if(key!==advisor.selection){advisor.selection=key;clearAdvisor();$('advisor-panel').open=false;const now=datetimeInput(app.state?.now);$('advisor-depart-at').value=c&&now?(c.depart_time?now.slice(0,10)+'T'+c.depart_time:now):'';}
  updateAdvisorControls();
}
function showAdvisor(data,scope,generation){
  const out=clear('advisor-output');
  if(data.status!=='ok'){add(out,'p',data.status==='scope_changed'?'Saved profile or source scope changed. No recommendation; refresh app data and reopen the latest saved trip.':'Comparison unavailable. No recommendation.','notice');return;}
  if(asDate(data.arrive_by))add(out,'p','Fixed deadline: '+dateTime(data.arrive_by),'small');
  add(out,'p','Three sampled departures only. Published estimates are not live arrivals or guaranteed connections.', 'tiny muted');
  if(data.coverage_partial===true)badge(out,'Partial search','warning');
  const labels={fits_schedule:'Schedule fits deadline',estimated_late:'Estimated late',no_supported_option:'No supported option',partial_no_option:'No option found in partial search',not_checked_after_deadline:'Not checked · after deadline',not_checked_budget:'Not checked · search budget',unknown:'Unknown'};
  const slots=list(data.slots).slice(0,3),selected=data.latest_sampled_fit_index;
  const latest=Number.isInteger(selected)&&selected>=0&&selected<slots.length&&slots[selected]?.status==='fits_schedule'?selected:null;
  const rows=add(out,'ol',null,'advisor-slots');
  slots.forEach((slot,i)=>{const row=add(rows,'li',null,'record advisor-slot'),head=add(row,'div',null,'stop-board-row');
    add(head,'strong',asDate(slot.depart_at)?timeLocal(slot.depart_at):'Departure unavailable');
    add(head,'span',Object.hasOwn(labels,slot.status)?labels[slot.status]:labels.unknown,'tiny muted');
    if(i===latest)badge(row,'Latest sampled schedule fit');
    if(slot.search_partial===true)badge(row,'Partial','warning');
    if(asDate(slot.arrival_latest))add(row,'p','Latest estimated arrival: '+timeLocal(slot.arrival_latest),'small');
    if(Number.isInteger(slot.buffer_seconds)){const abs=Math.abs(slot.buffer_seconds),margin=Math.floor(abs/60)+' min'+(abs%60?' '+abs%60+' s':'');add(row,'p',slot.buffer_seconds>=0?margin+' scheduled margin before deadline':margin+' estimated beyond deadline','tiny muted');}
    const routes=list(slot.route_numbers).filter(v=>typeof v==='string'&&v.trim());if(routes.length)add(row,'p','Routes: '+routes.join(' → ')+(slot.transfers===1?' · one bus change':''),'tiny muted');
    if(!['fits_schedule','estimated_late'].includes(slot.status)&&typeof slot.reason==='string'&&slot.reason)add(row,'p',slot.reason,'tiny muted');
    if(i===latest&&asDate(slot.depart_at)){
      add(row,'p','Latest of these samples only; not a safe departure.','small muted');
      const use=add(row,'button','Use time in planner','secondary');use.id='advisor-use-time';use.type='button';
      use.addEventListener('click',()=>{if(app.busy||!advisorScopeMatches(scope,generation))return;const depart=datetimeInput(slot.depart_at);if(!depart)return;run('Opening saved trip at sampled time…',async()=>{await openSaved();$('depart-at').value=depart;showDateNote();updateControls();});});
    }
  });
  if(latest===null)add(out,'p','No sampled schedule fit established. This does not prove there is no service.','small muted');
  if(typeof data.note==='string'&&data.note)add(out,'p',data.note,'tiny muted');
  updateAdvisorControls();
}
async function compareDepartureTimes(){
  const scope=advisorScope();if(!scope||app.page!=='saved'||document.hidden||!$('advisor-panel').open||!profileAvailable(advisorSelected()))return;
  const generation=++advisor.generation,out=clear('advisor-output');add(out,'p','Comparing three schedule samples…','small muted');
  try{const data=await api('departure-advisor',scope);if(!advisorScopeMatches(scope,generation))return;showAdvisor(data,scope,generation);}
  catch(e){if(!advisorScopeMatches(scope,generation))return;clear('advisor-output');add(out,'p','Comparison unavailable. No recommendation.','notice');throw e;}
}
function watchSelected(){const c=selectedSaved();return isPointProfile(c)&&typeof c.revision==="string"&&c.revision?c:null;}
function watchScope(){const c=watchSelected();return c&&validDeparture("watch-depart-at")?{name:c.name,revision:c.revision,depart_at:$("watch-depart-at").value+"+05:30"}:null;}
function foregroundWatch(){const now=watchScope(),old=watch.scope;return watch.active&&app.page==="saved"&&!document.hidden&&now&&old&&now.name===old.name&&now.revision===old.revision&&now.depart_at===old.depart_at;}
function updateWatchControls(){
  const c=watchSelected();$("watch-panel").hidden=!c;
  $("watch-start").disabled=!c||app.busy||watch.active||watch.pending>0||!profileAvailable(c)||!validDeparture("watch-depart-at")||document.hidden||app.page!=="saved";
  $("watch-stop").disabled=!watch.active;
  $("watch-depart-at").disabled=!c||app.busy||watch.active||watch.pending>0;
  $("watch-indicator").textContent=watch.active?(watch.id?"Watching":"Starting"):"Off";
  updateSavedStressControl();
}
function setWatchStatus(message){$("watch-status").textContent=message;}
function clearWatchTimers(){if(watch.timer!==null)clearTimeout(watch.timer);if(watch.expiry!==null)clearTimeout(watch.expiry);watch.timer=watch.expiry=null;}
async function requestWatchStop(id){if(!id)return;watch.pending++;updateWatchControls();try{await api("watch-stop",{id},{keepalive:true});}catch{}finally{watch.pending--;updateWatchControls();}}
function stopWatch(message="Watch stopped. Previous observations are historical."){
  if(!watch.active)return;const id=watch.id;watch.active=false;watch.id=null;watch.scope=null;watch.generation++;clearWatchTimers();clear("watch-current");setWatchStatus(message);updateWatchControls();if(id)void requestWatchStop(id);
}
function syncWatchSelection(){
  const c=watchSelected(),key=c?JSON.stringify([c.name,c.revision]):null;
  if(key!==watch.selection){stopWatch("Watch stopped because the saved selection changed.");watch.selection=key;clear("watch-current");clear("watch-timeline");$("watch-history").hidden=true;
    const now=asDate(app.state?.now);let value="";if(now){const later=new Date(now.getTime()+15*60000),date=datetimeInput(now),usual=asDate(date.slice(0,10)+"T"+(c?.depart_time||"")+"+05:30");value=datetimeInput(usual&&usual>now&&usual-now<=2*3600000?usual:later);}
    $("watch-depart-at").value=value;setWatchStatus("Watch is off. Start to request live evidence.");}
  updateWatchControls();
}
function showWatchTimeline(events){
  const rows=list(events).slice(-12).filter(e=>typeof e?.title==="string"),target=clear("watch-timeline");$("watch-history").hidden=!rows.length;
  for(const e of rows){const li=add(target,"li");li.dataset.severity=e.severity==="warn"?"warn":"info";add(li,"strong",txt(e.title,"Decision update"));if(e.checked_at)add(li,"p",dateTime(e.checked_at),"tiny muted");if(e.detail)add(li,"p",e.detail,"small");if(e.previous_decision&&e.current_decision)add(li,"p",human(e.previous_decision)+" → "+human(e.current_decision),"tiny muted");const entries=Object.entries(obj(e.source_timestamps));if(entries.length){const detail=add(li,"details",null,"source-detail");add(detail,"summary","Source timestamps at this check");kv(detail,entries.map(([k,v])=>[human(k),dateTime(v)]));}}
}
function showWatchCurrent(result){
  const root=clear("watch-current"),d=obj(result?.decision),journeys=list(result?.journeys),i=decisionIndices(result).recommended,card=add(root,"article",null,"record");add(card,"h3",txt(d.title,"Current evidence unavailable"));add(card,"p",txt(d.reason,"No verified current decision; check the operator."),"small");
  if(i!==null&&journeys[i]){const j=journeys[i];badge(card,"RECOMMENDED · OPTION "+(i+1));add(card,"p",multiSteps(j).map(s=>s.wait?"Change bus":s.walk?"Walk":transitModeLabel(s.leg)).join(" → "),"small");add(card,"p","Estimated arrival: "+scheduleTime(j.arrival,j.arrival_window)+" · not a guarantee","tiny muted");}else badge(card,"NO SUPPORTED RECOMMENDATION","warning");
  if(d.next_step)add(card,"p",d.next_step,"small");const stamps={};
  for(const a of list(d.candidate_assessments))for(const l of list(a.leg_evidence))for(const [k,v] of Object.entries(obj(l.source_timestamps))){if(asDate(v)){if(!stamps[k])stamps[k]=new Set();stamps[k].add(dateTime(v));}}
  const sources=add(card,"details",null,"source-detail");add(sources,"summary","Evidence timestamps at check");kv(sources,[["Checked at",result?.checked_at_epoch?dateTime(result.checked_at_epoch):null],...Object.entries(stamps).map(([k,v])=>[human(k),Array.from(v).join(" · ")])]);if(!Object.keys(stamps).length)add(sources,"p","No verified source timestamp was returned for this check. Service remains unverified.","tiny muted");add(card,"p","Point-in-time snapshot. Missing or stale observations do not imply cancellation or recovery.","tiny muted");
}
function watchEnded(data){return data?.status==="watch_ended"||data?.status==="watch_busy";}
function setWatchExpiry(session,generation){if(watch.expiry!==null)clearTimeout(watch.expiry);const seconds=session?.remaining_seconds;if(Number.isFinite(seconds)&&seconds>=0)watch.expiry=setTimeout(()=>{if(generation===watch.generation&&watch.active)stopWatch("Watch ended at its time limit. Start another upcoming trip to check again.");},Math.max(0,seconds*1000));}
function scheduleWatch(session,generation,initial=false){
  if(!foregroundWatch()||generation!==watch.generation)return;if(watch.timer!==null)clearTimeout(watch.timer);
  const seconds=Number.isFinite(session?.next_poll_after_seconds)?Math.max(initial?0:1,session.next_poll_after_seconds):60,expiry=session?.expires_at?" Ends "+timeLocal(session.expires_at)+".":"";
  setWatchStatus("Watching — next check in "+Math.ceil(seconds)+"s."+expiry);setWatchExpiry(session,generation);watch.timer=setTimeout(()=>void pollWatch(generation),seconds*1000);
}
async function pollWatch(generation){
  watch.timer=null;if(generation!==watch.generation||!watch.active)return;if(!foregroundWatch()){stopWatch("Watch stopped while Saved was not visible.");return;}
  if(app.busy||watch.pending){watch.timer=setTimeout(()=>void pollWatch(generation),1000);return;}if(!watch.id){stopWatch("Watch ended. Start again to request fresh evidence.");return;}
  const id=watch.id;watch.pending++;updateWatchControls();clear("watch-current");setWatchStatus("Checking fresh evidence… Earlier results are historical.");
  try{const data=await api("watch-refresh",{id});if(generation!==watch.generation||!foregroundWatch())return;
    if(watchEnded(data)){stopWatch("Watch ended. "+txt(data.reason,"Start again to check an upcoming saved trip."));return;}
    if(!["ok","watch_wait","watch_retry"].includes(data.status)||data.watch?.id!==id){stopWatch("Watch could not be verified. Start again to check.");return;}
    if(data.status==="ok"&&data.result)showWatchCurrent(data.result);showWatchTimeline(data.watch.events);scheduleWatch(data.watch,generation);
    if(data.change?.meaningful&&data.change.title)setWatchStatus(data.change.title+". "+$("watch-status").textContent);
    if(data.status==="watch_retry")setWatchStatus("Check unavailable; no current decision. Retrying in "+Math.max(1,data.watch.next_poll_after_seconds||60)+"s.");
  }catch(e){if(generation===watch.generation&&watch.active)stopWatch("Watch check failed. No current decision shown; start again when ready.");}finally{watch.pending--;updateWatchControls();}
}
async function startWatch(){
  const scope=watchScope();if(!scope||watch.active||watch.pending||app.busy||app.page!=="saved"||document.hidden||!profileAvailable(watchSelected()))return;
  watch.active=true;watch.scope=scope;watch.generation++;const generation=watch.generation;watch.pending++;clear("watch-current");clear("watch-timeline");$("watch-history").hidden=true;setWatchStatus("Starting watch…");updateWatchControls();
  try{const data=await api("watch-start",scope);if(generation!==watch.generation||!foregroundWatch()){if(data?.status==="ok"&&data.watch?.id)void requestWatchStop(data.watch.id);return;}
    if(watchEnded(data)){stopWatch(data.status==="watch_busy"?"Another watch is active. Stop it in its tab or wait until it ends.":"Watch ended. "+txt(data.reason,"Choose an upcoming departure."));return;}
    if(data.status!=="ok"||typeof data.watch?.id!=="string"){stopWatch("Watch unavailable. Choose a valid upcoming departure and try again.");return;}
    watch.id=data.watch.id;updateWatchControls();scheduleWatch(data.watch,generation,true);
  }catch(e){if(generation===watch.generation&&watch.active)stopWatch("Watch could not start. "+txt(e?.message,"Try an upcoming departure."));}finally{watch.pending--;updateWatchControls();}
}
function compactSheetLayout(){return Number.isFinite(window.innerWidth)&&window.innerWidth<=840;}
function liveSheetExpanded(){return !$("live-info").hidden&&!$("live-info-content").hidden;}
function syncJourneySheetVisibility(){
  const sheet=$("journey-sheet"),liveOwnsSheet=compactSheetLayout()&&liveSheetExpanded();
  const hidden=!app.lastCheck||boardWalkActive||!!app.pickSide||!$("search-body").hidden||liveOwnsSheet;
  if(hidden&&!sheet.hidden&&sheet.contains?.(document.activeElement)){
    (liveOwnsSheet?$("live-info-toggle"):$("toggle-search")).focus?.({preventScroll:true});
  }
  // Keep the journey's expansion state intact while a mobile live panel is
  // inspected. Hiding removes controls from focus and the accessibility tree.
  sheet.hidden=hidden;
}
function syncMapKeyboard(){
  const phonePlanner=Number.isFinite(window.innerWidth)&&window.innerWidth<=540&&!$('search-body').hidden;
  const map=$('map'),actions=document.querySelector('.map-actions');
  if(phonePlanner&&(document.activeElement===map||actions?.contains?.(document.activeElement)))$('toggle-search').focus?.({preventScroll:true});
  map.setAttribute('tabindex',phonePlanner?'-1':'0');
}
function setSearchCollapsed(collapsed){
  if(collapsed&&($("search-body").contains?.(document.activeElement)||$("search-footer").contains?.(document.activeElement)))$("toggle-search").focus?.({preventScroll:true});
  if(!collapsed&&compactSheetLayout()&&liveSheetExpanded())expandLiveInfo(false);
  $("search-panel").dataset.collapsed=String(collapsed);$("search-body").hidden=collapsed;$("search-footer").hidden=collapsed;
  $("toggle-search").setAttribute("aria-expanded",String(!collapsed));
  $("toggle-search").setAttribute("aria-label",(collapsed?"Expand":"Collapse")+" route search");
  syncMapKeyboard();syncJourneySheetVisibility();
}
// Selected automatic commute assistant: no background provider/model or writes.
function selectedCommuteAgentProfile(){return autoAgent.profiles.find(p=>p.name===$('auto-agent-profile').value)||null;}
function agentForeground(generation){return $('chat-dialog').open&&!document.hidden&&generation===autoAgent.generation;}
function clearCommuteAgentResult(message='Choose a focus and check the selected commute.',resetOptions=false){
  autoAgent.generation++;
  if(resetOptions){$('auto-agent-live').checked=false;$('auto-agent-model').checked=false;}
  placeholder('auto-agent-output',message);$('auto-agent-output').classList.add('assistant-output');
  updateCommuteAgentControls();
}
function updateCommuteAgentControls(){
  const p=selectedCommuteAgentProfile(),foreground=$('chat-dialog').open&&!document.hidden,focus=$('auto-agent-focus').value;
  const ready=foreground&&!app.busy,selected=usableAutoProfile(p),history=focus==='history';
  $('assistant-request').hidden=!selected;
  $('auto-agent-refresh').disabled=!ready||!!autoAgent.refreshing||!!autoAgent.checking;
  $('auto-agent-profile').disabled=!ready||!!autoAgent.refreshing||!autoAgent.profiles.length;
  $('auto-agent-open-saved').disabled=!ready;
  $('auto-agent-focus').disabled=!ready||!selected||!!autoAgent.refreshing;
  $('auto-agent-date-fields').hidden=history;$('auto-agent-depart').disabled=!ready||!selected||history||!!autoAgent.refreshing;
  const departValue=$('auto-agent-depart').value,readout=$('auto-agent-depart-readable');
  const departText=!selected||history?'':validDeparture('auto-agent-depart')&&Number.isFinite(Date.parse(departValue+'+05:30'))?
    'Selected departure: '+departValue.replace('T',' ')+' IST':'Choose a valid departure date and time (IST).';
  if(readout.textContent!==departText)readout.textContent=departText;
  readout.hidden=!departText;
  $('auto-agent-live-fields').hidden=history;$('auto-agent-live').disabled=!ready||!selected||history||!!autoAgent.refreshing;
  if(history)$('auto-agent-live').checked=false;
  const configured=app.state?.model_configured===true;
  $('auto-agent-model').disabled=!ready||!selected||!!autoAgent.refreshing||!configured;
  if(!configured)$('auto-agent-model').checked=false;
  $('auto-agent-model-indicator').textContent=configured?'Local answer works without Gemini.':'Gemini not configured · Local answer works.';
  $('auto-agent-focus-note').textContent=history?'Read remembered checks only. No live check.':focus==='changes'?'Compare current evidence with remembered checks.':'Current check only; no history.';
  const button=$('auto-agent-run');
  button.disabled=!ready||!selected||!!autoAgent.refreshing||!!autoAgent.checking||(!history&&(!available('bus')||!validDeparture('auto-agent-depart')));
  button.textContent=autoAgent.checking?'Checking…':history?'Read history':focus==='changes'?'Compare checks':'Check commute';
  $('auto-agent-output').setAttribute('aria-busy',String(!!autoAgent.checking));
}
function syncCommuteAgentProfile(){
  const p=selectedCommuteAgentProfile(),summary=clear('auto-agent-profile-summary'),now=datetimeInput(app.state?.now);
  if(p){
    add(summary,'strong',txt(p.origin_name,'Origin stop')+' → '+txt(p.destination_name,'Destination stop'));
    add(summary,'p','Usually '+txt(p.depart_time)+' IST'+(p.arrive_by?' · deadline '+p.arrive_by+' IST':''),'tiny muted');
    $('auto-agent-depart').value=now&&p.depart_time?now.slice(0,10)+'T'+p.depart_time:'';
  }else{
    $('auto-agent-depart').value='';
    add(summary,'p',autoAgent.profiles.length?'Choose a saved auto commute.':'Save an automatic bus commute in Saved to begin.','tiny muted');
  }
  $('auto-agent-open-saved').hidden=autoAgent.profiles.length>0;
  clearCommuteAgentResult(p?'Choose a focus and check the selected commute.':'Nothing is remembered automatically.',true);
}
function setCommuteAgentProfiles(values){
  autoAgent.profiles=list(values).filter(p=>usableAutoProfile(p)&&/^[0-9a-f]{32}$/.test(p.revision)).slice(0,50);
  const el=clear('auto-agent-profile'),first=add(el,'option',autoAgent.profiles.length?'Choose a saved auto commute':'No saved auto commutes');first.value='';
  for(const p of autoAgent.profiles){const option=add(el,'option',p.name);option.value=p.name;}
  // A loaded list is not permission to choose a profile.
  el.value='';syncCommuteAgentProfile();
}
async function refreshCommuteAgentProfiles(){
  if(!$('chat-dialog').open||document.hidden)return;
  if(autoAgent.refreshing){autoAgent.reload=true;return;}
  clearCommuteAgentResult('Reading saved profiles…',true);const generation=autoAgent.generation,request={};
  autoAgent.refreshing=request;updateCommuteAgentControls();
  try{
    const data=await api('list-auto-commutes',{});
    if(!agentForeground(generation))return;
    if(data.status!=='ok')throw new Error('Unavailable profiles');
    setCommuteAgentProfiles(data.profiles);
  }catch(e){
    if(agentForeground(generation)){setCommuteAgentProfiles([]);placeholder('auto-agent-output','Profiles unavailable. Refresh and try again.');$('auto-agent-output').classList.add('assistant-output');}
  }finally{
    if(autoAgent.refreshing===request)autoAgent.refreshing=null;updateCommuteAgentControls();
    if(autoAgent.reload){autoAgent.reload=false;if($('chat-dialog').open&&!document.hidden)refreshCommuteAgentProfiles();}
  }
}
function agentScopeKey(){const p=selectedCommuteAgentProfile();if(!p)return null;return JSON.stringify([p.name,p.revision,$('auto-agent-focus').value,$('auto-agent-depart').value,$('auto-agent-live').checked,$('auto-agent-model').checked]);}
function agentStateTitle(state){const names={no_supported_journey:'No supported option found',partial_search_no_option:'No option found in partial search',schedule_only:'Sampled schedule option',deadline_estimated_missed:'Sampled schedule misses deadline',live_evidence_unknown:'Live availability unverified',route_observed:'Route observation only',provider_trip_evidence:'Provider trip evidence reported',alternative_recommended:'Consider an alternative',confirmed_disruption_no_feasible_alternative:'Disruption reported; no qualifying alternative'};return Object.hasOwn(names,state)?names[state]:'Decision unavailable';}
function agentModelLabel(status){const names={not_requested:'Local answer',completed:'Gemini selected evidence',quota_fallback:'Gemini quota reached · Local answer',unavailable_fallback:'Gemini unavailable · Local answer',invalid_fallback:'Gemini response rejected · Local answer',incomplete_fallback:'Gemini incomplete · Local answer'};return Object.hasOwn(names,status)?names[status]:'Local answer';}
function renderCommuteAgent(data){
  const target=output('auto-agent-output');target.classList.add('assistant-output');
  const card=add(target,'article',null,'assistant-result'),head=add(card,'div',null,'assistant-result-head');
  badge(head,agentModelLabel(data.model_status));badge(head,'Read only');
  if(!['ok','partial'].includes(data.status)){
    add(card,'h3','No current answer');add(card,'p',data.status==='scope_changed'?'Saved commute changed. Refresh profiles before trying again.':'Could not verify this check. Review the selected profile and departure.');return;
  }
  const evidence=list(data.evidence),read=id=>obj(evidence.find(r=>r.id===id)?.data),d=read('D1'),h=read('H1');
  if(d.status==='ok'){
    add(card,'h3',agentStateTitle(d.state));
    if(d.live_expired_schedule_fallback===true)add(card,'p','Live evidence expired; showing schedule only.','notice');
    else if(d.live_checked===true)add(card,'p','Recent community reports were checked. Actual service remains unverified.','small muted');
    else add(card,'p','Schedule only · no live check','small muted');
    const option=list(d.options).find(r=>r.option===d.recommended_option);
    if(option&&asDate(option.scheduled_arrival)){
      const a=add(card,'div',null,'assistant-arrival');
      const routes=list(option.route_numbers).filter(r=>typeof r==='string'&&r.trim());
      if(routes.length)add(a,'strong',routes.map(route_number=>transitModeLabel({route_number})).join(' → '));
      if(asDate(option.scheduled_departure))add(a,'span','Scheduled boarding · '+timeLocal(option.scheduled_departure),'small');
      add(a,'span','Estimated final arrival · Option '+option.option,'tiny muted');add(a,'strong',timeLocal(option.scheduled_arrival));
      add(a,'span',Number.isInteger(option.transfers)?(option.transfers===0?'Direct bus':option.transfers+' transfer'):'Transfer details unavailable','small muted');
      if(Number.isSafeInteger(option.deadline_margin_seconds))add(a,'span',marginText(option.deadline_margin_seconds),'deadline-margin');
      else if(d.deadline_status==='within_schedule_only')add(a,'span','Fits the estimated deadline','small');
    }
    if(d.state==='alternative_recommended')add(card,'p','The earliest scheduled option had an exact provider disruption report. Alternative service is unverified.','small');
    if(d.state==='confirmed_disruption_no_feasible_alternative')add(card,'p','No sampled schedule-fitting option avoided the reported disruption.','small');
    if(Number.isInteger(d.candidate_count))add(card,'p',d.candidate_count+' sampled option'+(d.candidate_count===1?'':'s')+(d.search_truncated===true?' · partial search':''),'tiny muted');
    add(card,'p','Published schedules and provider reports do not guarantee boarding, connections or arrival. Use Saved to see the journey options.','assistant-disclaimer');
  }else if(d.status==='unavailable'){
    add(card,'h3','Current decision unavailable');add(card,'p','No current recommendation can be made.','notice');
  }
  if(Object.keys(h).length){
    const box=add(card,'div',null,Object.keys(d).length?'assistant-history':'');
    add(box,Object.keys(d).length?'strong':'h3','Remembered checks');
    if(h.status!=='ok')add(box,'p','History unavailable.','notice');
    else{
      add(box,'p',Number.isInteger(h.valid_count)?h.valid_count+' valid remembered check'+(h.valid_count===1?'':'s')+'.':'No valid remembered checks.');
      const latest=list(h.records)[0];if(latest&&asDate(latest.checked_at))add(box,'p','Latest: '+dateTime(latest.checked_at)+' · '+agentStateTitle(latest.state),'small muted');
      if(typeof h.comparison?.note==='string')add(box,'p',h.comparison.note,'small');
    }
    add(box,'p','Historical checks do not establish current service.','assistant-disclaimer');
  }
  const details=add(card,'details',null,'assistant-details');add(details,'summary','Evidence & retrieval trace');
  if(typeof data.answer==='string')add(details,'p',data.answer,'answer');
  const traces=list(data.trace).slice(0,12),toolNames={get_preferences:'Read saved scope',get_current:'Check current options',get_history:'Read remembered checks',finish:'Complete',invalid:'Reject invalid request',fallback:'Use local retrieval',model_unavailable:'Gemini unavailable',expire_live:'Discard expired live evidence'};
  const traceStates={ok:'Done',completed:'Done',unavailable:'Unavailable',rejected:'Rejected',cached:'Reused',skipped:'Skipped',error:'Unavailable',fallback:'Local fallback',schedule_fallback:'Schedule fallback'};
  if(traces.length){const ul=add(details,'ol',null,'assistant-trace');for(const t of traces){
    const tool=Object.hasOwn(toolNames,t.name)?toolNames[t.name]:'Bounded retrieval step';
    const state=Object.hasOwn(traceStates,t.status)?traceStates[t.status]:'Not verified';
    const ids=list(t.evidence_ids).filter(x=>['P1','D1','H1'].includes(x));
    add(ul,'li',(t.actor==='model'?'Gemini':'Local controller')+' · '+tool+' · '+state+(ids.length?' ['+ids.join(', ')+']':''));
  }}
}
async function checkCommuteAgent(){
  const p=selectedCommuteAgentProfile(),focus=$('auto-agent-focus').value,history=focus==='history';
  if(!$('chat-dialog').open||document.hidden||app.busy||autoAgent.checking||autoAgent.refreshing||!usableAutoProfile(p)||(!history&&!validDeparture('auto-agent-depart')))return;
  const payload={name:p.name,revision:p.revision,focus,live:!history&&$('auto-agent-live').checked,use_model:app.state?.model_configured===true&&$('auto-agent-model').checked,...(!history?{depart_at:$('auto-agent-depart').value+'+05:30'}:{})};
  const scope=agentScopeKey();clearCommuteAgentResult('Retrieving selected commute evidence…');
  const generation=autoAgent.generation,request={},ticket=focusTicket();let completed=false;autoAgent.checking=request;updateCommuteAgentControls();
  try{
    const data=await api('auto-commute-agent',payload);
    if(!agentForeground(generation)||agentScopeKey()!==scope)return;
    renderCommuteAgent(data);
    completed=true;
  }catch(e){
    if(agentForeground(generation)&&agentScopeKey()===scope){placeholder('auto-agent-output','No current answer. Refresh the saved profile or review the departure.');$('auto-agent-output').classList.add('assistant-output');completed=true;}
  }finally{
    if(autoAgent.checking===request)autoAgent.checking=null;updateCommuteAgentControls();
    if(completed&&agentForeground(generation)&&agentScopeKey()===scope&&ownsFocus(ticket))$('auto-agent-output').focus?.();
  }
}
function setSheetExpanded(expanded){
  if(expanded&&compactSheetLayout()&&liveSheetExpanded())expandLiveInfo(false);
  if(!expanded&&$("sheet-detail").contains?.(document.activeElement))$("view-evidence").focus?.({preventScroll:true});
  $("journey-sheet").dataset.expanded=String(expanded);$("sheet-detail").hidden=!expanded;
  $("expand-sheet").setAttribute("aria-expanded",String(expanded));$("expand-sheet").setAttribute("aria-label",(expanded?"Collapse":"Expand")+" journey details");
  $("view-evidence").setAttribute("aria-expanded",String(expanded));$("view-evidence").textContent=expanded?"Hide details":!$("point-stress-output").hidden&&isAutoPoint()?"View delay comparison":"View details";
  if(expanded)setSearchCollapsed(true);
  syncJourneySheetVisibility();
  // A wide, expanded evidence card can cover the start of a horizontal route.
  if(expanded&&!compactSheetLayout()&&app.displayedJourney&&recommending())MAP?.reset?.();
}
function collapseForMap(){
  setSearchCollapsed(true);setSheetExpanded(false);
}
function setPage(page){
  if(!["live","saved","agent"].includes(page))return;
  if(app.page!==page){pointStressGeneration++;cancelSearch();}
  if(app.page!==page&&app.page==="live"&&isAutoPoint())clearSearch();
  if(page!=="live"&&app.pickSide)cancelPick();
  app.page=page;
  for(const key of ["live","saved","agent"]){$(key+"-panel").hidden=key!==page;$(key+"-tab").setAttribute("aria-pressed",String(key===page));}
  if(page!=="live"){clearWalkTransferResults();clearBoardLive();clearBoardWalkScope();MAP?.setAccessPreview?.(null);if(app.live)stopLive("Paused while outside Explore.");}
  if(page!=="saved"){clearAutoProfileResults();clearAdvisor();if(watch.active)stopWatch("Watch stopped on leaving Saved. Start again to check.");}
  updateAdvisorControls();updateAutoProfileControls();
  updateWatchControls();
  const heading=page==='saved'?'saved-title':page==='agent'?'agent-title':'search-title';
  const skip=$('skip-main');if(skip){skip.setAttribute('href','#'+heading);skip.textContent=page==='saved'?'Skip to saved trips':page==='agent'?'Skip to journey updates':'Skip to journey search';}
  if(page==="live"){MAP?.resize?.();syncMapKeyboard();if($('search-body').hidden)$('toggle-search').focus?.({preventScroll:true});else $('search-title').focus?.({preventScroll:true});}
  if(page==="saved"){$("save-arrive-by").value=$("arrive-by").value;showSaveSelection();$("saved-title").focus();}
  else if(page==="agent"){$("agent-title").focus();showActivity();}
}
function showActivity(){
  const c=selectedSaved(),summary=clear("activity-summary"),history=clear("activity-history");
  $("activity-watch").textContent=watch.active||autoWatch.active?
    "Checking the selected trip in Saved.":"Off. Watches run only while Saved is visible and stop when you leave it.";
  const auto=selectedAutoProfile();
  if(usableAutoProfile(auto)){
    add(summary,"h3",auto.name);
    add(summary,"p",txt(auto.origin_name,auto.origin_id)+" → "+txt(auto.destination_name,auto.destination_id));
    badge(summary,"Automatic bus commute");
    const read=add(summary,"button","Read bus commute history","secondary");
    read.type="button";
    read.addEventListener("click",()=>run("Reading local history…",()=>showAutoHistory(true)));
    const previous=add(summary,"div");previous.id="activity-auto-history";
    previous.setAttribute("aria-live","polite");
    if(!c)return;
  }
  if(!c){
    add(summary,"p","No trip selected. Save an exact-stop or point journey, or choose one in Saved.","muted");
    return;
  }
  add(summary,"h3",c.name);
  const point=isPointProfile(c);
  add(summary,"p",point?c.origin.name+" → "+c.destination.name:
    txt(c.origin_name,c.origin_id)+" → "+txt(c.destination_name,c.destination_id));
  badge(summary,point?profileNetworkLabel(c):human(c.mode));
  kv(summary,[["Usual departure",c.depart_time?c.depart_time+" IST":null],
    ["Arrival deadline",c.arrive_by?c.arrive_by+" IST":null]]);
  if(point){
    const button=add(summary,"button","Read remembered checks","secondary");
    button.type="button";
    button.addEventListener("click",()=>run("Reading local history…",async()=>{
      const data=await api("point-history",{name:c.name,limit:10});
      if(app.page==="agent"&&selectedSaved()===c)showPointHistory(clear("activity-history"),data.history,true);
    }));
  }else if(app.lastRequest?.endpoint==="check"&&app.lastRequest.payload.name===c.name&&app.lastCheck?.decision){
    add(history,"h3","Last check this session");
    add(history,"p",compactDecision(app.lastCheck.decision));
    add(history,"p","Past evidence, not a current arrival prediction.","muted");
  }else add(history,"p","No check for this trip on the map. Open it in Saved to compare schedules.","muted");
}
$("activity-saved").addEventListener("click",()=>setPage("saved"));
$("chat-open").addEventListener("click",()=>{
  const dialog=$("chat-dialog");
  dialog.showModal();
  document.querySelector(".commute-assistant-layout").scrollTop=0;
  $("auto-agent-focus").value="overview";
  setCommuteAgentProfiles([]);
  $("auto-agent-profile").options[0].textContent="Not loaded";
  $("auto-agent-profile-summary").textContent="Choose Load to read automatic bus commutes on this device.";
  $("auto-agent-open-saved").hidden=true;
  placeholder("auto-agent-output","I can compare your schedule with past checks or explain a change. Load a saved commute to start.");
  $("chat-status").textContent="";
  $("chat-close").focus();
});
$("chat-close").addEventListener("click",()=>$("chat-dialog").close());
$("chat-dialog").addEventListener("close",()=>{
  autoAgent.reload=false;
  clearCommuteAgentResult("Select a profile to begin.",true);
  $("agent-live").checked=false;
  if(document.activeElement===document.body)$("chat-open").focus();
});
function pickStatus(message){
  $("pick-status").textContent=message||"";$("pick-status").hidden=!message;
}
function activeEndpoint(side){
  app.activeSide=side;
  $("pick-point").textContent="Pick "+(side==="origin"?"From":"To")+" on map";
}
function cancelPick(){
  const target=app.pickSide==="board"?"stop-board-pin":"pick-point";
  setPickSide(null);setSearchCollapsed(false);notify("");$(target).focus();
}
function setPickSide(side){
  const wasPicking=!!app.pickSide;
  app.pickSide=side;$("pick-banner").hidden=!side;$("pick-banner-text").textContent=side?"Select "+(side==="origin"?"origin":"destination")+" · tap or press Enter at center.":"";
  $("pick-point").setAttribute("aria-pressed",String(!!side&&side!=="board"));
  MAP?.setPicking?.(!!side);
  if(side){pickStatus(isMultimodal()?"Click the map to choose a journey endpoint.":"Click the map to choose a point, then select an indexed stop from the nearest list.");collapseForMap();$("map").focus?.();notify("");}
  else {pickStatus("");syncJourneySheetVisibility();}
  if(wasPicking!==!!side&&app.displayedJourney&&compactSheetLayout())MAP?.reset?.();
}
function updatePins(){MAP?.setPins(app.requestedPins.origin||coord(app.origin),app.requestedPins.destination||coord(app.destination));}
function updateSummary(){
  const parts=["origin","destination"].map(side=>{
    const stop=app[side],point=app.requestedPins[side];
    if(!stop)return null;
    const label=side==="origin"?"From: ":"To: ";
    if(isMultimodal()&&stop.access_point&&app.pointLandmarks[side])return label+txt(app.pointLandmarks[side].name)+" → "+txt(stop.name)+" ("+Math.round(stop.access_shift_m)+" m straight-line shift; gap excluded, entrance unverified)";
    if(isAutoPoint())return label+(stop.metro_stop_id?"indexed metro station":stop.coordinate_basis==="indexed_stop_coordinate"?"indexed bus stop":stop.requestedPlace?"public place anchor, entrance unverified":"map pin");
    const distance=Number.isFinite(stop.distance_m)?(" · "+Math.round(stop.distance_m)+" m straight-line from "+(point?.requestedPlace?txt(point.name,"place"):"pin")+"; walking not verified"):"";
    return label+txt(stop.name,stop.stop_id)+distance+(isMultimodal()&&stop.coordinate_basis==="representative_point"?" · representative point, entrance unverified":isAutoPoint()&&stop.coordinate_basis==="indexed_stop_coordinate"?" · indexed bus stop":"");
  }).filter(Boolean);
  $("selection-summary").textContent=parts.join(" · ")+(parts.length&&busOnlyPoint()?" · Bus + Walk only"+(busTransferEnabled()?" · up to one bus change":" · direct bus only"):"")+(adaptedPoint()?" · Access is directional. Choose new points to reverse.":"");
  showSaveSelection();updatePins();updateControls();
}
function clearSearch(){pointCatalogGeneration++;clear("search-results");$("search-results").hidden=true;MAP?.setAccessPreview?.(null);}
function resetLiveScope(){
  cancelSearch("recommend");
  app.scopeVersion++;
  if(app.live)stopLive("Live buses stopped when the journey selection changed. Start again for the selected bus route.");
  else if(!$("live-info").hidden)clearLivePanel();
}
function clearPlan(){
  showDateNote();
  $("journey-choices").hidden=true;clear("journey-choice");
  clearWalkTransferResults();clearBoardWalkScope();clearAdvisor();
  if(watch.active)stopWatch("Watch stopped because the journey changed.");
  resetLiveScope();app.viewingAlternative=false;
  app.lastCheck=null;app.lastRequest=null;app.displayedJourney=null;app.displayedJourneyMode=null;app.compareResult=null;
  MAP?.setPlan(null);updatePins();
  $("journey-title").textContent="Plan your trip";
  $("journey-caption").textContent=isMultimodal()?"Pick two named places or map pins to plan with schedule and pedestrian evidence.":"Pick two indexed stops to compare a schedule with available community evidence.";
  clear("journey-summary");clear("decision-output");clearStress("point-stress-output");clear("schedule-output");clear("live-output");clear("memory-output");clear("compare-output");
  $("decision-change").hidden=true;$("decision-change").textContent="";
  updateControls();
}
function assignStop(side,c){
  if(!c||typeof c.stop_id!=="string"||!c.stop_id)return;
  app[side]=c;app.pointLandmarks[side]=null;app.requestedPins[side]=app.pendingPin?.side===side?app.pendingPin.point:null;app.pendingPin=null;app.activeSaved=null;
  $(side+"-query").value=txt(c.name,c.stop_id);
  clearSearch();setPickSide(null);clearPlan();updateSummary();$(side+"-query").focus();
}
function showCandidates(side,data,nearby=false){
  const root=clear("search-results");root.hidden=false;
  const candidates=list(data.candidates);
  const named=nearby&&app.pendingPin?.point?.requestedPlace?app.pendingPin.point.name:null;
  add(root,"p",(nearby?"Nearest indexed "+selectedMode()+" stops"+(named?" to "+named:"")+" · straight-line distance only; walking route not verified":"Choose an exact "+(side==="origin"?"origin":"destination")+" stop"),"small muted");
  if(!candidates.length){add(root,"p","No indexed stop candidates. Try another name or map point.","small muted");return;}
  for(const stop of candidates.slice(0,10)){
    const b=add(root,"button",null,"stop-choice");b.type="button";
    add(b,"strong",txt(stop.name,stop.stop_id));
    add(b,"span",(Number.isFinite(stop.distance_m)?Math.round(stop.distance_m)+" m straight-line · ":"")+"ID "+txt(stop.stop_id));
    b.addEventListener("click",()=>assignStop(side,stop));
  }
  focusRunResult(root.querySelector?.("button"));
}
function searchKind(){return isAutoPoint()?"catalog":isMultimodal()||$("search-kind").value==="places"?"places":"stops";}
function searchStatus(){return isAutoPoint()?"Searching local places and stops…":searchKind()==="places"?"Searching offline places…":"Searching indexed stops…";}
function updateSearchKind(){
  const places=searchKind()==="places",catalog=isAutoPoint();
  if(isMultimodal())$("search-kind").value="places";
  else app.singleSearchKind=$("search-kind").value;
  for(const side of ["origin","destination"]){
    $(side+"-query").placeholder=catalog?(recommending()?"Place, stop or station":"Place or bus stop"):places?"Search named place":"Search stop or station";
    const label="Search "+side+" "+(catalog?(recommending()?"places, stops and stations":"places and bus stops"):places?"places":"stops");
    $("search-"+side).setAttribute("aria-label",label);
    $("search-"+side).title=label;
  }
  app.pendingPin=null;clearSearch();updateControls();
}
function clearBoardPath(drop=true){
  if(boardWalkActive)MAP?.setBoardWalk?.(null);boardWalkActive=false;
  if(drop){boardWalkData=null;clear("stop-board-walk-note");}
  $("stop-board-walk").hidden=!boardWalkData;updateControls();
}
function clearBoardWalkScope(){
  cancelSearch("nearby");
  const interrupted=boardSearchOrigin&&document.hidden&&$("stop-board-panel").open;
  clearBoardLive();boardGeneration++;boardSearchOrigin=null;clearBoardPath();
  if(!boardStop){
    const root=clear("stop-board-results");
    if(interrupted)add(root,"p","The tab was hidden. Pick a map point again to check nearby stops.","small muted");
  }
}
function clearStopBoard(){cancelSearch("nearby");if(walkTransfer.mapActive)clearWalkTransferResults();boardGeneration++;clearBoardExpiry();boardLive=false;boardStop=null;boardSearchOrigin=null;clearBoardPath();clear("stop-board-results");clear("stop-board-output");$("stop-board-selection").hidden=true;MAP?.setBoardStop?.(null);updateControls();}
function boardPoint(p){return p&&Number.isFinite(p.lat)&&Number.isFinite(p.lon)&&Math.abs(p.lat)<=90&&Math.abs(p.lon)<=180?{lat:p.lat,lon:p.lon,name:txt(p.name,"Map point")}:null;}
// The service checks the unrounded 1,800 m total. Rounded display
// components can add to 1,801 m even for a path just inside the boundary.
function boardWalkValid(w){return w?.type==="osm_pedestrian_path"&&Array.isArray(w.path)&&w.path.length>=2&&w.path.length<=4096&&w.path.every(boardPoint)&&w.mapped_distance_m>0&&w.mapped_walk_seconds>0&&w.origin_snap_m<=60&&w.destination_snap_m<=30&&w.mapped_distance_m+w.origin_snap_m+w.destination_snap_m<=1801&&["mapped_distance_m","mapped_walk_seconds","origin_snap_m","destination_snap_m"].every(k=>Number.isFinite(w[k])&&w[k]>=0);}
function walkBoardText(w){return Math.round(w.mapped_distance_m)+" m mapped walk · "+Math.ceil(w.mapped_walk_seconds/60)+" min estimated";}
function walkGapText(w){return "Unverified end gaps: "+Math.round(w.origin_snap_m)+" m from pin; "+Math.round(w.destination_snap_m)+" m to bus stop. Gaps excluded from distance and time; entrance/accessibility/service unverified.";}
function activateBoardWalk(focus=true){
  if(!boardWalkData||!boardStop)return;
  if(app.live)stopLive("");
  const d=boardWalkData;
  boardWalkActive=MAP?.setBoardWalk?.(d.walk,d.origin,coord(boardStop),focus)===true;
  updateControls();
}
async function selectBoardStop(stop,walk=null,origin=null){
  clearBoardPath();boardStop=stop;boardSearchOrigin=null;$("stop-board-query").value=txt(stop.name,stop.stop_id);clear("stop-board-results");$("stop-board-name").textContent=txt(stop.name,"Indexed bus stop");$("stop-board-selection").hidden=false;
  MAP?.setBoardStop?.(coord(stop));
  if(walk&&origin&&boardWalkValid(walk)){
    boardWalkData={walk,origin};const n=clear("stop-board-walk-note");add(n,"strong",walkBoardText(walk));add(n,"p",walkGapText(walk),"tiny muted");
    activateBoardWalk(true);
  }
  updateControls();await refreshStopBoard();
  if(origin&&boardStop===stop&&ownsFocus(runFocus))$("stop-board-selection").scrollIntoView?.({block:"start"});
}
function displayBoardChoices(data,origin=null){
  const root=clear("stop-board-results"),generation=boardGeneration;
  const items=list(data.candidates).filter(stop=>typeof stop?.stop_id==="string"&&stop.stop_id&&
    (!origin||(boardPoint(stop)&&Number.isFinite(stop.distance_m)&&stop.distance_m>=0&&stop.distance_m<=data.radius_m)));
  if(!items.length){
    const message=origin?(data.walking_status==="no_stops"?
      "No indexed bus stops with stop times within 1.8 km. Pick another point or search by stop name.":
      "Nearby stop results could not be verified. Refresh local indexes and pick the point again."):"No indexed bus stop matches.";
    add(root,"p",message,"empty");return;
  }
  if(origin){
    add(root,"p","Choose a stop for departures · straight-line distance from your pin.","small muted");
    const hasWalk=data.walking_status==="ok"&&items.some(s=>boardWalkValid(s.walk));
    const note=hasWalk?"Mapped walks exclude the gaps at each end. Access and service are unverified.":
      data.walking_status==="unavailable"?"Walking index unavailable. Restore it to check mapped access.":
      data.walking_status==="no_pin_snap"?"No mapped walking node within 60 m of this pin. Try a pin closer to a street.":
      "No directed walk verified within 1.8 km to these stops. Try another point near a mapped street.";
    add(root,"p",note,"tiny muted");
    if(data.search_truncated)add(root,"p","Partial search. Some walking paths could not be checked.","tiny muted");
  }else add(root,"p","Choose the exact boarding stop.","small muted");
  for(const stop of items.slice(0,10)){
    const walk=origin&&data.walking_status==="ok"&&boardWalkValid(stop.walk)?stop.walk:null;
    const b=add(root,"button",null,"stop-choice"+(walk?" board-walk-choice":""));b.type="button";
    add(b,"strong",txt(stop.name,"Indexed bus stop"));
    if(origin)add(b,"span",Math.round(stop.distance_m)+" m straight line · "+(walk?walkBoardText(walk):"walking access unverified"));
    if(walk)add(b,"span","Pin gap "+walk.origin_snap_m+" m · stop gap "+walk.destination_snap_m+" m (unverified)");
    add(b,"span","View departures · "+stop.stop_id);
    b.addEventListener("click",()=>{
      if(generation!==boardGeneration||origin!==boardSearchOrigin||app.page!=="live")return;
      run("Checking published bus departures…",()=>selectBoardStop(stop,walk,origin),()=>$("stop-board-name"));
    });
  }
  if(!origin)focusRunResult(root.querySelector?.("button"));
}
async function searchStopBoard(){const q=$("stop-board-query").value.trim();if(!q)throw new Error("Enter a bus stop name.");clearStopBoard();const generation=boardGeneration;const data=await api("search",{mode:"bus",query:q});if(boardGeneration!==generation||$("stop-board-query").value.trim()!==q||app.page!=="live"||document.hidden)return;displayBoardChoices(data);}
async function findBoardNearby(point){
  clearSearch();app.pendingPin=null;setPickSide(null);setSearchCollapsed(false);clearStopBoard();
  $("stop-board-panel").open=true;$("stop-board-query").value="";
  const root=$("stop-board-results"),origin=boardPoint(point);
  if(!origin){add(root,"p","Choose a point inside the Hyderabad map.","empty");return;}
  boardSearchOrigin=origin;
  const generation=boardGeneration,epoch=focusEpoch;
  add(root,"p","Checking indexed bus stops and mapped walks…","small muted");
  root.scrollIntoView?.({block:"nearest"});
  let data;
  try{
    data=await readSearch("nearby",{mode:"bus",lat:origin.lat,lon:origin.lon,limit:10,include_walk:true});
    if(!data){
      if(boardGeneration===generation&&boardSearchOrigin===origin)
        add(clear("stop-board-results"),"p","Search cancelled. Choose another map point to retry.","empty");
      return;
    }
    if(data.mode!=="bus"||data.lat!==origin.lat||data.lon!==origin.lon||data.radius_m!==1800)
      throw new Error("The result did not match the pin. Select your point again.");
  }catch(e){
    if(boardGeneration!==generation||boardSearchOrigin!==origin)return;
    add(clear("stop-board-results"),"p",txt(e.message,"Stop search unavailable. Refresh local indexes and retry."),"empty");
    return;
  }
  if(boardGeneration!==generation||boardSearchOrigin!==origin||app.page!=="live")return;
  displayBoardChoices(data,origin);
  if(focusEpoch===epoch)root.scrollIntoView?.({block:"start"});
}
const stopBoardSourceLabels={fresh_pair:"Fresh paired feeds matched the schedule version; exact boarding reports may still be unknown.",stale_or_future:"Feed timestamps are stale or future-dated; no current boarding evidence.",malformed:"Feed response was malformed; no current boarding evidence.",version_unmatched:"Feed and indexed timetable versions could not be matched.",unavailable:"Community source unavailable; actual service unknown.",unverified:"Source freshness or scope could not be verified.",not_evaluated:"No eligible live check was completed."};
function clearBoardExpiry(){if(boardExpiry!==null){clearTimeout(boardExpiry);boardExpiry=null;}}
function clearBoardLive(){clearBoardExpiry();if(!boardLive)return;boardGeneration++;boardLive=false;const root=clear("stop-board-output");if(boardStop)add(root,"p","Previous live check cleared. Refresh the schedule or explicitly check live evidence again.","small muted");}
function expireBoardLive(generation,stop){
  boardExpiry=null;if(generation!==boardGeneration||boardStop!==stop||!boardLive)return;
  boardLive=false;const root=$("stop-board-output"),summary=root.querySelector?.(".stop-board-live-summary");
  const focused=summary?.contains?.(document.activeElement);
  for(const row of root.querySelectorAll?.(".stop-board-live-row")||[])row.remove();
  if(summary){summary.replaceChildren();add(summary,"strong","Live check expired","small");add(summary,"p","Published schedule snapshot retained. Actual service unknown; refresh schedule or check live evidence again.","small muted");if(focused)root.focus?.({preventScroll:true});}
}
function boardClock(){return typeof performance!=="undefined"&&typeof performance.now==="function"?performance.now():Date.now();}
function stopBoardEvidence(li,value){
  const e=obj(value),status=e.status;
  const labels={not_checked:"Live not checked",unsupported_frequency:"No uniquely checkable occurrence",unknown:"Live evidence unknown",provider_cancellation_reported:"Provider reports cancellation",provider_board_stop_skipped_reported:"Provider reports boarding stop skipped",provider_departure_estimate:"Provider departure estimate"};
  const card=add(li,"div",null,"stop-board-live-row");
  add(card,"strong",Object.hasOwn(labels,status)?labels[status]:labels.unknown,"tiny");
  if(status==="provider_departure_estimate"&&Number.isInteger(e.departure_estimate)&&e.departure_estimate>0)add(card,"p",dateTime(e.departure_estimate)+" · community estimate, not verified departure.","small");
  if(["provider_cancellation_reported","provider_board_stop_skipped_reported"].includes(status))add(card,"p","Provider report; actual service unverified.","tiny muted");
}
async function refreshStopBoard(live=false){
  const stop=boardStop;if(!stop)return;if(live&&(document.hidden||app.page!=="live"))return;
  clearBoardExpiry();const generation=++boardGeneration;boardLive=live===true;const begun=boardClock();
  const root=clear("stop-board-output");add(root,"p",live?"Checking published departures and bounded live evidence…":"Checking published departures…","small muted");
  let data;try{data=await api("stop-board",{stop_id:stop.stop_id,...(live?{live:true}:{})});}catch(e){if(boardGeneration!==generation||boardStop!==stop)return;root.replaceChildren();add(root,"p",live?"Live check unavailable. No current results shown; service is unknown. Refresh the schedule or try again.":"Schedule board unavailable. Refresh to try again.","empty");throw e;}
  if(boardGeneration!==generation||boardStop!==stop)return;
  root.replaceChildren();const elapsed=Math.max(0,Math.ceil((boardClock()-begun)/1000));
  const validity=Number.isInteger(data.live_valid_for_seconds)&&data.live_valid_for_seconds>0&&data.live_valid_for_seconds<=60?data.live_valid_for_seconds-elapsed:0;
  const showAnnotations=live&&validity>0;badge(root,live?"PUBLISHED SCHEDULE":"SCHEDULE ONLY","warning");
  if(!live)add(root,"p","No live ETA · service unconfirmed","tiny muted");
  if(live){const summary=add(root,"div",null,"stop-board-live-summary"),status=txt(data.live_status,"unknown");
    add(summary,"strong",showAnnotations&&status==="evaluated"?"Live evidence checked":status==="not_evaluated"?"Live evidence not evaluated":"Live evidence unavailable or expired","small");
    add(summary,"p",Object.hasOwn(stopBoardSourceLabels,data.live_source_state)?stopBoardSourceLabels[data.live_source_state]:stopBoardSourceLabels.unverified,"small muted");
    const checked=Number.isInteger(data.live_checked_count)&&data.live_checked_count>=0?data.live_checked_count:null;
    if(checked!==null)add(summary,"p",checked+" departures checked (up to "+(Number.isInteger(data.live_check_limit)?data.live_check_limit:4)+" eligible); checked does not mean matched.","tiny muted");
    const stamps=list(data.departures).map(row=>row.live_evidence?.checked_at).filter(stamp=>Number.isInteger(stamp)&&stamp>0);
    if(stamps.length)add(summary,"p","Checked "+dateTime(Math.max(...stamps)),"tiny muted");
    const sources=[["vehicle_positions","Position feed"],["trip_updates","Trip-update feed"]].map(([key,label])=>[label,data.live_source_timestamps?.[key]]).filter(([,stamp])=>Number.isInteger(stamp)&&stamp>0);
    if(showAnnotations&&sources.length){const detail=add(summary,"details",null,"source-detail");add(detail,"summary","Source timestamps");for(const [label,stamp] of sources)add(detail,"p",label+": "+dateTime(stamp),"tiny muted");}
    add(summary,"p","TGSRTC community evidence via reclaim.city; scheduled times unchanged. Missing evidence does not mean no service; boarding and arrivals remain unverified.","tiny muted");
    if(showAnnotations)add(summary,"p","Live labels expire within "+validity+"s. No automatic refresh.","tiny muted");
    else add(summary,"p","No current live labels shown. Refresh the published schedule or explicitly recheck.","tiny muted");
  }
  const windowLabel=data.window_end?"Window ends "+timeLocal(data.window_end)+(data.limited?" · up to 12 results":""):"";
  const rows=list(data.departures);
  if(!live&&(data.note||data.source_attribution)){
    const details=add(root,"details",null,"source-detail");
    add(details,"summary",data.window_end?"Until "+timeLocal(data.window_end)+" · Source":"Schedule source and limits");
    if(windowLabel)add(details,"p",windowLabel,"tiny muted");
    if(data.note)add(details,"p",txt(data.note),"small muted");
    if(data.source_attribution)add(details,"p",txt(data.source_attribution),"tiny muted");
  }else if(windowLabel)add(root,"p",windowLabel,"tiny muted");
  if(data.status==="unavailable"){add(root,"p",txt(data.message,"Schedule board unavailable; no current timetable results."),"empty");return;}
  if(!rows.length){add(root,"p","No upcoming published departures found in the bounded schedule window. This does not confirm service has stopped.","empty");return;}
  const ul=add(root,"ul",null,"stop-board-list");for(const row of rows.slice(0,12)){const li=add(ul,"li",null,"record"),heading=add(li,"div",null,"stop-board-row");add(heading,"strong",row.route_number?"Route "+txt(row.route_number):"Route number unavailable");add(heading,"span","Published: "+scheduleTime(row.departure,row.departure_window),"stop-board-time");add(li,"p","Toward "+txt(row.destination,"Destination unavailable"),"small");if(row.route_name&&row.route_name!==row.destination)add(li,"p",row.route_name,"tiny muted");if(row.timing_basis)add(li,"p",human(row.timing_basis)+" · published estimate","tiny muted");if(showAnnotations)stopBoardEvidence(li,row.live_evidence);}
  sourceLinks(root,[data.source,data.sources]);
  if(showAnnotations)boardExpiry=setTimeout(()=>expireBoardLive(generation,stop),validity*1000);
}
function showPlaces(side,data){
  const root=clear("search-results");root.hidden=false;
  add(root,"p",isMultimodal()?"Offline named places · select a point for the journey. Walking access is not guaranteed.":"Offline named places · choose a landmark, then select an exact indexed stop.","small muted");
  if(typeof data.note==="string"&&data.note)add(root,"p",data.note,"small muted");
  const candidates=list(data.candidates).filter(c=>typeof c.name==="string"&&c.name&&Number.isFinite(c.lat)&&Number.isFinite(c.lon)&&Math.abs(c.lat)<=90&&Math.abs(c.lon)<=180);
  if(!candidates.length){
    add(root,"p",isMultimodal()?"No matching offline place. Try another name or set a map pin.":"No matching offline place. Try another name, switch to Stops, or set a map pin.","small muted");return;
  }
  for(const place of candidates.slice(0,8)){
    const choice=add(root,"button",null,"stop-choice place-choice");choice.type="button";
    add(choice,"strong",place.name);
    add(choice,"span",human(place.kind)+" · "+txt(place.source,"Offline geographic index")+(place.coordinate_basis==="representative_point"?" · Representative point":""));
    choice.addEventListener("click",()=>run(isMultimodal()?"Selecting "+place.name+"…":"Finding indexed stops near "+place.name+"…",async()=>{
      if(isMultimodal()){assignPoint(side,{...place,requestedPlace:true});return;}
      if(!available(selectedMode()))throw new Error("Build the selected "+selectedMode()+" timetable index before choosing nearby indexed stops.");
      app[side]=null;app.requestedPins[side]=null;app.pendingPin=null;app.activeSaved=null;
      $(side+"-query").value=place.name;
      clearSearch();clearPlan();updateSummary();
      await nearby(side,{lat:place.lat,lon:place.lon,name:place.name,requestedPlace:true});
    }));
  }
  focusRunResult(root.querySelector?.("button"));
}
function canCheckSpelling(query){
  const name=query.normalize("NFKC").trim();
  return /^[\p{L}\p{M}\p{Zs}.'’\-]+$/u.test(name)&&[...name.matchAll(/[\p{L}\p{M}]/gu)].length>=5;
}
function pointCatalogCurrent(side,query,generation){
  return generation===pointCatalogGeneration&&app.page==="live"&&!document.hidden&&isAutoPoint()&&$(side+"-query").value.trim()===query;
}
function showPointCatalog(side,data,query,generation,suggested=false){
  if(!pointCatalogCurrent(side,query,generation))return;
  const root=clear("search-results");root.hidden=false;
  add(root,"p","Choose a local match. Place anchors are not verified entrances.","small muted");
  if(data.availability?.gazetteer===false)add(root,"p","Local place search unavailable.","tiny muted");
  if(data.availability?.bus_stops===false)add(root,"p","Local bus stop index unavailable.","tiny muted");
  if(data.availability?.metro_stops===false)add(root,"p","Metro station index unavailable.","tiny muted");
  const valid=c=>(["public_place","indexed_bus_stop"].includes(c.entry_type)||
    (recommending()&&!suggested&&c.entry_type==="indexed_metro_stop"))&&
    typeof c.name==="string"&&c.name&&Number.isFinite(c.lat)&&Number.isFinite(c.lon)&&Math.abs(c.lat)<=90&&Math.abs(c.lon)<=180&&
    (c.entry_type==="public_place"||(typeof c.stop_id==="string"&&c.stop_id&&c.coordinate_basis==="indexed_stop_coordinate"));
  const candidates=list(data.candidates).filter(valid);
  // Spelling results can never be mixed into ordinary matches or promoted
  // from an unsolicited response. Only a fresh explicit request can show them.
  const possible=suggested&&!candidates.length?list(data.suggestions).filter(c=>valid(c)&&c.match_basis==="possible_spelling"&&c.requires_explicit_selection===true&&Number.isInteger(c.edit_distance)&&c.edit_distance>=1&&c.edit_distance<=2):[];
  if(!candidates.length){
    if(possible.length){
      add(root,"h3","Possible spellings","point-discovery-heading");
      add(root,"p","Not confirmed matches. Choose a public point explicitly; these are not addresses or entrances.","small muted");
    }else{
      add(root,"p",suggested?"No possible spelling found in local public names. Try another name or set a map pin.":"No matching local point. Try another name or set a map pin.","small muted");
      if(!suggested&&data.status==="ok"&&canCheckSpelling(query)){
        const button=add(root,"button","Check possible spellings","point-discovery-action");
        button.type="button";
        button.addEventListener("click",()=>{
          if(app.busy||!pointCatalogCurrent(side,query,generation))return;
          void run("Checking local public spellings…",async()=>{button.disabled=true;await search(side,true,data);}).finally(()=>{if(button.isConnected)button.disabled=false;});
        });
        focusRunResult(button);
      }else if(suggested){
        focusRunResult($(side+"-query"));
      }
      return;
    }
  }
  for(const item of (candidates.length?candidates:possible).slice(0,8)){
    const choice=add(root,"button",null,"stop-choice place-choice");choice.type="button";
    if(!candidates.length)choice.classList.add("point-spelling-choice");
    add(choice,"strong",item.name);
    const metro=item.entry_type==="indexed_metro_stop",stop=metro||item.entry_type==="indexed_bus_stop";
    add(choice,"span",metro?"Metro station "+item.stop_id+" · entrance unverified":stop?"Indexed bus stop "+item.stop_id+" · boarding/alighting unverified":human(item.kind)+" · Public place"+(item.coordinate_basis==="representative_point"?" · representative point":""));
    if(!candidates.length)add(choice,"span",txt(item.source,"Local public index")+(stop&&item.feed_version?" · "+txt(item.feed_version):"")+" · possible spelling");
    choice.addEventListener("click",()=>{
      if(app.busy||!pointCatalogCurrent(side,query,generation))return;
      run("Selecting journey point…",async()=>assignPoint(side,{...item,requestedPlace:!stop}),()=>$(app.activeSide+"-query"));
    });
  }
  focusRunResult(root.querySelector?.("button"));
}
async function search(side,suggested=false,previousLiteral=null){
  const q=$(side+"-query").value.trim(),kind=searchKind();
  if(!q)throw new Error(kind==="places"?"Enter a place or landmark name.":"Enter a bus stop or metro station name.");
  app.pendingPin=null;
  if(kind==="catalog"){
    const generation=++pointCatalogGeneration;
    try{
      const data=await api("point-catalog",{query:q,limit:8,...(suggested?{suggestions:true}:recommending()?{include_metro:true}:{})});
      if(pointCatalogCurrent(side,q,generation))showPointCatalog(side,data,q,generation,suggested);
    }catch(error){
      // Allow an explicit retry from the last literal result if transport
      // failed, without assuming any successful spelling search.
      if(suggested&&previousLiteral&&pointCatalogCurrent(side,q,generation))showPointCatalog(side,previousLiteral,q,generation,false);
      throw error;
    }
    return;
  }
  if(kind==="places"){showPlaces(side,await api("places",{query:q,limit:8}));return;}
  const mode=selectedMode(),r=await api("search",{mode,query:q});
  showCandidates(side,r);
}
function assignPoint(side,point){
  if(!point||!Number.isFinite(point.lat)||!Number.isFinite(point.lon)||Math.abs(point.lat)>90||Math.abs(point.lon)>180)throw new Error("Choose a valid point on the map.");
  const metro=recommending()&&point.entry_type==="indexed_metro_stop";
  const indexed=isAutoPoint()&&(metro||point.entry_type==="indexed_bus_stop")&&point.coordinate_basis==="indexed_stop_coordinate";
  const other=app[side==="origin"?"destination":"origin"];
  const pin=other?.name==="Map pin A"?"Map pin B":"Map pin A";
  const name=indexed?txt(point.name,"Indexed bus stop"):point.requestedPlace?txt(point.name,"Named place"):pin;
  app[side]={lat:point.lat,lon:point.lon,name,...(indexed?{[metro?"metro_stop_id":"stop_id"]:point.stop_id}:{}),requestedPlace:point.requestedPlace===true,coordinate_basis:point.coordinate_basis,kind:point.kind};
  app.pointLandmarks[side]=point.requestedPlace===true&&typeof point.kind==="string"&&typeof point.coordinate_basis==="string"?{name,kind:point.kind,lat:point.lat,lon:point.lon,coordinate_basis:point.coordinate_basis}:null;
  app.requestedPins[side]=coord(app[side]);app.pendingPin=null;app.activeSaved=null;
  $(side+"-query").value=name;
  clearSearch();setPickSide(null);clearPlan();setSearchCollapsed(false);updateSummary();activeEndpoint(side==="origin"&&!app.destination?"destination":side);
}
function assignMappedAccess(side,c,landmark){
  if(!isMultimodal()||app.pointLandmarks[side]!==landmark||!Number.isFinite(c?.lat)||!Number.isFinite(c?.lon)||Math.abs(c.lat)>90||Math.abs(c.lon)>180||!Number.isFinite(c.straight_line_m))return;
  const stop=txt(c.stop_name,"indexed bus stop"),name="Mapped point near "+stop.slice(0,60);
  app[side]={lat:c.lat,lon:c.lon,name,access_point:true,access_shift_m:c.straight_line_m,coordinate_basis:"mapped_access_point"};
  app.requestedPins[side]=coord(app[side]);app.pendingPin=null;app.activeSaved=null;$(side+"-query").value=name;
  $("point-network").value="bus_only";$("bus-transfer-opt-in").checked=false;clearSearch();setPickSide(null);clearPlan();setSearchCollapsed(false);updateSummary();
  notify("Mapped point selected. The gap from the original landmark is excluded.");$(side+"-query").focus();
}
async function findMappedAccess(side,radius=400){
  const landmark=app.pointLandmarks[side];if(!landmark||!isMultimodal())throw new Error("Select a named landmark first.");
  MAP?.setAccessPreview?.(null);
  const generation=++pointCatalogGeneration;
  const data=await api("access-points",{landmark:{...landmark},side,radius_m:radius,limit:5,eligible_screening:true});
  if(!isMultimodal()||app.pointLandmarks[side]!==landmark||app.page!=="live"||document.hidden||generation!==pointCatalogGeneration)return;
  const root=clear("search-results");root.hidden=false;
  add(root,"h3","Mapped access near "+landmark.name);
  if(!["ok","no_candidates"].includes(data.status)){add(root,"p",txt(data.reason,"Mapped access evidence unavailable; no point inferred."),"empty");return;}
  if(data.coverage?.eligible_screening!==true||data.side!==side||data.radius_m!==radius||data.direction!==(side==="origin"?"access":"egress")||["name","kind","coordinate_basis","lat","lon"].some(k=>data.landmark?.[k]!==landmark[k])){add(root,"p","Mapped access evidence scope could not be verified; no point inferred.","empty");return;}
  if(data.coverage?.search_truncated===true)add(root,"p","Search stopped at its work/time limit. Other points may exist.","tiny muted");
  add(root,"p","Choose a mapped point explicitly. The straight-line gap from the landmark anchor is not a walking route and is excluded from the journey timing. Entrances are unverified.","small muted");
  if(data.note)add(root,"p",txt(data.note),"tiny muted");
  const rows=list(data.candidates).filter(c=>Number.isFinite(c.lat)&&Number.isFinite(c.lon)&&Number.isFinite(c.straight_line_m)&&c.straight_line_m>=0&&Number.isFinite(c.walk_path_m)&&c.walk_path_m>=0&&typeof c.stop_name==="string");
  if(!rows.length)add(root,"p","No qualifying mapped access point was found within this search limit. Keep the landmark unchanged or choose an exact map pin.","empty");
  for(const c of rows.slice(0,5)){
    const row=add(root,"div",null,"access-choice-row"),b=add(row,"button",null,"stop-choice access-choice");b.type="button";
    add(b,"strong","Choose mapped point near "+c.stop_name);
    add(b,"span",Math.round(c.straight_line_m)+" m straight-line from landmark · "+Math.round(c.walk_path_m)+" m mapped stop link"+(Number.isFinite(c.stop_snap_m)?" · "+Math.round(c.stop_snap_m)+" m stop offset unverified":""));
    b.addEventListener("click",()=>{if(!app.busy)assignMappedAccess(side,c,landmark);});
    const preview=add(row,"button","Preview", "secondary access-preview-button");preview.type="button";preview.setAttribute("aria-label","Preview mapped point near "+c.stop_name+" on map without selecting");
    preview.addEventListener("click",()=>{if(app.busy||app.pointLandmarks[side]!==landmark)return;setSheetExpanded(false);setSearchCollapsed(true);MAP?.setAccessPreview?.({lat:c.lat,lon:c.lon,name:"Mapped point preview"},landmark);notify("");});
  }
  if(radius===400){const b=add(root,"button","Search up to 800 m","secondary");b.type="button";b.addEventListener("click",()=>run("Searching wider mapped access…",()=>findMappedAccess(side,800)));}
  focusRunResult(root.querySelector?.("button"));
}
async function nearby(side,point){
  if(isMultimodal()){assignPoint(side,point);return;}
  if(!point||!Number.isFinite(point.lat)||!Number.isFinite(point.lon))throw new Error("Choose a valid point on the map.");
  clearSearch();setSearchCollapsed(false);
  const r=await api("nearby",{mode:selectedMode(),lat:point.lat,lon:point.lon,limit:6});
  app.pendingPin={side,point:{lat:point.lat,lon:point.lon,name:point.requestedPlace?txt(point.name,"Requested place"):side==="origin"?"Requested origin pin":"Requested destination pin",requestedPlace:point.requestedPlace===true}};
  setPickSide(null);showCandidates(side,r,true);
}
function showDateNote(){
  const value=$("depart-at").value,by=$("arrive-by").value;
  const saved=app.activeSaved,overnight=by&&saved?.depart_time&&saved.arrive_by===by&&by<saved.depart_time;
  const date=value.slice(0,10);
  const next=overnight&&date?datetimeInput(new Date(Date.parse(date+"T00:00+05:30")+86400000)).slice(0,10):null;
  $("time-preview").textContent=value?(by?value.slice(11)+" → "+by+(next?" +1d":""):value.replace("T"," "))+" IST":"";
  $("deadline-date").textContent=by&&date?(next?"Saved deadline on "+next:by<=value.slice(11)?"Choose a later time on "+date+".":"Deadline on "+date+"."):"Deadline on the departure date.";
  const depart=asDate($("depart-at").value+"+05:30"),now=asDate(app.state?.now);
  const past=depart&&now&&Math.floor(depart.getTime()/60000)<Math.floor(now.getTime()/60000);
  $("departure-note").hidden=!past;
  $("departure-note").textContent=past?"This departure is earlier than the local state refresh. Live data describes the latest check, not past travel.":"";
}
function showSaveSelection(){
  const mixed=isMultimodal(),chosen=mixed?distinctPoints():distinctStops();
  const label=recommending()?(transportFilter()?human(transportFilter())+" only":"Automatic"):
    mixed?profileNetworkLabel(pointScopePayload()):human(selectedMode());
  $("save-selection-caption").textContent=chosen?label+" · "+txt(app.origin?.name)+" → "+txt(app.destination?.name):"Select From and To on the map first.";
  if(chosen&&adaptedPoint())for(const [side,a] of Object.entries(pointAccessMetadata()))$("save-selection-caption").textContent+=" · "+(side==='origin'?'From: ':'To: ')+a.landmark.name+" ("+a.gap_m+" m gap excluded)";
  $("save-arrive-by-label").hidden=!mixed;
  $("save-form-note").textContent=isAutoPoint()?"Automatic place-to-place routes are temporary. Saving and watching are unavailable.":adaptedPoint()?"Chosen mapped points, original landmarks, straight-line gaps and bus-transfer preference are stored locally. Gaps are excluded from journey timing; entrances unverified. No automatic checks or Gemini sharing.":mixed?"Point names and coordinates, preferred departure and deadline are kept locally. No automatic check, history, or Gemini sharing.":"The chosen mode, exact stops, arrive-by preference and transfer limit are saved.";
}
function fillCommuteSelect(id,preferred){
  const el=clear(id),commutes=profileList(false),points=id==="commute-select"?profileList(true):[];
  if(id==="commute-select")pointChoices.clear();
  const options=[];
  const first=add(el,"option",commutes.length||points.length?"Select a saved trip":"No saved trips");first.value="";
  for(const c of commutes){
    const opt=add(el,"option",txt(c.name)+" · "+human(c.mode));opt.value=c.name;
    options.push({value:c.name,name:c.name,point:false});
  }
  const used=new Set(options.map(o=>o.value));
  for(const c of points){
    let key="point:"+c.name;
    while(used.has(key))key="point:"+key;
    used.add(key);pointChoices.set(key,c.name);
    const opt=add(el,"option",txt(c.name)+" · "+profileNetworkLabel(c));opt.value=key;
    options.push({value:key,name:c.name,point:true});
  }
  const match=typeof preferred==="object"&&preferred?options.find(o=>o.name===preferred.name&&o.point===isPointProfile(preferred)):options.find(o=>o.value===preferred);
  if(match)el.value=match.value;else if(options.length)el.value=options[0].value;
}
function pointHistoryCard(parent,record){
  const summary=obj(record?.summary),card=add(parent,"div",null,"record point-history-card");
  badge(card,"HISTORICAL CHECK","warning");
  const recommended=summary.recommendation==="mixed"?"Bus + Metro":summary.recommendation==="none"?"No supported recommendation":human(summary.recommendation);
  kv(card,[["Checked at",record?.checked_at?dateTime(record.checked_at):null],
    ["Recommendation",recommended],["Decision",summary.decision_state?human(summary.decision_state):null],
    ["Deadline",summary.deadline_status?human(summary.deadline_status):null],
    ["Indexed routes",list(summary.route_ids).join(" → ")],
    ["Evidence",list(summary.evidence_statuses).map(human).join(" · ")]]);
  return card;
}
function showPointHistory(parent,records,open=false){
  const history=list(records).slice(0,10);
  if(!history.length){add(parent,"p","No explicitly remembered point commute checks yet.","empty");return;}
  const detail=add(parent,"details",null,"point-history");detail.open=open;
  add(detail,"summary","Remembered checks ("+history.length+" latest)");
  for(const record of history)pointHistoryCard(detail,record);
  add(detail,"p","Past derived decisions are not current service or arrival evidence.","tiny muted");
}
function showPointMemory(result){
  const el=output("memory-output");
  if(isAutoPoint()){add(el,"p","Temporary schedule check. No commute was saved or remembered.","empty");return;}
  if(result.saved_profile!==true){add(el,"p","Save this point commute locally, then explicitly recheck and remember to build history.","empty");return;}
  add(el,"h3","Remembered commute decisions");
  const previous=obj(result.previous_observation);
  if(previous.summary){add(el,"p","Previous remembered decision","small muted");pointHistoryCard(el,previous);}
  else add(el,"p","No previous remembered decision for this point commute.","empty");
  const change=obj(result.observation_change);
  const comparison=txt(change.reason,txt(change.note,""));
  if(comparison)add(el,"p",comparison,change.comparable===false||change.changed===true||change.scope_changed?"notice":"tiny muted");
  if(change.historical_note)add(el,"p",change.historical_note,"tiny muted");
  const remembered=obj(result.remember_result);
  if(remembered.note)add(el,"p",remembered.note,remembered.recorded===true?"notice":"tiny muted");
  showPointHistory(el,result.point_history);
  add(el,"p","Only explicitly remembered derived checks are stored. Schedule-only and live-checked decisions remain historical, not arrival predictions.","tiny muted");
}
function showSavedSummary(){
  syncWatchSelection();syncAdvisorSelection();
  const c=selectedSaved(),el=clear("commute-summary");
  if(!c){el.textContent="No saved trip selected.";updateControls();return;}
  if(isPointProfile(c)){
    badge(el,profileNetworkLabel(c));
    stopTimeline(el,[[txt(c.origin?.name,"Saved origin point"),"Origin point"],[txt(c.destination?.name,"Saved destination point"),"Destination point"]]);
    savedGapNote(el,c);
    kv(el,[["Usual departure",c.depart_time?c.depart_time+" IST":null],["Arrival deadline",c.arrive_by?c.arrive_by+" IST":null]]);
    add(el,"p","Opens the planner for an explicit check. Stored locally; never offered to Gemini.","tiny muted");
    const historyButton=add(el,"button","View remembered checks","secondary");historyButton.type="button";historyButton.id="point-history-button";
    const historyOutput=add(el,"div",null,"point-history-output");historyOutput.id="point-history-output";historyOutput.setAttribute("aria-live","polite");
    historyButton.addEventListener("click",()=>run("Reading local point commute history…",async()=>{
      historyButton.disabled=true;
      try{const data=await api("point-history",{name:c.name,limit:10});historyOutput.replaceChildren();showPointHistory(historyOutput,data.history,true);}
      finally{historyButton.disabled=false;}
    }));
  }else{
    badge(el,human(c.mode));stopTimeline(el,[[txt(c.origin_name,c.origin_id),"Origin"],[txt(c.destination_name,c.destination_id),"Destination"]]);
    kv(el,[["Usual departure",c.depart_time?c.depart_time+" IST":null],["Arrival deadline",c.arrive_by?c.arrive_by+" IST":null],["Maximum transfers",c.max_transfers]]);
  }
  updateControls();
}
async function loadState(preferredName=null){
  const saved=preferredName??selectedSaved()??$("commute-select").value,agent=$("agent-commute").value;
  const r=await api("state");app.state=r;
  if(!isMultimodal()&&!available(selectedMode())&&available(selectedMode()==="bus"?"metro":"bus")&&!app.origin){$("commute-mode").value=selectedMode()==="bus"?"metro":"bus";}
  const now=datetimeInput(r.now);
  if(now&&!$("depart-at").value)$("depart-at").value=now;
  if(now&&!$("agent-depart-at").value)$("agent-depart-at").value=now;
  if(app.activeSaved){const previous=app.activeSaved;const fresh=profileList(isPointProfile(previous)).find(c=>c.name===previous.name)||null;app.activeSaved=isPointProfile(previous)&&fresh?.revision!==previous.revision?previous:fresh;}
  fillCommuteSelect("commute-select",saved);fillCommuteSelect("agent-commute",agent);
  $("model-indicator").textContent=r.model_configured===true?"Gemini configured":"Gemini not configured";
  showSavedSummary();showDateNote();updateSummary();
}
async function openSaved(){
  const c=selectedSaved();if(!c)throw new Error("Select a saved trip.");
  previousMode=$("commute-mode").value=c.mode;$("point-network").value="mixed";$("bus-transfer-opt-in").checked=false;app.pointLandmarks={origin:null,destination:null};$("search-kind").value=app.singleSearchKind;updateSearchKind();
  if(isPointProfile(c)){
    app.origin={...c.origin,name:txt(c.origin.name,"Saved origin point")};
    app.destination={...c.destination,name:txt(c.destination.name,"Saved destination point")};
    $("point-network").value=c.network==="bus_only"?"bus_only":"mixed";$("bus-transfer-opt-in").checked=c.network==="bus_only"&&c.bus_transfers===1;restoreProfileAccess(c);
    app.requestedPins={origin:coord(app.origin),destination:coord(app.destination)};
  }else{
    app.origin={stop_id:c.origin_id,name:txt(c.origin_name,c.origin_id),lat:c.origin_lat,lon:c.origin_lon};
    app.destination={stop_id:c.destination_id,name:txt(c.destination_name,c.destination_id),lat:c.destination_lat,lon:c.destination_lon};
    app.requestedPins={origin:null,destination:null};
  }
  app.activeSaved=c;app.pendingPin=null;
  $("origin-query").value=app.origin.name;$("destination-query").value=app.destination.name;
  const now=datetimeInput(app.state?.now);
  $("depart-at").value=now&&c.depart_time?now.slice(0,10)+"T"+c.depart_time:now;
  $("arrive-by").value=c.arrive_by||"";
  if(!isPointProfile(c))$("max-transfers").value=String(c.max_transfers);
  $("default-depart").value=c.depart_time||"";
  clearSearch();setPickSide(null);clearPlan();showDateNote();updateSummary();setPage("live");setSearchCollapsed(false);
}
function compactDecision(decision){
  if(decision?.state==="within_schedule_only")return "Schedule fits deadline · live unverified";
  if(decision?.state==="schedule_only")return decision.deadline_status==="after_schedule_only"?"Schedule exceeds deadline · live unverified":"Schedule only · live unverified";
  const title=txt(decision?.title,"Published timetable · live unverified");
  return /unverified|unknown/i.test(title)?title:title+" · arrival unverified";
}
function updateJourneyChoices(index){
  const result=app.lastCheck, journeys=list(result?.journeys);
  const select=clear("journey-choice");
  $("journey-choices").hidden=journeys.length<2;
  if(journeys.length<2)return;
  const includesWalk=journeys.some(j=>j.mode==="walk");
  $("journey-choice-label").textContent=includesWalk?"Compare options · depart → arrive":"Compare schedules · board → arrive";
  journeys.forEach((j,i)=>{
    const legs=list(j.legs), first=legs[0], last=legs.at(-1);
    const route=j.mode==="walk"?"Walk only":legs.map(l=>recommending()?transitModeLabel(l):l.route_number||transitModeLabel(l)).join(" → ");
    const instant=(exact,window)=>window==null?exact:window.length===2&&window[0]===window[1]?window[0]:null;
    const start=includesWalk?j.depart_at:instant(first?.departure,first?.departure_window);
    const end=j.walks?instant(j.arrival,j.arrival_window):instant(last?.arrival,last?.arrival_window);
    const depart=datetimeInput(start), arrive=datetimeInput(displayArrival(end));
    const times=depart&&arrive?depart.slice(11)+"–"+(depart.slice(0,10)===arrive.slice(0,10)?arrive.slice(11):timeLocal(displayArrival(end))):"Time window";
    const duration=Number.isFinite(j.total_elapsed_seconds)?Math.ceil(j.total_elapsed_seconds/60)+" min · ":"";
    const option=add(select,"option",(i+1)+" · "+duration+times+" · "+route);
    option.value=String(i);
  });
  select.value=String(index);
}
$("journey-choice").addEventListener("change",()=>{
  const result=app.lastCheck,index=$("journey-choice").selectedIndex,journey=result?.journeys?.[index];
  if(!journey||app.busy||app.page!=="live")return;
  if(isMultimodal())showMultiOptionMap(journey,index,result.selected);
  else showOptionMap(journey,index,result.selected);
  setSheetExpanded(false);
  if(!$("journey-choice").getClientRects().length)$("view-evidence").focus({preventScroll:true});
});
function showJourneyContext(root,journey){
  const margin=scheduleMargin(journey,app.lastCheck?.arrive_by);
  if(margin)add(root,"p",margin,"deadline-margin");
  const legs=list(journey.legs);
  const missing=legs.filter(l=>l.geometry?.type!=="gtfs_shape").length;
  if(missing)add(root,"p",missing===legs.length?"No verified route line · see stop details":"Some route lines unavailable · see stop details","summary-mode small muted");
  const stops=journeyStops(journey);
  if(stops.length){
    const label=add(root,"label","Published departures at a stop","summary-technical stop-inspector");
    const select=add(label,"select");select.setAttribute("aria-label","Published departures at a stop");
    add(select,"option","Choose a bus stop").value="";
    for(const [i,stop] of stops.entries())add(select,"option",(i+1)+" · "+stop.name).value=String(i);
    select.addEventListener("change",()=>{
      const stop=stops[select.selectedIndex-1];select.value="";
      if(stop)openMapStop(stop,journey);
    });
  }
}
function journeyStops(journey){
  const stops=new Map();
  for(const leg of list(journey?.legs)){
    if((leg.mode||journey.mode||app.displayedJourneyMode)!=="bus")continue;
    for(const p of list(leg.geometry?.points)){
      if(typeof p.stop_id==="string"&&p.stop_id&&typeof p.name==="string"&&p.name.trim()&&boardPoint(p))
        stops.set(p.stop_id,p);
    }
  }
  return [...stops.values()];
}
function openMapStop(point,journey){
  if(app.pickSide||app.busy||app.page!=="live"||document.hidden||!available("bus"))return false;
  if(!walkTransfer.mapActive&&journey!==app.displayedJourney)return false;
  const stop=journeyStops(journey).find(s=>s.stop_id===point.stop_id&&s.lat===point.lat&&s.lon===point.lon);
  if(!stop)return false;
  clearBoardLive();setSearchCollapsed(false);$("stop-board-panel").open=true;
  $("stop-board-query").value=stop.name;
  const heading=$("stop-board-name");
  run("Checking published bus departures…",async()=>{
    await selectBoardStop(stop);
    // The loading message may be too short to scroll the title into place.
    if(document.activeElement===heading&&boardStop===stop&&app.page==="live")heading.scrollIntoView?.({block:"start"});
  });
  heading.focus();heading.scrollIntoView?.({block:"start"});
  return true;
}
function showOptionMap(journey,index,selected,comparison=false){
  if(comparison)$("journey-choices").hidden=true;else updateJourneyChoices(index);
  changeDisplayedJourney(journey,comparison?(selectedMode()==="bus"?"metro":"bus"):selectedMode());app.viewingAlternative=index!==selected||comparison;MAP?.setPlan(journey);
  const primaryLeg=list(journey.legs)[0],label=primaryLeg?.route_number?"Route "+primaryLeg.route_number:human(comparison?(selectedMode()==="bus"?"metro":"bus"):selectedMode())+" journey";
  $("journey-title").textContent=comparison?"Nearby alternative · "+label:label;
  $("journey-caption").textContent=app.viewingAlternative?"Schedule-only alternative · evidence target remains the original option":compactDecision(app.lastCheck?.decision);
  if(app.live&&app.liveSnapshot)renderMarkers();
  const legs=list(journey.legs),first=legs[0],last=legs.at(-1);
  const root=clear("journey-summary");badge(root,comparison?"NEARBY ALTERNATIVE · SCHEDULE ONLY":index===selected?"EVIDENCE TARGET":"ALTERNATIVE · SCHEDULE ONLY");
  const origin=txt(first?.from_stop_name,"Origin"),destination=txt(last?.to_stop_name,"Destination");
  const title=add(root,"div",null,"summary-route");add(title,"strong",origin+" → "+destination);
  add(root,"p","Estimated arrival · "+scheduleTime(last?.arrival,last?.arrival_window),"summary-estimate");
  add(root,"p","Scheduled departure · "+scheduleTime(first?.departure,first?.departure_window),"summary-boarding small");
  if(legs.length>1&&app.displayedJourneyMode==="bus")add(root,"p",legs.map(transitModeLabel).join(" → "),"summary-mode small muted");
  showJourneyContext(root,journey);
  const shapeLegs=legs.filter(leg=>leg.geometry?.type==="gtfs_shape").length;
  const geometryNote=shapeLegs===0?"Published route shape unavailable. Indexed stops only; no route line drawn.":shapeLegs===legs.length?"Scheduled GTFS route shape, not live road verification.":"Mixed: some published route shapes unavailable. Indexed stops only for those legs; no guessed line.";
  add(root,"p",String(legs.length)+" "+(legs.length===1?"leg":"legs")+" · "+geometryNote,"summary-technical small muted");updateControls();

}
function addMapOptionButtons(result){
  const records=Array.from($("schedule-output").querySelectorAll?.(".record-list > .record")||[]);
  list(result.journeys).forEach((j,i)=>{
    const card=records[i];if(!card)return;
    const btn=add(card,"button","Show option "+(i+1)+" on map","secondary");btn.type="button";
    btn.addEventListener("click",()=>{if(app.lastCheck===result){showOptionMap(j,i,result.selected);setSheetExpanded(false);}});
  });
}
function annotateChange(previous,current){
  const target=$("decision-change"),p=previous?.decision,c=current?.decision;
  target.hidden=true;target.textContent="";
  if(!p||!c)return;
  const oldStatus=human(p.state),newStatus=human(c.state);
  target.hidden=false;target.textContent=(oldStatus===newStatus?"Decision unchanged: "+newStatus:"Decision changed: "+oldStatus+" → "+newStatus)+
    (current.checked_at?". Checked "+dateTime(current.checked_at)+".":"")+
    " This comparison is only between the two checks in this session.";
}
function planResult(result,sent,prior=null){
  $("journey-choices").hidden=true;
  app.viewingAlternative=false;
  app.lastCheck=result;app.lastRequest=sent;app.compareResult=null;
  showDecision(result);showSchedule(result);showLive(result);showMemory(result);
  clear("compare-output");addMapOptionButtons(result);annotateChange(prior,result);
  const chosen=list(result.journeys)[result.selected]||null;
  $("journey-title").textContent=txt(result.decision?.title,chosen?"Scheduled journey":"No scheduled journey");
  $("journey-caption").textContent=chosen?"":txt(result.decision?.reason,"Service remains unverified.");
  if(chosen){
    showOptionMap(chosen,result.selected,result.selected);
    // Loaded saved trips may lack coordinates until actual geometry is known.
    const legs=list(chosen.legs),a=list(legs[0]?.geometry?.points)[0],b=list(legs.at(-1)?.geometry?.points).at(-1);
    if(!coord(app.origin)&&a)app.origin={...app.origin,lat:a.lat,lon:a.lon};
    if(!coord(app.destination)&&b)app.destination={...app.destination,lat:b.lat,lon:b.lon};
    updatePins();
  }else{changeDisplayedJourney(null,null);clear("journey-summary");MAP?.setPlan(null);}

  collapseForMap();updateControls();
  if(chosen){if(typeof requestAnimationFrame==="function")requestAnimationFrame(()=>MAP?.reset());else MAP?.reset();}
  if(app.live&&app.liveSnapshot)renderMarkers();
}
function multiModeLabel(mode){
  return mode==="walk"?"Walk only":mode==="mixed"?"Bus + Metro":mode==="metro"?"Metro + walk":"Bus + walk";
}
function transitModeLabel(leg){
  const label=leg.mode==="metro"?"Metro":"Bus";
  return label+(leg.route_number&&String(leg.route_number).toLowerCase()!==label.toLowerCase()?" "+txt(leg.route_number):"");
}
function sameStopBusWait(journey){
  const legs=list(journey?.legs),t=obj(journey?.transfer);
  if(t.kind!=="same_stop_wait"||legs.length!==2||legs.some(l=>l.mode!=="bus")||typeof t.from_stop_id!=="string"||!t.from_stop_id||t.from_stop_id!==t.to_stop_id||legs[0].to_stop_id!==t.from_stop_id||legs[1].from_stop_id!==t.to_stop_id)return null;
  return {...t,stop_name:txt(legs[0].to_stop_name,txt(legs[1].from_stop_name,"Indexed transfer stop"))};
}
function multiJourneyLabel(journey){
  const exact=list(journey.walks).length===2&&journey.walks.every(w=>w.type==="exact_indexed_stop");
  const label=exact&&journey.mode!=="mixed"?human(journey.mode):multiModeLabel(journey.mode);
  return label+(sameStopBusWait(journey)||journey?.transfer?.kind==="walking_stop_change"?" · 1 bus change":"");}
function multiSteps(journey){
  const walks=list(journey.walks),legs=list(journey.legs),transfers=walks.filter(w=>w.kind==="transfer");
  const steps=walks.filter(w=>w.kind==="access"||w.kind==="direct").map(w=>({walk:w})),wait=sameStopBusWait(journey);
  legs.forEach((leg,index)=>{
    steps.push({leg});
    if(index<legs.length-1&&wait)steps.push({wait});else if(index<legs.length-1&&transfers[index])steps.push({walk:transfers[index]});
  });
  steps.push(...walks.filter(w=>w.kind==="egress").map(w=>({walk:w})));
  return steps;
}
function multiStepLabel(step){
  if(step.wait)return "Change bus at same stop";
  if(step.walk?.kind==="direct")return "Direct walk";
  if(step.walk){if(step.walk.type==="exact_indexed_stop")return step.walk.kind==="access"?"Boarding point":"Alighting point";return step.walk.kind==="transfer"?"Transfer walk":step.walk.kind==="access"?"Access walk":"Egress walk";}
  return transitModeLabel(step.leg||{});
}
function rideMinutes(leg){
  // Paired ends of a frequency window refer to the same scheduled run.
  const start=asDate(leg.departure??leg.departure_window?.[0]),end=asDate(leg.arrival??leg.arrival_window?.[0]);
  return start&&end&&end>=start?Math.ceil((end-start)/60000):null;
}
function routeDistance(m){
  return m>=1000?Number((m/1000).toFixed(2))+" km":Math.round(m)+" m";
}
function rideDistance(leg){
  const geometry=leg.geometry;
  return geometry?.type==="gtfs_shape"&&Number.isFinite(geometry.distance_m)&&geometry.distance_m>0?
    routeDistance(geometry.distance_m):null;
}
function stepSummary({walk,leg,wait}){
  if(wait)return "Change bus";
  if(leg){
    const minutes=rideMinutes(leg);
    return [transitModeLabel(leg),rideDistance(leg),minutes===null?null:minutes+" min"].filter(Boolean).join(" · ");
  }
  if(walk.type==="exact_indexed_stop")return walk.kind==="access"?"At boarding stop":"At alighting stop";
  const seconds=walk.mapped_walk_seconds??walk.estimated_seconds;
  return [walk.kind==="transfer"?"Change on foot":"Walk",Number.isFinite(walk.distance_m)?routeDistance(walk.distance_m):null,
    Number.isFinite(seconds)?Math.ceil(seconds/60)+" min":null].filter(Boolean).join(" · ");
}
function multiWalkCard(parent,walk){
  const el=add(parent,"div",null,"multimodal-step");
  el.dataset.mode="walk";
  const label=multiStepLabel({walk});
  add(el,"strong",label,"multimodal-mode");
  if(walk.from?.name||walk.to?.name)add(el,"p",txt(walk.from?.name,"Point")+" → "+txt(walk.to?.name,"Point"));
  if(walk.type==="exact_indexed_stop"){
    add(el,"p","Exact indexed stop coordinate. No walking path claimed; physical boarding and entrance unverified.","tiny muted");
    if(walk.station_access_allowance_seconds>0)add(el,"p",Math.ceil(walk.station_access_allowance_seconds/60)+" min assumed for station "+walk.station_access_kind+".","small");
    return;
  }
  const seconds=walk.mapped_walk_seconds??walk.estimated_seconds;
  const estimate=Number.isFinite(seconds)?Math.ceil(seconds/60)+" min estimated":null;
  const distance=Number.isFinite(walk.distance_m)?Math.round(walk.distance_m)+" m mapped path":null;
  const timeframe=walk.departure||walk.arrival?scheduleTime(walk.departure,walk.departure_window)+" → "+scheduleTime(walk.arrival,walk.arrival_window):null;
  add(el,"p",[estimate,distance,timeframe].filter(Boolean).join(" · "),"small muted");
  if(Number.isFinite(walk.origin_snap_m)||Number.isFinite(walk.destination_snap_m))add(el,"p","Path endpoint offsets: "+[walk.origin_snap_m,walk.destination_snap_m].map(m=>Number.isFinite(m)?Math.round(m)+" m":"unknown").join(" / ")+". Exact access not verified.","tiny muted");
  if(isAutoPoint()&&Number.isFinite(walk.assumed_gap_seconds)&&walk.assumed_gap_seconds>0)add(el,"p",walk.assumed_gap_seconds+" s assumed endpoint-gap time included in elapsed estimate. No connector path shown.","tiny muted");
  if(Number.isFinite(walk.station_access_allowance_seconds)&&walk.station_access_allowance_seconds>0)add(el,"p","Station entry/exit unverified; "+Math.ceil(walk.station_access_allowance_seconds/60)+" min assumed in elapsed timing. Mapped outdoor path only.","tiny muted");
  if(walk.station_access_note)add(el,"p",walk.station_access_note,"tiny muted");
  add(el,"p",txt(walk.note,"Estimated mapped pedestrian path; accessibility and precise walking time are not guaranteed."),"tiny muted");
  sourceLinks(el,[walk.evidence?.source,walk.evidence?.source_url]);
}
function multiBusWaitCard(parent,wait){
  const el=add(parent,"div",null,"multimodal-step bus-transfer-wait");el.dataset.mode="wait";
  add(el,"strong","Change bus at same indexed stop","multimodal-mode");add(el,"p",wait.stop_name,"route-name");
  const buffer=Number.isFinite(wait.buffer_seconds)&&wait.buffer_seconds>=300?wait.buffer_seconds:null;
  const seconds=Number.isFinite(wait.actual_minimum_wait_seconds)&&wait.actual_minimum_wait_seconds>=300?wait.actual_minimum_wait_seconds:null;
  if(seconds!==null)add(el,"p","Minimum schedule-estimated wait: "+Math.floor(seconds/60)+" min"+(seconds%60?" "+Math.round(seconds%60)+" s":""),"small");
  kv(el,[["Latest first bus arrival",wait.departure?scheduleTime(wait.departure,null):null],["Earliest next bus departure",wait.arrival?scheduleTime(wait.arrival,null):null],["Planning buffer",buffer!==null?Math.floor(buffer/60)+" min"+(buffer%60?" "+Math.round(buffer%60)+" s":"")+" minimum (at least 5 min assumed)":"Unknown"]]);
  add(el,"p","Wait at the same stop; no mapped transfer walk is claimed. Published timing and connection are not guaranteed.","tiny muted");
  if(wait.note)add(el,"p",wait.note,"tiny muted");
}
function multiTransitCard(parent,leg){
  const el=add(parent,"div",null,"multimodal-step");el.dataset.mode=leg.mode==="metro"?"metro":"bus";
  add(el,"strong",transitModeLabel(leg),"multimodal-mode");
  const minutes=rideMinutes(leg),distance=rideDistance(leg);
  const timing=leg.timing_basis==="schedule_approximate"?" min · approximate timetable":" min scheduled";
  add(el,"p",[minutes===null?null:minutes+timing,distance?distance+" along the published shape":"Route distance unavailable"].filter(Boolean).join(" · "),"small muted");
  if(leg.route_name)add(el,"p",leg.route_name,"route-name");
  stopTimeline(el,[[txt(leg.from_stop_name,txt(leg.from_stop_id,"Origin stop")),"Depart · "+scheduleTime(leg.departure,leg.departure_window)],
    [txt(leg.to_stop_name,txt(leg.to_stop_id,"Destination stop")),"Arrive · "+scheduleTime(leg.arrival,leg.arrival_window)]]);
  if(leg.note)add(el,"p",leg.note,"tiny muted");
  if(leg.geometry?.type)add(el,"p",leg.geometry.type==="gtfs_shape"?txt(leg.geometry.note,"Published timetable shape, not a live vehicle path."):"Published route shape unavailable. Indexed stops only; no route line drawn.","tiny muted");
}
function decisionIndices(result){
  const journeys=list(result?.journeys),valid=i=>Number.isInteger(i)&&i>=0&&i<journeys.length;
  const decision=obj(result?.decision);
  return {recommended:valid(decision.recommended_index)?decision.recommended_index:null,
    scheduleBest:valid(decision.schedule_best_index)?decision.schedule_best_index:valid(result?.selected)?result.selected:null};
}
// Do not display an estimated arrival earlier than its conservative bound
// just because the card uses minute precision. The API keeps full instants.
function displayArrival(value){
  const date=asDate(value);
  return recommending()&&date?new Date(Math.ceil(date.getTime()/60000)*60000).toISOString():value;
}
function pointArrivalText(journey){
  const win=journey.arrival_window;
  if(Array.isArray(win)&&win.length===2&&win[0]!==win[1])
    return scheduleTime(null,[win[0],displayArrival(win[1])]);
  return scheduleTime(displayArrival(journey.arrival||win?.[1]),null);
}
function showMultiOptionMap(journey,index,selected){
  updateJourneyChoices(index);
  changeDisplayedJourney(journey,"multimodal");app.viewingAlternative=index!==selected;MAP?.setPlan(journey);
  $("journey-title").textContent=multiJourneyLabel(journey);
  const ranking=decisionIndices(app.lastCheck);
  const category=index===ranking.recommended?(recommending()?"Fastest supported · ":"Recommended · "):ranking.recommended===null?"For review · ":"Alternative · ";
  const due=journey.scheduled_deadline_status==="schedule_suggests_within_deadline"?"Within deadline estimate":journey.scheduled_deadline_status==="schedule_suggests_after_deadline"?"After deadline estimate":journey.mode==="walk"?"Mapped walk":isAutoPoint()?"Schedule only":"Estimated timing";
  $("journey-caption").textContent=category+"Option "+(index+1)+" · "+due+(app.lastCheck?.coverage?.search_truncated?" · partial search":"")+" · arrival unverified";
  const root=clear("journey-summary");
  const title=add(root,"div",null,"summary-route");add(title,"strong",txt(app.origin?.name,"From")+" → "+txt(app.destination?.name,"To"));
  const elapsed=Number.isFinite(journey.total_elapsed_seconds)?Math.ceil(journey.total_elapsed_seconds/60)+" min total · ":"";
  add(root,"p",elapsed+"Estimated arrival · "+pointArrivalText(journey),"summary-estimate");
  if(recommending()){
    const first=journey.legs[0];
    if(first){
      const timing=first.timing_basis==="schedule_approximate"?"Approx. ":"";
      add(root,"p","Board "+transitModeLabel(first)+" · "+timing+scheduleTime(first.departure,first.departure_window),"summary-boarding");
    }
    if(ranking.recommended===null)add(root,"p",app.lastCheck.decision.reason,"small muted");
  }
  showJourneyContext(root,journey);
  add(root,"p",multiSteps(journey).map(stepSummary).join(" → "),"summary-mode small muted");
  const gaps=list(journey.walks).flatMap(w=>[w.origin_snap_m,w.destination_snap_m]).filter(m=>Number.isFinite(m)&&m>0);
  if(gaps.length)add(root,"p","Mapped walks exclude unverified gaps ("+gaps.map(m=>m+" m").join(", ")+"). Total includes gap allowances"+(journey.legs.length?" and waits.":"."),"tiny muted");
  else if(recommending()&&journey.legs.length)add(root,"p","Total includes scheduled waits, walks and changes.","small muted");
  add(root,"p","Requested departure · "+scheduleTime(journey.depart_at,null)+(app.lastCheck?.coverage?.search_truncated?" · partial search":"")+" · arrival unverified","summary-technical small muted");
  if(!recommending()&&list(journey.legs).some(leg=>leg.geometry?.type!=="gtfs_shape"))add(root,"p",isAutoPoint()?"Some route shapes unavailable; indexed stops shown.":"Published route shape unavailable for one or more legs; indexed stops only, no guessed transit line.","summary-technical small muted");
  if(adaptedPoint()){const labels=["origin","destination"].map(side=>app[side]?.access_point&&app.pointLandmarks[side]?txt(app.pointLandmarks[side].name)+" ("+Math.round(app[side].access_shift_m)+" m straight-line shift)":null).filter(Boolean);add(root,"p","Original landmark: "+labels.join(" · ")+" — gaps excluded from route and timing. Entrances unverified.","access-gap-note");}updateControls();
  if(typeof requestAnimationFrame==="function")requestAnimationFrame(()=>MAP?.reset());else MAP?.reset();
}
function showMultiSchedule(result){
  const el=output("schedule-output"),journeys=list(result.journeys);
  add(el,"h3","Journey options","subheading");
  add(el,"p","Compare supported options from available schedule and pedestrian evidence. Walking times and representative-place access are estimates; do not assume accessible crossings or guaranteed arrivals.","small muted");
  if(!journeys.length)add(el,"p","No supported complete journey was returned for these points.","empty");
  const ranking=decisionIndices(result);
  for(const [index,j] of journeys.entries()){
    const card=add(el,"article",null,"record multimodal-option");
    add(card,"h3","Option "+(index+1)+" · "+multiJourneyLabel(j));
    if(index===ranking.scheduleBest&&!recommending())badge(card,"SCHEDULE BEST");
    if(index===ranking.recommended)badge(card,recommending()?"FASTEST SUPPORTED":isAutoPoint()?"SCHEDULE ESTIMATE":"RECOMMENDED");
    const assessment=list(result.decision?.candidate_assessments).find(a=>a.index===index);
    if(assessment){
      kv(card,[["Deadline",assessment.deadline_status?human(assessment.deadline_status):null],
        ["Live evidence",assessment.live_state?human(assessment.live_state):null],
        ["Reported disruption",assessment.disrupted===true?"Yes":null]]);
    }
    if(Number.isFinite(j.total_elapsed_seconds))add(card,"p",Math.ceil(j.total_elapsed_seconds/60)+" min from requested departure","route-name");
    add(card,"p","Estimated arrival: "+pointArrivalText(j),"route-name");
    if(j.scheduled_deadline_status&&j.scheduled_deadline_status!=="not_requested")add(card,"p","Deadline: "+human(j.scheduled_deadline_status),"tiny muted");
    for(const step of multiSteps(j)){
      if(step.wait)multiBusWaitCard(card,step.wait);else if(step.walk)multiWalkCard(card,step.walk);else multiTransitCard(card,step.leg);
    }
    if(j.transfer&&!sameStopBusWait(j)){
      if(j.transfer.note)add(card,"p",j.transfer.note,"tiny muted");
      if(j.transfer.facility)add(card,"p","Transfer: "+txt(j.transfer.facility),"tiny muted");
      if(Number.isFinite(j.transfer.buffer_seconds))add(card,"p","Transfer buffer: "+Math.ceil(j.transfer.buffer_seconds/60)+" min.","tiny muted");
      if(isAutoPoint()&&Number.isFinite(j.transfer.actual_wait_seconds))add(card,"p","Estimated wait after mapped transfer: "+Math.floor(j.transfer.actual_wait_seconds/60)+" min.","tiny muted");
      sourceLinks(card,[j.transfer.source]);
    }
    const button=add(card,"button","Show option "+(index+1)+" on map","secondary multimodal-view-map");button.type="button";
    button.addEventListener("click",()=>{showMultiOptionMap(j,index,result.selected);setSheetExpanded(false);});
  }
  for(const note of list(result.notes))if(typeof note==="string")add(el,"p",note,"tiny muted");
  if(typeof result.coverage==="string")add(el,"p",result.coverage,"tiny muted");
  if(result.coverage?.search_truncated===true)add(el,"p","Search stopped at its work/time limit; other supported routes may exist.","notice");
  for(const mode of ["bus","metro"]){
    const info=obj(result.evidence?.[mode]);if(info.source)sourceLinks(el,[info.source]);
  }
  const source=["bus","metro"].filter(m=>result.evidence?.[m]?.pinned_schedule===true)
    .map(m=>m==="bus"?"TGSRTC":"community metro");
  const schedule=source.length?source.join(" / ")+" via reclaim.city. ":"Local GTFS timetable. ";
  add(el,"p",schedule+"Pedestrian geometry © OpenStreetMap contributors.","tiny muted");
}
function multimodalResult(result,sent){
  $("journey-choices").hidden=true;
  clearStress("point-stress-output");app.viewingAlternative=false;
  app.lastCheck=result;app.lastRequest=sent;app.compareResult=null;
  const journeys=list(result.journeys);
  const ranking=decisionIndices(result);
  const index=ranking.recommended??ranking.scheduleBest??(journeys.length?0:null);
  const decision=output("decision-output");
  add(decision,"h3",txt(result.decision?.title,index===null?"No supported route":"Review estimated journey"));
  add(decision,"p",txt(result.decision?.reason,txt(result.message,index===null?"No verified door-to-door routing option is available for these points.":"Schedules and mapped walking paths are estimates, not guaranteed arrival.")));
  if(result.decision?.next_step)add(decision,"p",result.decision.next_step,"next");
  if(recommending()&&journeys.length>1){
    const listEl=add(decision,"ol",null,"option-comparison");
    for(const journey of journeys){
      const total=Math.ceil(journey.total_elapsed_seconds/60);
      const walking=Math.ceil(journey.total_walk_estimated_seconds/60);
      const change=journey.transfers?"one change":"direct";
      const late=journey.scheduled_deadline_status==="schedule_suggests_after_deadline";
      const label=journey.mode==="walk"?"Walk only · "+total+" min":
        journey.legs.map(transitModeLabel).join(" → ")+" · "+total+" min · "+change+(walking?" · "+walking+" min walking":"");
      add(listEl,"li",label+(late?" · after deadline":""));
    }
  }else if(!recommending()&&(ranking.scheduleBest!==null||ranking.recommended!==null)){
    kv(decision,[["Schedule best",ranking.scheduleBest!==null?"Option "+(ranking.scheduleBest+1):"None"],
      [isAutoPoint()?"Schedule estimate":"Recommended",ranking.recommended!==null?"Option "+(ranking.recommended+1):"No supported recommendation"]]);
    if(ranking.recommended!==null&&ranking.scheduleBest!==null&&ranking.recommended!==ranking.scheduleBest)add(decision,"p","Recommendation differs from the published timetable's fastest estimate. It is still not a live arrival guarantee.","notice");
  }
  showMultiSchedule(result);
  const liveOut=output("live-output");
  add(liveOut,"p",isAutoPoint()?"Schedule-only planner. The separate live bus map layer, if enabled, shows route observations only; it does not verify a journey or arrivals.":"Live community evidence, if explicitly requested, describes individual transit legs in the considered options. It does not verify pedestrian access, transfers or arrival. Metro evidence is not a live train location.","small muted");
  const candidateRows=list(result.candidate_evidence);
  const checked=candidateRows.length?candidateRows:list(result.live_evidence?.legs).map(e=>({...e,candidate_index:result.selected}));
  if(!checked.length)add(liveOut,"p","No live per-leg evidence was requested or available.","empty");
  for(const entry of checked){
    const part=add(liveOut,"article",null,"record");
    const leg=list(journeys[entry.candidate_index]?.legs)[entry.leg_index];
    add(part,"h3",(Number.isInteger(entry.candidate_index)?"Option "+(entry.candidate_index+1)+" · ":"")+(Number.isInteger(entry.leg_index)?"Leg "+(entry.leg_index+1)+" · ":"")+(entry.mode==="metro"?"Metro advisory":leg?transitModeLabel(leg):"Bus")+(!leg?.route_number&&entry.mode!=="metro"?" · Route number unavailable":""));
    if(entry.candidate_index===ranking.scheduleBest)badge(part,"SCHEDULE BEST");
    if(entry.candidate_index===ranking.recommended)badge(part,"RECOMMENDED");
    liveCards(part,entry.evidence,false,leg?[leg]:[]);
  }
  showPointMemory(result);
  clear("compare-output");$("decision-change").hidden=true;
  if(index!==null){
    showMultiOptionMap(journeys[index],index,result.selected);updatePins();
  }else{
    changeDisplayedJourney(null,null);MAP?.setPlan(null);clear("journey-summary");
    $("journey-title").textContent=txt(result.decision?.title,"No supported journey");
    $("journey-caption").textContent=txt(result.decision?.reason,txt(result.message,"Try different points, time or a single transport mode."));
    if(result.decision?.next_step)add($("journey-summary"),"p",result.decision.next_step,"small");
    const side=result.decision?.edit_endpoint;
    if(recommending()&&["origin","destination"].includes(side)){
      const label=side==="origin"?"From":"To";
      const change=add($("journey-summary"),"button","Change "+label+" point","secondary");
      change.type="button";change.addEventListener("click",()=>{
        setSheetExpanded(false);setSearchCollapsed(false);$(side+"-query").focus();
      });
    }
    const edit=add($("journey-summary"),"button","Change departure time","secondary");
    edit.type="button";edit.addEventListener("click",()=>{
      setSearchCollapsed(false);$("trip-options").open=true;$("depart-at").focus();
    });
    if(adaptedPoint())savedGapNote($("journey-summary"),{origin:app.origin,destination:app.destination,...pointScopePayload()});
    if(transportFilter()!=="metro"&&available("bus")&&app.state?.walking_available&&(app.pointLandmarks.origin||app.pointLandmarks.destination)){const b=add($("journey-summary"),"button","Choose mapped access points","secondary");b.type="button";b.addEventListener("click",()=>{setSheetExpanded(false);setSearchCollapsed(false);$(app.pointLandmarks.origin?"access-origin":"access-destination").focus();});}
    updatePins();
  }
  collapseForMap();updateControls();
}
function autoPointResult(result,sent){
  const journeys=list(result.journeys),valid=i=>Number.isInteger(i)&&i>=0&&i<journeys.length;
  const selected=valid(result.selected)?result.selected:null,recommended=valid(result.recommended_index)?result.recommended_index:null;
  if(result.network!=="bus_only"||result.live_requested!==false||result.saved_profile!==false)throw new Error("Unexpected automatic bus planning scope.");
  const noOption=result.status==="partial_no_option"?"Search incomplete · try another time or mapped access point":result.status==="unavailable"?"Local planning data unavailable":"No supported journey";
  const title=journeys.length?(recommended===null&&result.arrive_by?"No checked journey fits deadline":"Schedule-based journey options"):noOption;
  const reason=journeys.length?(recommended===null&&result.arrive_by?"All returned estimates arrive after the chosen deadline.":"Published bus times and mapped pedestrian estimates, not guaranteed arrivals."):txt(result.reason,"No complete verified option was returned; this does not show service is absent.");
  multimodalResult({...result,selected,decision:{title,reason,schedule_best_index:selected,recommended_index:recommended}},sent);
}
async function check(remember=false,forceLive=false,stress=false){
  if(stress&&(selectedMode()!=="auto_point_bus"||app.live||remember||forceLive))return;
  clearStress("point-stress-output");
  if(isAutoPoint()&&app.live)stopLive("");
  clearWalkTransferResults();clearBoardPath();const req=planInputs(forceLive);
  if(remember&&(!canRemember()||!["check","check-point-commute"].includes(req.endpoint)))throw new Error(isMultimodal()?"Run a saved point commute check first.":"Run an eligible fresh saved direct-bus check first.");
  if(remember)req.payload.remember=true;
  const previous=app.lastCheck,scopeVersion=app.scopeVersion,stressGeneration=pointStressGeneration;
  try{const result=req.endpoint==="recommend"?await readSearch(req.endpoint,req.payload):
      await api(req.endpoint,stress?{...req.payload,stress:true}:req.payload);
    if(!result)return;
    if(req.endpoint==="check-point-commute"&&result.point_commute&&((result.point_commute.revision&&app.activeSaved?.revision&&result.point_commute.revision!==app.activeSaved.revision)||!profilePointMatch(result.point_commute))){
      throw new Error("The saved point commute changed. Reopen it from Saved before checking again.");
    }
    if(["recommend","auto-point-bus"].includes(req.endpoint)){
      // An offline recommendation can finish while the tab is in the
      // background. Keep the visible-tab rule for the separate delay pilot.
      if(!isAutoPoint()||scopeVersion!==app.scopeVersion||app.page!=="live"||
        (req.endpoint!=="recommend"&&document.hidden)||(stress&&stressGeneration!==pointStressGeneration))return;
      let current;try{current=planInputs();}catch{return;}
      if(current.endpoint!==req.endpoint||JSON.stringify(current.payload)!==JSON.stringify(req.payload))return;
      if(req.endpoint==="recommend")multimodalResult(result,req);
      else autoPointResult(result,req);
      if(stress){renderStress("point-stress-output",result);if(ownsFocus(runFocus))setSheetExpanded(true);else $("view-evidence").textContent="View delay comparison";}
    }else if(["multimodal","check-point-commute"].includes(req.endpoint))multimodalResult(result,req);else planResult(result,req,previous);}
  catch(e){if(stress&&(scopeVersion!==app.scopeVersion||stressGeneration!==pointStressGeneration||app.page!=="live"||document.hidden))return;clearPlan();throw e;}
}
async function compareMode(){
  if(!app.lastCheck||!coord(app.origin)||!coord(app.destination))throw new Error("Complete a journey check with coordinates first.");
  const mode=selectedMode()==="bus"?"metro":"bus",origin=app.requestedPins.origin||coord(app.origin),destination=app.requestedPins.destination||coord(app.destination);
  const start=await api("nearby",{mode,lat:origin.lat,lon:origin.lon,limit:3});
  const finish=await api("nearby",{mode,lat:destination.lat,lon:destination.lon,limit:3});
  const el=clear("compare-output");
  const from=list(start.candidates),to=list(finish.candidates);
  add(el,"p","Pick alternative-mode stops. These distances are straight-line from your selected points, not travel/walking times; verify access independently.","small muted");
  if(!from.length||!to.length){add(el,"p","No nearby alternate-mode stops in the local index.");return;}
  const selects=[];
  for(const [label,candidates] of [["Alternative origin",from],["Alternative destination",to]]){
    const l=add(el,"label",label),select=add(l,"select");select.setAttribute("aria-label",label);
    for(const [i,c] of candidates.entries()){const o=add(select,"option",txt(c.name)+" · "+Math.round(c.distance_m)+" m straight-line");o.value=String(i);}
    selects.push(select);
  }
  const b=add(el,"button","Check "+human(mode)+" alternative (schedule only)","secondary");b.type="button";
  b.addEventListener("click",()=>run("Checking independent alternative…",async()=>{
    const a=from[Number(selects[0].value)],z=to[Number(selects[1].value)];
    if(!a||!z||a.stop_id===z.stop_id)throw new Error("Choose two distinct alternate stops.");
    const result=await api("plan",{mode,origin_id:a.stop_id,destination_id:z.stop_id,depart_at:$("depart-at").value+"+05:30",...($("arrive-by").value?{arrive_by:$("arrive-by").value}:{}),max_transfers:Number($("max-transfers").value),live:false});
    app.compareResult=result;let out=el.querySelector?.(".compare-result");if(!out)out=add(el,"div",null,"compare-result");else out.replaceChildren();
    decisionCard(out,result.decision);
    scheduleCards(out,list(result.journeys),null,result.deadline_excluded);
    const j=list(result.journeys)[result.selected];
    if(j){const map=add(out,"button","View alternative on map","secondary");map.type="button";map.addEventListener("click",()=>showOptionMap(j,-1,result.selected,true));}
  }));
}
function expandLiveInfo(expanded){
  if(expanded&&compactSheetLayout())setSearchCollapsed(true);
  if(!expanded&&$("live-info-content").contains?.(document.activeElement))$("live-info-toggle").focus?.({preventScroll:true});
  $("live-info").dataset.expanded=String(expanded);
  $("live-info-content").hidden=!expanded;$("live-info-toggle").setAttribute("aria-expanded",String(expanded));
  syncJourneySheetVisibility();
}
function selectedBusRoutes(){
  const journey=app.displayedJourney,mode=app.displayedJourneyMode;if(!journey||!app.lastCheck||!["bus","multimodal"].includes(mode))return [];
  const legs=list(journey.legs).filter(l=>mode==="bus"||l.mode==="bus");return [...new Set(legs.map(l=>l.route_id).filter(id=>typeof id==="string"&&id.length))].slice(0,10);
}
function displayedScope(journey,mode){return journey?JSON.stringify([mode,list(journey.legs).map(l=>[l.mode,l.route_id,l.trip_id,l.service_date,l.from_stop_id,l.from_sequence,l.to_stop_id,l.to_sequence,l.departure,l.departure_window])]):"";}
function changeDisplayedJourney(journey,mode){if(displayedScope(app.displayedJourney,app.displayedJourneyMode)!==displayedScope(journey,mode))resetLiveScope();app.displayedJourney=journey;app.displayedJourneyMode=mode;}
function liveCount(value){return Number.isSafeInteger(value)&&value>=0;}
function liveIdentityDetail(data){
  const total=data?.observed_count,unknown=data?.unknown_route_count;
  const counts=obj(data?.route_identity_counts),reported=counts.reported_route,resolved=counts.indexed_trip_route;
  if(![total,unknown,reported,resolved,counts.unknown].every(liveCount)||
     counts.unknown!==unknown||reported+resolved+unknown!==total||!total)return null;
  return {summary:(reported+resolved)+" of "+total+" fresh area observations linked to the schedule.",
    basis:"Identity basis: "+reported+" reported route ID"+(reported===1?"":"s")+", "+resolved+" exact indexed-trip lookup"+(resolved===1?"":"s")+"."};
}
function liveHealthDetail(value){
  const health=obj(value),provider=obj(health.provider),positions=obj(health.positions);
  // Allow-list only known diagnostic states. Never print raw provider payloads
  // or infer Hyderabad coverage from unfiltered statewide entity counts.
  if(!["healthy","degraded","unavailable"].includes(health.status))return "";
  const providerLabels={accepted:"Provider status fresh.",unavailable:"Provider status unavailable.",malformed:"Provider status invalid.",unhealthy:"Provider reports an outage or error.",stale:"Provider status stale.",future_dated:"Provider status timestamp too far ahead."};
  const positionLabels={unavailable:"Position feed unavailable.",malformed:"Position feed invalid.",provider_rejected:"Position feed not accepted.",stale:"Position feed stale.",future_dated:"Position feed timestamp too far ahead.",out_of_sync:"Position feed and provider status out of sync.",version_unknown:"Position feed version unavailable.",version_mismatch:"Position feed version differs from the local schedule."};
  const label=(dict,key)=>typeof key==="string"&&Object.hasOwn(dict,key)?dict[key]:"";
  return [label(providerLabels,provider.state),label(positionLabels,positions.state)].filter(Boolean).join(" ");
}
function liveFeedAge(age){
  if(!Number.isSafeInteger(age))return "";
  return age<0?"Feed timestamp "+Math.abs(age)+"s ahead at check. ":"Feed age "+age+"s at check. ";
}
function setLiveSourceContext(text=""){
  const el=$("live-source-context");el.textContent=text;el.hidden=!text;
}
function showSnapshot(data){
  const el=$("live-info");el.hidden=false;
  const freshFeed=data?.status==="fresh_observations",routeMatching=freshFeed&&data.static_version_match===true;
  clearMarkerInfo();app.liveSnapshot=routeMatching?data:null;app.markerPage=0;renderMarkers();
  const markers=filteredMarkers().length;
  el.dataset.live=routeMatching&&markers>0?"fresh":"unavailable";
  $("live-info-title").textContent=!freshFeed?"Live source unavailable":!routeMatching?"Route matching unavailable":markers?markers+" route observations":"No route matches · service unknown";
  const age=liveFeedAge(data?.age_seconds),checked=liveCount(data?.checked_at)&&data.checked_at>0&&data.checked_at<=8640000000000?"Checked "+dateTime(data.checked_at)+".":"";
  const health=liveHealthDetail(data?.source_health),coverage=routeMatching?liveIdentityDetail(data):null;
  const body=$("live-info-body");
  if(!freshFeed){
    body.textContent=txt(data?.reason,"Stale or unavailable observations are removed; current service is unknown.")+(health?" "+health:"");
  }else{
    body.textContent="Feed timestamp fresh. "+age;
    if(!routeMatching){
      body.textContent+="Feed and indexed route version could not be matched. No markers displayed; current service is unknown.";
    }else{
      if(coverage)body.textContent+=coverage.summary+" ";
      if(liveCount(data.unknown_route_count)&&liveCount(data.observed_count)&&data.unknown_route_count>0&&data.unknown_route_count<=data.observed_count)body.textContent+=data.unknown_route_count+" of "+data.observed_count+" fresh observations had no indexed route association; not displayed. ";
      body.textContent+=markers?"Matched route observations, not service or arrival confirmation.":"No route matches. This does not mean buses are not running; current service is unknown.";
      if(data.truncated===true)body.textContent+=" Display limited; further observations may exist.";
    }
  }
  // Keep check metadata and identity provenance in the existing observation
  // inspector. The expanded panel's first screen answers the user's question.
  setLiveSourceContext([checked,freshFeed?health:"",coverage?.basis].filter(Boolean).join(" "));
}
function markerAge(marker){
  return Number.isInteger(marker.age_seconds)?(marker.age_seconds<0?"source timestamp "+Math.abs(marker.age_seconds)+"s ahead of check":marker.age_seconds+"s old at check"):"age unavailable";
}
// Match backend Hyderabad bounds and integer freshness; map and keyboard
// choices must expose exactly the same selected-route observations.
function validSelectedMarker(p){
  return p?.association==="selected_route"&&typeof p.route_id==="string"&&p.route_id.length>0&&p.route_id.length<=256&&
    typeof p.lat==="number"&&Number.isFinite(p.lat)&&p.lat>=17.2&&p.lat<=17.7&&
    typeof p.lon==="number"&&Number.isFinite(p.lon)&&p.lon>=78.2&&p.lon<=78.7&&
    Number.isInteger(p.age_seconds)&&p.age_seconds>=-30&&p.age_seconds<=90;
}
function filteredMarkers(){
  if(app.liveSnapshot?.status!=="fresh_observations"||app.liveSnapshot.static_version_match!==true)return [];
  const routes=new Set(selectedBusRoutes());
  return list(app.liveSnapshot.observations).slice(0,10000).filter(p=>validSelectedMarker(p)&&routes.has(p.route_id)).map(p=>{
    const publicRoute=routeCatalogEntry(p);return {...p,route_number:publicRoute.route_number,route_name:publicRoute.route_name};
  });
}
function routeCatalogEntry(marker){
  const catalog=obj(app.liveSnapshot?.route_catalog),id=marker?.route_id;
  return typeof id==="string"&&Object.hasOwn(catalog,id)?obj(catalog[id]):{};
}
function markerRouteTitle(marker){
  const entry=routeCatalogEntry(marker);
  return typeof entry.route_number==="string"&&entry.route_number.trim()?"Route "+entry.route_number:"Route number unavailable";
}
function clearMarkerInfo(restoreInvoker=false){
  const el=$("marker-info"),wasSelected=!el.hidden,invoker=app.markerInvoker;
  const restore=restoreInvoker===true&&wasSelected&&invoker?.generation===app.markerListGeneration&&$("marker-list").contains?.(invoker.button);
  // Show the same snapshot's list before restoring focus; a refreshed or
  // detached row is never a restoration target.
  if(wasSelected&&!restore&&(document.activeElement===el||el.contains?.(document.activeElement)))$("live-info-toggle").focus();
  app.markerInvoker=null;
  el.hidden=true;el.replaceChildren();
  $("live-feed-details").hidden=false;
  $("live-info-toggle").removeAttribute("aria-label");
  $("live-info").dataset.markerSelected="false";
  if(wasSelected){
    if(restore){expandLiveInfo(true);invoker.button.focus?.({preventScroll:true});}
    else expandLiveInfo(false);
  }
  return !!restore;
}
function renderMarkers(pageOnly=false){
  const markers=filteredMarkers(),pages=Math.max(1,Math.ceil(markers.length/15));
  app.markerPage=Math.min(pages-1,Math.max(0,app.markerPage));
  const root=$("marker-list"),active=document.activeElement;
  const movePageFocus=pageOnly&&(active===$("marker-prev")||active===$("marker-next"));
  // Never leave focus on a replaced row or a page control disabled by refresh.
  if(root.contains?.(active)||(!pageOnly&&((active===$("marker-prev")&&app.markerPage===0)||(active===$("marker-next")&&app.markerPage>=pages-1))))$("live-info-toggle").focus?.({preventScroll:true});
  if(!pageOnly)MAP?.setMarkers(markers);
  const generation=app.markerListGeneration=(app.markerListGeneration||0)+1;
  const el=clear("marker-list");$("marker-list-count").textContent="("+markers.length+")";$("marker-visible-count").textContent=app.liveSnapshot?.status==="fresh_observations"?"Showing "+markers.length+" selected-route observations, fresh at the last check. Other and unidentified routes are not displayed.":"No current route-matched snapshot displayed.";
  let first=null;
  for(const [offset,m] of markers.slice(app.markerPage*15,(app.markerPage+1)*15).entries()){
    const label="Selected route · "+markerRouteTitle(m)+" · "+markerAge(m);
    const b=add(el,"button",label,"marker-choice");if(!first)first=b;
    // Ordinals are per displayed snapshot; no vehicle identifier or tracking key.
    b.setAttribute("aria-label","Observation "+(app.markerPage*15+offset+1)+" · "+label);
    b.type="button";b.addEventListener("click",()=>{
      if(generation!==app.markerListGeneration||!$("marker-list").contains?.(b))return;
      displayMarker(m,{button:b,generation});
    });
  }
  if(!markers.length)add(el,"p",app.liveSnapshot?.status==="fresh_observations"?"No matched observation. Current service is unknown.":"No verified current markers.","small muted");
  $("marker-page-label").textContent="Page "+(app.markerPage+1)+" / "+pages;
  $("marker-prev").disabled=app.markerPage===0;$("marker-next").disabled=app.markerPage>=pages-1;
  if(movePageFocus)(first||$("live-info-toggle")).focus?.({preventScroll:true});
}
function changeMarkerPage(delta){
  app.markerPage+=delta;renderMarkers(true);
}
function displayMarker(marker,invoker=null){
  if(!marker||app.liveSnapshot?.status!=="fresh_observations"||
     !filteredMarkers().some(p=>p.route_id===marker.route_id&&p.lat===marker.lat&&p.lon===marker.lon&&p.age_seconds===marker.age_seconds))return;
  app.markerInvoker=invoker;
  // Bring the actual observation into view on phone and desktop. Form values and
  // selected stops remain intact; only the planner/evidence panels collapse.
  if(app.pickSide)setPickSide(null);
  setSearchCollapsed(true);
  $("live-info").hidden=false;expandLiveInfo(true);
  const el=clear("marker-info");el.hidden=false;
  $("live-feed-details").hidden=true;
  $("live-info").dataset.markerSelected="true";
  $("live-info-toggle").setAttribute("aria-label","Show selected-route live bus observations");
  const heading=add(el,"div",null,"marker-detail-heading");
  const title=add(heading,"strong",markerRouteTitle(marker));
  const close=add(heading,"button","×","icon-button marker-detail-close");close.type="button";
  close.setAttribute("aria-label","Close bus observation");
  // A pointer dismissal on a phone returns to the journey. Keyboard users
  // resume at the invoking observation when its snapshot is still current.
  close.addEventListener("click",event=>clearMarkerInfo(!(event.detail>0&&compactSheetLayout())));
  const route=routeCatalogEntry(marker);
  if(typeof route.route_name==="string"&&route.route_name.trim())add(el,"p",route.route_name,"marker-route-name");
  add(el,"p",human(marker.association)+" · "+markerAge(marker)+". Not a confirmed arrival.");
  $("live-info").scrollTop=0;
  el.focus({preventScroll:true});
}
let markerExpiry=null;
function cancelMarkerExpiry(){
  if(markerExpiry!==null)clearTimeout(markerExpiry);
  markerExpiry=null;
}
function expireSnapshot(generation,started){
  cancelMarkerExpiry();
  const snapshot=app.liveSnapshot;
  if(!snapshot||!app.live||generation!==app.liveGeneration)return;
  // Count request time against the observation's remaining freshness. Never
  // increase polling frequency to keep a nearly expired observation visible.
  const ages=filteredMarkers().map(m=>m.age_seconds);
  if(!ages.length)return;
  const oldest=Math.max(...ages,Number.isInteger(snapshot.age_seconds)?snapshot.age_seconds:0);
  const remaining=(90-oldest)*1000-(boardClock()-started);
  const expire=()=>{
    if(generation!==app.liveGeneration||snapshot!==app.liveSnapshot)return;
    markerExpiry=null;
    const elapsed=(boardClock()-started)/1000;
    const fresh=list(snapshot.observations).filter(m=>validSelectedMarker(m)&&m.age_seconds+elapsed<90);
    if(fresh.length&&snapshot.age_seconds+elapsed<90){
      showSnapshot({...snapshot,observations:fresh});
      expireSnapshot(generation,started);
    }else{
      showSnapshot({reason:"Observations expired since the last check. Current service is unknown."});
      $("live-info-title").textContent="Observations expired · awaiting refresh";
    }
  };
  if(remaining<=0)expire();
  else if(remaining<30000)markerExpiry=setTimeout(expire,Math.ceil(remaining));
}
function clearLivePanel(){
  cancelMarkerExpiry();
  // Clear derived coverage, timestamps, focus and marker details even when
  // the layer has already stopped due to a failed request.
  if($("live-info").contains?.(document.activeElement))$("live-opt-in").focus();
  app.liveSnapshot=null;app.markerPage=0;clearMarkerInfo();renderMarkers();
  $("live-info").dataset.live="unavailable";$("live-info-title").textContent="Live observations paused";
  $("live-info-body").textContent="No current observations displayed.";setLiveSourceContext();
  expandLiveInfo(false);$("live-info").hidden=true;syncJourneySheetVisibility();
}
function stopLive(reason="Live bus layer paused."){
  app.live=false;app.liveGeneration++;if(app.liveTimer!==null)clearTimeout(app.liveTimer);app.liveTimer=null;
  clearLivePanel();$("live-opt-in").setAttribute("aria-pressed","false");$("live-state").textContent="Off";$("live-opt-in").title="Live buses: Off";
  updateControls();
  if(reason)notify(reason);
}
async function liveTick(generation){
  if(!app.live||generation!==app.liveGeneration)return;
  cancelMarkerExpiry();
  if(document.hidden||app.page!=="live"||Date.now()-app.liveStarted>=10*60*1000){stopLive("Live bus layer paused. Turn it on again to refresh.");return;}
  // No old markers are displayed while waiting for a fresh response.
  app.liveSnapshot=null;renderMarkers();clearMarkerInfo();$("live-info").dataset.live="unavailable";$("live-info-title").textContent="Refreshing observations…";$("live-info-body").textContent="Previous markers cleared while awaiting a fresh snapshot.";setLiveSourceContext();
  const version=app.scopeVersion;
  const routes=selectedBusRoutes();
  if(!routes.length){stopLive("Check and select a bus journey before starting live observations.");return;}
  try{
    const started=boardClock();
    const data=await api("map-snapshot",{mode:"bus",live:true,route_ids:routes});
    if(!app.live||generation!==app.liveGeneration)return;
    if(Date.now()-app.liveStarted>=10*60*1000){stopLive("Live session ended. Turn it on again to refresh.");return;}
    if(version!==app.scopeVersion){app.liveTimer=setTimeout(()=>liveTick(generation),30000);return;}
    app.liveSnapshot=data;showSnapshot(data);
    if(data.status!=="fresh_observations"){stopLive("");$("live-info").hidden=false;showSnapshot(data);$("live-info-body").textContent+=" Turn on the layer to try again.";return;}
    $("live-state").textContent="On";$("live-opt-in").title="Live buses: On";
    expireSnapshot(generation,started);
    app.liveTimer=setTimeout(()=>liveTick(generation),30000);
  }catch(e){
    if(!app.live||generation!==app.liveGeneration)return;
    stopLive("");$("live-info").hidden=false;showSnapshot({reason:"Live request failed. No current markers shown. Turn on the layer to try again."});
    notify(e.message||"Unable to request live observations.",true);
  }
}
function startLive(){
  if(boardWalkActive||!selectedBusRoutes().length||document.hidden||app.page!=="live"){notify("Check and select a bus journey before starting live observations.");return;}
  clearStress("point-stress-output");clearStress("walk-transfer-stress-output");
  app.live=true;app.liveStarted=Date.now();app.liveGeneration++;
  $("live-opt-in").setAttribute("aria-pressed","true");$("live-state").textContent="Wait…";$("live-opt-in").title="Live buses: Loading";
  $("live-info").hidden=false;$("live-info").dataset.live="unavailable";$("live-info-title").textContent="Requesting fresh bus observations…";
  $("live-info-body").textContent="Only bus routes in the selected journey are displayed. Refreshes about every 30 seconds while Explore is visible, for up to 10 minutes. No position history is kept.";setLiveSourceContext();
  expandLiveInfo(false);updateControls();
  if(app.displayedJourney){if(typeof requestAnimationFrame==="function")requestAnimationFrame(()=>MAP?.reset());else MAP?.reset();}
  liveTick(app.liveGeneration);
}
const themeMedia=typeof window.matchMedia==="function"?window.matchMedia("(prefers-color-scheme: dark)"):null;
function applyTheme(preference,save=false){
  if(!["light","dark","system"].includes(preference))preference="system";
  app.theme=preference;$("theme-select").value=preference;
  const value=preference==="system"?(themeMedia?.matches?"dark":"light"):preference;
  document.documentElement.dataset.theme=value;MAP?.setTheme(value);
  if(save)try{localStorage.setItem("transitsense-appearance",preference);}catch{}
}
function streetStatusNow(){
  return MAP?.getBasemapStatus?.()||app.streetStatus||{state:"loading"};
}
function renderStreetStatus(status=streetStatusNow()){
  app.streetStatus=status;
  const state=typeof status?.state==="string"?status.state:"loading";
  const labels={
    loading:"Connecting to the online street map…",
    online:"Street: online via OpenFreeMap. Map geography, not live road or traffic data.",
    offline:app.streetOnline?"Online street map unavailable. Showing bundled offline OpenStreetMap snapshot.":"Street: bundled offline OpenStreetMap snapshot.",
    coordinate:"Street geography unavailable; showing coordinates only."
  };
  const text=(!app.streetOnline&&state==="loading")?"Loading the bundled local street map…":labels[state]||"Street map status unavailable.";
  $("street-map-status").textContent=text;
  const retry=$("retry-street-map");
  retry.disabled=!app.streetOnline||app.streetRetryBusy||state==="online"||state==="loading";
}
async function setStreetPreference(){
  app.streetOnline=$("street-online").checked;
  try{localStorage.setItem("transitsense-street-online",String(app.streetOnline));}catch{}
  try{
    if(MAP?.setPreferOnline)await MAP.setPreferOnline(app.streetOnline);
    else await MAP?.setBasemap?.(app.streetOnline);
  }catch{renderStreetStatus({state:"offline"});}
  finally{renderStreetStatus();}
}
async function retryStreetMap(){
  if(!app.streetOnline||app.streetRetryBusy)return;
  app.streetRetryBusy=true;renderStreetStatus({state:"loading"});
  try{if(MAP?.retryOnline)await MAP.retryOnline();else await MAP?.setBasemap?.(true);}
  catch{renderStreetStatus({state:"offline"});}
  finally{app.streetRetryBusy=false;renderStreetStatus();}
}
// Street map tiles use the saved preference; transit data and search remain separate.
try{app.streetOnline=localStorage.getItem("transitsense-street-online")==="true";}catch{}
$("street-online").checked=app.streetOnline;
MAP?.mount($("map"),{preferOnline:app.streetOnline,onBasemapStatus:renderStreetStatus,onStop:openMapStop,onPick(point){if(!app.pickSide)return;const side=app.pickSide;if(side==="board"){run("Finding nearby indexed bus stops…",()=>findBoardNearby(point),()=>$("stop-board-results").querySelector("button")||$("stop-board-results"));return;}run(isMultimodal()?"Selecting journey point…":"Finding indexed stops near your pin…",()=>nearby(side,point),()=>$(app.activeSide+"-query"));},onMarker:displayMarker,status(message){
  if(typeof message==="string"&&message)notify(message);
}});
let preference="system";try{preference=localStorage.getItem("transitsense-appearance")||"system";}catch{}
applyTheme(preference);themeMedia?.addEventListener?.("change",()=>{if(app.theme==="system")applyTheme("system");});
let settingsTrigger=null;
function openSettings(trigger){
  const dialog=$("settings-dialog");
  if(dialog.open)return;
  settingsTrigger=trigger;
  renderStreetStatus();
  dialog.showModal();
}
function closeSettings(){
  $("settings-dialog").close();
}
for(const view of ["live","saved","agent"]){
  const button=$("settings-"+view);
  button.addEventListener("click",()=>openSettings(button));
}
$("settings-close").addEventListener("click",closeSettings);
$("settings-dialog").addEventListener("close",()=>{settingsTrigger?.focus();settingsTrigger=null;});
$("theme-select").addEventListener("change",()=>applyTheme($("theme-select").value,true));
$("street-online").addEventListener("change",setStreetPreference);
$("retry-street-map").addEventListener("click",retryStreetMap);
renderStreetStatus();
$("live-opt-in").addEventListener("click",()=>app.live?stopLive():startLive());
$("live-info-toggle").addEventListener("click",()=>{
  if(!$("marker-info").hidden){clearMarkerInfo();expandLiveInfo(true);return;}
  expandLiveInfo($("live-info-content").hidden);
});
$("show-unmatched").addEventListener("change",()=>{app.markerPage=0;clearMarkerInfo();renderMarkers();});
for(const side of ['from','to']){
  $('transfer-'+side+'-query').addEventListener('input',()=>{walkTransfer[side]=null;clear('transfer-'+side+'-results');clearWalkTransferResults();syncWalkTransferScope();});
  $('transfer-'+side+'-query').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();run('Searching indexed transfer stops…',()=>searchWalkTransferStop(side));}});
  $('transfer-'+side+'-search').addEventListener('click',()=>run('Searching indexed transfer stops…',()=>searchWalkTransferStop(side)));
}
$('walk-transfer-check').addEventListener('click',()=>run('Checking walking change…',()=>checkWalkTransfer(false)));
$('walk-transfer-auto').addEventListener('click',()=>run('Finding walking changes…',()=>checkWalkTransfer(true)));
$('walk-transfer-stress').addEventListener('click',()=>run('Comparing hypothetical delays…',()=>checkWalkTransfer(true,false,true),()=>!$('walk-transfer-stress-output').hidden?$('walk-transfer-stress-output'):$('walk-transfer-stress')));
$('walk-transfer-live').addEventListener('click',()=>run('Checking live evidence…',()=>checkWalkTransfer(true,true)));
$('walk-transfer-save').addEventListener('click',openAutoSaveForm);
$('auto-profile-refresh').addEventListener('click',()=>run('Refreshing local auto profiles…',()=>refreshAutoProfiles(selectedAutoProfile()?.name||'')));
$('auto-profile-select').addEventListener('change',syncAutoProfile);
$('auto-profile-depart').addEventListener('input',()=>{clearAutoProfileResults();updateAutoProfileControls();});
$('auto-profile-depart').addEventListener('change',()=>{clearAutoProfileResults();updateAutoProfileControls();});
$('auto-profile-check').addEventListener('click',()=>run('Checking auto commute schedule…',()=>checkSavedAuto(false)));
$('auto-profile-remember').addEventListener('change',updateSavedStressControl);
$('auto-profile-stress').addEventListener('click',()=>run('Comparing hypothetical delays…',()=>checkSavedAuto(false,true),()=>!$('auto-profile-stress-output').hidden?$('auto-profile-stress-output'):$('auto-profile-stress')));
$('auto-profile-advisor').addEventListener('click',()=>run('Comparing saved commute departures…',compareAutoDepartureTimes));
$('auto-profile-live').addEventListener('click',()=>run('Checking auto commute evidence…',()=>checkSavedAuto(true)));
$('auto-profile-history').addEventListener('click',()=>run('Reading auto commute history…',showAutoHistory));
$('auto-profile-forget').addEventListener('click',forgetAutoProfile);
$('auto-save-form').addEventListener('submit',e=>{e.preventDefault();saveAutoProfile();});
$('auto-profile-panel').addEventListener('toggle',()=>{if(!$('auto-profile-panel').open)clearAutoProfileResults();updateAutoWatchControls();});
$('auto-watch-panel').addEventListener('toggle',()=>{if(!$('auto-watch-panel').open)stopAutoWatch('Watch stopped when closed.');updateAutoWatchControls();});
$('auto-watch-start').addEventListener('click',startAutoWatch);
$('auto-watch-stop').addEventListener('click',()=>stopAutoWatch(undefined,true));
$('walk-transfer-panel').addEventListener('toggle',()=>{if(!$('walk-transfer-panel').open)clearWalkTransferResults();});
$("stop-board-query").addEventListener("input",clearStopBoard);
$("stop-board-search-form").addEventListener("submit",e=>{e.preventDefault();run("Searching indexed bus stops…",searchStopBoard);});
$("stop-board-pin").addEventListener("click",()=>{clearStopBoard();if(app.live)stopLive("");setPickSide("board");$("pick-banner-text").textContent="Select a point near a bus stop.";pickStatus("Choose a map point, then an exact indexed bus stop.");notify("Choose a map point; then select an exact indexed bus stop.");});
$("stop-board-refresh").addEventListener("click",()=>run("Refreshing published departures…",()=>refreshStopBoard(false),()=>$("stop-board-output")));
$("stop-board-live").addEventListener("click",()=>run("Checking stop live evidence…",()=>refreshStopBoard(true),()=>$("stop-board-output")));
$("stop-board-center").addEventListener("click",()=>{if(boardStop){clearBoardPath(false);setSearchCollapsed(true);setSheetExpanded(false);MAP?.setBoardStop?.(coord(boardStop),true);}});
$("stop-board-walk").addEventListener("click",()=>{if(boardWalkData){setSearchCollapsed(true);setSheetExpanded(false);activateBoardWalk(true);}});
$("stop-board-panel").addEventListener("toggle",()=>{if(!$("stop-board-panel").open){clearBoardLive();clearBoardWalkScope();MAP?.setBoardStop?.(null);}});
$("marker-prev").addEventListener("click",()=>changeMarkerPage(-1));
$("marker-next").addEventListener("click",()=>changeMarkerPage(1));
$("zoom-in").addEventListener("click",()=>MAP?.zoom(1));$("zoom-out").addEventListener("click",()=>MAP?.zoom(-1));$("map-reset").addEventListener("click",()=>MAP?.reset());
$("cancel-pick").addEventListener("click",cancelPick);
$("pick-point").addEventListener("click",()=>setPickSide(app.activeSide));
document.addEventListener("keydown",event=>{
  if(event.key!=="Escape"||$("chat-dialog").open||$("settings-dialog").open||app.page!=="live")return;
  if(activeSearch)stopActiveSearch();
  else if(app.pickSide)cancelPick();
  else if(liveSheetExpanded()){
    if(!$("marker-info").hidden){if(clearMarkerInfo(true))return;}
    else expandLiveInfo(false);
    $("live-info-toggle").focus?.({preventScroll:true});
  }else if(!$("journey-sheet").hidden&&!$("sheet-detail").hidden){
    setSheetExpanded(false);$("view-evidence").focus?.({preventScroll:true});
  }
});
window.addEventListener?.("resize",()=>{syncMapKeyboard();syncJourneySheetVisibility();});
function focusPageContent(event){
  event.preventDefault();
  if(app.page==='live'){if(app.pickSide)cancelPick();if($('search-body').hidden){setSearchCollapsed(false);setSheetExpanded(false);}$('search-title').focus?.({preventScroll:true});}
  else $(app.page==='saved'?'saved-title':'agent-title').focus?.({preventScroll:true});
}
$('skip-main')?.addEventListener('click',focusPageContent);
document.querySelector('.brand')?.addEventListener('click',focusPageContent);
$("toggle-search").addEventListener("click",()=>{if(app.pickSide){cancelPick();return;}const collapsed=$("search-body").hidden;setSearchCollapsed(!collapsed);if(collapsed)setSheetExpanded(false);});
$("view-evidence").addEventListener("click",()=>setSheetExpanded($("sheet-detail").hidden));
$("expand-sheet").addEventListener("click",()=>setSheetExpanded($("sheet-detail").hidden));
$("live-tab").addEventListener("click",()=>setPage("live"));$("saved-tab").addEventListener("click",()=>setPage("saved"));$("agent-tab").addEventListener("click",()=>setPage("agent"));
$("back-to-map").addEventListener("click",()=>setPage("live"));
$("save-trip-shortcut").addEventListener("click",()=>{if(isAutoPoint())return;setPage("saved");$("commute-name").focus();});
$("refresh-state").addEventListener("click",()=>run("Refreshing local data…",()=>loadState()));
$("search-kind").addEventListener("change",updateSearchKind);
let previousMode=selectedMode();
$("commute-mode").addEventListener("change",()=>{
  const keepEndpoints=recommending()&&previousMode.startsWith("recommend");
  previousMode=selectedMode();
  if(keepEndpoints){
    clearSearch();setPickSide(null);clearPlan();updateSummary();return;
  }
  if(!isMultimodal())$("search-kind").value=app.singleSearchKind;activeEndpoint("origin");updateSearchKind();
  app.origin=app.destination=app.activeSaved=null;app.pointLandmarks={origin:null,destination:null};$("point-network").value="mixed";$("bus-transfer-opt-in").checked=false;app.requestedPins={origin:null,destination:null};app.pendingPin=null;$("origin-query").value=$("destination-query").value="";
  clearSearch();setPickSide(null);clearPlan();updateSummary();
});
for(const side of ["origin","destination"]){
  $(side+"-query").addEventListener("input",()=>{app[side]=null;app.pointLandmarks[side]=null;app.requestedPins[side]=null;app.pendingPin=null;app.activeSaved=null;clearSearch();clearPlan();updateSummary();});
  $(side+"-query").addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();if(!app.busy)run(searchStatus(),()=>search(side));}});
  $("search-"+side).addEventListener("click",()=>run(searchStatus(),()=>search(side)));
  $(side+"-query").addEventListener("focus",()=>activeEndpoint(side));
  $("access-"+side).addEventListener("click",()=>run("Finding mapped access points…",()=>findMappedAccess(side)));
}
$("swap-stops").addEventListener("click",()=>{
  if(adaptedPoint())return;
  [app.origin,app.destination]=[app.destination,app.origin];[app.pointLandmarks.origin,app.pointLandmarks.destination]=[app.pointLandmarks.destination,app.pointLandmarks.origin];[app.requestedPins.origin,app.requestedPins.destination]=[app.requestedPins.destination,app.requestedPins.origin];[$("origin-query").value,$("destination-query").value]=[$("destination-query").value,$("origin-query").value];
  app.activeSaved=null;clearSearch();clearPlan();updateSummary();
});
$("point-network").addEventListener("change",()=>{app.activeSaved=null;$("bus-transfer-opt-in").checked=false;clearPlan();updateSummary();});
$("bus-transfer-opt-in").addEventListener("change",()=>{app.activeSaved=null;clearPlan();updateSummary();});
for(const id of ["depart-at","arrive-by","max-transfers"]){$(id).addEventListener("change",()=>{if(id!=="depart-at")app.activeSaved=null;clearPlan();});}
for(const [id,minutes] of [["depart-now",0],["depart-earlier",-15],["depart-later",15]]){
  $(id).addEventListener("click",()=>{
    const field=$("depart-at"),old=field.value;
    const start=minutes?asDate(old+"+05:30"):new Date();
    if(app.busy||!start)return;
    const value=datetimeInput(new Date(start.getTime()+minutes*60000));
    if($("arrive-by").value&&value.slice(0,10)!==old.slice(0,10)){
      notify("Changing days would move your deadline. Edit the date directly or clear Arrive by.",true);return;
    }
    notify("");field.value=value;clearPlan();
  });
}
$("plan-form").addEventListener("submit",e=>{e.preventDefault();run("Checking your journey…",()=>check(),()=>app.lastCheck&&!$("journey-sheet").hidden?document.querySelector(".sheet-summary"):$("check-button"));});
$("point-stress-check").addEventListener("click",()=>run("Comparing hypothetical delays…",()=>check(false,false,true),()=>!$("point-stress-output").hidden&&!$("sheet-detail").hidden?$("point-stress-output"):$("point-stress-check")));
$("refresh-evidence").addEventListener("click",()=>run("Refreshing commute evidence…",()=>check(false,!isMultimodal())));
$("remember-button").addEventListener("click",()=>run("Rechecking qualifying live observation…",()=>check(true,!isMultimodal())));
$("compare-mode").addEventListener("click",()=>run("Finding nearby alternate-mode stops…",compareMode));
$("commute-select").addEventListener("change",showSavedSummary);
$("watch-depart-at").addEventListener("change",()=>{if(watch.active)stopWatch("Watch stopped because the departure changed.");updateWatchControls();});
$("watch-start").addEventListener("click",()=>void startWatch());
$("watch-stop").addEventListener("click",()=>stopWatch());
$("advisor-depart-at").addEventListener("input",()=>{clearAdvisor();updateAdvisorControls();});
$("advisor-depart-at").addEventListener("change",()=>{clearAdvisor();updateAdvisorControls();});
$("advisor-compare").addEventListener("click",()=>run("Comparing sampled departure times…",compareDepartureTimes));
$("advisor-panel").addEventListener("toggle",()=>{if(!$("advisor-panel").open)clearAdvisor();});
$("open-commute").addEventListener("click",()=>run("Opening saved trip…",openSaved));
$("save-form").addEventListener("submit",e=>{
  e.preventDefault();if(isAutoPoint()){notify("Automatic place-to-place routes cannot be saved yet.",true);return;}const name=$("commute-name").value.trim(),mixed=isMultimodal();
  if(profileList(mixed).some(c=>c.name===name)&&!window.confirm("Replace saved "+(mixed?"point ":"")+"trip '"+name+"' and invalidate its old history?"))return;
  clearAdvisor();if(watch.active)stopWatch("Watch stopped before saving trip preferences.");
  run("Saving explicit local trip…",async()=>{
    if(mixed?!distinctPoints():!distinctStops())throw new Error(mixed?"Select two point endpoints first.":"Select exact stops first.");
    if(!name)throw new Error("Enter a trip name.");
    const payload=mixed?{name,origin:coord(app.origin),destination:coord(app.destination),depart_time:$("default-depart").value||null,arrive_by:$("save-arrive-by").value||null,...pointScopePayload()}:{name,mode:selectedMode(),origin_id:app.origin.stop_id,destination_id:app.destination.stop_id,
      depart_time:$("default-depart").value||null,arrive_by:$("arrive-by").value||null,max_transfers:Number($("max-transfers").value)};
    const r=mixed?await api("save-point-commute",payload):await api("save",payload);
    app.activeSaved=r.commute;
    if(mixed)$("arrive-by").value=$("save-arrive-by").value;
    await loadState(r.commute);$("commute-name").value="";notify("Trip saved locally.");
  });
});
$("forget-button").addEventListener("click",()=>{
  const c=selectedSaved(),point=isPointProfile(c);
  if(!c||!window.confirm("Forget '"+c.name+"' and its historical "+(point?"decisions":"observation")+"?"))return;
  clearAdvisor();if(watch.active)stopWatch("Watch stopped before forgetting the trip.");
  run("Forgetting selected trip…",async()=>{
    if(point)await api("forget-point-commute",{name:c.name,revision:c.revision});else await api("forget",{name:c.name});
    if(app.activeSaved?.name===c.name&&isPointProfile(app.activeSaved)===point)app.activeSaved=null;
    await loadState("");
  });
});
$('auto-agent-refresh').addEventListener('click',refreshCommuteAgentProfiles);
$('auto-agent-profile').addEventListener('change',syncCommuteAgentProfile);
$('auto-agent-focus').addEventListener('change',()=>clearCommuteAgentResult('Check the selected focus.',true));
$('auto-agent-depart').addEventListener('input',()=>clearCommuteAgentResult('Check the selected departure.',true));
for(const id of ['auto-agent-live','auto-agent-model'])$(id).addEventListener('change',()=>clearCommuteAgentResult('Check with the selected evidence settings.'));
$('auto-agent-run').addEventListener('click',checkCommuteAgent);
$('auto-agent-open-saved').addEventListener('click',()=>{$('chat-dialog').close();setPage('saved');$('auto-profile-panel').open=true;$('auto-profile-refresh').focus();});
$("agent-commute").addEventListener("change",()=>{
  const c=selectedSaved("agent-commute"),now=datetimeInput(app.state?.now);$("agent-depart-at").value=c?.depart_time&&now?now.slice(0,10)+"T"+c.depart_time:now;
  placeholder("ask-output","No model request for this selection.");updateControls();
});
$("agent-depart-at").addEventListener("change",updateControls);
$("ask-button").addEventListener("click",()=>run("Running a bounded Gemini request…",async()=>{
  const c=selectedSaved("agent-commute");if(!c)throw new Error("Select a saved trip.");
  const q=$("ask-question").value.trim();showAsk(await api("ask",{name:c.name,depart_at:$("agent-depart-at").value+"+05:30",live:$("agent-live").checked,...(q?{question:q}:{})}));
}));
$("scenario").addEventListener("change",()=>placeholder("replay-output","Run the selected simulated scenario."));
$("replay-button").addEventListener("click",()=>run("Running isolated simulated scenario…",async()=>showReplay(await api("replay",{scenario:$("scenario").value}))));
document.addEventListener("visibilitychange",()=>{if(document.hidden){pointStressGeneration++;if($('chat-dialog').open){autoAgent.reload=false;clearCommuteAgentResult('Tab paused. Check again when visible.',true);}clearWalkTransferResults();clearBoardLive();clearBoardWalkScope();clearAdvisor();clearAutoProfileResults();}updateAutoProfileControls();updateAdvisorControls();if(document.hidden&&app.live)stopLive("Live layer paused while this tab was hidden.");if(document.hidden&&watch.active)stopWatch("Watch stopped while this browser tab was hidden.");updateWatchControls();updateCommuteAgentControls();});
window.addEventListener("pagehide",()=>{cancelSearch();pointStressGeneration++;autoAgent.reload=false;clearCommuteAgentResult("Selection closed.",true);clearAutoProfileResults();clearWalkTransferResults();clearBoardLive();clearBoardWalkScope();clearAdvisor();if(app.live)stopLive("");if(watch.active)stopWatch("Watch ended when this page closed.");});
updateSearchKind();setSearchCollapsed(false);setSheetExpanded(false);updateControls();
run("Loading local schedules…",()=>loadState());
