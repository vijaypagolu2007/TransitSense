"""Actual loopback HTTP integration, with no provider/model network calls."""
from contextlib import closing
from html.parser import HTMLParser
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from transitsense.webserver import make_server

NAME='Central – తెలుగు 🚇'
SECRET='PRIVATE_WEB_ERROR_MARKER_NOT_A_REAL_SECRET'


class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.token=None
    def handle_starttag(self,tag,attrs):
        fields=dict(attrs)
        if tag=='meta' and fields.get('name')=='transitsense-token':
            self.token=fields.get('content')


class FakeService:
    def __init__(self):
        self.state_calls=0
        self.calls=[]
        self.failure=None
    def state(self):
        self.state_calls+=1
        if self.failure:raise self.failure
        return {'status':'ok','label':NAME,'indexes':{},'commutes':[],'model_configured':False}
    def dispatch(self,action,payload):
        self.calls.append((action,payload))
        if self.failure:raise self.failure
        return {'status':'ok','action':action,'payload':payload,'label':NAME}


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.stub=FakeService()
        self.server=make_server(self.root/'indexes',self.root/'memory.sqlite3',port=0,service=self.stub)
        self.addCleanup(self.server.server_close)
        self.host,self.port=self.server.server_address[:2]
        self.origin=f'http://127.0.0.1:{self.port}'
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':0.01},daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        status,headers,body=self.request('GET','/')
        self.assertEqual(status,200,body)
        parser=MetaParser();parser.feed(body.decode('utf-8'))
        self.assertTrue(parser.token,'HTML must provide a session token')
        self.token=parser.token
        self.assertNotEqual(self.token,'__TRANSITSENSE_TOKEN__')
        self.assertGreaterEqual(len(self.token),24)

    def stop(self):
        self.server.shutdown()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def request(self,method,path,headers=None,body=None,*,raw=False):
        # Close every socket explicitly: Windows doesn't permit directory or
        # file cleanup reliably when resources are left to GC.
        headers=headers or {}
        with closing(http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)) as client:
            if raw:
                client.putrequest(method,path,skip_host=True,skip_accept_encoding=True)
                for key,value in (headers.items() if isinstance(headers,dict) else headers):client.putheader(key,value)
                client.endheaders(body)
            else:
                client.request(method,path,body=body,headers=headers)
            with closing(client.getresponse()) as response:
                return response.status,{k.lower():v for k,v in response.getheaders()},response.read()

    def api(self,method,path,payload=None,*,token=True,origin=True,headers=None,body=None):
        h={}
        if token:h['X-TransitSense-Token']=self.token
        if origin:h['Origin']=self.origin
        if payload is not None:
            body=json.dumps(payload,ensure_ascii=False).encode('utf-8')
            h['Content-Type']='application/json'
        h.update(headers or {})
        return self.request(method,path,h,body)

    def assert_secure_headers(self,headers):
        self.assertIn('no-store',headers.get('cache-control','').lower())
        self.assertNotIn('access-control-allow-origin',headers)
        self.assertNotIn('access-control-allow-credentials',headers)
        self.assertEqual(headers.get('x-content-type-options'),'nosniff')

    def assert_json(self,status,headers,body,expected=200):
        self.assertEqual(status,expected,body)
        self.assertIn('application/json',headers.get('content-type',''))
        self.assert_secure_headers(headers)
        return json.loads(body.decode('utf-8'))

    def assert_denied(self,method,path,expected,**kwargs):
        before=len(self.stub.calls),self.stub.state_calls
        status,headers,body=self.api(method,path,**kwargs)
        self.assertEqual(status,expected,body)
        self.assertNotIn('access-control-allow-origin',headers)
        self.assertEqual((len(self.stub.calls),self.stub.state_calls),before)
        self.assertNotIn(SECRET.encode(),body)

    def test_browser_disconnect_cancels_only_opted_in_searches(self):
        from transitsense import search_limits
        entered, closed, finished = (threading.Event() for _ in range(3))
        observed = []
        original = self.stub.dispatch

        def check(action, payload):
            with search_limits.search(2) as window:
                entered.set()
                closed.wait(2)
                observed.append(window.stopped())
            finished.set()
            return original(action, payload)

        self.stub.dispatch = check
        for action, opt_in, expected in (("recommend", True, "request_cancelled"),
                                         ("nearby", True, "request_cancelled"),
                                         ("recommend", False, None), ("save", True, None)):
            with self.subTest(action=action, opt_in=opt_in):
                entered.clear()
                closed.clear()
                finished.clear()
                headers = {"X-TransitSense-Token": self.token, "Content-Type": "application/json"}
                if opt_in:
                    headers["X-TransitSense-Cancel-On-Close"] = "1"
                with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)) as client:
                    client.request("POST", "/api/"+action, body=b"{}", headers=headers)
                    self.assertTrue(entered.wait(2))
                closed.set()
                self.assertTrue(finished.wait(3))
                self.assertEqual(observed[-1], expected)
                self.assertEqual(self.api("GET", "/api/state")[0], 200)

    def test_loopback_binding_and_local_assets(self):
        self.assertEqual(self.host,'127.0.0.1')
        for path,content_type in (('/','text/html'),('/index.html','text/html'),('/style.css','text/css'),('/app.js','javascript')):
            with self.subTest(path=path):
                status,headers,body=self.request('GET',path)
                self.assertEqual(status,200,body)
                self.assertIn(content_type,headers.get('content-type',''))
                self.assert_secure_headers(headers)
                self.assertTrue(body)
        self.assertFalse((self.root/'memory.sqlite3').exists())
        self.assertEqual(self.stub.calls,[])
        self.assertEqual(self.stub.state_calls,0)

    def test_place_search_is_exact_post_allowlisted_token_and_origin(self):
        payload={"query":"Hussain Sagar","limit":5}
        self.assert_denied('POST','/api/places',403,payload=payload,token=False)
        self.assert_denied('POST','/api/places',403,payload=payload,headers={'Origin':'https://unrelated.example'})
        self.assert_denied('POST','/api/places?query=private',404,payload=payload)
        status,headers,body=self.api('POST','/api/places',payload)
        result=self.assert_json(status,headers,body)
        self.assertEqual(result['action'],'places')
        self.assertEqual(self.stub.calls,[('places',payload)])

    def test_offline_basemap_exact_allowlisted_asset(self):
        path='/basemap/hyderabad.geojson'
        status,headers,body=self.request('GET',path)
        self.assertEqual(status,200)
        self.assertIn('application/geo+json',headers.get('content-type',''))
        self.assert_secure_headers(headers)
        data=json.loads(body.decode('utf-8'))
        self.assertEqual(data['type'],'FeatureCollection')
        self.assertGreater(len(data['features']),1000)
        self.assertEqual(self.stub.calls,[])
        self.assertEqual(self.stub.state_calls,0)
        for bad in (path+'?x=1','/basemap/../README.md','/basemap/missing.geojson'):
            self.assert_denied('GET',bad,404)

    def test_removed_satellite_endpoints_are_not_served(self):
        for path in ('/satellite/SOURCE.json','/satellite/satellite.jpg','/satellite/../README.md'):
            self.assert_denied('GET',path,404)

    def test_html_has_restrictive_policy_and_no_placeholder(self):
        _,headers,body=self.request('GET','/')
        csp=headers.get('content-security-policy','')
        self.assertIn("default-src 'self'",csp)
        self.assertNotIn("'unsafe-inline'",csp)
        self.assertNotIn('__TRANSITSENSE_TOKEN__',body.decode('utf-8'))

    def test_state_endpoint_roundtrips_unicode_and_no_external_call(self):
        r=self.assert_json(*self.api('GET','/api/state'))
        self.assertEqual(r['label'],NAME)
        self.assertEqual(self.stub.state_calls,1)
        self.assertEqual(self.stub.calls,[])

    def test_all_six_dispatch_routes_preserve_exact_json_payload(self):
        payload={'query':NAME,'unicode':'🚇','nested':{'boolean':True,'list':[0,None]}}
        for action in ('search','save','forget','check','ask','replay'):
            with self.subTest(action=action):
                r=self.assert_json(*self.api('POST','/api/'+action,payload))
                self.assertEqual(r['action'],action)
                self.assertEqual(r['payload'],payload)
                self.assertEqual(self.stub.calls[-1],(action,payload))
        self.assertEqual(len(self.stub.calls),6)

    def test_new_map_actions_require_token_and_preserve_payload(self):
        for action, payload in (
            ('plan',{'mode':'bus','origin_id':'alpha','destination_id':'gamma','depart_at':'2026-12-25T14:00'}),
            ('nearby',{'mode':'metro','lat':17.4,'lon':78.5,'limit':3}),
            ('map-snapshot',{'mode':'bus','live':True,'route_ids':['R']}),
        ):
            with self.subTest(action=action):
                path='/api/'+action
                self.assert_denied('POST',path,403,payload=payload,token=False)
                result=self.assert_json(*self.api('POST',path,payload))
                self.assertEqual(result['payload'],payload)
                self.assertEqual(self.stub.calls[-1],(action,payload))

    def test_map_csp_is_scoped_to_one_tile_origin(self):
        _,headers,_=self.request('GET','/')
        csp=headers['content-security-policy']
        self.assertIn("connect-src 'self' https://tiles.openfreemap.org;",csp)
        self.assertIn("worker-src 'self';",csp)
        self.assertIn("script-src 'self';",csp)
        self.assertNotIn("'unsafe-eval'",csp)
        self.assertNotIn("'unsafe-inline'",csp)
        self.assertNotIn("connect-src *",csp)
        for path in ('/vendor/LICENSE.txt','/vendor/../../README.md','/vendor/maplibre-gl-csp.js?x=1'):
            self.assert_denied('GET',path,404)

    def test_missing_and_wrong_tokens_denied(self):
        self.assert_denied('GET','/api/state',403,token=False)
        self.assert_denied('POST','/api/search',403,payload={},token=False)
        self.assert_denied('POST','/api/search',403,payload={},headers={'X-TransitSense-Token':'wrong'})
        # A token in a URL/query/payload must never substitute for its header.
        self.assert_denied('POST','/api/search',403,payload={'token':self.token},token=False)

    def test_bad_host_blocks_api_and_static_html(self):
        for host in ('evil.example','localhost:'+str(self.port),'127.0.0.1:1','127.0.0.1.evil.example:'+str(self.port)):
            with self.subTest(host=host):
                self.assert_denied('GET','/api/state',403,headers={'Host':host})
                status,_,body=self.request('GET','/',{'Host':host})
                self.assertEqual(status,403,body)
                self.assertNotIn(self.token.encode(),body)

    def test_missing_host_rejected(self):
        status,_,body=self.request('GET','/api/state',{'X-TransitSense-Token':self.token},raw=True)
        self.assertEqual(status,403,body)
        self.assertEqual(self.stub.state_calls,0)

    def test_cross_origin_request_blocked_before_dispatch(self):
        for origin in ('https://evil.example','null','http://127.0.0.1:1','https://127.0.0.1:'+str(self.port),'http://localhost:'+str(self.port)):
            with self.subTest(origin=origin):
                self.assert_denied('POST','/api/check',403,payload={},headers={'Origin':origin})

    def test_absent_origin_allowed_for_local_clients_with_valid_token(self):
        # Browser same-origin GET may omit Origin; local non-browser clients
        # also authenticate with the random token and exact loopback Host.
        r=self.assert_json(*self.api('GET','/api/state',origin=False))
        self.assertEqual(r['status'],'ok')

    def test_path_traversal_and_unspecified_endpoints_denied(self):
        for path in ('/../README.md','/%2e%2e/README.md','/../../transitsense/commutes.py',
                     '/api/../state','//api/state','/api/unknown','/favicon.ico','/.transitsense/memory.sqlite3'):
            with self.subTest(path=path):
                self.assert_denied('GET',path,404)
        self.assert_denied('POST','/api/unknown',404,payload={})

    def test_unsupported_methods_do_not_enable_cors(self):
        for method in ('PUT','DELETE','PATCH','OPTIONS','HEAD'):
            with self.subTest(method=method):
                self.assert_denied(method,'/api/state',405)

    def test_bad_content_type_denied(self):
        self.assert_denied('POST','/api/search',415,body=b'{}',headers={'Content-Type':'text/plain'})
        self.assert_denied('POST','/api/search',415,body=b'{}')

    def test_invalid_json_and_non_objects_rejected(self):
        for raw in (b'{bad',b'[]',b'null',b'"string"',b'23',b'\xff',b'{"x": NaN}',b'{"x":1,"x":2}',b'{"nested":{"a":0,"a":1}}'):
            with self.subTest(raw=raw):
                self.assert_denied('POST','/api/search',400,body=raw,headers={'Content-Type':'application/json'})

    def test_missing_length_and_oversized_body_rejected_before_read(self):
        headers={'Host':f'127.0.0.1:{self.port}','Origin':self.origin,
                 'X-TransitSense-Token':self.token,'Content-Type':'application/json'}
        status,_,body=self.request('POST','/api/search',headers,raw=True)
        self.assertEqual(status,411,body)
        status,_,body=self.request('POST','/api/search',dict(headers,**{'Content-Length':'65537'}),raw=True)
        self.assertEqual(status,413,body)
        self.assertEqual(self.stub.calls,[])

    def test_malformed_content_length_rejected(self):
        headers={'Host':f'127.0.0.1:{self.port}','Origin':self.origin,
                 'X-TransitSense-Token':self.token,'Content-Type':'application/json',
                 'Content-Length':'not a number'}
        status,_,body=self.request('POST','/api/check',headers,raw=True)
        self.assertEqual(status,400,body)
        self.assertEqual(self.stub.calls,[])

    def test_duplicate_security_headers_and_ambiguous_body_framing_denied(self):
        common=[('Host',f'127.0.0.1:{self.port}'),('Origin',self.origin),
                ('X-TransitSense-Token',self.token),('Content-Type','application/json'),
                ('Content-Length','2')]
        cases=[(('Host',f'127.0.0.1:{self.port}'),403),
               (('Origin',self.origin),403),
               (('X-TransitSense-Token',self.token),403),
               (('Content-Length','2'),400),
               (('Content-Type','application/json'),415),
               (('Transfer-Encoding','chunked'),400)]
        for header,expected in cases:
            with self.subTest(header=header[0]):
                status,_,body=self.request('POST','/api/check',common+[header],b'{}',raw=True)
                self.assertEqual(status,expected,body)
        self.assertEqual(self.stub.calls,[])

    def test_wrong_method_on_known_endpoint(self):
        self.assert_denied('GET','/api/check',405)
        self.assert_denied('POST','/api/state',405,payload={})
        self.assert_denied('POST','/',405,payload={})

    def test_validation_exception_sanitized(self):
        self.stub.failure=ValueError(SECRET)
        status,headers,body=self.api('POST','/api/check',{})
        self.assertEqual(status,400,body)
        self.assertNotIn(SECRET.encode(),body)
        self.assert_secure_headers(headers)
        self.assertEqual(json.loads(body.decode('utf-8'))['status'],'error')

    def test_unexpected_service_error_sanitized(self):
        self.stub.failure=RuntimeError(SECRET)
        for method,path,payload in (('GET','/api/state',None),('POST','/api/check',{})):
            with self.subTest(method=method):
                status,headers,body=self.api(method,path,payload)
                self.assertEqual(status,500,body)
                self.assertNotIn(SECRET.encode(),body)
                self.assertNotIn(b'Traceback',body)
                self.assert_secure_headers(headers)
                self.assertEqual(json.loads(body.decode('utf-8'))['status'],'error')


if __name__=='__main__':unittest.main()
