#!/usr/bin/env python3
"""Thin, dependency-free agent client for the authenticated Storm Lab API."""
import argparse,ipaddress,json,os,pathlib,re,socket,sys,time,urllib.error,urllib.parse,urllib.request
def service_url(url):
 """Pin an HTTP tailnet hostname to a verified Tailscale address, retaining Host."""
 u=urllib.parse.urlsplit(url)
 if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:
  raise ValueError('Invalid service URL.')
 if u.scheme=='https' or u.hostname in ('127.0.0.1','localhost','::1'):
  return url,None
 nets=(ipaddress.ip_network('100.64.0.0/10'),ipaddress.ip_network('fd7a:115c:a1e0::/48'))
 def is_tail(ip):return any(ip in net for net in nets)
 try:ip=ipaddress.ip_address(u.hostname)
 except ValueError:ip=None
 if ip is not None:
  if not is_tail(ip):raise ValueError('Use HTTPS outside localhost/Tailscale.')
  return url,None
 if not u.hostname.endswith('.ts.net'):raise ValueError('Use HTTPS outside localhost/Tailscale.')
 addrs={ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(u.hostname,u.port or 80,type=socket.SOCK_STREAM)}
 if not addrs or not all(is_tail(a) for a in addrs):raise ValueError('Tailscale hostname did not resolve exclusively to tailnet addresses.')
 ip=sorted(addrs,key=lambda a:(a.version,int(a)))[0]
 netloc=str(ip) if ip.version==4 else '['+str(ip)+']'
 if u.port:netloc+=':'+str(u.port)
 return urllib.parse.urlunsplit((u.scheme,netloc,u.path,'','')),u.netloc

def main():
 a=argparse.ArgumentParser(description=__doc__)
 a.add_argument('--url',default=os.environ.get('STORM_LAB_URL','http://127.0.0.1:8788/'))
 a.add_argument('--token-file',default=os.environ.get('STORM_LAB_TOKEN_FILE','/etc/storm-lab/token'))
 s=a.add_subparsers(dest='action',required=True)
 for key in ('list','suites','schema','pulls'):s.add_parser(key)
 start=s.add_parser('run');selector=start.add_mutually_exclusive_group(required=True)
 selector.add_argument('candidate',nargs='?',help='Trusted commit SHA or prefix')
 selector.add_argument('--pr',type=int,help='Open pull request number from pulls')
 start.add_argument('--expected-head-sha',help='Full head SHA observed in pulls (required with --pr)');start.add_argument('--suite',choices=['standard','imbalanced'],default='standard')
 start.add_argument('--times',nargs='+',type=int,default=[100,500,1000]);start.add_argument('--pairs',type=int,default=4);start.add_argument('--seed',type=int,default=42);start.add_argument('--max-plies',type=int,default=240);start.add_argument('--wait',action='store_true')
 for name in ('show','watch','cancel','download'):
  sel=s.add_parser(name);sel.add_argument('job')
  if name=='download':sel.add_argument('name',choices=['build.log','matches.pgn','results.json']);sel.add_argument('dest',type=pathlib.Path)
 c=a.parse_args()
 if c.action=='run':
  if c.pr is not None:
   if c.pr<=0:a.error('--pr must be a positive integer')
   if not c.expected_head_sha or not re.fullmatch('[a-fA-F0-9]{40}',c.expected_head_sha):
    a.error('--pr requires a full 40-digit --expected-head-sha from pulls')
  elif c.expected_head_sha is not None:a.error('--expected-head-sha requires --pr')
 class Strict(urllib.request.HTTPRedirectHandler):
  def redirect_request(self,*a):raise ValueError('Refusing redirect carrying a credential; use the canonical URL.')
 opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),Strict)
 base_url,host_header=service_url(c.url)
 token=pathlib.Path(c.token_file).read_text().strip()
 def request(path,body=None,raw=False):
  h={'Authorization':'Bearer '+token}
  if host_header:h['Host']=host_header
  if body is not None:h['Content-Type']='application/json'
  req=urllib.request.Request(base_url.rstrip('/')+'/api/v1/'+path,headers=h,data=None if body is None else json.dumps(body).encode())
  with opener.open(req,timeout=30) as resp:b=resp.read()
  return b if raw else json.loads(b)
 show=lambda v:print(json.dumps(v,indent=2,ensure_ascii=False),flush=True)
 if c.action in ('list','suites','schema','pulls'):show(request({'list':'jobs','suites':'suites','schema':'schema','pulls':'pulls'}[c.action]));return 0
 if c.action=='run':
  selector={'pr_number':c.pr,'expected_head_sha':c.expected_head_sha} if c.pr is not None else {'candidate':c.candidate}
  job=request('jobs',dict(**selector,suite=c.suite,times_ms=c.times,pairs=c.pairs,seed=c.seed,max_plies=c.max_plies))
  if not c.wait:show(job);return 0
  print('Job '+job['id'],file=sys.stderr);c.job=job['id'];c.action='watch'
 if not re.fullmatch('[a-f0-9]{32}',c.job):raise ValueError('Invalid job ID.')
 path='jobs/'+c.job
 if c.action=='watch':
  prev=None
  while True:
   job=request(path); p=job['progress'];mark=(job['status'],p.get('message'))
   if mark != prev:print(job['status']+': '+str(p.get('message','')),file=sys.stderr,flush=True);prev=mark
   if job['status'] in ('completed','cancelled','interrupted','failed'):show(job);return int(job['status']!='completed')
   time.sleep(3)
 if c.action=='show':show(request(path))
 if c.action=='cancel':show(request(path+'/cancel',{}))
 if c.action=='download':
  with c.dest.open('xb') as f:f.write(request(path+'/artifacts/'+c.name,raw=True))
 return 0
if __name__=='__main__':
 try:sys.exit(main())
 except urllib.error.HTTPError as e:
  print('HTTP',e.code,e.read(1000).decode(errors='replace'),file=sys.stderr);sys.exit(2)
 except (OSError,ValueError) as e:print(e,file=sys.stderr);sys.exit(2)
