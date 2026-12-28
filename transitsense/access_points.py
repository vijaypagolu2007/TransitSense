"""Explicit alternative mapped points near public landmarks, not entrance inference."""
from __future__ import annotations
import math,sqlite3,time
from . import map_geometry,walking
RADII=(400,800);MAX_LIMIT=5;MAX_NODES=20_000;MAX_STOPS=5_000
MAX_CANDIDATE_CHECKS=24;MAX_PATH_CHECKS=36;MAX_STOPS_PER_CANDIDATE=6
MAX_WALK_M=1800;MAX_SNAP_M=30;MIN_SEPARATION_M=60;ATTEMPT_SPACING_M=35
MAX_PROOF_POINTS=1024;SOFT_BUDGET_SECONDS=5.0
MAX_STOP_SNAP_CHECKS=72;MAX_ANCHOR_STOPS=24;ANCHOR_STOP_MARGIN_M=200;MAX_ANCHOR_ROWS=4096
MAX_STOP_SCREEN_CANDIDATES=18
NOTE=("These are alternative points on the mapped pedestrian network, not verified landmark entrances. "
      "Distance from the original landmark is straight-line displacement, not a walking connection. "
      "Choose a point explicitly only if it is a suitable public location. "
      "The proof covers mapped outdoor graph travel between that new point and a nearby indexed stop only; "
      "the stop snap gap, station/entrance access, crossings, accessibility and current service are unverified. "
      "A qualifying point does not guarantee a complete journey. The bounded search is not exhaustive.")
def _box(lat,lon,radius):
    dy=(radius+2)/110_500;dx=dy/max(.1,math.cos(math.radians(lat)));return lat-dy,lat+dy,lon-dx,lon+dx
def _distance(a,b):return walking.distance_m((a['lat'],a['lon']),(b['lat'],b['lon']))
def _nodes(conn,point,radius):
    rows=conn.execute('SELECT id,lat,lon FROM nodes WHERE snap=1 AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? ORDER BY lat,lon,id LIMIT ?',(*_box(point['lat'],point['lon'],radius),MAX_NODES+1)).fetchall()
    partial=len(rows)>MAX_NODES;unique={}
    for _,lat,lon in rows[:MAX_NODES]:
        if not map_geometry.inside_bbox(lat,lon):continue
        p={'lat':float(lat),'lon':float(lon)};d=_distance(point,p)
        if 1<=d<=radius:
            p['_distance']=d;unique.setdefault((p['lat'],p['lon']),p)
    return sorted(unique.values(),key=lambda p:(p['_distance'],p['lat'],p['lon'])),partial
def _stops(conn,point,radius,direction,eligible_screening=False):
    if direction=='access':
        clause='a.departure IS NOT NULL AND COALESCE(a.pickup_type,0)=0 AND EXISTS(SELECT 1 FROM stop_times b WHERE b.trip_id=a.trip_id AND b.sequence>a.sequence AND b.arrival IS NOT NULL AND COALESCE(b.drop_off_type,0)=0)'
    else:
        clause='a.arrival IS NOT NULL AND COALESCE(a.drop_off_type,0)=0 AND EXISTS(SELECT 1 FROM stop_times b WHERE b.trip_id=a.trip_id AND b.sequence<a.sequence AND b.departure IS NOT NULL AND COALESCE(b.pickup_type,0)=0)'
    if eligible_screening:
        if direction=='access':
            clause=('a.departure>=0 AND COALESCE(a.pickup_type,0)=0 AND EXISTS(SELECT 1 FROM stop_times b JOIN stops z ON z.stop_id=b.stop_id '
                    'WHERE b.trip_id=a.trip_id AND b.sequence>a.sequence AND b.arrival>=a.departure AND COALESCE(b.drop_off_type,0)=0 AND COALESCE(z.location_type,0)=0)')
        else:
            clause=('a.arrival>=0 AND COALESCE(a.drop_off_type,0)=0 AND EXISTS(SELECT 1 FROM stop_times b JOIN stops z ON z.stop_id=b.stop_id '
                    'WHERE b.trip_id=a.trip_id AND b.sequence<a.sequence AND b.departure>=0 AND b.departure<=a.arrival AND COALESCE(b.pickup_type,0)=0 AND COALESCE(z.location_type,0)=0)')
        clause=('COALESCE(s.location_type,0)=0 AND EXISTS(SELECT 1 FROM trips t JOIN routes r ON r.route_id=t.route_id WHERE t.trip_id=a.trip_id '
                'AND NOT EXISTS(SELECT 1 FROM frequencies f WHERE f.trip_id=t.trip_id)) AND '+clause)
    sql=('SELECT s.stop_id,s.name,s.lat,s.lon,EXISTS(SELECT 1 FROM stop_times a WHERE a.stop_id=s.stop_id AND '+clause+') as eligible '
         'FROM stops s WHERE s.lat BETWEEN ? AND ? AND s.lon BETWEEN ? AND ? '
         'AND EXISTS(SELECT 1 FROM stop_times t WHERE t.stop_id=s.stop_id) ORDER BY s.stop_id LIMIT ?')
    rows=conn.execute(sql,(*_box(point['lat'],point['lon'],radius+MAX_WALK_M),MAX_STOPS+1)).fetchall()
    if len(rows)>MAX_STOPS:return [],True
    out=[]
    for sid,name,lat,lon,eligible in rows:
        if not isinstance(sid,str) or not isinstance(name,str) or not map_geometry.inside_bbox(lat,lon):continue
        p={'stop_id':sid,'name':name,'lat':float(lat),'lon':float(lon),'eligible':bool(eligible)}
        if _distance(point,p)<=radius+MAX_WALK_M+1:out.append(p)
    return out,False
def _candidate_queue(nodes,point):
    """Nearest first, then round-robin over angular sectors with spacing."""
    if not nodes:return []
    buckets=[[] for _ in range(8)]
    for p in nodes:
        dx=(p['lon']-point['lon'])*math.cos(math.radians(point['lat']));dy=p['lat']-point['lat']
        sector=int(((math.atan2(dy,dx)+2*math.pi)%(2*math.pi))/(math.pi/4))%8;buckets[sector].append(p)
    chosen=[];positions=[0]*8
    while len(chosen)<MAX_CANDIDATE_CHECKS:
        round_items=[]
        for i,bucket in enumerate(buckets):
            while positions[i]<len(bucket):
                p=bucket[positions[i]];positions[i]+=1
                if all(_distance(p,q)>=ATTEMPT_SPACING_M for q in chosen):round_items.append((p,i));break
        if not round_items:break
        for p,_ in sorted(round_items,key=lambda item:(item[0]['_distance'],item[1],item[0]['lat'],item[0]['lon'])):
            if all(_distance(p,q)>=ATTEMPT_SPACING_M for q in chosen):
                chosen.append(p)
                if len(chosen)>=MAX_CANDIDATE_CHECKS:return chosen
    return chosen
def _shortlist(stops,point):
    ranked=sorted(((map_geometry.distance_m(point['lat'],point['lon'],s['lat'],s['lon']),s) for s in stops),key=lambda item:(item[0],item[1]['name'],item[1]['stop_id']))
    return [s for gap,s in ranked[:MAX_STOPS_PER_CANDIDATE] if gap<=MAX_WALK_M and s['eligible']]
def _screen_shortlist(stops,point,favored):
    """Directional eligibility precedes ranking and the finite shortlist cap."""
    ranked=[]
    for s in stops:
        if not s['eligible']:continue
        gap=_distance(point,s)
        if gap<=MAX_WALK_M:ranked.append((s['stop_id'] not in favored,gap,s['name'],s['stop_id'],s))
    ranked.sort(key=lambda x:x[:4])
    return [s for *_,s in ranked[:MAX_STOP_SCREEN_CANDIDATES]],len(ranked)>MAX_STOP_SCREEN_CANDIDATES
def _anchor_preferences(conn,nodes,stops,point,radius,direction,snapper):
    # Directional one-edge neighbors of canonical eligible stop snaps; purely
    # a work ordering heuristic. Every suggestion still needs canonical route().
    near=sorted((s for s in stops if s['eligible'] and _distance(point,s)<=radius+ANCHOR_STOP_MARGIN_M),key=lambda s:(_distance(point,s),s['name'],s['stop_id']))[:MAX_ANCHOR_STOPS]
    stop_by_node={}
    for s in near:
        snap=snapper(s)
        if snap is not None:stop_by_node.setdefault(snap[1],set()).add(s['stop_id'])
    if not stop_by_node:return {},False
    keys=sorted(stop_by_node);marks=','.join('?' for _ in keys);box=_box(point['lat'],point['lon'],radius)
    if direction=='access':
        sql=f'SELECT n.lat,n.lon,e.dst FROM nodes n JOIN edges e ON e.src=n.id WHERE n.snap=1 AND n.lat BETWEEN ? AND ? AND n.lon BETWEEN ? AND ? AND e.dst IN ({marks}) ORDER BY n.lat,n.lon,e.dst LIMIT ?'
        args=(*box,*keys,MAX_ANCHOR_ROWS+1)
    else:
        sql=f'SELECT n.lat,n.lon,e.src FROM nodes n JOIN edges e ON e.dst=n.id WHERE n.snap=1 AND n.lat BETWEEN ? AND ? AND n.lon BETWEEN ? AND ? AND e.src IN ({marks}) ORDER BY n.lat,n.lon,e.src LIMIT ?'
        args=(*box,*keys,MAX_ANCHOR_ROWS+1)
    rows=conn.execute(sql,args).fetchall()
    valid={(p['lat'],p['lon']) for p in nodes};pref={}
    for lat,lon,sid in rows[:MAX_ANCHOR_ROWS]:
        coord=(lat,lon)
        if coord in valid:pref.setdefault(coord,set()).update(stop_by_node[sid])
    return pref,len(rows)>MAX_ANCHOR_ROWS

def _mixed_queue(nodes,point,preferred):
    general=_candidate_queue(nodes,point)
    anchors=_candidate_queue([p for p in nodes if (p['lat'],p['lon']) in preferred],point)
    chosen=[]
    for i in range(max(len(general),len(anchors))):
        for branch in (anchors,general):
            if i>=len(branch):continue
            p=branch[i]
            if all(_distance(p,q)>=ATTEMPT_SPACING_M for q in chosen):chosen.append(p)
            if len(chosen)>=MAX_CANDIDATE_CHECKS:return chosen
    return chosen

def _proof(graph,point,stop,direction,digest,eligible_screening=False):
    a,b=(point,stop) if direction=='access' else (stop,point)
    proof=graph.route(a,b,max_distance_m=MAX_WALK_M,max_snap_m=MAX_SNAP_M)
    if eligible_screening:
        from .walk_to_stops_policy import validate_path
        if validate_path(proof,a,b,digest) is None:return None
    if not isinstance(proof,dict) or proof.get('type')!='osm_pedestrian_path':return None
    path=proof.get('path');ev=proof.get('evidence')
    if not isinstance(path,list) or not 2<=len(path)<=MAX_PROOF_POINTS or not isinstance(ev,dict) or ev.get('sha256')!=digest:return None
    if any(not isinstance(p,dict) or not map_geometry.inside_bbox(p.get('lat'),p.get('lon')) for p in path):return None
    vals=[proof.get(k) for k in ('distance_m','estimated_seconds','origin_snap_m','destination_snap_m')]
    if any(type(v) is not int or v<0 for v in vals):return None
    metres,seconds,origin_gap,dest_gap=vals
    candidate_gap,stop_gap=(origin_gap,dest_gap) if direction=='access' else (dest_gap,origin_gap)
    endpoint=path[0] if direction=='access' else path[-1];stop_endpoint=path[-1] if direction=='access' else path[0]
    if candidate_gap!=0 or point['lat']!=endpoint['lat'] or point['lon']!=endpoint['lon']:return None
    if stop_gap>MAX_SNAP_M or metres+stop_gap>MAX_WALK_M or metres<=0 or seconds<=0:return None
    if abs(_distance(stop,stop_endpoint)-stop_gap)>.51:return None
    return {'walk_path_m':metres,'walk_seconds':seconds,'candidate_snap_m':0,'stop_snap_m':stop_gap,'edge_count':len(path)-1,'walk_source_sha256':digest,'walk_source':ev.get('source'),'walk_snapshot':ev.get('snapshot'),'walk_attribution':ev.get('attribution'),'walk_license_url':ev.get('license_url'),'proof_path':[{'lat':float(p['lat']),'lon':float(p['lon'])} for p in path]}
def suggest_access_points(bus_conn,walk_graph,landmark,direction,*,radius_m=400,limit=5,eligible_screening=False):
    """Return alternate points; never mutate the original landmark."""
    if not isinstance(landmark,dict) or not map_geometry.inside_bbox(landmark.get('lat'),landmark.get('lon')):raise ValueError('Invalid public landmark coordinate.')
    if direction not in ('access','egress') or type(radius_m) is not int or radius_m not in RADII or type(limit) is not int or not 1<=limit<=MAX_LIMIT or type(eligible_screening) is not bool:raise ValueError('Invalid directional access search limits.')
    point={'lat':float(landmark['lat']),'lon':float(landmark['lon'])}
    started=time.monotonic();checked=0;paths=0;partial=False;nodes=[];queue=[];selected=[];snap_checks=0;anchor_count=0;screen_rejections=0;proof_checks=0
    def result(status,reason):
        out=sorted(selected,key=lambda p:(p['straight_line_m'],p['lat'],p['lon'],p['stop_id']))
        for i,item in enumerate(out,1):item['name']=f'Mapped pedestrian point {i}'
        return {'status':status,'direction':direction,'radius_m':radius_m,'candidates':out,'coverage':{'nodes_in_radius':len(nodes),'candidate_checks':checked,'path_checks':paths,'search_truncated':partial,'elapsed_seconds':round(time.monotonic()-started,3),'soft_budget_seconds':SOFT_BUDGET_SECONDS,'max_candidate_checks':MAX_CANDIDATE_CHECKS,'max_path_checks':MAX_PATH_CHECKS,'minimum_separation_m':MIN_SEPARATION_M,'stop_snap_checks':snap_checks,'max_stop_snap_checks':MAX_STOP_SNAP_CHECKS,'anchor_candidates':anchor_count,
            **({'eligible_screening':True,'max_stop_screen_candidates_per_point':MAX_STOP_SCREEN_CANDIDATES,'snap_screen_rejections':screen_rejections,'independent_directed_proof_checks':proof_checks} if eligible_screening else {})},'reason':reason,'note':NOTE}
    if bus_conn is None or not getattr(walk_graph,'available',False):return result('unavailable','Local bus schedule or mapped walking graph unavailable.')
    try:
        with walk_graph._open() as graph_conn:
            meta=dict(graph_conn.execute('SELECT key,value FROM metadata'))
            if not walking._valid_metadata(meta):return result('unavailable','Walking graph source could not be validated.')
            digest=meta['sha256'];nodes,node_partial=_nodes(graph_conn,point,radius_m);partial|=node_partial
            stops,stop_partial=_stops(bus_conn,point,radius_m,direction,eligible_screening);partial|=stop_partial
            if stop_partial:return result('no_candidates','Indexed stop shortlist exceeded the bounded search; no suggestion was inferred.')
            cache={}
            def over_budget():return time.monotonic()-started>=SOFT_BUDGET_SECONDS
            def snapper(stop):
                nonlocal snap_checks,partial
                sid=stop['stop_id']
                if sid in cache:return cache[sid]
                if snap_checks>=MAX_STOP_SNAP_CHECKS or over_budget():partial=True;return None
                snap_checks+=1;cache[sid]=walk_graph._snap(graph_conn,stop['lat'],stop['lon'],MAX_SNAP_M)
                return cache[sid]
            pref,anchor_partial=_anchor_preferences(graph_conn,nodes,stops,point,radius_m,direction,snapper)
            partial|=anchor_partial;anchor_count=len(pref);queue=_mixed_queue(nodes,point,pref);records=[]
            for p in queue:
                favored=pref.get((p['lat'],p['lon']),set())
                if eligible_screening:
                    candidates,truncated=_screen_shortlist(stops,p,favored);partial|=truncated
                else:
                    candidates=_shortlist(stops,p)
                    candidates.sort(key=lambda s:s['stop_id'] not in favored)
                records.append((p,candidates))
            seen=set();qualified=set();per_point={}
            # Offer each candidate its first eligible stop before spending another path call at the same point.
            for rank in range(MAX_STOP_SCREEN_CANDIDATES if eligible_screening else MAX_STOPS_PER_CANDIDATE):
                if len(selected)>=limit or paths>=MAX_PATH_CHECKS or over_budget():break
                for i,(p,options) in enumerate(records):
                    if len(selected)>=limit or paths>=MAX_PATH_CHECKS or over_budget():break
                    if i not in seen:seen.add(i);checked+=1
                    if i in qualified or rank>=len(options) or any(_distance(p,x)<MIN_SEPARATION_M for x in selected):continue
                    if eligible_screening and per_point.get(i,0)>=MAX_STOPS_PER_CANDIDATE:
                        partial=True;continue
                    stop=options[rank]
                    snap=snapper(stop)
                    if snap is None or eligible_screening and (snap[2],snap[3])==(p['lat'],p['lon']):
                        if eligible_screening:screen_rejections+=1
                        continue
                    if eligible_screening:per_point[i]=per_point.get(i,0)+1
                    paths+=1;proof=_proof(walk_graph,p,stop,direction,digest,**({'eligible_screening':True} if eligible_screening else {}))
                    if proof is None:continue
                    if eligible_screening:
                        from .walk_to_stops import verify_directed_path
                        a,b=(p,stop) if direction=='access' else (stop,p)
                        if over_budget():partial=True;break
                        proof_checks+=1
                        verified=verify_directed_path(walk_graph,{'path':proof['proof_path']},a,b,digest)
                        if verified is None:partial=True
                        if verified is not True or over_budget():continue
                    qualified.add(i)
                    selected.append({'lat':p['lat'],'lon':p['lon'],'straight_line_m':round(p['_distance']),'stop_id':stop['stop_id'],'stop_name':stop['name'],'stop_lat':stop['lat'],'stop_lon':stop['lon'],**proof})
            if over_budget() or (checked>=MAX_CANDIDATE_CHECKS and len(selected)<limit) or (paths>=MAX_PATH_CHECKS and len(selected)<limit):partial=True
        if eligible_screening and walk_graph.source_digest()!=digest:
            selected.clear();partial=True;return result('unavailable','Mapped source changed; suggestions discarded.')
        return result('ok' if selected else 'no_candidates','Explicit alternative mapped points found.' if selected else 'No qualifying directional mapped point found within this bounded radius. This does not establish that access or service is unavailable.')
    except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError,KeyError):
        selected.clear();partial=True
        return result('unavailable','Local indexed access evidence could not be checked.')
