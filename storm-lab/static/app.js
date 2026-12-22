"use strict";
const $ = id => document.getElementById(id);
let token = "", session = 0, selected = null, jobs = [], busy = false, pending = false, timer = 0, noticeTimer = 0, suites = [], pulls = [], pullsReady = false, loadingPulls = false, submitting = false, commentsConfigured = false;
const terminal = new Set(["completed", "complete", "failed", "cancelled", "interrupted"]);
const active = new Set(["queued","building","running","cancelling"]);
const names = {"games.pgn":"Game PGN", "matches.pgn":"Game PGN", "results.json":"Results JSON", "build.log":"Build log", "job.log":"Job log", "manifest.json":"Manifest"};
const node = (tag, text, cls) => {
  const e = document.createElement(tag);
  if (text !== null && text !== undefined) e.textContent = String(text);
  if (cls) e.className = cls;
  return e;
};
const fmt = (x, digits=1) => typeof x === "number" && Number.isFinite(x) ? x.toLocaleString(undefined,{minimumFractionDigits:digits,maximumFractionDigits:digits}) : "—";
const pct = x => typeof x === "number" && Number.isFinite(x) ? fmt(x) + "%" : "—";
const signed = x => typeof x === "number" && Number.isFinite(x) ? (x>0?"+":"")+pct(x) : "—";
const tone = x => x > 0 ? "positive" : x < 0 ? "negative" : "neutral";
const nps = x => typeof x === "number" && Number.isFinite(x) ? fmt(x/1000,1)+"k" : "—";
const stamp = t => { if (!t) return ""; const d = new Date(t); return Number.isNaN(d.getTime()) ? String(t) : d.toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}); };
const suiteName = s => s==="imbalanced" ? "Imbalanced" : "Standard";
const short = sha => typeof sha === "string" ? sha.slice(0,12) : "Unresolved";
const badge = j => {
  const status=j.status;
  const caps=j.capped_games??j.progress?.capped_games??(j.results?.controls||[]).reduce((n,c)=>n+(c.unfinished||0),0);
  const label=status==="completed"&&caps>0?"Finished · "+caps+" capped game"+(caps===1?"":"s"):status||"unknown";
  return node("span",label,"badge "+String(status||"unknown").replace(/[^a-z-]/g, ""));
};
function prLink(pr,text){
  const a=node("a",text);
  // Only ever link to the expected repository's canonical PR URL.
  if(Number.isSafeInteger(pr.number)&&pr.number>0&&pr.url==="https://github.com/Totomosic/Storm/pull/"+pr.number){
    a.href=pr.url;a.target="_blank";a.rel="noopener noreferrer";return a;
  }
  return node("span",text);
}
function isPR(){return document.querySelector("[name=mode]:checked").value==="pr";}
function usablePull(){return pullsReady&&pulls.find(p=>String(p.number)===$("pull").value&&p.supported===true);}
function syncSubmit(){$("submit").disabled=submitting||(isPR()&&(!usablePull()||!commentsConfigured));}
function pullHint(){
  const p=pulls.find(x=>String(x.number)===$("pull").value);
  if(pullsReady){
    $("pr-hint").textContent=p?(p.supported?"Head "+p.head_sha+" · base "+p.base_ref:(p.reason||"This PR is unsupported.")):"Select a supported pull request. Baseline: latest origin/codex.";
  }
  syncSubmit();
}
async function loadPulls(){
  if(loadingPulls||!token)return;
  const epoch=session, previous=pulls.find(p=>String(p.number)===$("pull").value);
  loadingPulls=true;pullsReady=false;commentsConfigured=false;syncSubmit();
  $("refresh-pulls").disabled=true;$("pull").disabled=true;
  $("pr-hint").textContent="Loading open pull requests…";$("pr-comments").textContent="";
  try{
    const body=await api("/pulls");
    if(epoch!==session)return;
    pulls=Array.isArray(body.pulls)?body.pulls:[];
    const placeholder=node("option",pulls.length?"Select a pull request":"No open pull requests");placeholder.value="";
    $("pull").replaceChildren(placeholder);
    for(const p of pulls){
      const option=node("option","#"+p.number+" · "+p.title+(p.draft?" (draft)":"")+(p.supported?"":" — "+(p.reason||"unsupported")));
      option.value=String(p.number);option.disabled=p.supported!==true;$("pull").append(option);
    }
    const current=previous&&pulls.find(p=>p.number===previous.number&&p.supported);
    if(current&&current.head_sha===previous.head_sha)$("pull").value=String(current.number);
    pullsReady=true;commentsConfigured=body.comments_configured===true;$("pull").disabled=!isPR();pullHint();
    if(previous&&!current)$("pr-hint").textContent="The previously selected PR is no longer supported or open. Select another.";
    else if(current&&current.head_sha!==previous.head_sha)$("pr-hint").textContent="The selected PR's head has changed. Review and select it again.";
    $("pr-comments").textContent=commentsConfigured?"Submitting this PR experiment posts its configuration and results on the public GitHub PR. The lab attempts a start and final result comment; no merge is performed.":"GitHub comment credentials are not configured. PR submission is disabled; commit mode remains available.";
  }catch(e){
    if(epoch===session){$("pr-hint").textContent="Could not refresh PRs: "+explain(e)+". Use Refresh PRs to retry.";pullsReady=false;}
  }finally{
    if(epoch===session){loadingPulls=false;$("refresh-pulls").disabled=false;syncSubmit();}
  }
}
function changeMode(){
  const pr=isPR();
  $("commit-picker").hidden=pr;$("candidate").disabled=pr;
  $("pr-picker").hidden=!pr;$("pull").disabled=!pr||!pullsReady;
  warning("form-error","");syncSubmit();
  if(pr)loadPulls();
}
function explain(error) { return error && error.message ? error.message : String(error || "Operation failed."); }
function warning(id, value) { $(id).hidden = !value; $(id).textContent = value || ""; }
function toast(value) {
  $("notification").textContent = value; $("notification").hidden = false;
  clearTimeout(noticeTimer); noticeTimer = setTimeout(()=>{ $("notification").hidden = true; },5000);
}
function setConnection(yes) {
  $("connection").textContent = yes ? "Connected" : "Locked";
  $("connection").classList.toggle("connected",yes);
  $("workspace").hidden = !yes;
  $("login-panel").hidden = yes;
  $("logout").hidden = !yes;
}
function lock(message) {
  token = ""; session++; selected = null; jobs=[]; suites=[]; pulls=[]; pullsReady=false; loadingPulls=false; submitting=false; commentsConfigured=false; busy=false; pending=false;
  clearTimeout(timer); $("jobs-list").replaceChildren(); emptyDetail();
  $("token").value = ""; $("pull").replaceChildren(); $("pr-hint").textContent=""; $("pr-comments").textContent=""; document.querySelector("[name=mode][value=commit]").checked=true; changeMode(); $("submit").disabled = false; $("refresh").disabled=false; $("refresh-pulls").disabled=false;
  setConnection(false); warning("login-error",message||""); warning("form-error","");
}
async function api(route, options={}) {
  const epoch = session;
  const headers = new Headers(options.headers||{});
  headers.set("Authorization","Bearer "+token);
  if (options.body) headers.set("Content-Type","application/json");
  const r = await fetch("./api/v1"+route,{...options,headers,cache:"no-store",credentials:"same-origin"});
  if (epoch !== session) throw new Error("Disconnected.");
  if (r.status===401 || r.status===403) {
    const message = "Access denied. Check your token and reconnect.";
    lock(message); throw new Error(message);
  }
  if (!r.ok) {
    let message = "Request failed ("+r.status+").";
    try { const error = await r.json(); message = error.error || error.message || error.detail || message; } catch (_) {}
    if (typeof message !== "string") message = JSON.stringify(message);
    throw new Error(message);
  }
  return options.raw ? r : r.json();
}
function emptyDetail() {
  const empty=node("div",null,"empty"); empty.append(node("p","Select an experiment to inspect its commits, progress and results.")); $("detail").replaceChildren(empty);
}
function renderHistory() {
  const list = $("jobs-list"); const previouslyFocused = document.activeElement && document.activeElement.dataset.job;
  if (!jobs.length) {
    $("history-message").textContent = "";
    list.replaceChildren(node("div","No experiments yet. Queue one to get started.","empty")); return;
  }
  const count=jobs.filter(j=>active.has(j.status)).length;
  $("history-message").textContent = jobs.length+" experiment"+(jobs.length===1?"":"s")+(count?" · "+count+" active":"");
  const fragment = document.createDocumentFragment();
  for (const j of jobs) {
    const item = node("button",null,"job"+(String(j.id)===selected?" selected":""));
    item.type="button"; item.dataset.job=String(j.id); item.setAttribute("aria-pressed",String(String(j.id)===selected));
    const left=node("div"), c=j.config||{}, meta=j.metadata||{};
    left.append(node("strong",j.pr?"PR #"+j.pr.number+" · "+j.pr.title:short(meta.candidate_sha || c.candidate || c.candidate_sha || j.candidate)),node("span",stamp(j.created_at)+(c.pairs?" · "+c.pairs+" opening pair"+(c.pairs===1?"":"s")+"/control":"")+" · "+suiteName(c.suite),"job-meta"));
    item.append(left,badge(j));
    item.addEventListener("click",()=>{ selected=String(j.id); renderHistory(); renderDetail(j); refreshNow(); });
    fragment.append(item);
  }
  list.replaceChildren(fragment);
  if (previouslyFocused) {
    const replacement = Array.from(list.querySelectorAll("button")).find(e=>e.dataset.job===previouslyFocused);
    if (replacement) replacement.focus({preventScroll:true});
  }
}
async function cancelJob(j, button) {
  if (!window.confirm("Cancel this experiment? Finished games and results will be preserved.")) return;
  const id=String(j.id), epoch=session; button.disabled=true;
  try{
    await api("/jobs/"+encodeURIComponent(id)+"/cancel",{method:"POST",body:"{}"});
    if(epoch!==session)return;
    toast("Cancellation requested."); refreshNow();
  }catch(e){if(epoch===session){button.disabled=false;toast(explain(e));}}
}
async function download(j, name, button){
  button.disabled=true;const epoch=session;
  try {
    const r=await api("/jobs/"+encodeURIComponent(j.id)+"/artifacts/"+encodeURIComponent(name),{raw:true});
    const blob=await r.blob(); if(epoch!==session)return;
    const url=URL.createObjectURL(blob), a=node("a"); a.href=url; a.download="storm-"+String(j.id).slice(0,12)+"-"+name; document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  }catch(e){if(epoch===session)toast(explain(e));}finally{button.disabled=false;}
}
function metric(label,value,cls) {
  const box=node("div",null,"metric"); box.append(node("span",label),node("strong",value,cls));return box;
}
function scoreCell(c) {
  const td=node("td",null,"score-cell");const score=c.score_pct;
  if(typeof score==="number") {
    td.append(node("span",pct(score),"score-value "+tone(score-50)));
    const bar=node("progress",null,"scorebar"); bar.max=100;bar.value=score;bar.setAttribute("aria-label","Candidate score "+pct(score));td.append(bar);
  }else{
    td.append(node("span","—","score-value neutral"));
    if(typeof c.score_lower_pct==="number" && typeof c.score_upper_pct==="number"){
      td.append(node("small",pct(c.score_lower_pct)+"–"+pct(c.score_upper_pct)+" range"));
    }
    if(typeof c.decided_score_pct==="number") td.append(node("small",pct(c.decided_score_pct)+" decided games"));
  }return td;
}
function appendResults(container,results) {
  if (!results || !Array.isArray(results.controls)) return;
  if(Array.isArray(results.selected_openings)&&results.selected_openings.length){
    const details=node("details",null,"selected-openings");
    details.append(node("summary","Selected "+suiteName(results.config?.suite||results.suite).toLowerCase()+" openings · "+results.selected_openings.length));
    const list=node("ul",null,"opening-list");
    for(const item of results.selected_openings){
      const li=node("li");li.append(node("strong",item.name||item.id||"Opening"));
      if(Array.isArray(item.tags)&&item.tags.length)li.append(node("small",item.tags.join(" · ")));
      if(item.notes)li.append(node("small",item.notes));
      list.append(li);
    }details.append(list);container.append(details);
  }
  const b=results.benchmark;
  if(b && (typeof b.baseline_nps==="number" || typeof b.candidate_nps==="number")) {
    const section=node("div",null,"result-heading"); section.append(node("h3","Controlled search speed"),node("p","Same opening positions and fixed node budgets · "+(b.roots??0)+" / "+(b.planned_roots??b.roots??0)+" roots · "+fmt(b.nodes,0)+" nodes per search. Engine-reported search time."));container.append(section);
    const metrics=node("div",null,"metrics-summary");
    metrics.append(metric("Baseline NPS",nps(b.baseline_nps)),metric("Candidate NPS",nps(b.candidate_nps)),metric("Change",signed(b.nps_change_pct),tone(b.nps_change_pct)));container.append(metrics);
  }
  const heading=node("div",null,"result-heading");heading.append(node("h3","Playing strength by time control"),node("p","Candidate perspective. Scores are wins plus half of draws. Capped or unfinished games are not assumed to be draws. Intervals resample fully decided opening pairs."));container.append(heading);
  const wrap=node("div",null,"metrics-table-wrapper");wrap.tabIndex=0;wrap.setAttribute("role","region");wrap.setAttribute("aria-label","Results by time control; horizontally scrollable");
  const table=node("table",null,"metrics-table"),thead=node("thead"),head=node("tr");
  ["Time/move","Games","W / D / L","Unfinished","Score","Paired 95% CI","Game NPS (base → cand)","NPS Δ"].forEach(t=>{const th=node("th",t);th.scope="col";head.append(th);});
  thead.append(head);table.append(thead);const body=node("tbody");
  for(const c of results.controls){
    const tr=node("tr"), ci=c.paired_ci95_pct;
    tr.append(node("td",fmt(c.time_ms,0)+" ms"),node("td",(c.completed_games??0)+" / "+(c.planned_games??0)),node("td",(c.wins??0)+" / "+(c.draws??0)+" / "+(c.losses??0)),node("td",c.unfinished??0),scoreCell(c));
    const ciCell=node("td",Array.isArray(ci)&&ci.length===2?pct(ci[0])+"–"+pct(ci[1]):"—","nodes-cell");
    ciCell.append(node("small",(c.complete_pairs??0)+" complete pair"+(c.complete_pairs===1?"":"s")));
    if(typeof c.paired_score_pct==="number")ciCell.append(node("small","Paired score "+pct(c.paired_score_pct)));tr.append(ciCell);
    tr.append(node("td",nps(c.baseline_nps)+" → "+nps(c.candidate_nps)),node("td",signed(c.nps_change_pct),tone(c.nps_change_pct)));
    body.append(tr);
  }
  if(!results.controls.length){const tr=node("tr"),td=node("td","No results yet.");td.colSpan=8;tr.append(td);body.append(tr);}
  table.append(body);wrap.append(table);container.append(wrap,node("p","Game NPS uses actual search nodes and engine-reported time; different positions and search trees can influence it. The controlled search above is the fairer speed comparison.","details-note"));
}
function renderDetail(j) {
  if(!j || String(j.id)!==selected)return;
  const container=node("div"), meta=j.metadata||{}, c=j.config||{}, p=j.progress||{}, results=j.results||null;
  const title=node("div",null,"detail-heading"), description=node("h3",(j.pr?"PR #"+j.pr.number+" · "+j.pr.title:short(meta.candidate_sha||c.candidate||j.candidate))+" · experiment"),actions=node("div",null,"detail-actions");actions.append(node("span",suiteName(c.suite)+" suite","suite-tag"),badge(j));
  if(active.has(j.status)&&j.status!=="cancelling"){
    const btn=node("button","Cancel experiment","button danger-btn"); btn.type="button"; btn.addEventListener("click",()=>cancelJob(j,btn));actions.append(btn);
  }
  title.append(description,actions);container.append(title);
  if(j.pr){
    const note=node("p",null,"details-note");
    note.append(prLink(j.pr,"View PR #"+j.pr.number+" on GitHub"),node("span"," · base "+j.pr.base_ref+" · queued head "+j.pr.head_sha));
    container.append(note);
    const commentBox=node("div",null,"pr-comment-status");
    for(const phase of ["start","final"]){
      const state=j.comments?.[phase];
      const line=node("p",phase==="start"?"Start comment: ":"Final comment: ");
      line.append(node("strong",state?.state||"Not recorded"));
      if(state?.id)line.append(node("span"," (ID "+state.id+")"));
      if(state?.error)line.append(node("span"," · "+state.error));
      commentBox.append(line);
    }
    container.append(commentBox);
  }
  const commits=node("div",null,"commits");
  for(const [label,hash] of [["BASELINE · ORIGIN/CODEX",meta.baseline_sha||"Resolved at job start"],["CANDIDATE",meta.candidate_sha||j.pr?.head_sha||c.candidate||j.candidate||"Pending"]]){
    const box=node("div",null,"commit");box.append(node("span",label),node("code",hash));commits.append(box);
  }container.append(commits);
  const times=(c.times_ms||[]).map(t=>fmt(t,0)+" ms");
  container.append(node("p",(c.pairs?c.pairs+" pairs / control · ":"")+(times.length?times.join(", ")+" · ":"")+(c.seed!==undefined?"seed "+c.seed+" · ":"")+(c.max_plies!==undefined?c.max_plies+" ply cap":""),"details-note"));
  const progress=node("div",null,"progress-block"),caption=node("div",null,"progress-caption");
  const total=p.total_games??results?.total_games??((c.pairs||0)*(c.times_ms||[]).length*2),done=p.completed_games??results?.completed_games??0;
  const bench=p.phase==="benchmark"&&p.benchmark_total_roots;
  const count=bench?(p.benchmark_roots??0)+" / "+p.benchmark_total_roots+" benchmark roots":done+" / "+total+" games";
  caption.append(node("span",p.message||j.status||"Waiting"),node("span",count));progress.append(caption);
  const bar=node("progress");bar.max=Math.max(1,bench?p.benchmark_total_roots:total||1);bar.value=bench?p.benchmark_roots??0:done;bar.setAttribute("aria-label",count); progress.append(bar);container.append(progress);
  if(j.error)container.append(node("p",typeof j.error==="string"?j.error:JSON.stringify(j.error),"error"));
  if(results)appendResults(container,{...results,suite:c.suite});
  else container.append(node("p",terminal.has(j.status)?"No match results were produced. Check the logs, if available.":"Results appear as games finish.","details-note"));
  if(Array.isArray(j.artifacts)&&j.artifacts.length){
    const group=node("div",null,"artifacts");for(const a of j.artifacts){
      const name=typeof a==="string"?a:a?.name;if(!name)continue;
      const button=node("button","↓ "+(names[name]||name),"button");button.type="button";button.addEventListener("click",()=>download(j,name,button));group.append(button);
    }container.append(group);
  }
  container.append(node("p",["Created "+stamp(j.created_at),j.started_at?"Started "+stamp(j.started_at):"",j.finished_at?"Finished "+stamp(j.finished_at):""].filter(Boolean).join(" · "),"timestamp"));
  // Preserve keyboard focus on stable controls while polling.
  const previous=document.activeElement;
  const previousLabel=$("detail").contains(previous)&&previous.tagName==="BUTTON"?previous.textContent:null;
  $("detail").replaceChildren(container);
  if(previousLabel){const replacement=Array.from($("detail").querySelectorAll("button")).find(b=>b.textContent===previousLabel);if(replacement)replacement.focus({preventScroll:true});}
}
function schedule() {
  clearTimeout(timer);if(!token)return; timer=setTimeout(refreshNow,jobs.some(j=>active.has(j.status))?1600:8000);
}
async function refreshNow(){
  if(!token)return;
  if(busy){pending=true;return;}
  const epoch=session;busy=true;$("refresh").disabled=true;
  try{
    const body=await api("/jobs");
    if(epoch!==session)return;
    jobs=Array.isArray(body.jobs)?body.jobs:[];
    if(selected&&!jobs.some(j=>String(j.id)===selected))selected=null;
    if(!selected&&jobs.length)selected=String(jobs[0].id);
    renderHistory();
    const id=selected;
    if(id){
      const full=await api("/jobs/"+encodeURIComponent(id));
      if(epoch===session&&id===selected)renderDetail(full);
    }else emptyDetail();
  }catch(e){if(epoch===session)$("history-message").textContent="Could not refresh: "+explain(e);}
  finally{
    if(epoch===session){busy=false;$("refresh").disabled=false;if(pending){pending=false;refreshNow();}else schedule();}
  }
}
$("login-form").addEventListener("submit",async event=>{
  event.preventDefault();const btn=event.currentTarget.querySelector("button");btn.disabled=true;warning("login-error","");
  token=$("token").value.trim();if(!token){warning("login-error","Enter your API token.");btn.disabled=false;return;}
  const epoch=++session;
  try{
    await api("/jobs");
    if(epoch!==session)return;
    $("token").value="";setConnection(true);loadSuites(epoch);refreshNow();$("candidate").focus();
  }catch(e){if(epoch===session)lock(explain(e));}
  finally{btn.disabled=false;}
});
$("logout").addEventListener("click",()=>{lock("");$("token").focus();});
$("refresh").addEventListener("click",refreshNow);
async function loadSuites(epoch){
  try{const response=await api("/suites");if(epoch===session){suites=Array.isArray(response.suites)?response.suites:[];suiteHint();}}
  catch(_){if(epoch===session){suites=[];suiteHint();}}
}
function suiteHint(){
  const chosen=$("suite").value;
  const details=suites.find(x=>x.id===chosen);
  const max=Number.isInteger(details?.count)&&details.count>0?Math.min(32,details.count):32;
  $("pairs").max=String(max);
  const desc=chosen==="imbalanced"
    ?"Curated asymmetric positions to stress-test difficult decisions. Compare separately from standard openings; their scores are not pooled."
    :"Ordinary seeded openings, used to compare general playing strength.";
  $("suite-hint").textContent=desc+(details?" Up to "+max+" pairs / control.":"");
}
$("suite").addEventListener("change",suiteHint);
for(const input of document.querySelectorAll("[name=mode]"))input.addEventListener("change",changeMode);
$("refresh-pulls").addEventListener("click",loadPulls);
$("pull").addEventListener("change",pullHint);
function estimate(){
  const times=document.querySelectorAll("[name=time]:checked").length,pairs=Number($("pairs").value); $("game-count").textContent=Number.isFinite(pairs)&&pairs>0?fmt(times*pairs*2,0):"—";
}
$("experiment-form").addEventListener("input",estimate);
$("experiment-form").addEventListener("submit",async e=>{
  e.preventDefault();warning("form-error","");
  const times=Array.from(document.querySelectorAll("[name=time]:checked"),e=>Number(e.value));
  if(!times.length){warning("form-error","Choose at least one time control.");return;}
  const pr=isPR(), pull=pr&&usablePull();
  if(pr&&!commentsConfigured){warning("form-error","GitHub comment credentials are not configured. Use commit mode or ask an administrator.");return;}
  if(pr&&!pull){warning("form-error","Refresh PRs and select a supported pull request.");return;}
  submitting=true;syncSubmit();const epoch=session;
  const selector=pr?{pr_number:pull.number,expected_head_sha:pull.head_sha}:{candidate:$("candidate").value.trim()};
  const config={...selector,suite:$("suite").value,times_ms:times,pairs:Number($("pairs").value),seed:Number($("seed").value),max_plies:Number($("max-plies").value)};
  try {
    const job=await api("/jobs",{method:"POST",body:JSON.stringify(config)});
    if(epoch!==session)return;selected=String(job.id);jobs=[job,...jobs.filter(j=>String(j.id)!==selected)];renderHistory();renderDetail(job);toast("Experiment queued.");
    refreshNow();
  }catch(error){if(epoch===session){warning("form-error",explain(error));if(pr){pullsReady=false;$("pull").disabled=true;$("pr-hint").textContent="Refresh PRs before retrying the experiment.";}}}
  finally{if(epoch===session){submitting=false;syncSubmit();}}
});
estimate();
