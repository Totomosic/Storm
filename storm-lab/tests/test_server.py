import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from server import Lab,Web,Problem,validate_config
class HTTP(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.token='Q'*40;self.gate=threading.Event()
        def build(data,sha,log,cancel,on_resolved):
            on_resolved({'baseline':{'sha':'a'*40},'candidate':{'sha':'b'*40}})
            while not self.gate.wait(.01):
                if cancel():raise InterruptedError('cancelled')
            return 'a','b',{'baseline':{'sha':'a'*40},'candidate':{'sha':'b'*40}}
        def matches(b,c,cfg,p,report,cancel):
            state={'status':'complete','completed_games':2};(p/'results.json').write_text(json.dumps(state));(p/'matches.pgn').write_text('[Result "*"]');return state
        self.lab=Lab(self.tmp.name,self.token,build,matches,min_free=0)
        self.web=Web(('127.0.0.1',0),self.lab);self.thread=threading.Thread(target=self.web.serve_forever,daemon=True);self.thread.start()
        self.base='http://127.0.0.1:'+str(self.web.server_port)
    def tearDown(self):
        self.gate.set();self.web.shutdown();self.web.server_close();self.lab.close();self.tmp.cleanup()
    def req(self,path,body=None,auth=True):
        headers={'Authorization':'Bearer '+self.token} if auth else {}
        if body is not None:headers['Content-Type']='application/json'
        r=urllib.request.Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with urllib.request.urlopen(r) as f: return f.status,f.read()
        except urllib.error.HTTPError as e:return e.code,e.read()
    def job(self,cfg={}):
        status,raw=self.req('/api/v1/jobs',{'candidate':'1234567',**cfg});self.assertEqual(status,201,raw);return json.loads(raw)
    def wait(self,job,state):
        for _ in range(180):
            v=json.loads(self.req('/api/v1/jobs/'+job)[1])
            if v['status']==state:return v
            time.sleep(.02)
        self.fail((v,state))
    def test_auth_validation_results(self):
        self.assertEqual(self.req('/api/v1/jobs',auth=False)[0],401)
        self.assertEqual(self.req('/api/v1/jobs',{'candidate':'1234567'},False)[0],401)
        for o in ({'candidate':'codex'},{'url':'x','candidate':'abc1234'},{'candidate':'abc1234','pairs':True},{'candidate':'abc1234','times_ms':[100,100]}):
            self.assertEqual(self.req('/api/v1/jobs',o)[0],400)
        v=self.job();self.assertEqual(v['config']['times_ms'],[100,500,1000]);self.gate.set()
        j=self.wait(v['id'],'completed');self.assertEqual(j['metadata']['candidate_sha'],'b'*40);self.assertIn('matches.pgn',j['artifacts'])
        u='/api/v1/jobs/'+j['id']+'/artifacts/';self.assertEqual(self.req(u+'matches.pgn')[0],200);self.assertEqual(self.req(u+'matches.pgn',auth=False)[0],401)
        self.assertEqual(self.req(u+'nonexistent')[0],404);self.assertEqual(self.req('/')[0],200)
    def test_cancel_queued_building_and_queue_bound(self):
        vs=[self.job() for _ in range(4)];self.assertEqual(self.req('/api/v1/jobs',{'candidate':'abcdef0'})[0],429)
        self.wait(vs[0]['id'],'building')
        self.assertEqual(json.loads(self.req('/api/v1/jobs/'+vs[3]['id']+'/cancel',{})[1])['status'],'cancelled')
        self.req('/api/v1/jobs/'+vs[0]['id']+'/cancel',{});self.wait(vs[0]['id'],'cancelled')
    def test_restart_preserves_history(self):
        v=self.job();self.gate.set();self.wait(v['id'],'completed')
        self.web.shutdown();self.lab.close()
        self.lab=Lab(self.tmp.name,self.token,min_free=0);self.assertEqual(self.lab.get(v['id'])['status'],'completed')
    def test_existing_completed_history_recovers_cap_count_without_rescoring(self):
        v=self.job();self.gate.set();self.wait(v['id'],'completed')
        path=self.lab.jobs/v['id']/'results.json'
        path.write_text(json.dumps({'status':'complete','controls':[{'unfinished':2}]}))
        self.lab._put(v['id'],progress={'message':'Run complete.'})
        self.web.shutdown();self.lab.close()
        self.lab=Lab(self.tmp.name,self.token,min_free=0)
        old=self.lab.list()[0]
        self.assertEqual(old['status'],'completed')
        self.assertEqual(old['progress']['capped_games'],2)
        self.assertNotIn('results',old)
if __name__=='__main__':unittest.main()
