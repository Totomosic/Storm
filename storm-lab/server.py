#!/usr/bin/env python3
"""Storm Lab · local authenticated, durable, single-worker UCI comparison service."""
from lab_github import GitHub, GitHubError
from lab_reports import start_report, final_report
import datetime
import fcntl
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HERE=Path(__file__).resolve().parent
ART={'build.log':'text/plain; charset=utf-8','matches.pgn':'application/x-chess-pgn','results.json':'application/json'}
ACTIVE=('building','running','cancelling')
FINAL=('completed','failed','cancelled','interrupted')
CSP="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
class Problem(Exception):
    def __init__(self,code,description):self.code=code;self.description=description
def validate_config(o):
    if not isinstance(o,dict) or set(o)-{'candidate','pairs','seed','times_ms','max_plies','suite'}:raise Problem(400,'Unknown or invalid job fields.')
    sha=o.get('candidate')
    if not isinstance(sha,str) or not re.fullmatch('[0-9a-fA-F]{7,40}',sha):raise Problem(400,'Candidate must be a 7–40 digit hexadecimal commit ID.')
    def integer(key,default,lo,hi):
        v=o.get(key,default)
        if type(v) is not int or not lo<=v<=hi:raise Problem(400,f'{key} must be an integer from {lo} to {hi}.')
        return v
    t=o.get('times_ms',[100,500,1000])
    if not isinstance(t,list) or not 1<=len(t)<=6 or any(type(x) is not int or not 100<=x<=1000 for x in t) or len(set(t))!=len(t):raise Problem(400,'Choose 1–6 distinct integer time controls between 100 and 1000 ms.')
    suite=o.get('suite','standard')
    if suite not in ('standard','imbalanced'):raise Problem(400,'Opening suite must be standard or imbalanced.')
    from lab_matches import _load_suite
    try:available=len(_load_suite(suite)[0])
    except (OSError,ValueError) as e:raise Problem(503,'Opening suite is unavailable or invalid.') from e
    n=integer('pairs',4,1,min(32,available));cap=integer('max_plies',240,40,400)
    if 2*n*cap*sum(t)>86400000:raise Problem(400,'Job exceeds 24 hours of scheduled move time. Reduce pairs, move cap or controls.')
    return dict(suite=suite,candidate=sha.lower(),pairs=n,times_ms=sorted(t),seed=integer('seed',42,0,2147483647),max_plies=cap,hash_mb=32)

class Lab:
    def __init__(self,data,token,build=None,matches=None,min_free=None,github=None):
        self.data=Path(data).resolve(); self.data.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.lockfile=(self.data/'service.lock').open('a+')
        fcntl.flock(self.lockfile,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.jobs=self.data/'jobs';self.jobs.mkdir(mode=0o700,exist_ok=True);self.token=token
        self.github=github if github is not None else GitHub()
        self.min_free=(1024**3 if min_free is None else min_free)
        self.cv=threading.Condition(threading.RLock()); self.closing=False
        from lab_build import resolve_builds
        from lab_matches import run_matches
        self.build=build or resolve_builds;self.matches=matches or run_matches
        self.db=sqlite3.connect(str(self.data/'jobs.sqlite3'),timeout=10,check_same_thread=False)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,status TEXT,created_at TEXT,started_at TEXT,finished_at TEXT,config TEXT,metadata TEXT,progress TEXT,error TEXT)')
        # Additive migration: preserve legacy commit jobs and their artifacts.
        self.db.execute("CREATE TABLE IF NOT EXISTS pull_jobs (job TEXT PRIMARY KEY, pr TEXT NOT NULL)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS pr_comments (
            job TEXT NOT NULL, phase TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting',
            attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
            id INTEGER, error TEXT, PRIMARY KEY(job,phase))""")
        self.db.execute("UPDATE jobs SET status='interrupted',finished_at=?,error='Service restarted before this job finished; partial artifacts retained.' WHERE status IN ('building','running','cancelling')",(now(),));self.db.commit()
        # Migrate history cards once without putting large result files in listing responses.
        for old in self.db.execute("SELECT id,progress FROM jobs WHERE status='completed'").fetchall():
            try:
                progress=json.loads(old['progress'] or '{}')
                if 'capped_games' in progress:continue
                result=json.loads((self.jobs/old['id']/'results.json').read_text())
                controls=result.get('controls')
                if not isinstance(controls,list):continue
                progress['capped_games']=sum(c.get('unfinished',0) for c in controls)
                self._put(old['id'],progress=progress)
            except (OSError,ValueError,TypeError,AttributeError):pass
        self.worker=threading.Thread(target=self._worker,daemon=True,name='stormlab-worker');self.worker.start()
        self.notifier=threading.Thread(target=self._notifier,daemon=True,name='stormlab-comments');self.notifier.start()
    def _put(self,job,**vals):
        with self.cv:
            for k in ['config','metadata','progress']:
                if k in vals:vals[k]=json.dumps(vals[k],separators=(',',':'))
            self.db.execute('UPDATE jobs SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),job));self.db.commit()
    def _read(self,row,detail):
        j=dict(row)
        for k in ['config','metadata','progress']:j[k]=json.loads(j[k] or '{}')
        pull=self.db.execute("SELECT pr FROM pull_jobs WHERE job=?",(j['id'],)).fetchone()
        if pull:
            j['pr']=json.loads(pull[0])
            j['comments']={r['phase']:{k:r[k] for k in ('state','id','error','attempts')} for r in
                self.db.execute("SELECT * FROM pr_comments WHERE job=?",(j['id'],))}
        if detail:
            p=self.jobs/j['id'];j['artifacts']=[n for n in ART if (p/n).is_file()]
            j['results']=None
            if 'results.json' in j['artifacts']:
                try:j['results']=json.loads((p/'results.json').read_text())
                except (FileNotFoundError,ValueError):pass
        return j
    def get(self,job,detail=True):
        with self.cv:
            r=self.db.execute('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
            if not r:raise Problem(404,'Job not found.')
            return self._read(r,detail)
    def list(self):
        with self.cv:return [self._read(r,False) for r in self.db.execute('SELECT * FROM jobs ORDER BY rowid DESC LIMIT 400')]
    def submit(self,o):
        pr=None
        if isinstance(o,dict) and ('pr_number' in o or 'expected_head_sha' in o):
            number=o.get('pr_number');expected=o.get('expected_head_sha')
            if 'candidate' in o or type(number) is not int or not 1<=number<=2147483647:
                raise Problem(400,'Choose either a commit or a positive PR number, not both.')
            if not isinstance(expected,str) or not re.fullmatch('[0-9a-fA-F]{40}',expected):
                raise Problem(400,'PR mode requires the full expected_head_sha from the open PR list.')
            cfg=validate_config({**{k:v for k,v in o.items() if k not in ('pr_number','expected_head_sha')},'candidate':expected.lower()})
            if not self.github.available():raise Problem(503,'PR comments are not configured. Ask the administrator to install a GitHub PR-write token; commit mode is still available.')
            try:
                self.github.check_identity()
                pr=self.github.get_pr(number)
            except GitHubError as e:raise Problem(e.status,str(e)) from None
            if pr['state']!='open' or not pr['supported']:raise Problem(409,pr.get('reason') or 'PR is no longer open or eligible.')
            if pr['head_sha']!=cfg['candidate']:raise Problem(409,'PR head changed. Refresh the list and review the new revision.')
        else:cfg=validate_config(o)
        with self.cv:
            if self.closing:raise Problem(503,'Service is stopping.')
            if shutil.disk_usage(self.data).free<self.min_free:raise Problem(507,'Insufficient free disk space; ask an administrator to free storage.')
            if self.db.execute("SELECT COUNT(*) FROM jobs WHERE status NOT IN ('cancelled','failed','completed','interrupted')").fetchone()[0]>=4:raise Problem(429,'The queue is full (one worker plus three waiting).')
            if self.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]>=400:raise Problem(507,'Job retention limit reached. Archive old jobs before creating more.')
            job=uuid.uuid4().hex; p=self.jobs/job;p.mkdir(mode=0o700);(p/'build.log').touch(mode=0o600)
            self.db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)',(job,'queued',now(),None,None,json.dumps(cfg),'{}',json.dumps(dict(message='Waiting for worker',completed_games=0,total_games=2*cfg['pairs']*len(cfg['times_ms']))),None))
            if pr:
                self.db.execute("INSERT INTO pull_jobs VALUES (?,?)",(job,json.dumps(pr)))
                self.db.executemany("INSERT INTO pr_comments(job,phase) VALUES (?,?)",[(job,'start'),(job,'final')])
            self.db.commit();self.cv.notify_all()
            return self.get(job)
    def cancel(self,job):
        with self.cv:
            j=self.get(job,False)
            if j['status']=='queued':self._put(job,status='cancelled',finished_at=now(),progress={**j['progress'],'message':'Cancelled before build.'})
            elif j['status'] in ('building','running'):self._put(job,status='cancelling',progress={**j['progress'],'message':'Stopping at the next safe boundary.'})
            self.cv.notify_all()
            return self.get(job)
    def halted(self,job):
        with self.cv:return self.closing or self.db.execute('SELECT status FROM jobs WHERE id=?',(job,)).fetchone()[0]=='cancelling'
    def _worker(self):
        while True:
            with self.cv:
                if self.closing:return
                row=self.db.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
                if not row:self.cv.wait(timeout=5);continue
                job=row[0];self._put(job,status='building',started_at=now())
            self._run(job)
    def _comment(self,job,phase):
        # Persist the attempt before IO. A single thread owns each phase; on
        # recovery the notifier checks GitHub's marker before attempting delivery.
        with self.cv:
            c=self.db.execute('SELECT * FROM pr_comments WHERE job=? AND phase=?',(job,phase)).fetchone()
            if c['state']=='sent':return True
            if c['attempts']>=3:
                self.db.execute("UPDATE pr_comments SET state='failed',error='Delivery not confirmed after 3 attempts.' WHERE job=? AND phase=?",(job,phase))
                self.db.commit();return False
            n=c['attempts']+1
            self.db.execute("UPDATE pr_comments SET state='sending',attempts=?,retry_at=? WHERE job=? AND phase=?",(n,time.time(),job,phase))
            self.db.commit()
            j=self.get(job)
        try:
            pr=j['pr']['number']
            if phase=='start':body=start_report(j)
            else:
                try:current=self.github.get_pr(pr)
                except GitHubError:current=None
                body=final_report(j,current)
            marker=f'<!-- storm-lab:{job}:{phase} -->'
            cid=self.github.ensure_comment(pr,marker,body)
        except Exception as exc:
            error=str(exc)[:200] if isinstance(exc,GitHubError) else 'Could not prepare or deliver GitHub comment.'
            with self.cv:
                self.db.execute('UPDATE pr_comments SET state=?,error=?,retry_at=? WHERE job=? AND phase=?',('retry' if n<3 else 'failed',error,time.time()+(2,10,30)[n-1],job,phase))
                self.db.commit();self.cv.notify_all()
            return False
        with self.cv:
            self.db.execute("UPDATE pr_comments SET state='sent',id=?,error=NULL WHERE job=? AND phase=?",(cid,job,phase))
            self.db.commit();self.cv.notify_all()
        return True

    def _started(self,job):
        while True:
            with self.cv:
                c=self.db.execute("SELECT * FROM pr_comments WHERE job=? AND phase='start'",(job,)).fetchone()
                if c['state']=='sent':return
                if self.halted(job):raise InterruptedError('Job cancelled.')
                if c['state']=='failed':raise RuntimeError('PR start comment was not confirmed; engine run was not started.')
                delay=c['retry_at']-time.time()
                if delay>0:self.cv.wait(timeout=min(delay,2));continue
            if self._comment(job,'start'):return

    def _notifier(self):
        while True:
            with self.cv:
                if self.closing:return
                row=self.db.execute("""SELECT c.job,c.phase,c.attempts FROM pr_comments c JOIN jobs j ON j.id=c.job
                    WHERE j.status IN ('completed','failed','interrupted','cancelled') AND c.state NOT IN ('sent','failed','skipped')
                      AND c.retry_at<=? AND (c.phase='start' OR NOT EXISTS
                      (SELECT 1 FROM pr_comments s WHERE s.job=c.job AND s.phase='start' AND s.state NOT IN ('sent','failed','skipped')))
                    ORDER BY j.created_at LIMIT 1""",(time.time(),)).fetchone()
                if not row:self.cv.wait(timeout=1);continue
                job,phase,attempts=row
                if phase=='start':
                    # Never announce that a terminal job is *starting* after restart/cancellation.
                    self.db.execute("UPDATE pr_comments SET state=?,error=? WHERE job=? AND phase='start'",('failed' if attempts else 'skipped','Start delivery was interrupted; final report supersedes it.' if attempts else None,job))
                    self.db.commit();continue
            self._comment(job,phase)

    def _run(self,job):
        p=self.jobs/job;j=self.get(job,False);cfg=j['config'];progress=j['progress'].copy()
        def log(s):
            target=p/'build.log'
            if target.stat().st_size<2*1024**2:
                with target.open('a',encoding='utf8') as f:f.write(now()+' '+str(s)[:8192]+'\n')
        last=[0.0]
        def report(msg):
            progress.update(msg)
            if time.monotonic()-last[0]>1 or ('game' in str(msg.get('message','')).lower() and 'ply' not in msg):
                self._put(job,progress=progress);last[0]=time.monotonic()
        def resolved(m):
            m=dict(m)
            for side in ('baseline','candidate'):
                s=m.get(side,{})
                if isinstance(s,dict) and s.get('sha'):m[side+'_sha']=s['sha']
            self._put(job,metadata=m)
            if j.get('pr'):
                if m.get('candidate_sha')!=j['pr']['head_sha']:raise RuntimeError('Resolved candidate differs from the queued PR head.')
                self._started(job)
            return m
        try:
            report({'message':'Fetching trusted Storm branches and freezing commit IDs.'})
            if j.get('pr'):
                curr=self.github.get_pr(j['pr']['number'])
                if not curr['supported'] or curr['state']!='open' or curr['head_sha']!=cfg['candidate']:
                    raise RuntimeError('PR closed, became ineligible, or changed head while queued; submit a fresh run.')
            base,cand,meta=self.build(self.data,cfg['candidate'],log,lambda:self.halted(job),resolved)
            resolved(meta)
            with self.cv:
                if self.halted(job):raise InterruptedError('Job cancelled.')
                self._put(job,status='running')
            r=self.matches(str(base),str(cand),cfg,p,report,lambda:self.halted(job))
            with self.cv:
                aborted=self.halted(job) or r.get('status')=='cancelled'
                state=('interrupted' if self.closing else 'cancelled') if aborted else 'completed'
                progress['capped_games']=sum(c.get('unfinished',0) for c in r.get('controls',[]))
                self._put(job,status=state,finished_at=now(),progress={**progress,'message':('Run complete.' if state=='completed' else 'Stopped. Partial results retained.')})
        except Exception as e:
            with self.cv:
                status=('interrupted' if self.closing else 'cancelled') if self.halted(job) else 'failed'
                msg=str(e).strip()[:1500] or type(e).__name__
                log(msg);self._put(job,status=status,finished_at=now(),error=msg,progress={**progress,'message':'Stopped.' if status!='failed' else 'Job failed. See build log.'})
    def close(self):
        with self.cv:self.closing=True;self.cv.notify_all()
        self.worker.join(timeout=25)
        self.notifier.join(timeout=5)
        if not self.worker.is_alive() and not self.notifier.is_alive():self.db.close();self.lockfile.close()

class Web(ThreadingHTTPServer):
    daemon_threads=True;request_queue_size=16
    def __init__(self,addr,lab):
        self.lab=lab;self.accepts=threading.BoundedSemaphore(24)
        super().__init__(addr,Handler)
    def get_request(self):
        s,a=super().get_request();s.settimeout(10);return s,a
    def process_request(self,s,a):
        if not self.accepts.acquire(False):
            try:s.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n')
            except OSError:pass
            self.shutdown_request(s);return
        try:super().process_request(s,a)
        except BaseException:self.accepts.release();raise
    def process_request_thread(self,*args):
        try:super().process_request_thread(*args)
        finally:self.accepts.release()

class Handler(BaseHTTPRequestHandler):
    server_version='StormLab/1';sys_version=''
    def log_message(self,*args):pass
    def reply(self,status,body,ctype='application/json',attach=None):
        if isinstance(body,(dict,list)):body=json.dumps(body,separators=(',',':')).encode()
        self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store');self.send_header('Content-Security-Policy',CSP)
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Content-Type-Options','nosniff')
        if status==401:self.send_header('WWW-Authenticate','Bearer realm="Storm Lab"')
        if attach:self.send_header('Content-Disposition','attachment; filename="'+attach+'"')
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(body)
    def route(self):
        method=self.command;path=urlsplit(self.path).path
        if method in ('GET','HEAD') and path in ('/','/index.html','/style.css','/app.js','/static/style.css','/static/app.js'):
            key=path.rsplit('/',1)[1] or 'index.html';m={'index.html':'text/html; charset=utf-8','style.css':'text/css; charset=utf-8','app.js':'text/javascript; charset=utf-8'}
            return self.reply(200,(HERE/'static'/key).read_bytes(),m[key])
        if path=='/healthz' and method in ('GET','HEAD'):return self.reply(200,{'status':'ok'})
        lab=self.server.lab
        if not path.startswith('/api/v1/'):raise Problem(404,'Not found.')
        hdr=self.headers.get('Authorization','')
        if not hdr.startswith('Bearer ') or not hmac.compare_digest(hdr[7:].encode('utf8'),lab.token.encode('utf8')):raise Problem(401,'Valid Bearer token required.')
        parts=path.rstrip('/').split('/')[3:]
        if method=='POST':
            if self.headers.get('Transfer-Encoding'):raise Problem(400,'Transfer encoding not supported.')
            if str(self.headers.get('Content-Type','')).split(';')[0]!='application/json':raise Problem(415,'Send application/json.')
            size=self.headers.get('Content-Length','0')
            if not re.fullmatch(r'\d{1,5}',size) or int(size)>8192:raise Problem(413,'Request body too large.')
            try:body=json.loads(self.rfile.read(int(size)).decode('utf8')) if int(size) else {}
            except (ValueError,UnicodeDecodeError):raise Problem(400,'Malformed JSON.')
        if parts==['schema'] and method in ('GET','HEAD'):return self.reply(200,(HERE/'openapi.json').read_bytes())
        if parts==['pulls'] and method in ('GET','HEAD'):
            try:return self.reply(200,{'pulls':lab.github.list_open(),'comments_configured':lab.github.available()})
            except GitHubError as e:raise Problem(e.status,str(e)) from None
        if parts==['suites'] and method in ('GET','HEAD'):
            from lab_matches import suite_catalog
            desc={'standard':'Seeded ordinary 8-move test-book positions.','imbalanced':'Curated asymmetric positions; reported separately from ordinary opening strength.'}
            return self.reply(200,{'suites':[{**x,'name':x['label'],'description':desc[x['id']]} for x in suite_catalog()]})
        if parts==['jobs']:
            if method in ('GET','HEAD'):return self.reply(200,{'jobs':lab.list()})
            if method=='POST':return self.reply(201,lab.submit(body))
        if len(parts)>=2 and parts[0]=='jobs' and re.fullmatch('[a-f0-9]{32}',parts[1]):
            job=parts[1]
            if len(parts)==2 and method in ('GET','HEAD'):return self.reply(200,lab.get(job))
            if parts[2:]==['cancel'] and method=='POST':
                if body!={}:raise Problem(400,'Cancellation takes an empty object.')
                return self.reply(200,lab.cancel(job))
            if len(parts)==4 and parts[2]=='artifacts' and parts[3] in ART and method in ('GET','HEAD'):
                lab.get(job,False);target=lab.jobs/job/parts[3]
                if not target.is_file():raise Problem(404,'Artifact not ready.')
                return self.reply(200,target.read_bytes(),ART[parts[3]],parts[3])
        raise Problem(404,'Unknown API route or method.')
    def _dispatch(self):
        try:self.route()
        except Problem as e:self.reply(e.code,{'error':e.description})
        except (BrokenPipeError,ConnectionResetError,TimeoutError):return
        except Exception:logging.exception('request failed');self.reply(500,{'error':'Internal server error.'})
    do_HEAD=do_GET=do_POST=_dispatch

def main():
    os.umask(0o077)
    if os.geteuid()==0:raise SystemExit('Run Storm Lab as a dedicated unprivileged user.')
    token=Path(os.environ.get('STORM_LAB_TOKEN_FILE','/etc/storm-lab/token')).read_text().strip()
    if not re.fullmatch(r'[!-~]{32,256}',token):raise SystemExit('Token must contain 32–256 printable non-space ASCII characters.')
    address=ipaddress.ip_address(os.environ.get('STORM_LAB_BIND','127.0.0.1'))
    if address.version!=4 or not (address.is_loopback or address in ipaddress.ip_network('100.64.0.0/10')):raise SystemExit('Bind to IPv4 loopback or a Tailscale IPv4 address only.')
    lab=Lab(os.environ.get('STORM_LAB_DATA','/var/lib/storm-lab'),token)
    srv=Web((str(address),int(os.environ.get('STORM_LAB_PORT','8788'))),lab)
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:threading.Thread(target=srv.shutdown,daemon=True).start())
    try:srv.serve_forever()
    finally:srv.server_close();lab.close()
if __name__=='__main__':main()
