#!/usr/bin/env python3
"""Browser smoke test of the static client against a deterministic HTTP API fixture.

Optional dev dependency: Playwright and installed Chromium. Does not use a running
Storm service, create any actual build jobs, or require a real lab token.
Run: python tests/test_dashboard.py
"""
from pathlib import Path
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import tempfile
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parent.parent/'static'
PREFIX='/storm-lab/'
TOKEN='ui-test-token'
job = None
posted = []
pulls_error = False
comments_configured = False
pull_head = 'c'*40
pulls = [
    {'number':7,'title':'<img src=x onerror=alert(1)> Safe title','url':'https://github.com/Totomosic/Storm/pull/7','head_sha':pull_head,'base_ref':'codex','draft':False,'supported':True,'reason':None},
    {'number':8,'title':'Fork PR','url':'javascript:alert(1)','head_sha':'d'*40,'base_ref':'codex','draft':False,'supported':False,'reason':'Fork unsupported'},
]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send_content(self,status,data,content_type='application/json'):
        if isinstance(data,dict):
            data=json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)
    def route(self):
        path=urlsplit(self.path).path
        if not path.startswith(PREFIX): return None
        return path[len(PREFIX):]
    def allowed(self): return self.headers.get('Authorization')=='Bearer '+TOKEN
    def do_GET(self):
        p=self.route()
        if p in ('','app.js','style.css'):
            name=p or 'index.html'
            self.send_content(200,(ROOT/name).read_bytes(),{'index.html':'text/html','app.js':'text/javascript','style.css':'text/css'}[name]);return
        if p is None or not p.startswith('api/v1/'):
            self.send_content(404,{'error':'Not found'});return
        if not self.allowed():
            self.send_content(401,{'error':'Unauthorized'});return
        if p=='api/v1/suites':
            self.send_content(200,{'suites':[{'id':'standard','name':'Standard','count':128},{'id':'imbalanced','name':'Imbalanced','count':20}]})
        elif p=='api/v1/pulls':
            if pulls_error:self.send_content(502,{'error':'GitHub unavailable'})
            else:self.send_content(200,{'pulls':pulls,'comments_configured':comments_configured})
        elif p=='api/v1/jobs':
            self.send_content(200,{'jobs':[{k:v for k,v in job.items() if k not in ('results','artifacts')}] if job else []})
        elif p=='api/v1/jobs/test-job':
            self.send_content(200,job)
        elif p=='api/v1/jobs/test-job/artifacts/games.pgn':
            self.send_content(200,b'[Event "Test"]\n\n*\n','application/x-chess-pgn')
        else:self.send_content(404,{'error':'Not found'})
    def do_POST(self):
        global job
        p=self.route()
        if not self.allowed():
            self.send_content(401,{'error':'Unauthorized'});return
        if p=='api/v1/jobs':
            cfg=json.loads(self.rfile.read(int(self.headers['Content-Length'])));posted.append(cfg)
            if 'pr_number' in cfg and cfg['expected_head_sha']!=pulls[0]['head_sha']:
                self.send_content(409,{'error':'PR head changed. Refresh and review.'});return
            job={'id':'test-job','status':'running','created_at':'2026-12-22T11:50:00Z','config':cfg,'metadata':{'baseline_sha':'b'*40,'candidate_sha':'a'*40},'progress':{'completed_games':2,'total_games':4,'message':'Running pair 2'},'results':{'selected_openings':[{'id':'test-opening','name':'Exchange for initiative','tags':['material imbalance'],'notes':'White holds the initiative.'}],'controls':[{'time_ms':100,'completed_games':2,'planned_games':2,'wins':1,'draws':1,'losses':0,'unfinished':0,'score_pct':75,'paired_ci95_pct':[75,75],'complete_pairs':1,'baseline_nps':180000,'candidate_nps':171000,'nps_change_pct':-5},{'time_ms':200,'completed_games':0,'planned_games':2,'wins':0,'draws':0,'losses':0,'unfinished':0,'score_pct':None}],'benchmark':{'nodes':100000,'roots':4,'planned_roots':4,'baseline_nps':500000,'candidate_nps':520000,'nps_change_pct':4}},'artifacts':['games.pgn']}
            if 'pr_number' in cfg:
                job['pr']=dict(pulls[0]);job['comments']={'start':{'state':'sent','id':123},'final':{'state':'failed','error':'Delivery not confirmed'}}
                job['status']='completed';job['progress']['capped_games']=2;job['results']['controls'][1]['unfinished']=2
            self.send_content(201,job)
        elif p=='api/v1/jobs/test-job/cancel':
            assert self.headers.get('Content-Type')=='application/json'
            assert json.loads(self.rfile.read(int(self.headers['Content-Length'])))=={}
            job['status']='cancelled';job['progress']['message']='Cancelled';self.send_content(200,job)
        else:self.send_content(404,{'error':'Not found'})

def main():
    global pulls_error, comments_configured
    from playwright.sync_api import sync_playwright
    import shutil, os
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM_EXECUTABLE') or shutil.which('chromium'),args=['--no-sandbox'])
            page=browser.new_page(viewport={'width':1280,'height':850})
            page.set_default_timeout(10000)
            errors=[]
            page.on('pageerror',lambda err: errors.append(str(err)))
            page.goto(f'http://127.0.0.1:{server.server_port}{PREFIX}')
            page.locator('#token').fill('incorrect');page.get_by_role('button',name='Connect',exact=True).click()
            page.get_by_text('Access denied. Check your token and reconnect.').wait_for()
            page.locator('#token').fill(TOKEN);page.get_by_role('button',name='Connect',exact=True).click()
            page.get_by_text('No experiments yet. Queue one to get started.').wait_for()
            assert page.locator('#token').input_value()==''
            assert page.evaluate('Object.keys(localStorage).length + Object.keys(sessionStorage).length')==0
            assert TOKEN not in page.url
            assert page.locator('#game-count').inner_text()=='24'
            page.locator('#candidate').fill('a'*12);page.locator('#pairs').fill('1')
            assert page.locator('#suite').input_value()=='standard'
            page.locator('#suite').select_option('imbalanced')
            page.get_by_text('Up to 20 pairs / control.',exact=False).wait_for()
            assert page.locator('#pairs').get_attribute('max')=='20'
            page.locator('#pairs').fill('21')
            assert not page.locator('#pairs').evaluate('(e)=>e.checkValidity()')
            page.locator('#pairs').fill('1')
            for v in ['100','500','1000']: page.locator(f'input[value="{v}"] + span').click()
            page.get_by_role('button',name='Queue experiment').click();page.get_by_text('Choose at least one time control.').wait_for();assert not posted
            for v in ['100','200']: page.locator(f'input[value="{v}"] + span').click()
            assert page.locator('#game-count').inner_text()=='4'
            page.get_by_role('button',name='Queue experiment').click()
            page.get_by_text('Controlled search speed').wait_for();page.get_by_role('table').wait_for()
            assert posted==[{'candidate':'a'*12,'suite':'imbalanced','times_ms':[100,200],'pairs':1,'seed':42,'max_plies':240}]
            page.get_by_text('Selected imbalanced openings · 1').click()
            page.get_by_text('Exchange for initiative',exact=True).wait_for()
            assert page.get_by_text('Imbalanced suite',exact=True).count()==1
            assert page.get_by_text('75.0%',exact=True).count()==1
            assert page.get_by_text('180.0k → 171.0k').count()==1
            assert page.get_by_text('+4.0%',exact=True).count()==1
            with page.expect_download() as downloaded:
                page.get_by_role('button',name='↓ Game PGN').click()
            assert downloaded.value.suggested_filename.endswith('games.pgn')
            assert 'Event "Test"' in Path(downloaded.value.path()).read_text()
            page.set_viewport_size({'width':375,'height':812})
            page.wait_for_timeout(150)
            assert page.evaluate('document.documentElement.scrollWidth') <= 375
            page.once('dialog',lambda d:d.accept())
            page.get_by_role('button',name='Cancel experiment').click()
            page.locator('#detail .badge').get_by_text('cancelled',exact=True).wait_for()
            assert page.get_by_role('button',name='Cancel experiment').count()==0
            # PR mode with unsupported entries, stale head rejection and unavailable GitHub.
            page.get_by_role('radio',name='Pull request').check()
            page.get_by_text('GitHub comment credentials are not configured.',exact=False).wait_for()
            assert page.locator('#candidate').is_disabled()
            assert page.locator('#pull option[value="8"]').is_disabled()
            assert page.locator('#submit').is_disabled()
            page.locator('#pull').select_option('7')
            assert page.locator('#pr-hint').inner_text().startswith('Head '+'c'*40)
            assert page.locator('#submit').is_disabled()
            page.get_by_role('radio',name='Commit SHA').check()
            assert not page.locator('#submit').is_disabled()
            comments_configured=True
            page.get_by_role('radio',name='Pull request').check()
            page.get_by_text('Submitting this PR experiment posts its configuration',exact=False).wait_for()
            assert not page.locator('#submit').is_disabled()
            pulls[0]['head_sha']='e'*40
            page.locator('#submit').click()
            page.get_by_text('PR head changed. Refresh and review.',exact=True).wait_for()
            assert page.locator('#submit').is_disabled()
            pulls_error=True
            page.get_by_role('button',name='Refresh PRs').click()
            page.get_by_text('Could not refresh PRs: GitHub unavailable.',exact=False).wait_for()
            assert page.locator('#submit').is_disabled()
            pulls_error=False
            page.get_by_role('button',name='Refresh PRs').click()
            page.get_by_text("The selected PR's head has changed.",exact=False).wait_for()
            assert page.locator('#pull').input_value()==''
            page.locator('#pull').select_option('7')
            page.locator('#submit').click()
            page.locator('#detail .badge').get_by_text('Finished · 2 capped games').wait_for()
            page.locator('#jobs-list .badge').get_by_text('Finished · 2 capped games').wait_for()
            assert posted[-1]=={'pr_number':7,'expected_head_sha':'e'*40,'suite':'imbalanced','times_ms':[100,200],'pairs':1,'seed':42,'max_plies':240}
            assert page.locator('#detail h3 img').count()==0
            assert page.get_by_role('link',name='View PR #7 on GitHub').get_attribute('href')==pulls[0]['url']
            page.get_by_text('Start comment:',exact=False).wait_for()
            page.get_by_text('Delivery not confirmed',exact=False).wait_for()
            page.get_by_role('radio',name='Commit SHA').check()
            assert not page.locator('#candidate').is_disabled()
            page.get_by_role('button',name='Disconnect').click()
            assert not page.locator('#workspace').is_visible()
            assert not errors, errors
            browser.close()
            print('PASS: prefixed routing, API auth, invalid/valid form, game count, results, download, responsive layout, cancellation, PR discovery/stale SHA/retry, comments, capped status, logout.')
    finally:server.shutdown()
if __name__=='__main__':main()
