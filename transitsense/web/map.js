/* Bundled OSM by default. OpenFreeMap requires explicit opt-in. */
(function () {
  "use strict";
  const NS="http://www.w3.org/2000/svg";
  const PROVIDER="https://tiles.openfreemap.org";
  const PROVIDER_STYLE=PROVIDER+"/styles/positron";
  const LOCAL_DATA="/basemap/hyderabad.geojson";
  const MARKER_HIT_RADIUS=22;
  const INITIAL={lat:17.42,lon:78.49};
  // Published snapshot bounds, not a statement of routing or footpath coverage.
  const NW={lat:17.7,lon:78.2},SE={lat:17.2,lon:78.7};
  const INITIAL_ZOOM=11.2;
  const MIN_ZOOM=7; // Long cross-city trips in a compact visible map band.
  const IDS={route:"ts-schematic-route",stops:"ts-schematic-stops",live:"ts-live-observations",pins:"ts-user-pins"};
  const PAL={
    light:{background:"#e1e8e4",route:"#1564dc",outline:"#f7fbfd",stop:"#ffffff",endpoint:"#1564dc",unknown:"#758d87",other:"#178075",selected:"#c47916",pin:"#f1aa29",pinStroke:"#663e07"},
    dark:{background:"#152731",route:"#75baff",outline:"#14222d",stop:"#152731",endpoint:"#75baff",unknown:"#91a8aa",other:"#5ed2bd",selected:"#ffc566",pin:"#ffc566",pinStroke:"#4c3008"}
  };

  const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
  const valid=p=>!!p && typeof p.lat==="number" && typeof p.lon==="number" && Number.isFinite(p.lat) && Number.isFinite(p.lon) && Math.abs(p.lat)<=85 && Math.abs(p.lon)<=180;
  const normalize=p=>valid(p)?{lat:p.lat,lon:p.lon,name:typeof p.name==="string"?p.name.slice(0,160):""}:null;
  const worldSize=z=>512*Math.pow(2,z);
  function project(p,z) {
    const lat=clamp(p.lat,-85,85)*Math.PI/180;
    const size=worldSize(z);
    return {x:(p.lon+180)/360*size,y:(.5-Math.log(Math.tan(Math.PI/4+lat/2))/(2*Math.PI))*size};
  }
  function unproject(p,z) {
    const size=worldSize(z);
    return {lon:clamp(p.x/size*360-180,-180,180), lat:clamp(Math.atan(Math.sinh(Math.PI*(1-2*p.y/size)))*180/Math.PI,-85,85)};
  }
  function svg(tag,attrs={},text=null) {
    const element=document.createElementNS(NS,tag);
    for(const [key,value] of Object.entries(attrs)) element.setAttribute(key,String(value));
    if(text!==null) element.textContent=String(text);
    return element;
  }
  function html(tag,cls) { const el=document.createElement(tag); if(cls) el.className=cls; return el; }
  function geo(features=[]) { return {type:"FeatureCollection",features}; }
  function point(lon,lat,props) { return {type:"Feature",properties:props||{},geometry:{type:"Point",coordinates:[lon,lat]}}; }
  function line(points,props) { return {type:"Feature",properties:props||{},geometry:{type:"LineString",coordinates:points.map(p=>[p.lon,p.lat])}}; }

  function geometry(journey) {
    const legs=journey&&Array.isArray(journey.legs)?journey.legs:[];
    const routes=[], stops=[];
    const sameBusTransfer=journey?.transfer?.kind==="same_stop_wait"&&legs.length===2&&legs.every(l=>l.mode==="bus")&&typeof journey.transfer.from_stop_id==="string"&&journey.transfer.from_stop_id===journey.transfer.to_stop_id&&legs[0].to_stop_id===journey.transfer.from_stop_id&&legs[1].from_stop_id===journey.transfer.to_stop_id;
    const walkingBusTransfer=journey?.transfer?.kind==="walking_stop_change"&&legs.length===2&&legs.every(l=>l.mode==="bus")&&typeof journey.transfer.from_stop_id==="string"&&typeof journey.transfer.to_stop_id==="string"&&journey.transfer.from_stop_id!==journey.transfer.to_stop_id&&legs[0].to_stop_id===journey.transfer.from_stop_id&&legs[1].from_stop_id===journey.transfer.to_stop_id;
    for(const [legIndex,leg] of legs.entries()) {
      const path=leg&&leg.geometry;
      if(!path||!["stop_sequence_schematic","gtfs_shape"].includes(path.type)||!Array.isArray(path.points)) continue;
      const points=path.points;
      /* Stops must still be exact indexed coordinates in travel order. */
      if(points.length<2||points.length>500||!points.every(p=>valid(p))) continue;
      /* Only a validated published GTFS shape may draw a transit line.
         Missing or invalid geometry retains exact indexed stop markers. */
      const isShape=path.type==="gtfs_shape"&&Array.isArray(path.path)&&
        path.path.length>=2&&path.path.length<=30000&&path.path.every(valid);
      if(isShape)routes.push({type:"gtfs_shape",
        points:path.path.map(normalize),mode:leg.mode==="metro"?"metro":"bus"});
      for(const [i,p] of points.entries()) {
        const name=typeof p.name==="string"?p.name.slice(0,160):"";
        // A mixed transfer has two exact indexed stop markers, often close.
        // Keep both markers and names for inspection, but use one short map
        // label at the metro-side point to avoid overlapping transfer text.
        const isMixedTransfer=journey?.mode==="mixed"&&legs.length===2&&((legIndex===0&&i===points.length-1)||(legIndex===1&&i===0));
        const sameBoundary=sameBusTransfer&&((legIndex===0&&i===points.length-1)||(legIndex===1&&i===0))&&p.stop_id===journey.transfer.from_stop_id;
        if(sameBoundary&&legIndex===1&&stops.some(s=>s.sameTransfer&&s.lat===p.lat&&s.lon===p.lon))continue;
        const transferRole=walkingBusTransfer&&legIndex===0&&i===points.length-1&&p.stop_id===journey.transfer.from_stop_id?"alight":walkingBusTransfer&&legIndex===1&&i===0&&p.stop_id===journey.transfer.to_stop_id?"board":null;
        const endpoint=i===0||i===points.length-1;
        const label=transferRole==="alight"?"Alight":transferRole==="board"?"Board":sameBoundary?"Change bus":isMixedTransfer?(leg.mode==="metro"?"Transfer":""):endpoint?(i===0?"Board":"Alight"):"";
        const labelRole=transferRole?"transfer-"+transferRole:sameBoundary?"change":isMixedTransfer?"mixed-transfer":i===0?"start-board":"end-alight";
        // Exact-stop plans keep their mode on the controller. It checks the
        // displayed mode and stop membership again before opening a board.
        const stop_id=(leg.mode||journey.mode)!=="metro"&&typeof p.stop_id==="string"?p.stop_id:null;
        stops.push({lat:p.lat,lon:p.lon,name,stop_id,label,labelRole,transferRole,sameTransfer:sameBoundary,kind:i===0?"board":(i===points.length-1?"alight":"stop")});
      }
    }
    // Real graph paths only. Snap gaps are intentionally never connected.
    for(const walk of (Array.isArray(journey?.walks)?journey.walks:[])){
      if(walk?.type!=="osm_pedestrian_path"||!Array.isArray(walk.path)||walk.path.length<2||walk.path.length>30000||!walk.path.every(valid))continue;
      routes.push({type:"osm_pedestrian_path",points:walk.path.map(normalize),mode:"walk"});
    }
    return {routes,stops};
  }
  function visibleGeometry(){return state.boardWalk?{routes:[{type:"osm_pedestrian_path",points:state.boardWalk.path,mode:"walk"}],stops:[]}:geometry(state.plan);}
  function shownMarkers(){return state.boardWalk?[]:state.markers;}
  function shownPins(stops){
    // An exact indexed endpoint already has a boarding/alighting marker.
    // Do not hide it behind a second pin. Keep the original From/To slots.
    return state.boardWalk?[]:state.pins.map((pin,i)=>{
      const stop=i?stops.at(-1):stops[0];
      return pin&&stop&&pin.lat===stop.lat&&pin.lon===stop.lon?null:pin;
    });
  }
  function shownPreview(){return state.boardWalk?null:state.accessPreview;}
  function cleanMarkers(observations) {
    const rows=Array.isArray(observations)?observations:[];
    return rows.slice(0,10000).filter(p=>p?.association==="selected_route"&&typeof p.route_id==="string"&&p.route_id.length>0&&p.route_id.length<=256&&valid(p)&&p.lat>=17.2&&p.lat<=17.7&&p.lon>=78.2&&p.lon<=78.7&&Number.isInteger(p.age_seconds)&&p.age_seconds>=-30&&p.age_seconds<=90).map(p=>({
      lat:p.lat,lon:p.lon,age_seconds:p.age_seconds,
      association:["selected_route","other_indexed_route","route_unknown"].includes(p.association)?p.association:"route_unknown",
      ...(typeof p.route_id==="string" && p.route_id.length<=256 ? {route_id:p.route_id}: {}),...(typeof p.route_number==="string" ? {route_number:p.route_number.slice(0,64)}:{}),...(typeof p.route_name==="string"?{route_name:p.route_name.slice(0,160)}:{})
    }));
  }
  function pointLabel(p) {
    return p.name||p.lat.toFixed(5)+", "+p.lon.toFixed(5);
  }
  function markerLabel(p,index) {
    return "Observation "+(index+1)+" · Observed bus · "+(p.route_number?"Route "+p.route_number:"Route number unavailable")+(p.route_name?" · "+p.route_name:"")+(p.age_seconds < 0 ? " · source timestamp "+Math.round(-p.age_seconds)+"s ahead of check" : " · age at snapshot "+Math.round(p.age_seconds)+"s");
  }
  // One deterministic nearest-marker rule for both SVG and MapLibre.
  // The visible dot stays small; a 44px target makes touch selection practical.
  function nearestMarker(markers,indices,screenAt,screenPoint,radius=MARKER_HIT_RADIUS){
    let best=null,bestDistance=radius,bestIndex=Infinity;
    for(const i of indices){
      if(!Number.isInteger(i)||i<0||i>=markers.length)continue;
      const marker=markers[i],q=screenAt(marker);
      if(!q||!Number.isFinite(q.x)||!Number.isFinite(q.y))continue;
      const d=Math.hypot(q.x-screenPoint.x,q.y-screenPoint.y);
      if(d<bestDistance||(d===bestDistance&&i<bestIndex)){
        best=marker;bestDistance=d;bestIndex=i;
      }
    }
    return best;
  }
  function inspectStop(project,point){
    if(!state.callback.onStop||state.boardWalk)return false;
    const stops=visibleGeometry().stops.filter(s=>s.stop_id);
    const stop=nearestMarker(stops,stops.keys(),project,point,22);
    return !!stop&&state.callback.onStop(stop,state.plan)===true;
  }
  function allowedURL(url) {
    try {
      const parsed=new URL(url,PROVIDER_STYLE);
      return parsed.origin===PROVIDER && parsed.protocol==="https:" && !parsed.username && !parsed.password;
    } catch (_) { return false; }
  }
  /* Only permit documented provider style assets at the same HTTPS origin. */
  function validateStyle(raw) {
    if(!raw||raw.version!==8||!raw.sources||!Array.isArray(raw.layers)) throw new Error("Unsupported basemap style");
    if(raw.glyphs&&!allowedURL(raw.glyphs)) throw new Error("Unapproved glyph origin");
    if(typeof raw.sprite==="string"&&!allowedURL(raw.sprite)) throw new Error("Unapproved sprite origin");
    if(Array.isArray(raw.sprite)&&raw.sprite.some(x=>!x||!allowedURL(x.url))) throw new Error("Unapproved sprite origin");
    for(const source of Object.values(raw.sources)) {
      if(!source||!["vector","raster","raster-dem"].includes(source.type)) throw new Error("Unsupported basemap source");
      if(source.url&&!allowedURL(source.url)) throw new Error("Unapproved tile origin");
      if(Array.isArray(source.tiles)&&source.tiles.some(url=>!allowedURL(url))) throw new Error("Unapproved tile origin");
    }
    const layerIDs=new Set(raw.layers.map(l=>l.id));
    if(Object.values(IDS).some(id=>layerIDs.has(id)||Object.keys(raw.sources).includes(id))) throw new Error("Basemap layer collision");
    return raw;
  }
  // The application appearance never recolors street geography.
  // For opt-in online streets, omit ordinary POIs and road-name labels.
  function quietOnlineStyle(raw) {
    const out=JSON.parse(JSON.stringify(raw));
    out.layers=out.layers.filter(l=>{
      if(l.type!=="symbol")return true;
      const name=String(l.id||"")+" "+String(l["source-layer"]||"");
      return /place|water|marine/i.test(name)&&!/poi|transport|road|street|address/i.test(name);
    });
    for(const layer of out.layers)if(layer.type==="symbol"){
      layer.layout=layer.layout||{};
      layer.layout["text-padding"]=12;
      layer.layout["text-allow-overlap"]=false;
      layer.layout["text-ignore-placement"]=false;
    }
    return out;
  }

  const BASEMAP={
    light:{land:"#e9e7e1",urban:"#e4e0d9",park:"#cbdabf",water:"#a9d3e6",waterLine:"#a8cfdc",rail:"#a6aaa8",road:"#ffffff",minor:"#fafafa",casing:"#d8d5cf",major:"#f4f8fc",majorCasing:"#bdcbd7",label:"#4a5860",halo:"#f4f2ed"},
    dark:{land:"#172329",urban:"#1c2b32",park:"#263f38",water:"#173f54",waterLine:"#285d72",rail:"#56676b",road:"#52616b",minor:"#35464e",casing:"#27353c",major:"#657780",majorCasing:"#384b54",label:"#cfdbdf",halo:"#172329"}
  };
  const HIGH=["motorway","trunk","primary","motorway_link","trunk_link","primary_link"];
  const MID=["secondary","tertiary","secondary_link","tertiary_link"];
  const highFilter=["in",["get","class"],["literal",HIGH]];
  const midFilter=["in",["get","class"],["literal",MID]];
  function kindFilter(kind,geom) {
    return ["all",["==",["get","kind"],kind],["==",["geometry-type"],geom]];
  }
  function localStyle(data) {
    const p=BASEMAP[state.theme],src="ts-local-geography",road=kindFilter("road","LineString");
    const layers=[{id:"local-land",type:"background",paint:{"background-color":p.land}}];
    function fill(id,kind,color) {layers.push({id,type:"fill",source:src,filter:kindFilter(kind,"Polygon"),paint:{"fill-color":color,"fill-antialias":true}});}
    function stroke(id,filter,color,width,minzoom=0,extra={}) {
      layers.push({id,type:"line",source:src,minzoom,filter,layout:{"line-cap":"round","line-join":"round"},paint:{"line-color":color,"line-width":width,...extra}});
    }
    const z=(a,b,c,d)=>["interpolate",["linear"],["zoom"],10,a,12,b,15,c,17,d];
    fill("local-urban","urban",p.urban);fill("local-parks","park",p.park);fill("local-water","water",p.water);
    stroke("local-waterways",kindFilter("water","LineString"),p.waterLine,z(.65,1.2,3.2,6));
    stroke("local-rail",["==",["get","kind"],"rail"],p.rail,z(.35,.6,1.6,2.8),10.5,{"line-dasharray":[2,1.8]});
    const minor=["all",road,["!",highFilter],["!",midFilter]],mid=["all",road,midFilter],high=["all",road,highFilter];
    stroke("local-road-minor-casing",minor,p.casing,z(.7,1.4,4.7,9.5),12.3);
    stroke("local-road-minor",minor,p.minor,z(.45,1,3.6,7.6),12.3);
    stroke("local-road-mid-casing",mid,p.casing,z(1.3,2.4,7.5,14.8));
    stroke("local-road-mid",mid,p.road,z(.9,1.8,6.1,12.6));
    stroke("local-road-high-casing",high,p.majorCasing,z(2.0,3.7,11,21));
    stroke("local-road-high",high,p.major,z(1.5,2.9,9.4,18.7));
    return {version:8,sources:{[src]:{type:"geojson",data,tolerance:.5,maxzoom:15}},layers};
  }
  async function loadLocalData() {
    if(state.localData)return state.localData;
    if(state.localPending)return state.localPending;
    state.localPending=(async()=>{
      const response=await fetch(LOCAL_DATA,{credentials:"same-origin",redirect:"error"});
      if(!response.ok)throw new Error("Local street geography unavailable");
      const data=await response.json();
      if(data?.type!=="FeatureCollection"||!Array.isArray(data.features)||!data.features.length||data.features.length>250000)throw new Error("Invalid local street geography");
      state.localData=data;state.localPaths=null;state.canvasKey=null;
      const hierarchy={city:0,town:1,suburb:2,borough:2,village:3,quarter:3,neighbourhood:4,hamlet:4,locality:5};
      state.places=data.features.filter(f=>f?.properties?.kind==="place"&&f?.geometry?.type==="Point"&&typeof f.properties.name==="string"&&Object.hasOwn(hierarchy,f.properties.class)).map(f=>({
        lon:Number(f.geometry.coordinates[0]),lat:Number(f.geometry.coordinates[1]),name:f.properties.name.trim().slice(0,80),
        kind:"place",rank:hierarchy[f.properties.class]
      })).filter(f=>valid(f)&&f.name);
      // Real named lakes and large parks gain labels at city overview. A
      // polygon centroid is a cartographic label anchor, not a routing point.
      for(const f of data.features){
        const prop=f?.properties||{},g=f?.geometry;
        if(!["water","park"].includes(prop.kind)||typeof prop.name!=="string"||!g||!["Polygon","MultiPolygon"].includes(g.type))continue;
        const rings=g.type==="Polygon"?[g.coordinates[0]]:g.coordinates.map(poly=>poly[0]);
        for(const ring of rings){
          if(!ring||ring.length<4)continue;
          let area=0,x=0,y=0;
          for(let i=0;i+1<ring.length;i++){const a=ring[i],b=ring[i+1],cross=a[0]*b[1]-b[0]*a[1];area+=cross;x+=(a[0]+b[0])*cross;y+=(a[1]+b[1])*cross;}
          if(Math.abs(area)<.00012)continue;
          const label={lon:x/(3*area),lat:y/(3*area),name:prop.name.trim().slice(0,80),rank:3,kind:prop.kind,area:Math.abs(area)};
          if(valid(label))state.places.push(label);
        }
      }
      state.places.sort((a,b)=>a.rank-b.rank||(b.area||0)-(a.area||0)||a.name.localeCompare(b.name));
      return data;
    })();
    try{return await state.localPending;}finally{state.localPending=null;}
  }
  function compileLocalPaths() {
    if(state.localPaths)return state.localPaths;
    const result=[];
    for(const f of state.localData?.features||[]){
      const g=f.geometry,p=f.properties||{};if(!g||!["road","water","park","urban","rail"].includes(p.kind))continue;
      let sequences=[],polygon=false;
      if(g.type==="LineString")sequences=[g.coordinates];
      else if(g.type==="MultiLineString")sequences=g.coordinates;
      else if(g.type==="Polygon"){sequences=g.coordinates;polygon=true;}
      else if(g.type==="MultiPolygon"){sequences=g.coordinates.flat();polygon=true;}
      else continue;
      let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
      const paths=[];
      for(const seq of sequences){
        const coords=[];
        for(const a of seq||[]){
          if(!Array.isArray(a))continue;
          const point={lon:Number(a[0]),lat:Number(a[1])};if(!valid(point))continue;
          const q=project(point,0);coords.push(q.x,q.y);
          left=Math.min(left,q.x);right=Math.max(right,q.x);top=Math.min(top,q.y);bottom=Math.max(bottom,q.y);
        }
        if(coords.length>3)paths.push(coords);
      }
      if(paths.length)result.push({kind:p.kind,class:p.class,polygon,paths,left,right,top,bottom});
    }
    state.localPaths=result;return result;
  }
  function drawLocalCanvas(w,h) {
    const canvas=state.localCanvas,ctx=canvas?.getContext?.("2d");
    if(!ctx||!state.localData){if(canvas)canvas.hidden=true;return false;}
    canvas.hidden=false;
    const ratio=Math.min(2,window.devicePixelRatio||1),width=Math.round(w*ratio),height=Math.round(h*ratio);
    const cacheKey=[width,height,state.center.lat,state.center.lon,state.zoom].join("|");
    if(state.canvasKey===cacheKey&&canvas.width===width&&canvas.height===height)return true;
    if(canvas.width!==width)canvas.width=width;if(canvas.height!==height)canvas.height=height;
    ctx.setTransform(ratio,0,0,ratio,0,0);
    const p=BASEMAP[state.theme],scale=2**state.zoom,c=project(state.center,0),ox=w/2-c.x*scale,oy=h/2-c.y*scale;
    const bound={left:(-30-ox)/scale,right:(w+30-ox)/scale,top:(-30-oy)/scale,bottom:(h+30-oy)/scale};
    const visible=compileLocalPaths().filter(f=>f.right>=bound.left&&f.left<=bound.right&&f.bottom>=bound.top&&f.top<=bound.bottom);
    ctx.fillStyle=p.land;ctx.fillRect(0,0,w,h);ctx.lineCap="round";ctx.lineJoin="round";
    function trace(features,fill,color,width) {
      ctx.beginPath();
      for(const f of features)for(const seq of f.paths){
        ctx.moveTo(seq[0]*scale+ox,seq[1]*scale+oy);
        for(let i=2;i<seq.length;i+=2)ctx.lineTo(seq[i]*scale+ox,seq[i+1]*scale+oy);
        if(f.polygon)ctx.closePath();
      }
      if(fill){ctx.fillStyle=color;ctx.fill("evenodd");}
      else{ctx.strokeStyle=color;ctx.lineWidth=width;ctx.stroke();}
    }
    for(const k of ["urban","park","water"])trace(visible.filter(f=>f.kind===k&&f.polygon),true,p[k],0);
    const roadWidth=(a,b,c,d)=>{
      const z=state.zoom;return z<=12?a+(b-a)*clamp((z-10)/2,0,1):z<=15?b+(c-b)*(z-12)/3:c+(d-c)*clamp((z-15)/2,0,1);
    };
    trace(visible.filter(f=>f.kind==="water"&&!f.polygon),false,p.waterLine,roadWidth(.65,1.2,3.2,6));
    trace(visible.filter(f=>f.kind==="rail"),false,p.rail,roadWidth(.35,.6,1.6,2.8));
    const roads=visible.filter(f=>f.kind==="road"),minor=roads.filter(f=>!HIGH.includes(f.class)&&!MID.includes(f.class)),mid=roads.filter(f=>MID.includes(f.class)),major=roads.filter(f=>HIGH.includes(f.class));
    if(state.zoom>=12.3){trace(minor,false,p.casing,roadWidth(.7,1.4,4.7,9.5));trace(minor,false,p.minor,roadWidth(.45,1,3.6,7.6));}
    trace(mid,false,p.casing,roadWidth(1.3,2.4,7.5,14.8));trace(mid,false,p.road,roadWidth(.9,1.8,6.1,12.6));
    trace(major,false,p.majorCasing,roadWidth(2,3.7,11,21));trace(major,false,p.major,roadWidth(1.5,2.9,9.4,18.7));
    state.canvasKey=cacheKey;
    return true;
  }
  function renderPlaceLabels(layer,map=null) {
    if(!layer||!state.localData||(state.online&&state.providerReady))return;
    const {w,h}=rootSize();layer.setAttribute("viewBox","0 0 "+w+" "+h);
    const occupied=[...state.routeLabelBoxes],chosen=[],names=new Set(),p=BASEMAP[state.theme];
    const overlays=state.root?.parentElement?.querySelectorAll?.("#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#settings-live,#live-info,.map-legend,.ts-map-attribution,#pick-banner")||[];
    const bounds=state.root?.getBoundingClientRect?.()||{left:0,top:0};
    for(const el of overlays){const r=el.getBoundingClientRect();if(r.width>0&&r.height>0&&!el.hidden)occupied.push({l:r.left-bounds.left-12,r:r.right-bounds.left+12,t:r.top-bounds.top-12,b:r.bottom-bounds.top+12});}
    const direct=v=>map?map.project([v.lon,v.lat]):localProject(v);
    const g=visibleGeometry(),routeLines=g.routes.map(r=>r.points.map(direct));
    for(const stop of g.stops){
      if(stop.kind==="stop")continue;
      const q=direct(stop);
      occupied.push({l:q.x-165,r:q.x+165,t:q.y-32,b:q.y+20});
    }
    for(const pin of [...shownPins(g.stops),state.boardWalk?.origin,state.boardStop].filter(valid)){const q=direct(pin);occupied.push({l:q.x-20,r:q.x+20,t:q.y-35,b:q.y+15});}
    function distToSegment(q,a,b){
      const dx=b.x-a.x,dy=b.y-a.y,t=clamp(((q.x-a.x)*dx+(q.y-a.y)*dy)/(dx*dx+dy*dy||1),0,1);
      return Math.hypot(q.x-a.x-dx*t,q.y-a.y-dy*t);
    }
    function crossesRoute(q,r){
      for(const points of routeLines)for(let i=1;i<points.length;i++){
        if([q,{x:r.l,y:q.y},{x:r.r,y:q.y}].some(v=>distToSegment(v,points[i-1],points[i])<15))return true;
      }
      return false;
    }
    const zoom=map?map.getZoom():state.zoom;
    const budget=Math.min(w<650?8:15,Math.max(2,Math.floor(w*h/(w<650?58000:82000))));
    const minSpacing=w<650?96:125;
    const candidates=(state.places||[]).filter(label=>{
      if(label.kind!=="place")return zoom>=10.6&&(label.kind==="water"||zoom>=12.4);
      return label.rank<= (zoom<10.4?1:zoom<11.8?2:zoom<13.2?3:zoom<14.7?4:5);
    }).map(label=>({label,q:direct(label)})).filter(({q})=>inside(q,w,h,0));
    // Stable rank and geographic feature size take precedence, then prefer
    // central anchors over arbitrary alphabetically sorted names.
    candidates.sort((a,b)=>a.label.rank-b.label.rank||(b.label.area||0)-(a.label.area||0)||Math.hypot(a.q.x-w/2,a.q.y-h/2)-Math.hypot(b.q.x-w/2,b.q.y-h/2));
    for(const {label,q} of candidates){
      const key=label.name.toLocaleLowerCase().replace(/[^\p{L}\p{N}]+/gu,"");
      if(!key||names.has(key))continue;
      const font=label.rank===0?15:label.rank===1?13:label.rank===2?12:11;
      const span=Math.max(20,[...label.name].length*font*.60);
      const r={l:q.x-span/2-8,r:q.x+span/2+8,t:q.y-font-8,b:q.y+9};
      if(r.l<12||r.r>w-12||r.t<12||r.b>h-12||
          occupied.some(o=>r.l<o.r&&r.r>o.l&&r.t<o.b&&r.b>o.t)||
          chosen.some(v=>Math.hypot(v.x-q.x,v.y-q.y)<minSpacing)||crossesRoute(q,r))continue;
      layer.appendChild(svg("text",{x:q.x,y:q.y,"text-anchor":"middle",class:"ts-map-place-label","data-place-kind":label.kind,"data-place-rank":label.rank,"font-size":font,"font-weight":label.rank<2?650:500,fill:p.label,stroke:p.halo,"stroke-width":3,"paint-order":"stroke"},label.name));
      names.add(key);occupied.push(r);chosen.push(q);
      if(names.size>=budget)break;
    }
    state.root?.setAttribute("data-visible-context-labels",names.size);
  }

  const state={
    root:null, grid:null, engine:null, attribution:null, map:null, callback:{}, resize:null, creditResize:null, creditSize:null, localCanvas:null, canvasKey:null, placeLayer:null, localData:null, localPaths:null, localPending:null, places:[], online:false,
    theme:"light", appTheme:"light", plan:null, markers:[], markerGeneration:0, pins:[null,null],boardStop:null,boardWalk:null,accessPreview:null,center:{...INITIAL},zoom:INITIAL_ZOOM,
    enabled:false,providerReady:false,serial:0,abort:null,style:null,timer:null,drag:null,
    preferOnline:false,overview:true,basemapStatus:{state:"loading",message:"Loading street map…"},
    renderedSize:{w:800,h:600},routeLabelLayer:null,routeLabelBoxes:[],frame:null
  };
  function notify(msg) { if(typeof state.callback.status==="function") state.callback.status(msg); }
  function getBasemapStatus(){return {...state.basemapStatus,preferOnline:state.preferOnline};}
  function publishBasemap(status,message) {
    state.basemapStatus={state:status,message};
    state.root?.setAttribute("data-basemap-status",status);
    state.callback.onBasemapStatus?.(getBasemapStatus());
  }
  function publishLocal(reason=""){
    if(state.localData){
      publishBasemap("offline",reason||(!state.preferOnline?"Local-only street map. Bundled OpenStreetMap geography.":"Online street map unavailable; using bundled OpenStreetMap geography."));
    }else{
      publishBasemap("coordinate","Street geography unavailable; showing real coordinates only.");
    }
  }
  async function setPreferOnline(prefer) {
    if(typeof prefer!=="boolean")return false;
    state.preferOnline=prefer;
    await setBasemap(prefer);return true;
  }
  async function retryOnline(){
    if(!state.preferOnline)return false;
    return await setBasemap(true);
  }
  function rootSize() {
    const r=state.root&&state.root.getBoundingClientRect?state.root.getBoundingClientRect():{};
    return {w:Math.max(1,r.width||800),h:Math.max(1,r.height||600)};
  }
  function localProject(p) {
    const c=project(state.center,state.zoom),f=project(p,state.zoom),{w,h}=state.renderedSize;
    return {x:f.x-c.x+w/2,y:f.y-c.y+h/2};
  }
  function localUnproject(x,y) {
    const c=project(state.center,state.zoom),{w,h}=state.renderedSize;
    return unproject({x:c.x+x-w/2,y:c.y+y-h/2},state.zoom);
  }
  function inside(p,w,h,margin=12) {return p.x>=-margin&&p.x<=w+margin&&p.y>=-margin&&p.y<=h+margin}
  function title(parent,text) {parent.appendChild(svg("title",{},text));}
  function positionCredit() {
    const credit=state.attribution,root=state.root,scope=root?.parentElement;
    if(!credit||!scope||!root.getBoundingClientRect)return;
    // The map credit belongs to the map canvas itself. Keep it at the fixed
    // lower-left edge, even when a journey/details panel is visible.
    if(credit.parentElement!==root)root.appendChild(credit);
    credit.dataset.creditDock="map";
    const base=root.getBoundingClientRect();
    if(base.width<1||base.height<1)return;
    const height=Math.ceil(credit.getBoundingClientRect().height);
    if(height>0){
      const clearance=(height+8)+"px";
      if(scope.style.getPropertyValue("--map-credit-clearance")!==clearance)scope.style.setProperty("--map-credit-clearance",clearance);
    }
  }
  function renderAttribution() {
    if(!state.attribution) return;
    state.attribution.replaceChildren();
    state.attribution.removeAttribute("title");
    function osm(){
      const line=html("span","ts-map-credit-osm");line.appendChild(document.createTextNode("© "));
      const a=html("a");a.textContent="OpenStreetMap contributors";a.href="https://www.openstreetmap.org/copyright";a.rel="noopener noreferrer";a.target="_blank";line.appendChild(a);state.attribution.appendChild(line);
    }
    if((!state.online||!state.providerReady)&&state.localData){
      const limit=html("span","ts-coverage");
      limit.textContent="Offline · limited Hyderabad coverage";
      state.attribution.appendChild(limit);
      osm();state.attribution.title="Selected streets · 17.2–17.7° N, 78.2–78.7° E · 25 Dec 2026";
    }else if(!state.providerReady) state.attribution.textContent="Coordinate view · streets unavailable";
    else {
      for(const [i,[name,url]] of [["OpenFreeMap","https://openfreemap.org/"],["OpenMapTiles","https://openmaptiles.org/"],["OpenStreetMap contributors","https://www.openstreetmap.org/copyright"]].entries()) {
        if(i===1) state.attribution.appendChild(document.createTextNode(" © "));
        if(i===2) state.attribution.appendChild(document.createTextNode(" · Data from "));
        const a=html("a");a.textContent=name;a.href=url;a.rel="noopener noreferrer";a.target="_blank";
        state.attribution.appendChild(a);
      }
    }
    positionCredit();
  }

  /* One projected layout for CPU streets and MapLibre. Stop, vehicle and
     pin coordinates are never displaced. Only optional role text is placed
     around a marker or omitted when space is genuinely unavailable. Full
     stop names remain in the local marker title and the journey timeline. */
  function renderRouteLabels(map=null){
    const layer=state.routeLabelLayer;
    if(!layer)return;
    layer.replaceChildren();state.routeLabelBoxes=[];
    const {w,h}=rootSize();layer.setAttribute("viewBox","0 0 "+w+" "+h);
    const direct=v=>map?map.project([v.lon,v.lat]):localProject(v);
    const occupied=[],items=[],g=visibleGeometry();
    const bounds=state.root?.getBoundingClientRect?.()||{left:0,top:0};
    const overlays=state.root?.parentElement?.querySelectorAll?.("#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#settings-live,#live-info,.map-legend,.ts-map-attribution,#pick-banner")||[];
    for(const el of overlays){
      const r=el.getBoundingClientRect();
      if(r.width>0&&r.height>0&&!el.hidden)occupied.push({l:r.left-bounds.left-5,r:r.right-bounds.left+5,t:r.top-bounds.top-5,b:r.bottom-bounds.top+5});
    }
    function marker(v,r){
      const q=direct(v);
      if(inside(q,w,h,r))occupied.push({l:q.x-r-3,r:q.x+r+3,t:q.y-r-3,b:q.y+r+3});
      return q;
    }
    function item(v,q,label,role,r,transferRole=null){
      if(label&&inside(q,w,h,0))items.push({v,q,label,role,r,transferRole});
    }
    for(const stop of g.stops){
      const endpoint=stop.kind!=="stop",r=endpoint?9:5;
      const q=marker(stop,r);
      if(endpoint)item(stop,q,stop.label,stop.labelRole,r,stop.transferRole);
    }
    for(const v of shownMarkers())marker(v,12);
    for(const v of [...shownPins(g.stops),state.boardWalk?.origin].filter(valid)){
      const q=direct(v);
      // Offline map uses a teardrop extending above its real point; online
      // uses an exact circle. Reserve both visual footprints conservatively.
      if(inside(q,w,h,20))occupied.push({l:q.x-13,r:q.x+13,t:q.y-24,b:q.y+13});
    }
    if(valid(state.boardStop))item(state.boardStop,marker(state.boardStop,11),"Bus stop","board-stop",11);
    if(valid(shownPreview()))item(shownPreview(),marker(shownPreview(),12),"Preview only","preview",12);
    const priority={preview:0,"board-stop":0,"transfer-alight":1,"transfer-board":1,change:1,"mixed-transfer":1,"start-board":2,"end-alight":2};
    items.sort((a,b)=>(priority[a.role]??3)-(priority[b.role]??3));
    const seen=new Set();let suppressed=0;
    function overlaps(a,b){return a.l<b.r&&a.r>b.l&&a.t<b.b&&a.b>b.t;}
    for(const {v,q,label,role,r,transferRole} of items){
      const key=role+":"+v.lat+","+v.lon;
      if(seen.has(key))continue;seen.add(key);
      const text=svg("text",{x:0,y:0,"text-anchor":"middle",class:"ts-map-label"+(map?" ts-map-end-label":""),"data-label-role":role,"data-route-label":"true"},label);
      if(transferRole)text.setAttribute("data-transfer-role",transferRole);
      layer.appendChild(text);
      let glyph={x:-label.length*3.8,y:-12,width:label.length*7.6,height:15};
      try{const measured=text.getBBox?.();if(measured&&measured.width>0&&measured.height>0)glyph=measured;}catch(_){}
      const up=[0,-1],down=[0,1],left=[-1,0],right=[1,0];
      const near=role==="transfer-board"?[down,up,right,left]:role==="transfer-alight"?[up,down,left,right]:q.x>w/2?[up,left,down,right]:[up,right,down,left];
      const sides=[...near,[-1,-1],[1,-1],[-1,1],[1,1]];
      let selected=null;
      for(const extra of [0,6,12]){
        for(const [sx,sy] of sides){
          const cx=q.x+sx*(r+8+glyph.width/2+extra),cy=q.y+sy*(r+8+glyph.height/2+extra);
          const x=cx-glyph.x-glyph.width/2,y=cy-glyph.y-glyph.height/2;
          // Halo and four-pixel breathing clearance are counted, not just
          // the bare glyph bounds returned by getBBox().
          const box={l:x+glyph.x-4,r:x+glyph.x+glyph.width+4,t:y+glyph.y-4,b:y+glyph.y+glyph.height+4};
          if(box.l<5||box.r>w-5||box.t<5||box.b>h-5||occupied.some(o=>overlaps(box,o)))continue;
          selected={x,y,box};break;
        }
        if(selected)break;
      }
      if(!selected){text.remove();suppressed++;continue;}
      text.setAttribute("x",String(selected.x));text.setAttribute("y",String(selected.y));
      occupied.push(selected.box);state.routeLabelBoxes.push(selected.box);
    }
    state.root?.setAttribute("data-visible-route-labels",state.routeLabelBoxes.length);
    state.root?.setAttribute("data-suppressed-route-labels",suppressed);
  }
  function renderGrid() {
    if(!state.grid||state.providerReady||typeof document.createElementNS!=="function") return;
    positionCredit();
    const s=state.grid,{w,h}=rootSize(); state.renderedSize={w,h};
    s.setAttribute("viewBox","0 0 "+w+" "+h);
    const local=drawLocalCanvas(w,h);
    updateCoverage(local);
    state.root?.setAttribute("data-basemap",local?"local":"coordinate");
    state.root?.setAttribute("data-renderer",local?"canvas":"coordinate");
    state.root?.setAttribute("data-basemap-features",local?(state.localData?.features?.length||0):0);
    s.replaceChildren();
    renderRouteLabels();
    if(local)renderPlaceLabels(s);
    else {s.appendChild(svg("rect",{x:0,y:0,width:w,height:h,class:"ts-map-background"}));
    const nw=localUnproject(0,0),se=localUnproject(w,h);
    const spanLon=se.lon-nw.lon,spanLat=nw.lat-se.lat;
    const step=span=>{const b=span/6; return Math.pow(10,Math.floor(Math.log10(Math.max(.000001,b))))*[1,2,5,10].find(n=>n>=b/Math.pow(10,Math.floor(Math.log10(Math.max(.000001,b)))));}
    const lonStep=step(spanLon),latStep=step(spanLat);
    const decimals=n=>Math.max(0,-Math.floor(Math.log10(n)));
    for(let i=0,l=Math.ceil(nw.lon/lonStep)*lonStep;i<40&&l<=se.lon+lonStep*.0001;i++,l+=lonStep) {
      const p=localProject({lat:state.center.lat,lon:l});
      s.appendChild(svg("line",{x1:p.x,y1:0,x2:p.x,y2:h,class:"ts-map-gridline"}));
      if(p.x>6&&p.x<w-48)s.appendChild(svg("text",{x:p.x+4,y:18,class:"ts-map-grid-label"},l.toFixed(decimals(lonStep))+"° E"));
    }
    for(let i=0,l=Math.ceil(se.lat/latStep)*latStep;i<40&&l<=nw.lat+latStep*.0001;i++,l+=latStep) {
      const p=localProject({lat:l,lon:state.center.lon});
      s.appendChild(svg("line",{x1:0,y1:p.y,x2:w,y2:p.y,class:"ts-map-gridline"}));
      if(p.y>25&&p.y<h-12)s.appendChild(svg("text",{x:8,y:p.y-5,class:"ts-map-grid-label"},l.toFixed(decimals(latStep))+"° N"));
    }
    if(state.markers.length===0&&!(state.plan&&geometry(state.plan).routes.length)&&!state.boardStop&&!state.accessPreview&&!state.pins.some(Boolean)) {
      s.appendChild(svg("text",{x:w/2,y:h*.46,"text-anchor":"middle",class:"ts-map-context"},"HYDERABAD"));
      s.appendChild(svg("text",{x:w/2,y:h*.46+24,"text-anchor":"middle",class:"ts-map-grid-label"},state.localPending?"Loading offline street geography…":"Street data unavailable · real coordinate view"));
    }
    }
    const g=visibleGeometry();
    state.root?.setAttribute("data-board-walk-active",String(!!state.boardWalk));
    state.root?.setAttribute("data-route-points",g.stops.length);state.root?.setAttribute("data-live-markers",shownMarkers().length);
    state.root?.setAttribute("data-route-shape-legs",g.routes.filter(r=>r.type==="gtfs_shape").length);
    state.root?.setAttribute("data-route-schematic-legs",g.routes.filter(r=>r.type==="stop_sequence_schematic").length);
    state.root?.setAttribute("data-walk-legs",g.routes.filter(r=>r.mode==="walk").length);
    for(const route of g.routes) {
      const pts=route.points.map(localProject).map(p=>p.x.toFixed(2)+","+p.y.toFixed(2)).join(" ");
      s.appendChild(svg("polyline",{points:pts,class:"ts-map-route-outline","data-geometry-type":route.type,"data-travel-mode":route.mode}));
      s.appendChild(svg("polyline",{points:pts,class:"ts-map-route","data-geometry-type":route.type,"data-travel-mode":route.mode}));
    }
    for(const stop of g.stops) {
      const q=localProject(stop); if(!inside(q,w,h)) continue;
      const endpoint=stop.kind!=="stop";
      const circle=svg("circle",{cx:q.x,cy:q.y,r:endpoint?7:3.4,class:endpoint?"ts-map-endpoint":"ts-map-stop"});
      title(circle,pointLabel(stop));s.appendChild(circle);
    }
    // Invisible larger hit targets sit below the actual dots. Pointer events
    // are resolved against current projected coordinates, never DOM order.
    const visibleMarkers=shownMarkers().map((marker,index)=>({marker,index,p:localProject(marker)}))
      .filter(({p})=>inside(p,w,h,0));
    for(const {p} of visibleMarkers){
      s.appendChild(svg("circle",{cx:p.x,cy:p.y,r:MARKER_HIT_RADIUS,class:"ts-map-marker-hit","aria-hidden":"true"}));
    }
    for(const {marker,p,index} of visibleMarkers){
      const c=svg("g",{transform:"translate("+p.x+" "+p.y+")",class:"ts-map-marker ts-bus-marker","data-association":marker.association,"data-marker-index":index,"data-marker-generation":state.markerGeneration,"aria-label":markerLabel(marker,index)});
      title(c,markerLabel(marker,index));
      c.appendChild(svg("rect",{x:-10,y:-10,width:20,height:20,rx:6,class:"ts-bus-background"}));
      c.appendChild(svg("rect",{x:-6,y:-7,width:12,height:12,rx:2.5,class:"ts-bus-body"}));
      c.appendChild(svg("rect",{x:-4.2,y:-5,width:8.4,height:5,rx:1,class:"ts-bus-window"}));
      c.appendChild(svg("circle",{cx:-3.5,cy:3,r:1,class:"ts-bus-window"}));
      c.appendChild(svg("circle",{cx:3.5,cy:3,r:1,class:"ts-bus-window"}));
      c.appendChild(svg("path",{d:"M-4 5v2 M4 5v2",class:"ts-bus-wheels"}));
      s.appendChild(c);
    }
    if(valid(state.boardStop)){const q=localProject(state.boardStop);if(inside(q,w,h)){const circle=svg("circle",{cx:q.x,cy:q.y,r:9,class:"ts-map-board-stop"});title(circle,"Indexed bus stop: "+pointLabel(state.boardStop));s.appendChild(circle);}}
    if(valid(shownPreview())){const q=localProject(shownPreview());if(inside(q,w,h)){const marker=svg("circle",{cx:q.x,cy:q.y,r:10,class:"ts-map-access-preview"});title(marker,"Mapped access point preview, not a selected endpoint");s.appendChild(marker);}}
    if(state.boardWalk){const origin=state.boardWalk.origin,q=localProject(origin);if(inside(q,w,h)){const group=svg("g",{class:"ts-map-board-origin"});title(group,"Requested walking origin: "+pointLabel(origin));group.appendChild(svg("path",{d:"M "+q.x+" "+(q.y+8)+" l -8 -17 a 9 9 0 1 1 16 0 Z",class:"ts-map-pinned"}));group.appendChild(svg("text",{x:q.x,y:q.y-11,"text-anchor":"middle",class:"ts-map-pin-letter"},"O"));s.appendChild(group);}}
    for(const [idx,pin] of shownPins(g.stops).entries()) {
      if(!valid(pin))continue;
      const p=localProject(pin);
      if(!inside(p,w,h))continue;
      const group=svg("g");title(group,(idx?"Destination":"Origin")+" pin: "+pointLabel(pin));
      group.appendChild(svg("path",{d:"M "+p.x+" "+(p.y+8)+" l -8 -17 a 9 9 0 1 1 16 0 Z",class:"ts-map-pinned"}));
      group.appendChild(svg("text",{x:p.x,y:p.y-11,"text-anchor":"middle",class:"ts-map-pin-letter"},idx?"D":"O"));s.appendChild(group);
    }
  }
  function visibleRectangles(w,h) {
    const root=state.root,scope=root?.parentElement;
    const bounds=root?.getBoundingClientRect?.();
    const margin=w<650?16:26;
    const base={left:margin,top:margin,right:w-margin,bottom:h-margin};
    if(!scope?.querySelectorAll||!bounds)return [base];
    const overlays=[];
    const selectors="#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#settings-live,#live-info,.map-legend,.ts-map-attribution,#pick-banner";
    for(const el of scope.querySelectorAll(selectors)) {
      const r=el.getBoundingClientRect();
      if(r.width<=0||r.height<=0||el.hidden)continue;
      const padding=12, offsetX=bounds.left,offsetY=bounds.top;
      const b={left:Math.max(base.left,r.left-offsetX-padding),top:Math.max(base.top,r.top-offsetY-padding),
        right:Math.min(base.right,r.right-offsetX+padding),bottom:Math.min(base.bottom,r.bottom-offsetY+padding)};
      if(b.right>b.left&&b.bottom>b.top)overlays.push(b);
    }
    const live=scope.querySelector("#live-info");
    // At the smallest mobile breakpoint a live summary can leave useful
    // map bands shorter than the normal 90px route-fit threshold.
    const compactLive=w<=350&&live&&!live.hidden&&live.getBoundingClientRect().height>0;
    const minHeight=compactLive?58:90;
    const xs=[...new Set([base.left,base.right,...overlays.flatMap(o=>[o.left,o.right])])].sort((a,b)=>a-b);
    const ys=[...new Set([base.top,base.bottom,...overlays.flatMap(o=>[o.top,o.bottom])])].sort((a,b)=>a-b);
    const result=[];
    for(let a=0;a<xs.length;a++)for(let b=a+1;b<xs.length;b++){
      if(xs[b]-xs[a]<100)continue;
      for(let c=0;c<ys.length;c++)for(let d=c+1;d<ys.length;d++){
        if(ys[d]-ys[c]<minHeight)continue;
        const rect={left:xs[a],right:xs[b],top:ys[c],bottom:ys[d]};
        if(!overlays.some(o=>rect.left<o.right&&rect.right>o.left&&rect.top<o.bottom&&rect.bottom>o.top))result.push(rect);
      }
    }
    /* The expanded detail sheet can intentionally cover the map. Fit again
       via the visible-map button after collapsing if nothing remains visible. */
    return result.length?result:[base];
  }
  function fitOverview(){
    // Centre the city in the exposed area, not underneath the planner.
    // Use a uniform Mercator scale large enough to cover the entire canvas.
    const {w,h}=rootSize(), city=project(INITIAL,0),nw=project(NW,0),se=project(SE,0);
    const area=r=>(r.right-r.left)*(r.bottom-r.top);
    const rect=visibleRectangles(w,h).sort((a,b)=>area(b)-area(a))[0];
    const x=clamp((rect.left+rect.right)/2,w*.32,w*.68);
    const y=clamp((rect.top+rect.bottom)/2,h*.32,h*.68);
    const scale=Math.max(x/(city.x-nw.x),(w-x)/(se.x-city.x),y/(city.y-nw.y),(h-y)/(se.y-city.y));
    state.overview=true;
    state.zoom=clamp(Math.log2(scale*1.06),INITIAL_ZOOM,17);
    state.center=unproject({x:city.x+(w/2-x)/2**state.zoom,y:city.y+(h/2-y)/2**state.zoom},0);
    if(state.providerReady)state.map.jumpTo({center:[state.center.lon,state.center.lat],zoom:state.zoom});
  }
  function updateCoverage(local){
    const box=state.coverage;
    if(!box)return;
    box.hidden=!local;
    if(!local)return;
    const screen=p=>state.providerReady?state.map.project([p.lon,p.lat]):localProject(p);
    const nw=screen(NW),se=screen(SE);
    Object.assign(box.style,{left:nw.x+"px",top:nw.y+"px",width:(se.x-nw.x)+"px",height:(se.y-nw.y)+"px"});
    const limit=state.attribution.querySelector(".ts-coverage");
    if(limit){
      const {w,h}=rootSize();
      const outside=nw.x>w||nw.y>h||se.x<0||se.y<0;
      const msg=outside?"Outside offline map · reset to return":"Offline · limited Hyderabad coverage";
      if(limit.textContent!==msg)limit.textContent=msg;
    }
  }
  function fitPoints(points) {
    if(!points.length)return;
    state.overview=false;
    const {w,h}=rootSize(), projected=points.map(p=>project(p,0));
    // Multiple long shape and walk legs can exceed the engine's argument limit.
    let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
    for(const p of projected){
      left=Math.min(left,p.x);right=Math.max(right,p.x);
      top=Math.min(top,p.y);bottom=Math.max(bottom,p.y);
    }
    const dx=Math.max(right-left,.00001),dy=Math.max(bottom-top,.00001);
    const padX=w<650?26:65;
    const live=state.root?.parentElement?.querySelector("#live-info");
    const compactLive=w<=350&&live&&!live.hidden&&live.getBoundingClientRect().height>0;
    let best=null;
    for(const rect of visibleRectangles(w,h)){
      const bandH=rect.bottom-rect.top;
      const padY=compactLive?Math.min(28,Math.max(16,bandH*.22)):28;
      const width=Math.max(1,rect.right-rect.left-2*padX),height=Math.max(1,bandH-2*padY);
      const scale=Math.min(width/dx,height/dy);
      if(!best||scale>best.scale)best={rect,scale};
    }
    const zoom=clamp(Math.log2(Math.max(.0001,best.scale)),MIN_ZOOM,16.3),scale=Math.pow(2,zoom);
    const centerX=(best.rect.left+best.rect.right)/2,centerY=(best.rect.top+best.rect.bottom)/2;
    state.center=unproject({x:(left+right)/2-(centerX-w/2)/scale,y:(top+bottom)/2-(centerY-h/2)/scale},0);
    state.zoom=zoom;
    if(state.map&&state.providerReady)state.map.jumpTo({center:[state.center.lon,state.center.lat],zoom});
  }
  function fitPlan() {
    positionCredit();
    const g=visibleGeometry();
    const pts=[...g.routes.flatMap(r=>r.points),...g.stops];
    if(state.boardWalk)pts.push(state.boardWalk.origin,state.boardStop);
    else if(state.plan)pts.push(...shownPins(g.stops));
    fitPoints(pts.filter(valid));
  }
  function requestRender(){if(state.frame!==null)return;if(typeof requestAnimationFrame==="function")state.frame=requestAnimationFrame(()=>{state.frame=null;render();});else render();}
  function moveBy(dx,dy) {
    state.overview=false;
    const c=project(state.center,state.zoom);state.center=unproject({x:c.x+dx,y:c.y+dy},state.zoom);
    if(state.map&&state.providerReady) state.map.jumpTo({center:[state.center.lon,state.center.lat]});
    else requestRender();
  }

  function sourceData() {
    const g=visibleGeometry();
    return {
      [IDS.route]:geo(g.routes.map(route=>line(route.points,{geometry_type:route.type,travel_mode:route.mode}))),
      [IDS.stops]:geo(g.stops.map(p=>point(p.lon,p.lat,{kind:p.kind,name:p.name}))),
      [IDS.live]:geo(shownMarkers().map((p,i)=>point(p.lon,p.lat,{association:p.association,index:i,generation:state.markerGeneration}))),
      [IDS.pins]:geo([...shownPins(g.stops).filter(valid).map(p=>point(p.lon,p.lat,{name:p.name,kind:"journey_pin"})),...(state.boardWalk?[point(state.boardWalk.origin.lon,state.boardWalk.origin.lat,{name:"Requested walking origin",kind:"board_origin"})]:[]),...(valid(state.boardStop)?[point(state.boardStop.lon,state.boardStop.lat,{name:state.boardStop.name,kind:"board_stop"})]:[]),...(valid(shownPreview())?[point(shownPreview().lon,shownPreview().lat,{name:"Mapped access preview",kind:"access_preview"})]:[])])
    };
  }
  function clearEndpointLabels() {
    state.routeLabelLayer?.replaceChildren();state.routeLabelBoxes=[];
  }
  function addGLContents() {
    const m=state.map;if(!m||(!m.isStyleLoaded()&&!m.getSource(IDS.route)))return;
    const p=PAL[state.theme],data=sourceData();
    state.root?.setAttribute("data-board-walk-active",String(!!state.boardWalk));
    state.root?.setAttribute("data-route-points",data[IDS.stops].features.length);state.root?.setAttribute("data-live-markers",data[IDS.live].features.length);
    state.root?.setAttribute("data-route-shape-legs",data[IDS.route].features.filter(f=>f.properties.geometry_type==="gtfs_shape").length);
    state.root?.setAttribute("data-route-schematic-legs",data[IDS.route].features.filter(f=>f.properties.geometry_type==="stop_sequence_schematic").length);
    state.root?.setAttribute("data-walk-legs",data[IDS.route].features.filter(f=>f.properties.travel_mode==="walk").length);
    for(const [id,d] of Object.entries(data)) {
      const src=m.getSource(id);
      if(src) src.setData(d);else m.addSource(id,{type:"geojson",data:d});
    }
    const add=(id,type,source,paint,layout,filter)=>{
      if(!m.getLayer(id))m.addLayer({id,type,source,paint,...(layout?{layout}: {}),...(filter?{filter}:{})});
    };
    const lineLayout={"line-cap":"round","line-join":"round"};
    const shapeFilter=["==",["get","geometry_type"],"gtfs_shape"];
    const walkFilter=["==",["get","geometry_type"],"osm_pedestrian_path"];
    const modeColor=["match",["get","travel_mode"],"metro","#7b3fc6",p.route];
    add(IDS.route+"-shape-halo","line",IDS.route,{"line-color":p.outline,"line-width":9},lineLayout,shapeFilter);
    add(IDS.route+"-shape","line",IDS.route,{"line-color":modeColor,"line-width":5},lineLayout,shapeFilter);
    add(IDS.route+"-walk-halo","line",IDS.route,{"line-color":p.outline,"line-width":7,"line-dasharray":[0.6,1.5]},lineLayout,walkFilter);
    add(IDS.route+"-walk","line",IDS.route,{"line-color":"#087e64","line-width":4.2,"line-dasharray":[1,1.55]},lineLayout,walkFilter);
    add(IDS.stops,"circle",IDS.stops,{"circle-radius":["case",["==",["get","kind"],"stop"],3.7,7],
      "circle-color":["case",["==",["get","kind"],"stop"],p.stop,p.endpoint],"circle-stroke-width":["case",["==",["get","kind"],"stop"],1.8,2.6],
      "circle-stroke-color":["case",["==",["get","kind"],"stop"],p.route,p.stop]});
    const busIcon="ts-observed-bus-icon";
    if(!m.hasImage(busIcon)){
      const canvas=document.createElement("canvas");canvas.width=44;canvas.height=44;
      const ctx=canvas.getContext("2d");
      if(ctx){
        ctx.fillStyle="#c47916";ctx.strokeStyle="#fff5dc";ctx.lineWidth=2;
        ctx.beginPath();ctx.roundRect(2,2,40,40,12);ctx.fill();ctx.stroke();
        ctx.fillStyle="#fff";ctx.beginPath();ctx.roundRect(10,8,24,24,5);ctx.fill();
        ctx.fillStyle="#9a580f";ctx.beginPath();ctx.roundRect(13,11,18,10,2);ctx.fill();
        ctx.beginPath();ctx.arc(15,28,1.9,0,Math.PI*2);ctx.arc(29,28,1.9,0,Math.PI*2);ctx.fill();
        ctx.fillStyle="#fff";ctx.fillRect(13,31,4,5);ctx.fillRect(27,31,4,5);
        m.addImage(busIcon,ctx.getImageData(0,0,44,44),{pixelRatio:2});
      }
    }
    if(m.hasImage(busIcon))add(IDS.live,"symbol",IDS.live,{},{"icon-image":busIcon,"icon-allow-overlap":true,"icon-ignore-placement":true});
    add(IDS.pins,"circle",IDS.pins,{"circle-radius":["match",["get","kind"],"access_preview",10,"board_stop",9,8.4],"circle-color":["match",["get","kind"],"access_preview","#fff","board_stop","#fff",p.pin],"circle-stroke-color":["match",["get","kind"],"access_preview","#7b3fc6","board_stop","#1664d9",p.pinStroke],"circle-stroke-width":2.4});
  }
  function drawGLLabels(){if(!state.placeLayer)return;updateCoverage(!state.online);renderRouteLabels(state.map);state.placeLayer.replaceChildren();const hidden=state.online||!state.providerReady;if(hidden)state.placeLayer.setAttribute("hidden","");else{state.placeLayer.removeAttribute("hidden");renderPlaceLabels(state.placeLayer,state.map);}}
  function render() {if(state.providerReady){addGLContents();drawGLLabels();}else renderGrid();}
  function hideGrid(hidden) {
    if(!state.grid)return;
    state.grid.hidden=hidden;
    if(state.localCanvas)state.localCanvas.hidden=hidden||!state.localData;
    if(state.placeLayer){if(!hidden||state.online)state.placeLayer.setAttribute("hidden","");else state.placeLayer.removeAttribute("hidden");}
    if(hidden)state.grid.setAttribute("hidden","");else state.grid.removeAttribute?.("hidden");
  }
  function cleanupMap() {
    clearEndpointLabels();
    if(state.map) {
      if(state.providerReady)try{const c=state.map.getCenter();state.center={lat:c.lat,lon:c.lng};state.zoom=state.map.getZoom();}catch(_){}
      try{state.map.remove()}catch(_){}
    }
    state.map=null;state.providerReady=false;state.enabled=false;state.online=false;
    if(state.abort){state.abort.abort();state.abort=null;}
    if(state.timer){clearTimeout(state.timer);state.timer=null;}
    if(state.engine){state.engine.hidden=true;state.engine.replaceChildren()}
    hideGrid(false);
    renderAttribution();renderGrid();
  }
  function failMap(message) {
    const online=state.online;++state.serial;cleanupMap();
    publishLocal(message);
    state.callback.onBasemapChange?.(false);
    if(online){notify(message);void setBasemap(false,message);}
  }
  async function fetchStyle(signal) {
    if(state.style)return state.style;
    const response=await fetch(PROVIDER_STYLE,{credentials:"omit",referrerPolicy:"no-referrer",redirect:"error",signal});
    if(!response.ok)throw new Error("Basemap style unavailable");
    const raw=validateStyle(await response.json());
    state.style=raw;
    return raw;
  }
  function acceleratedGL() {
    // The geographic CPU map is already interactive. Skip the optional local
    // vector-tile GPU upgrade on software/headless renderers where it only
    // competes for CPU and delays startup.
    try{
      const canvas=document.createElement("canvas");
      const gl=canvas.getContext?.("webgl2",{failIfMajorPerformanceCaveat:true,antialias:false});
      if(!gl)return false;
      const ext=gl.getExtension("WEBGL_debug_renderer_info");
      const vendor=String(gl.getParameter(ext?.UNMASKED_RENDERER_WEBGL||gl.RENDERER));
      const software=/swiftshader|llvmpipe|software|softpipe|lavapipe/i.test(vendor);
      gl.getExtension("WEBGL_lose_context")?.loseContext();
      return !software;
    }catch(_){return false;}
  }
  async function setBasemap(enabled,fallbackReason="") {
    if(!state.root)return false;
    const serial=++state.serial;
    cleanupMap();
    state.enabled=true;state.online=enabled===true;
    state.abort=new AbortController();
    // Draw the genuine local street snapshot while the online provider loads.
    // An absent local asset must not prevent a working online provider.
    const localTask=loadLocalData().catch(()=>null);
    localTask.then(()=>{if(serial===state.serial&&!state.providerReady){
      renderAttribution();renderGrid();if(!state.online)publishLocal(fallbackReason);
    }});
    if(state.online){
      publishBasemap("loading","Loading online street map from OpenFreeMap; local map used while loading.");
      // Include the network style fetch itself in the bounded attempt.
      state.timer=setTimeout(()=>{if(serial===state.serial)failMap("Online street map timed out. Using bundled OpenStreetMap geography.");},15000);
    }else if(state.localData)publishLocal(fallbackReason);
    else publishBasemap("loading","Loading bundled local street geography.");
    try {
      const data=state.online?null:await localTask;
      if(serial!==state.serial||!state.enabled)return false;
      if(!state.online){
        renderAttribution();renderGrid();
        if(!data){state.enabled=false;publishLocal(fallbackReason);return false;}
      }
      if(!window.maplibregl||!window.maplibregl.Map){
        if(state.online)throw new Error("WebGL map renderer unavailable");
        state.enabled=false;publishLocal(fallbackReason);state.callback.onBasemapChange?.(false);return false;
      }
      if(!state.online&&!acceleratedGL()){
        state.enabled=false;publishLocal(fallbackReason);state.callback.onBasemapChange?.(false);return false;
      }
      const raw=state.online?await fetchStyle(state.abort.signal):localStyle(data);
      if(serial!==state.serial||!state.enabled)return false;
      if(!state.timer)state.timer=setTimeout(()=>{if(serial===state.serial)failMap("Map display timed out. Using bundled OpenStreetMap geography.");},15000);
      window.maplibregl.setWorkerUrl("/vendor/maplibre-gl-csp-worker.js");
      let map;
      map=new window.maplibregl.Map({
        container:state.engine,
        style:state.online?quietOnlineStyle(raw):raw,
        center:[state.center.lon,state.center.lat],zoom:state.zoom,minZoom:MIN_ZOOM,maxZoom:17,
        attributionControl:false,dragRotate:false,pitchWithRotate:false,touchPitch:false,keyboard:false,
        renderWorldCopies:false,fadeDuration:0,cancelPendingTileRequestsWhileZooming:true,
        maxBounds:[[77.7,16.85],[79.25,18.1]],
        transformRequest(url) {
          if(!state.online){
            const local=new URL(url,window.location.href);
            if(local.origin!==window.location.origin||!["/basemap/hyderabad.geojson","/vendor/maplibre-gl-csp-worker.js"].includes(local.pathname))throw new Error("Map resource outside local assets");
            return {url:local.href,credentials:"same-origin"};
          }
          if(!allowedURL(url))throw new Error("Map resource outside approved provider");
          return {url:new URL(url,PROVIDER_STYLE).href,credentials:"omit"};
        }
      });
      state.map=map;
      map.touchZoomRotate?.disableRotation();
      map.getCanvas().tabIndex=-1; // One keyboard target across renderers.
      map.on("movestart",e=>{if(e.originalEvent&&map===state.map)state.overview=false;});
      /* Keep loading map visually behind geographic plot, then reveal it. */
      state.engine.hidden=false;map.resize();
      map.on("moveend",()=>{if(map!==state.map||!state.providerReady)return;const c=map.getCenter();state.center={lat:c.lat,lon:c.lng};state.zoom=map.getZoom();drawGLLabels()});
      map.on("move",()=>{if(map===state.map&&state.providerReady)drawGLLabels()});
      function hitGL(q){
        if(state.boardWalk||!map.getLayer(IDS.live))return null;
        try{
          const r=MARKER_HIT_RADIUS;
          const rendered=map.queryRenderedFeatures([[q.x-r,q.y-r],[q.x+r,q.y+r]],{layers:[IDS.live]});
          const indices=new Set(rendered.filter(f=>Number(f.properties?.generation)===state.markerGeneration)
            .map(f=>Number(f.properties?.index)));
          return nearestMarker(state.markers,indices,p=>map.project([p.lon,p.lat]),q);
        }catch(_){return null;}
      }
      map.on("click",e=>{
        if(map!==state.map||!state.providerReady)return;
        const marker=hitGL(e.point);
        if(marker){state.callback.onMarker?.(marker);return;}
        if(inspectStop(p=>map.project([p.lon,p.lat]),e.point))return;
        const picked={lat:e.lngLat.lat,lon:e.lngLat.lng};if(valid(picked))state.callback.onPick?.(picked);
      });
      map.on("mousemove",e=>{
        if(map!==state.map||!state.providerReady)return;
        map.getCanvas().style.cursor=hitGL(e.point)?"pointer":"";
      });
      map.on("webglcontextlost",()=>{if(serial===state.serial)failMap("Map graphics unavailable. Using local street geography.");});
      map.on("error",()=>{
        /* Treat source/tile errors as an unavailable layer, not partial street data. */
        if(serial===state.serial)failMap("Map unavailable. Using local street geography.");
      });
      return await new Promise(resolve=>{
        let finished=false;
        const finish=ok=>{if(!finished){finished=true;resolve(ok)}};
        map.once("load",()=>{
          if(serial!==state.serial||state.map!==map){finish(false);return;}
          try {
            // The local canvas stays interactive during loading. Never replace
            // an intervening zoom, keyboard pan or route fit with stale bounds.
            map.resize();
            map.jumpTo({center:[state.center.lon,state.center.lat],zoom:state.zoom});
            addGLContents();
            if(state.timer){clearTimeout(state.timer);state.timer=null;}
            state.providerReady=true;
            hideGrid(true);renderAttribution();map.resize();drawGLLabels();
            state.root?.setAttribute("data-basemap",state.online?"online":"local");
            state.root?.setAttribute("data-renderer","webgl");
            state.root?.setAttribute("data-basemap-features",state.online?0:state.localData.features.length);
            if(state.online)publishBasemap("online","Online street map · OpenFreeMap. Live bus evidence is separate.");
            else publishLocal(fallbackReason);
            state.callback.onBasemapChange?.(state.online);finish(state.online);
          }catch(_){failMap("Map unavailable. Using local street geography.");finish(false);}
        });
        map.once("error",()=>finish(false));
        map.once("remove",()=>finish(false));
        setTimeout(()=>finish(state.map===map&&state.providerReady&&state.online),16000);
      });
    } catch (_) {
      if(serial===state.serial)failMap(state.online?"Online street map unavailable. Using bundled OpenStreetMap geography.":"Local street graphics unavailable. Using real geographic fallback.");
      return false;
    }
  }

  function mount(container,callback={}) {
    destroy();state.root=container;state.callback=callback;state.theme="light";
    state.preferOnline=callback.preferOnline===true;
    try{if(new URLSearchParams(window.location?.search||"").get("map")==="offline")state.preferOnline=false;}catch(_){}
    state.root.classList.add("ts-map-root");
    state.root.setAttribute("data-map-theme",state.theme);
    state.root.setAttribute("data-map-mode","street");
    if(!state.root.hasAttribute("tabindex"))state.root.setAttribute("tabindex","0");
    state.root.setAttribute("role","region");
    state.root.setAttribute("aria-label","Geographical transit map");
    state.root.setAttribute("aria-describedby","map-keyboard-help");
    state.engine=html("div","ts-map-engine");state.engine.hidden=true;
    state.localCanvas=html("canvas","ts-map-offline-canvas");state.localCanvas.hidden=true;state.localCanvas.setAttribute("aria-hidden","true");
    state.attribution=html("div","ts-map-attribution");
    if(typeof document.createElementNS!=="function") {
      state.grid=html("div","ts-map-grid");container.replaceChildren(state.engine,state.grid,state.attribution);state.attribution.textContent="Coordinate map unavailable in this environment";return;
    }
    state.grid=svg("svg",{class:"ts-map-grid",role:"img","aria-label":"Geographic street map and transit observations.",focusable:"false"});
    state.placeLayer=svg("svg",{class:"ts-map-place-labels","aria-hidden":"true",focusable:"false"});state.placeLayer.setAttribute("hidden","");
    state.routeLabelLayer=svg("svg",{class:"ts-map-route-labels","aria-hidden":"true",focusable:"false"});
    state.coverage=html("div","ts-map-coverage");state.coverage.hidden=true;
    state.coverage.setAttribute("aria-hidden","true");
    container.replaceChildren(state.engine,state.localCanvas,state.coverage,state.grid,state.placeLayer,state.routeLabelLayer,state.attribution);
    fitOverview();
    renderAttribution();renderGrid();
    state.root.addEventListener("keydown",keyHandler);
    // A pin is picked on pointerup, which brings the search panel back under
    // the finger. Suppress the touch-generated mouse click on that new target.
    // Keep this local to the fallback grid while a pick is active.
    state.grid.addEventListener("touchstart",e=>{
      if(e.cancelable&&state.root?.getAttribute("data-picking")==="true")e.preventDefault();
    },{passive:false});
    state.grid.addEventListener("pointerdown",e=>{
      if(e.button!==undefined&&e.button!==0||e.isPrimary===false)return;
      state.drag={id:e.pointerId,x:e.clientX,y:e.clientY,originalX:e.clientX,originalY:e.clientY,
        moved:false,generation:state.markerGeneration};
      try{state.grid.setPointerCapture?.(e.pointerId);}catch(_){}
    });
    state.grid.addEventListener("pointermove",e=>{
      const d=state.drag;if(!d||d.id!==e.pointerId)return;
      const dx=e.clientX-d.x,dy=e.clientY-d.y;d.x=e.clientX;d.y=e.clientY;
      if(Math.hypot(e.clientX-d.originalX,e.clientY-d.originalY)>8)d.moved=true;
      if(d.moved)moveBy(-dx,-dy);
    });
    const end=e=>{
      const d=state.drag;if(!d||d.id!==e.pointerId)return;
      state.drag=null;
      if(d.moved||Math.hypot(e.clientX-d.originalX,e.clientY-d.originalY)>8)return;
      // A refresh during a tap must not select an observation from the old feed.
      if(d.generation!==state.markerGeneration)return;
      const r=state.grid.getBoundingClientRect(),{w,h}=state.renderedSize;
      const q={x:(e.clientX-r.left)*(r.width?w/r.width:1),y:(e.clientY-r.top)*(r.height?h/r.height:1)};
      const markers=shownMarkers(),indices=markers.map((_,i)=>i).filter(i=>inside(localProject(markers[i]),w,h,0));
      const marker=nearestMarker(markers,indices,localProject,q);
      if(marker){state.callback.onMarker?.(marker);return;}
      if(inspectStop(localProject,q))return;
      const p=localUnproject(q.x,q.y);if(valid(p))state.callback.onPick?.(p);
    };
    state.grid.addEventListener("pointerup",end);
    const cancel=e=>{if(state.drag?.id===e.pointerId)state.drag=null;};
    state.grid.addEventListener("pointercancel",cancel);state.grid.addEventListener("lostpointercapture",cancel);
    state.grid.addEventListener("wheel",e=>{e.preventDefault();zoom(e.deltaY<0?.5:-.5);},{passive:false});
    if(typeof ResizeObserver==="function") {
      state.resize=new ResizeObserver(()=>{if(state.map&&state.providerReady)state.map.resize();if(state.plan||state.boardWalk)fitPlan();else if(state.overview)fitOverview();render();});
      state.resize.observe(container);
      // An expanded/collapsed overlay can occlude optional text without
      // resizing the map. Recalculate labels, without moving the camera.
      state.creditResize=new ResizeObserver(()=>{positionCredit();requestRender();});
      for(const el of container.parentElement?.querySelectorAll("#search-panel,#journey-sheet,.floating-toolbar,.map-actions,#settings-live,#live-info,.map-legend")||[])state.creditResize.observe(el);
      state.creditResize.observe(state.attribution);
    }
    void setBasemap(state.preferOnline);
  }
  function setPicking(active){
    state.root?.setAttribute("data-picking",String(!!active));
  }
  function keyHandler(e) {
    if((e.target!==state.root&&e.target!==state.map?.getCanvas())||e.ctrlKey||e.metaKey||e.altKey)return;
    const key=e.key;
    if(["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","+","=","-","Enter"," "].includes(key))e.preventDefault();else return;
    if(key==="ArrowLeft")moveBy(-80,0);
    else if(key==="ArrowRight")moveBy(80,0);
    else if(key==="ArrowUp")moveBy(0,-80);
    else if(key==="ArrowDown")moveBy(0,80);
    else if(key==="+"||key==="=")zoom(.7);
    else if(key==="-")zoom(-.7);
    else if(key==="Enter"||key===" ")state.callback.onPick?.({...state.center});
  }
  function destroy() {
    ++state.serial;if(state.frame!==null&&typeof cancelAnimationFrame==="function")cancelAnimationFrame(state.frame);state.frame=null;cleanupMap();state.resize?.disconnect();state.resize=null;state.creditResize?.disconnect();state.creditResize=null;state.creditSize=null;state.attribution?.remove();
    if(state.root)state.root.removeEventListener("keydown",keyHandler);
    state.root=null;state.grid=null;state.engine=null;state.attribution=null;state.coverage=null;state.drag=null;state.localCanvas=null;state.canvasKey=null;state.placeLayer=null;state.routeLabelLayer=null;state.routeLabelBoxes=[];
    state.plan=null;state.markers=[];state.pins=[null,null];state.boardStop=null;state.boardWalk=null;state.accessPreview=null;state.center={...INITIAL};state.zoom=INITIAL_ZOOM;
  }
  function setTheme(theme) {
    // App appearance is independent of cartography: street stays light.
    state.appTheme=theme==="dark"?"dark":"light";
    if(state.root)state.root.setAttribute("data-app-map-theme",state.appTheme);
  }
  function setPlan(journey) {
    state.drag=null;
    if(state.boardWalk){state.boardWalk=null;state.boardStop=null;state.markerGeneration++;}state.plan=journey||null;fitPlan();render();
    const selected=state.plan;
    /* The journey summary and route-search collapse update in the same tick.
       Measure the settled overlays before fitting the actual route to view. */
    if(selected&&typeof requestAnimationFrame==="function")requestAnimationFrame(()=>{
      if(selected!==state.plan||!state.root)return;fitPlan();render();
    });
  }
  function setMarkers(observations) {state.markerGeneration++;state.markers=cleanMarkers(observations);render();}
  function setBoardStop(stop,focus=false){
    const next=normalize(stop);const changed=state.boardWalk&&(!next||!state.boardStop||next.lat!==state.boardStop.lat||next.lon!==state.boardStop.lon);
    if(changed){state.boardWalk=null;state.markerGeneration++;}
    state.boardStop=next;if(focus&&next){if(state.boardWalk)fitPlan();else fitPoints([next]);}else if(changed&&!next)fitPlan();render();
  }
  function setBoardWalk(walk,origin,stop,focus=true){
    const a=normalize(origin),b=normalize(stop);state.markerGeneration++;
    if(!a||!b||walk?.type!=="osm_pedestrian_path"||!Array.isArray(walk.path)||walk.path.length<2||walk.path.length>4096||!walk.path.every(valid)){
      const had=!!state.boardWalk;state.boardWalk=null;if(had&&focus)fitPlan();render();return false;
    }
    state.boardWalk={path:walk.path.map(normalize),origin:a};state.boardStop=b;
    if(focus)fitPlan();render();return true;
  }
  function setAccessPreview(point,anchor){const next=normalize(point);if(!next&&!state.accessPreview)return;state.accessPreview=next;if(state.accessPreview)fitPoints([state.accessPreview,normalize(anchor)].filter(valid));render();}
  function setPins(origin,destination) {state.pins=[normalize(origin),normalize(destination)];render();}
  function zoom(delta) {
    state.overview=false;
    state.zoom=clamp(state.zoom+Number(delta||0),MIN_ZOOM,17);if(state.map&&state.providerReady)state.map.jumpTo({zoom:state.zoom});else renderGrid();
  }
  function reset() {
    const g=visibleGeometry();if(g.routes.length||g.stops.length)fitPlan();else if(state.boardStop)fitPoints([state.boardStop]);else fitOverview();
    render();
  }
  window.TransitMap=Object.freeze({mount,setTheme,setPicking,setBasemap,setPreferOnline,retryOnline,getBasemapStatus,setPlan,setMarkers,setPins,setBoardStop,setBoardWalk,setAccessPreview,zoom,reset,destroy});
})();
