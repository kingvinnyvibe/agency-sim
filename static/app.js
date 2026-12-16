'use strict';
// UI for the AI Agency Life Simulator. Plain JS, no build step.
{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const SECTOR = {};
let AGENTS = {};
let S = null;                 // latest /api/state
let APPR = { plans: [], stages: [], posts: [], counts: { total: 0 } };
let project = null;           // latest /api/projects/:id
let tab = 'timeline';
let taskId = null;            // selected task in the project
let selAgent = null;
const openDetails = new Set();

async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.body && !(o.body instanceof FormData)) { o.body = JSON.stringify(o.body); o.headers = { 'Content-Type': 'application/json' }; }
  const r = await fetch(path, o);
  if (r.status === 401) { location.href = '/login'; throw new Error('Please sign in.'); }
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error(data.detail || data || r.statusText);
  return data;
}
const post = (p, body) => api(p, { method: 'POST', body: body || {} });

function notice(msg, err) {
  const n = $('#notice'); n.textContent = msg; n.className = err ? 'err' : ''; n.hidden = false;
  clearTimeout(notice.t); notice.t = setTimeout(() => n.hidden = true, err ? 9000 : 4000);
}
async function act(fn, ok) {
  try { await fn(); if (ok) notice(ok); await refresh(); } catch (e) { notice(e.message, true); }
}

// ---------------------------------------------------------------- markdown (escaped first, then formatted)
function md(src) {
  const lines = esc(src || '').split('\n');
  let out = '', inCode = false, list = null, table = [];
  const inline = s => s.replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/(^|[\s(])_([^_]+)_(?=[\s).,:;]|$)/g, '$1<i>$2</i>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  const flushList = () => { if (list) { out += `</${list}>`; list = null; } };
  const flushTable = () => {
    if (!table.length) return;
    const rows = table.filter(r => !/^\|?\s*:?-{2,}/.test(r)).map(r => r.replace(/^\||\|$/g, '').split('|'));
    out += '<table>' + rows.map((r, i) => '<tr>' + r.map(c => i ? `<td>${inline(c.trim())}</td>` : `<th>${inline(c.trim())}</th>`).join('') + '</tr>').join('') + '</table>';
    table = [];
  };
  for (const l of lines) {
    if (l.startsWith('```')) { flushList(); flushTable(); out += inCode ? '</pre>' : '<pre>'; inCode = !inCode; continue; }
    if (inCode) { out += l + '\n'; continue; }
    if (/^\s*\|.*\|\s*$/.test(l)) { flushList(); table.push(l.trim()); continue; } else flushTable();
    let m;
    if ((m = l.match(/^(#{1,4})\s+(.*)/))) { flushList(); const n = Math.min(4, m[1].length + 1); out += `<h${n}>${inline(m[2])}</h${n}>`; }
    else if ((m = l.match(/^\s*[-*]\s+(.*)/))) { if (list !== 'ul') { flushList(); out += '<ul>'; list = 'ul'; } out += `<li>${inline(m[1])}</li>`; }
    else if ((m = l.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== 'ol') { flushList(); out += '<ol>'; list = 'ol'; } out += `<li>${inline(m[1])}</li>`; }
    else if (!l.trim()) { flushList(); }
    else { flushList(); out += `<p>${inline(l)}</p>`; }
  }
  flushList(); flushTable(); if (inCode) out += '</pre>';
  return out;
}

const st = s => `<span class="st st-${esc(s)}">${esc(String(s).replace(/_/g, ' '))}</span>`;
const agentName = id => AGENTS[id] ? AGENTS[id].name : id;
const agentRole = id => AGENTS[id] ? AGENTS[id].role : '';
const money = v => '$' + Number(v || 0).toFixed(2);
const when = iso => iso ? new Date(iso).toLocaleString() : 'not set';

// ---------------------------------------------------------------- city + clock
const city = new City($('#city'), id => { selAgent = id; showAgent(id); });

function renderTop() {
  const c = S.calendar;
  $('#clk-time').textContent = c.time;
  $('#clk-date').textContent = `${c.weekday}, day ${c.day} · ${c.season} (day ${c.season_day}) · ${c.phase}${c.weather !== 'clear' ? ' · ' + c.weather : ''}`;
  $('#speeds').innerHTML = S.speeds.map(v => `<button data-speed="${v}" class="${v === S.speed ? 'on' : ''}" aria-pressed="${v === S.speed}">${v === 0 ? 'Pause' : v === 1 ? 'Normal' : v + 'x'}</button>`).join('');
  $('#dry').hidden = !S.dry_run;
  $('#pause-pub').checked = S.publishing_paused;
  $('#spent').textContent = `Spent ${money(S.spent_total)}`;
  const b = $('#badge'); b.textContent = S.counts.total; b.className = 'badge' + (S.counts.total ? ' hot' : '');
  const bp = $('#badge-posts'); bp.hidden = !S.counts.posts; bp.textContent = S.counts.posts;
}
$('#speeds').addEventListener('click', e => { const b = e.target.closest('button'); if (b) act(() => post('/api/speed', { speed: Number(b.dataset.speed) })); });
$('#pause-pub').addEventListener('change', e => act(() => post('/api/settings', { publishing_paused: e.target.checked }),
  e.target.checked ? 'All publishing is paused.' : 'Publishing resumed. Only approved posts will publish, at their approved times.'));

async function pollState() {
  try { S = await api('/api/state'); city.setState(S); renderTop(); if (selAgent) showAgentLive(); } catch (e) { /* server restarting */ }
}
function loop() { city.frame(); requestAnimationFrame(loop); }

// ---------------------------------------------------------------- agent card
async function showAgent(id) {
  const a = await api('/api/agents/' + id);
  const card = $('#agent-card'); card.hidden = false; card.className = 'card';
  card.innerHTML = `<div class="row" style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
    <div><h3>${esc(a.name)}</h3><div class="muted">${esc(a.role)} · ${esc(SECTOR[a.sector]?.name || 'Agency HQ')}</div></div>
    <button class="sm" id="close-agent">Close</button></div>
    <dl class="kv"><dt>Now</dt><dd id="ag-now">${esc(a.activity)}</dd><dt>Location</dt><dd id="ag-loc">${esc(a.driving || a.location)}</dd>
    <dt>Workload</dt><dd>${a.load} of ${a.workload} tasks</dd><dt>Home / office</dt><dd>${esc(a.home_name)} / ${esc(a.office_name)}</dd>
    <dt>Schedule</dt><dd>wake ${esc(a.schedule.wake)}, lunch ${esc(a.schedule.lunch)}, dinner ${esc(a.schedule.dinner)}, sleep ${esc(a.schedule.sleep)}</dd></dl>
    <b>Work</b>${a.jobs.length ? '<ul>' + a.jobs.map(j => `<li>${st(j.status)} ${esc(j.kind === 'combine' ? 'Combining sector deliverable' : j.kind === 'post_revision' ? 'Revising a post' : j.output_type)}
      for <i>${esc(j.task || 'post')}</i> ${j.status === 'working' ? `(${Math.round(100 * j.sim_progress / j.sim_required)}%)` : ''}
      ${j.kind !== 'post_revision' && ['done', 'approved', 'error'].includes(j.status) ? `<button class="sm" data-open="${j.id}">Open output</button>` : ''}</li>`).join('') + '</ul>' : '<p class="muted">No work yet.</p>'}`;
  $('#close-agent').onclick = () => { card.hidden = true; selAgent = null; city.selected = null; };
}
function showAgentLive() {
  const a = S.agents.find(x => x.id === selAgent); if (!a || !$('#ag-now')) return;
  $('#ag-now').textContent = a.activity + (a.waiting ? ' (waiting for your approval)' : '');
}
$('#agent-card').addEventListener('click', e => { const b = e.target.closest('[data-open]'); if (b) openOutput(Number(b.dataset.open)); });

// ---------------------------------------------------------------- approvals strip
async function pollApprovals() {
  try { APPR = await api('/api/approvals'); renderStrip(); } catch (e) { }
}
function renderStrip() {
  const el = $('#approvals-strip');
  const items = [];
  for (const t of APPR.plans) {
    if (t.status === 'plan_ready') items.push(`<div class="appr"><span class="what"><b>Plan ready</b> for “${esc(t.text)}” (${esc(t.project)})</span>
      <button class="primary sm" data-plan="${t.id}">Review plan and cost</button></div>`);
    else items.push(`<div class="appr"><span class="what"><b>Spending limit reached</b>: ${esc(t.status_note || '')}</span>
      <button class="primary sm" data-budget="${t.id}" data-project="${t.project_id}">Raise limit</button></div>`);
  }
  for (const s of APPR.stages) items.push(`<div class="appr"><span class="what"><b>${esc(s.sector_name)}</b> finished, for “${esc(s.task)}”</span>
    <button class="ok sm" data-stage-approve="${s.id}">Approve</button><button class="sm" data-stage="${s.id}" data-task="${s.task_id}">Review, edit or redo</button></div>`);
  const posts = APPR.posts;
  for (const p of posts.slice(0, 3)) items.push(`<div class="appr" data-post="${p.id}"><span class="what"><b>Post for ${esc(p.platform)}</b> · ${esc(p.account_label || 'no account: choose one in Edit')} · ${esc(when(p.scheduled_at))} · by ${esc(p.agent_name)}
    <div class="text" style="white-space:pre-wrap;background:#fff;border-radius:6px;padding:6px 8px;margin-top:4px">${esc(p.full_text)}</div></span>
    <button class="ok sm" data-pa="sched">Approve for this time</button><button class="ok sm" data-pa="now">Approve, publish now</button><button class="sm" data-goto-posts>Edit or reject</button></div>`);
  if (posts.length > 3) items.push(`<div class="appr"><span class="what">${posts.length - 3} more posts need approval.</span><button class="sm" data-goto-posts>Open Posts</button></div>`);
  el.innerHTML = items.length ? `<h4>Waiting for your approval (${APPR.counts.total})</h4>` + items.join('') : '';
}
$('#approvals-strip').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.plan) planModal(Number(b.dataset.plan));
  else if (b.dataset.budget) budgetModal(Number(b.dataset.budget), Number(b.dataset.project));
  else if (b.dataset.stageApprove) act(() => post(`/api/stages/${b.dataset.stageApprove}/approve`), 'Approved. The next sector picks it up during office hours.');
  else if (b.dataset.stage) stageModal(Number(b.dataset.stage), Number(b.dataset.task));
  else if ('gotoPosts' in b.dataset) setTab('posts');
  else if (b.dataset.pa) { const id = b.closest('[data-post]').dataset.post; act(() => post(`/api/posts/${id}/approve`, { publish_now: b.dataset.pa === 'now' }), b.dataset.pa === 'now' ? 'Approved. It publishes within a few seconds (unless publishing is paused).' : 'Approved for its scheduled time.'); }
});
$('#btn-approvals').onclick = () => { $('#approvals-strip').scrollIntoView({ behavior: 'smooth' }); if (!APPR.counts.total) notice('Nothing is waiting for your approval.'); };

// ---------------------------------------------------------------- projects
async function loadProjects(selectId) {
  const list = await api('/api/projects');
  const sel = $('#project-select');
  const cur = selectId || Number(localStorage.getItem('project')) || (list[0] && list[0].id);
  sel.innerHTML = list.length ? list.map(p => `<option value="${p.id}" ${p.id === cur ? 'selected' : ''}>${esc(p.name)} (${p.tasks} tasks)</option>`).join('')
    : '<option value="">No projects yet: create one</option>';
  if (list.length) { localStorage.setItem('project', sel.value); await loadProject(); }
}
$('#project-select').onchange = () => { localStorage.setItem('project', $('#project-select').value); taskId = null; loadProject(); };
async function loadProject() {
  const id = $('#project-select').value; if (!id) { project = null; renderPanel(); return; }
  project = await api('/api/projects/' + id);
  $('#project-budget').innerHTML = `${money(project.spent)} spent of ${money(project.budget_usd)} limit <button class="sm" id="edit-budget">Change limit</button>`;
  $('#edit-budget').onclick = () => budgetModal(null, project.id);
  if (!taskId || !project.tasks.find(t => t.id === taskId)) taskId = project.tasks.length ? project.tasks.at(-1).id : null;
  renderPanel();
}
$('#btn-new-project').onclick = () => modal(`<h2>New project</h2><div class="form">
  <label for="np-name">Name</label><input id="np-name" placeholder="Bible app">
  <label for="np-budget">Spending limit (USD)</label><input id="np-budget" type="number" min="0" step="0.5" value="5">
  <label for="np-task">First task (optional)</label><textarea id="np-task" rows="3" placeholder="Build a Bible web app"></textarea></div>
  <div class="sticky-actions"><button class="primary" id="np-go">Create project</button><button data-close>Cancel</button></div>`, () => {
  $('#np-go').onclick = () => act(async () => {
    const r = await post('/api/projects', { name: $('#np-name').value, budget_usd: Number($('#np-budget').value), task: $('#np-task').value.trim() || null });
    closeModal(); taskId = null; await loadProjects(r.id);
  }, 'Project created. The orchestrator is planning.');
});
$('#task-form').onsubmit = e => {
  e.preventDefault();
  const text = $('#task-text').value.trim(); if (!text) return;
  act(async () => {
    if (!project) { const r = await post('/api/projects', { name: text.slice(0, 40), task: text }); await loadProjects(r.id); }
    else { const r = await post(`/api/projects/${project.id}/tasks`, { text }); taskId = r.id; }
    $('#task-text').value = '';
  }, 'Sent to the orchestrator. Its plan will appear for your approval.');
};

// ---------------------------------------------------------------- panel + tabs
function setTab(t) { tab = t; document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === t)); renderPanel(); }
$('#tabs').onclick = e => { const b = e.target.closest('button'); if (b) setTab(b.dataset.tab); };

function taskPicker() {
  if (!project || !project.tasks.length) return '';
  return `<div class="task-pick">${project.tasks.map(t => `<button class="sm ${t.id === taskId ? 'on' : ''}" data-pick="${t.id}">${esc(t.text.slice(0, 48))}${t.text.length > 48 ? '…' : ''}</button>`).join('')}</div>`;
}

async function renderPanel() {
  const el = $('#panel');
  // keep open <details> open across refreshes
  el.querySelectorAll('details[data-k]').forEach(d => d.open ? openDetails.add(d.dataset.k) : openDetails.delete(d.dataset.k));
  if (tab === 'agents') return renderAgents(el);
  if (tab === 'log') return renderLog(el);
  if (!project) { el.innerHTML = '<p class="empty">Create a project, or just type a task above and send it.</p>'; return; }
  if (tab === 'posts') return renderPosts(el, project.posts);
  const t = project.tasks.find(x => x.id === taskId);
  if (!t) { el.innerHTML = '<p class="empty">No tasks in this project yet. Type one above.</p>'; return; }
  if (tab === 'timeline') el.innerHTML = taskPicker() + timeline(t);
  else el.innerHTML = taskPicker() + await outputsView(t.id);
  el.querySelectorAll('details[data-k]').forEach(d => { if (openDetails.has(d.dataset.k)) d.open = true; });
}

function taskHeader(t) {
  const est = t.estimate ? `estimate ${money(t.estimate.usd)} (range ${money(t.estimate.low)}–${money(t.estimate.high)})` : '';
  return `<div class="card" style="margin-bottom:10px"><div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
    ${st(t.status)} <b>${esc(t.plan?.title || t.text)}</b></div>
    <div class="muted">Type: ${esc(t.task_type || 'planning…')} · ${est} · spent ${money(t.spent)}${t.status_note ? ' · ' + esc(t.status_note) : ''}</div>
    <div class="actions">
      ${t.status === 'plan_ready' ? `<button class="primary" data-plan="${t.id}">Review plan and cost</button>` : ''}
      ${t.status === 'plan_error' ? `<button data-replan="${t.id}">Try planning again</button>` : ''}
      ${t.status === 'budget_paused' ? `<button class="primary" data-budget="${t.id}">Raise limit and continue</button>` : ''}
      ${['running', 'budget_paused', 'plan_ready'].includes(t.status) ? `<button class="bad sm" data-cancel="${t.id}">Cancel task</button>` : ''}
    </div></div>`;
}

function timeline(t) {
  let h = taskHeader(t);
  if (t.status === 'planning') return h + '<p class="empty">The orchestrator is reading your task and writing a plan…</p>';
  if (!t.stages.length && t.plan) {
    h += '<h3 class="sec">Proposed plan (not started)</h3><div class="tl">' + t.plan.sectors.map((s, i) =>
      (i ? '<div class="handoff">↓ hands off to</div>' : '') + `<div class="sector" style="--c:${SECTOR[s.sector].color}"><header><b>${esc(SECTOR[s.sector].name)}</b>${st('idle')}</header>
      <div class="muted">${esc(s.goal)}</div><div class="agents-row">${s.assignments.map(a => `<div class="ag"><div class="name">${esc(agentName(a.agent_id))}</div><div class="muted">${esc(agentRole(a.agent_id))}</div></div>`).join('')}</div></div>`).join('') + '</div>';
    return h;
  }
  const activeIdx = (t.stages.find(s => s.status !== 'done') || {}).idx;
  h += '<div class="tl">' + t.stages.map((s, i) => {
    const prevDone = i && t.stages[i - 1].status === 'done';
    const handoff = i ? `<div class="handoff ${prevDone && s.status !== 'done' ? 'live' : ''}">↓ ${prevDone ? 'handed off to' : 'will hand off to'}</div>` : '';
    const asg = s.assignments.map(a => {
      const live = S && S.agents.find(x => x.id === a.agent_id);
      const ag = AGENTS[a.agent_id] || {};
      const prog = a.status === 'working' ? Math.round(100 * a.sim_progress / a.sim_required) : ['done', 'approved'].includes(a.status) ? 100 : 0;
      const label = a.kind === 'combine' ? 'Combining deliverable (lead)' : `step ${a.step} · ${a.output_type}`;
      return `<div class="ag"><div class="name">${esc(agentName(a.agent_id))}${ag.is_lead ? ' (lead)' : ''}</div>
        <div class="muted">${esc(label)}</div>
        <div>${st(a.status)} <span class="muted">load ${ag.load ?? 0}/${ag.workload ?? 3}</span></div>
        ${a.status === 'working' ? `<div class="bar"><i style="width:${prog}%"></i></div><div class="muted">${live && !live.at_work ? 'paused: ' + esc(live.activity) : 'working at the office'}${a.api_state === 'done' ? '' : ' · Claude is writing'}</div>` : ''}
        ${a.status === 'queued' && live && !live.at_work ? `<div class="muted">starts at the office (now ${esc(live.activity)})</div>` : ''}
        ${a.error ? `<div style="color:var(--bad)">${esc(a.error)}</div>` : ''}
        ${['done', 'approved', 'error'].includes(a.status) ? `<div class="actions"><button class="sm" data-open="${a.id}">Open</button>${a.status === 'done' ? `<button class="sm ok" data-a-approve="${a.id}">Approve</button>` : ''}${s.status !== 'done' ? `<button class="sm" data-a-redo="${a.id}">Redo</button>` : ''}</div>` : ''}
        </div>`;
    }).join('');
    return handoff + `<div class="sector ${s.idx === activeIdx ? 'active' : ''}" style="--c:${SECTOR[s.sector].color}">
      <header><b>${esc(s.sector_name)}</b>${st(s.status)}<span class="muted">lead: ${esc(agentName(s.lead_agent_id))}</span></header>
      <div class="muted">${esc(s.goal || '')}</div><div class="agents-row">${asg}</div>
      ${s.status === 'waiting_approval' ? `<div class="actions"><button class="ok" data-stage-approve="${s.id}">Approve and hand off</button><button data-stage="${s.id}" data-task="${t.id}">Review, edit or redo</button></div>` : ''}
    </div>`;
  }).join('') + '</div>';
  if (t.status === 'completed') h += `<p><b>All sectors approved.</b> The final report and downloads are on the Outputs tab.</p>`;
  return h;
}

async function outputsView(id) {
  const t = await api('/api/tasks/' + id);
  let h = taskHeader(t);
  h += `<div class="downloads">
    <a href="/api/tasks/${t.id}/download/report" download>Report (Markdown)</a>
    ${t.code_files.length ? `<a href="/api/tasks/${t.id}/download/zip" download>Code project (zip)</a>` : `<a href="/api/tasks/${t.id}/download/zip" download>All deliverables (zip)</a>`}
    ${t.has_posts ? `<a href="/api/tasks/${t.id}/download/posts" download>Posts (CSV)</a>` : ''}
    <button class="sm" data-print="${t.id}">Print or save as PDF</button></div>`;
  if (t.code_files.length) h += `<details class="out" data-k="files-${t.id}"><summary>Code project: ${t.code_files.length} files</summary><div class="md"><ul>${t.code_files.map(f => `<li><code>${esc(f)}</code></li>`).join('')}</ul></div></details>`;
  if (t.final_report) h += `<details class="out" data-k="final-${t.id}" open><summary>Final combined report</summary><div class="md">${md(t.final_report)}</div></details>`;
  for (const s of t.stages) {
    if (s.display) h += `<details class="out" data-k="stage-${s.id}"><summary>${esc(s.sector_name)} deliverable ${st(s.status)}</summary><div class="md">${md(s.display)}
      ${s.status === 'waiting_approval' ? `<div class="actions"><button class="ok" data-stage-approve="${s.id}">Approve</button><button data-stage="${s.id}" data-task="${t.id}">Edit or redo</button></div>` : ''}</div></details>`;
    for (const a of s.assignments) if (a.output || a.error) h += `<details class="out" data-k="a-${a.id}"><summary>${esc(agentName(a.agent_id))}, ${esc(agentRole(a.agent_id))} ${a.kind === 'combine' ? '(combined)' : ''} ${st(a.status)} ${a.edited ? '<span class="chip">edited by you</span>' : ''}</summary>
      <div class="md">${a.error ? `<p style="color:var(--bad)">${esc(a.error)}</p>` : ''}${md(a.display)}${a.files ? `<p class="muted">Files: ${a.files.map(esc).join(', ')}</p>` : ''}
      <div class="actions"><button class="sm" data-open="${a.id}">Open, edit or redo</button>${a.status === 'done' ? `<button class="sm ok" data-a-approve="${a.id}">Approve</button>` : ''}</div></div></details>`;
  }
  if (!t.stages.length) h += '<p class="empty">No outputs yet. Approve the plan to start.</p>';
  return h;
}

$('#panel').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  const d = b.dataset;
  if (d.pick) { taskId = Number(d.pick); renderPanel(); }
  else if (d.plan) planModal(Number(d.plan));
  else if (d.replan) act(() => post(`/api/tasks/${d.replan}/replan`), 'Planning again.');
  else if (d.budget) budgetModal(Number(d.budget), project.id);
  else if (d.cancel) { if (confirmInline(b, 'Cancel this task?')) act(() => post(`/api/tasks/${d.cancel}/cancel`), 'Task cancelled.'); }
  else if (d.stageApprove) act(() => post(`/api/stages/${d.stageApprove}/approve`), 'Approved. The next sector picks it up during office hours.');
  else if (d.stage) stageModal(Number(d.stage), Number(d.task));
  else if (d.open) openOutput(Number(d.open));
  else if (d.aApprove) act(() => post(`/api/assignments/${d.aApprove}/approve`), 'Approved this agent\'s work.');
  else if (d.aRedo) openOutput(Number(d.aRedo), true);
  else if (d.print) printReport(Number(d.print));
  else postClick(b);
});
function confirmInline(b, q) {
  if (b.dataset.armed) return true;
  b.dataset.armed = 1; const old = b.textContent; b.textContent = q + ' Click again';
  setTimeout(() => { delete b.dataset.armed; b.textContent = old; }, 3000);
  return false;
}

// ---------------------------------------------------------------- modals
const dlg = $('#modal');
function modal(html, init) { $('#modal-body').innerHTML = html; if (!dlg.open) dlg.showModal(); init && init(); }
function closeModal() { dlg.close(); }
dlg.addEventListener('click', e => { if (e.target.closest('[data-close]')) closeModal(); });

async function planModal(id) {
  const t = await api('/api/tasks/' + id);
  let plan = JSON.parse(JSON.stringify(t.plan));
  const draw = (est) => {
    const used = new Set(plan.sectors.map(s => s.sector));
    modal(`<h2>Plan for “${esc(t.text)}”</h2>
      <p><b>${esc(plan.title)}</b> · type <b>${esc(plan.task_type)}</b><br>${esc(plan.summary)}</p>
      <p><b>Deliverables:</b> ${plan.deliverables.map(esc).join('; ')}</p>
      <p><b>Will propose social posts:</b> ${plan.will_propose_posts ? 'yes, each one needs your separate approval in the post queue' : 'no'}</p>
      <p class="card"><b>Estimated API cost: ${money(est.usd)}</b> (likely ${money(est.low)}–${money(est.high)})${est.dry_run ? ' · dry run: actual cost $0' : ''}.
        Project limit ${money(project?.budget_usd)}, spent ${money(project?.spent)}.</p>
      <h3 class="sec">Sectors in order</h3>
      ${plan.sectors.map((s, i) => `<div class="plan-sector" style="--c:${SECTOR[s.sector].color}"><div class="row"><b>${i + 1}. ${esc(SECTOR[s.sector].name)}</b>
        <button class="sm" data-up="${i}" ${i ? '' : 'disabled'}>Move up</button><button class="sm" data-down="${i}" ${i < plan.sectors.length - 1 ? '' : 'disabled'}>Move down</button>
        <button class="sm bad" data-rm="${i}">Remove sector</button></div>
        <label class="muted">Goal <textarea rows="2" data-goal="${i}">${esc(s.goal)}</textarea></label>
        ${s.assignments.map((a, j) => `<div class="plan-asg"><div><b>${esc(agentName(a.agent_id))}</b><div class="muted">${esc(agentRole(a.agent_id))}</div>
          <label class="muted">step <input type="number" min="1" value="${a.step}" data-step="${i}.${j}" style="width:60px"></label>
          <select data-ot="${i}.${j}">${['document', 'code', 'posts'].map(o => `<option ${o === a.output_type ? 'selected' : ''}>${o}</option>`).join('')}</select></div>
          <textarea rows="3" data-ins="${i}.${j}">${esc(a.instructions)}</textarea><button class="sm bad" data-rma="${i}.${j}">Remove</button></div>`).join('')}
        ${(() => { const free = Object.values(AGENTS).filter(a => a.sector === s.sector && !s.assignments.find(x => x.agent_id === a.id)); return free.length ? `<div class="row" style="margin-top:6px"><select data-addsel="${i}">${free.map(a => `<option value="${a.id}">${esc(a.name)}, ${esc(a.role)}</option>`).join('')}</select><button class="sm" data-add="${i}">Add agent</button></div>` : ''; })()}
      </div>`).join('')}
      <div class="row" style="display:flex;gap:6px;flex-wrap:wrap"><select id="add-sector">${Object.values(SECTOR).filter(s => !used.has(s.id)).map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join('')}</select><button class="sm" id="add-sector-btn">Add sector</button></div>
      <div class="sticky-actions"><button class="ok" id="plan-approve">Approve plan and start</button><button id="plan-save">Save edits and re-estimate</button>
        <button id="plan-replan">Ask for a new plan</button><button class="bad" id="plan-cancel">Cancel task</button><button data-close>Close</button></div>`, bind);
  };
  const sync = () => {
    document.querySelectorAll('[data-goal]').forEach(x => plan.sectors[x.dataset.goal].goal = x.value);
    document.querySelectorAll('[data-ins]').forEach(x => { const [i, j] = x.dataset.ins.split('.'); plan.sectors[i].assignments[j].instructions = x.value; });
    document.querySelectorAll('[data-step]').forEach(x => { const [i, j] = x.dataset.step.split('.'); plan.sectors[i].assignments[j].step = Math.max(1, Number(x.value) || 1); });
    document.querySelectorAll('[data-ot]').forEach(x => { const [i, j] = x.dataset.ot.split('.'); plan.sectors[i].assignments[j].output_type = x.value; });
  };
  const save = async () => { sync(); const r = await post(`/api/tasks/${id}/plan`, { plan }); plan = r.plan; return r.estimate; };
  const bind = () => {
    $('#modal-body').onclick = async e => {
      const b = e.target.closest('button'); if (!b) return; const d = b.dataset;
      try {
        if (d.up || d.down || d.rm || d.rma || d.add || b.id === 'add-sector-btn') {
          sync();
          if (d.up) { const i = +d.up; [plan.sectors[i - 1], plan.sectors[i]] = [plan.sectors[i], plan.sectors[i - 1]]; }
          if (d.down) { const i = +d.down; [plan.sectors[i + 1], plan.sectors[i]] = [plan.sectors[i], plan.sectors[i + 1]]; }
          if (d.rm) plan.sectors.splice(+d.rm, 1);
          if (d.rma) { const [i, j] = d.rma.split('.').map(Number); plan.sectors[i].assignments.splice(j, 1); if (!plan.sectors[i].assignments.length) plan.sectors.splice(i, 1); }
          if (d.add) { const sel = document.querySelector(`[data-addsel="${d.add}"]`); plan.sectors[d.add].assignments.push({ agent_id: sel.value, step: 1, instructions: 'Describe what this agent should produce.', output_type: 'document' }); }
          if (b.id === 'add-sector-btn') { const sid = $('#add-sector').value; if (sid) { const lead = Object.values(AGENTS).find(a => a.sector === sid && a.is_lead); plan.sectors.push({ sector: sid, goal: '', assignments: [{ agent_id: lead.id, step: 1, instructions: 'Describe what this agent should produce.', output_type: 'document' }] }); } }
          draw(await save());
        } else if (b.id === 'plan-save') { draw(await save()); notice('Plan saved; estimate updated.'); }
        else if (b.id === 'plan-approve') { await save(); await post(`/api/tasks/${id}/approve_plan`); closeModal(); notice('Plan approved. Agents start when they are at their offices.'); refresh(); }
        else if (b.id === 'plan-replan') { await post(`/api/tasks/${id}/replan`); closeModal(); notice('Asked the orchestrator for a new plan.'); refresh(); }
        else if (b.id === 'plan-cancel') { if (confirmInline(b, 'Cancel?')) { await post(`/api/tasks/${id}/cancel`); closeModal(); refresh(); } }
      } catch (err) { notice(err.message, true); }
    };
  };
  draw(t.estimate);
}

async function stageModal(stageId, tid) {
  const t = await api('/api/tasks/' + tid);
  const s = t.stages.find(x => x.id === stageId);
  modal(`<h2>${esc(s.sector_name)}: review</h2><p class="muted">For “${esc(t.text)}”. Combined by ${esc(agentName(s.lead_agent_id))}. Approving hands the work to the next sector. It does not approve any posts.</p>
    <div class="md card" style="max-height:45vh;overflow:auto">${md(s.display)}</div>
    <div class="actions"><button class="ok" id="sg-approve">Approve and hand off</button></div>
    <h3 class="sec">Edit the deliverable</h3><textarea id="sg-text" rows="10">${esc(s.combined_output || '')}</textarea>
    <div class="actions"><button id="sg-save">Save edit</button></div>
    <h3 class="sec">Send back for a redo</h3><textarea id="sg-notes" rows="3" placeholder="What should the team change?"></textarea>
    <div class="actions"><button id="sg-redo">Redo the whole sector with these notes</button></div>
    <div class="sticky-actions"><button data-close>Close</button></div>`, () => {
    $('#sg-approve').onclick = () => act(async () => { await post(`/api/stages/${stageId}/approve`); closeModal(); }, 'Approved and handed off.');
    $('#sg-save').onclick = () => act(() => post(`/api/stages/${stageId}/edit`, { text: $('#sg-text').value }), 'Edit saved. Approve when ready.');
    $('#sg-redo').onclick = () => { if (!$('#sg-notes').value.trim()) return notice('Add notes for the redo.', true); act(async () => { await post(`/api/stages/${stageId}/redo`, { notes: $('#sg-notes').value }); closeModal(); }, 'Sent back. The team redoes it during office hours.'); };
  });
}

async function openOutput(aid, focusRedo) {
  const a = await api('/api/assignments/' + aid);
  const files = Object.entries(a.files || {});
  modal(`<h2>${esc(agentName(a.agent_id))}</h2><p class="muted">${esc(agentRole(a.agent_id))} · ${a.kind === 'combine' ? 'combined sector deliverable' : esc(a.output_type)} · ${st(a.status)} · cost ${money(a.cost_usd)}</p>
    ${a.instructions ? `<p><b>Assignment:</b> ${esc(a.instructions)}</p>` : ''}
    ${a.error ? `<p style="color:var(--bad)">${esc(a.error)}</p>` : ''}
    <div class="md card" style="max-height:40vh;overflow:auto">${md(a.display)}</div>
    ${files.length ? `<details class="out"><summary>${files.length} files</summary><div class="md">${files.map(([p, c]) => `<h4>${esc(p)}</h4><pre>${esc(c)}</pre>`).join('')}</div></details>` : ''}
    <div class="actions">${a.status === 'done' ? '<button class="ok" id="o-approve">Approve</button>' : ''}</div>
    <h3 class="sec">Edit</h3><textarea id="o-text" rows="10">${esc(a.output || '')}</textarea><div class="actions"><button id="o-save">Save edit</button></div>
    <h3 class="sec">Redo</h3><textarea id="o-notes" rows="3" placeholder="What should this agent change?"></textarea><div class="actions"><button id="o-redo">Redo with these notes</button></div>
    <div class="sticky-actions"><button data-close>Close</button></div>`, () => {
    if ($('#o-approve')) $('#o-approve').onclick = () => act(async () => { await post(`/api/assignments/${aid}/approve`); closeModal(); }, 'Approved.');
    $('#o-save').onclick = () => act(() => post(`/api/assignments/${aid}/edit`, { text: $('#o-text').value }), 'Edit saved.');
    $('#o-redo').onclick = () => { if (!$('#o-notes').value.trim()) return notice('Add notes for the redo.', true); act(async () => { await post(`/api/assignments/${aid}/redo`, { notes: $('#o-notes').value }); closeModal(); }, 'Sent back to the agent.'); };
    if (focusRedo) $('#o-notes').focus();
  });
}

function budgetModal(tid, pid) {
  modal(`<h2>Spending limit</h2><p>Project spent ${money(project?.spent)} of ${money(project?.budget_usd)}.</p>
    <div class="form"><label for="b-val">New project limit (USD)</label><input id="b-val" type="number" min="0" step="0.5" value="${Math.max(5, Math.ceil((project?.budget_usd || 5) * 2))}"></div>
    <div class="sticky-actions"><button class="primary" id="b-go">${tid ? 'Save and continue the run' : 'Save'}</button><button data-close>Cancel</button></div>`, () => {
    $('#b-go').onclick = () => act(async () => {
      const v = Number($('#b-val').value);
      if (tid) await post(`/api/tasks/${tid}/resume`, { budget_usd: v }); else await post(`/api/projects/${pid}`, { budget_usd: v });
      closeModal();
    }, 'Limit updated.');
  });
}

async function printReport(tid) {
  const t = await api('/api/tasks/' + tid);
  const w = window.open('', '_blank');
  if (!w) return notice('Allow pop-ups to print, or download the Markdown report.', true);
  w.document.write(`<!DOCTYPE html><title>${esc(t.text)}</title><style>body{font-family:system-ui;max-width:780px;margin:30px auto;line-height:1.5}pre{white-space:pre-wrap}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:4px}</style>${md(t.final_report || '# ' + t.text + '\n\n' + t.stages.map(s => '## ' + s.sector_name + '\n\n' + (s.display || '')).join('\n\n'))}`);
  w.document.close(); w.focus(); w.print();
}

// ---------------------------------------------------------------- posts
function renderPosts(el, posts) {
  const accounts = renderPosts.accounts || [];
  if (!posts.length) { el.innerHTML = '<p class="empty">No posts yet. Social media tasks propose posts here; each one needs your approval before it can publish.</p>'; return; }
  const order = { needs_approval: 0, revising: 1, approved: 2, failed: 3, publishing: 4, published: 5, rejected: 6 };
  posts = [...posts].sort((a, b) => order[a.status] - order[b.status] || String(a.scheduled_at).localeCompare(String(b.scheduled_at)));
  el.innerHTML = `<p class="muted">Approving a sector or a plan never approves posts. Each post below publishes only after you approve that exact text, account and time. Editing an approved post sends it back for approval.</p>` +
    posts.map(p => `<div class="post" data-post="${p.id}"><div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">${st(p.status)}<b>${esc(p.platform)}</b><span class="muted">${esc(p.account_label || 'no account connected')}</span></div>
    <div class="text">${esc(p.full_text)}</div>
    ${p.has_media ? `<img src="/api/posts/${p.id}/media?${encodeURIComponent(p.updated_at)}" alt="Attached media">` : ''}
    <div class="meta"><span>Time: <b>${esc(when(p.scheduled_at))}</b></span><span>By ${esc(p.agent_name)}</span>${p.media_note ? `<span>Media idea: ${esc(p.media_note)}</span>` : ''}
      ${p.approval ? `<span>Approved ${esc(when(p.approval.approved_at))}</span>` : ''}${p.live_url ? `<span><a href="${esc(p.live_url)}" target="_blank" rel="noopener">View live post</a></span>` : ''}
      ${p.error ? `<span style="color:var(--bad)">Error: ${esc(p.error)}</span>` : ''}${p.notes ? `<span>Notes: ${esc(p.notes)}</span>` : ''}</div>
    ${p.status === 'needs_approval' || p.status === 'failed' ? `<div class="actions">
      <button class="ok" data-pa="now">${p.status === 'failed' ? 'Approve retry now' : 'Approve and publish now'}</button>
      <button class="ok" data-pa="sched">Approve for ${esc(when(p.scheduled_at))}</button>
      <button data-pe>Edit</button><button data-pr>Reject with notes</button><button class="bad" data-px>Reject</button></div>` : ''}
    ${p.status === 'approved' ? `<div class="actions"><button data-pe>Edit (needs approval again)</button><button class="bad" data-px>Reject</button></div>` : ''}
    ${p.status === 'published' ? `<div class="actions"><button class="sm" data-pm>Refresh likes and views</button><span class="muted" data-metrics></span></div>` : ''}
    <div data-form></div></div>`).join('');
  el.querySelectorAll('[data-form]').forEach(f => f.dataset.accounts = '');
  renderPosts.accountsHtml = (sel) => accounts.map(a => `<option value="${a.id}" ${a.id === sel ? 'selected' : ''}>${esc(a.label)} (${esc(a.platform)})</option>`).join('');
}
function postClick(b) {
  const card = b.closest('[data-post]'); if (!card) return;
  const id = Number(card.dataset.post), d = b.dataset;
  const p = project.posts.find(x => x.id === id);
  if (d.pa) act(() => post(`/api/posts/${id}/approve`, { publish_now: d.pa === 'now' }), d.pa === 'now' ? 'Approved. It publishes within a few seconds (unless publishing is paused).' : 'Approved for its scheduled time.');
  else if (d.px) act(() => post(`/api/posts/${id}/reject`, { notes: '' }), 'Rejected. It will never publish.');
  else if (d.pm) post(`/api/posts/${id}/metrics`).then(m => card.querySelector('[data-metrics]').textContent = `${m.likes} likes · ${m.reposts} reposts · ${m.replies} replies`).catch(e => notice(e.message, true));
  else if (d.pr) {
    card.querySelector('[data-form]').innerHTML = `<textarea rows="2" data-notes placeholder="What should the agent change?"></textarea><div class="actions"><button data-prgo>Send back to the agent</button></div>`;
  } else if ('prgo' in d) {
    const notes = card.querySelector('[data-notes]').value.trim(); if (!notes) return notice('Add notes for the agent.', true);
    act(() => post(`/api/posts/${id}/reject`, { notes }), 'Sent back. The agent revises it at the office and asks again.');
  } else if ('pe' in d) {
    const local = p.scheduled_at ? new Date(p.scheduled_at) : new Date();
    const v = new Date(local - local.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    card.querySelector('[data-form]').innerHTML = `<div class="form" style="margin-top:8px">
      <label>Account</label><select data-acc>${renderPosts.accountsHtml(p.account_id)}</select>
      <label>Text</label><textarea rows="4" data-text>${esc(p.text)}</textarea>
      <label>Hashtags</label><input data-tags value="${esc(p.hashtags)}">
      <label>Date and time (your local time)</label><input type="datetime-local" data-when value="${v}">
      <label>Image or video</label><span><input type="file" data-file accept="image/*,video/mp4"> ${p.has_media ? '<button class="sm" data-rmmedia>Remove media</button>' : ''}</span></div>
      <div class="actions"><button class="primary" data-pego>Save (then approve it)</button></div>`;
  } else if ('pego' in d) {
    const f = card.querySelector('[data-file]').files[0];
    act(async () => {
      await post(`/api/posts/${id}/edit`, { account_id: Number(card.querySelector('[data-acc]').value), text: card.querySelector('[data-text]').value,
        hashtags: card.querySelector('[data-tags]').value, scheduled_at: new Date(card.querySelector('[data-when]').value).toISOString().replace('.000', '') });
      if (f) { const fd = new FormData(); fd.append('file', f); await api(`/api/posts/${id}/media`, { method: 'POST', body: fd }); }
    }, 'Saved. The post now needs your approval.');
  } else if ('rmmedia' in d) act(() => post(`/api/posts/${id}/remove_media`), 'Media removed. The post needs approval again.');
}

async function renderLog(el) {
  const rows = await api('/api/publish_log');
  el.innerHTML = rows.length ? `<div class="scroll"><table class="log"><tr><th>Time</th><th>Platform</th><th>Status</th><th>Post</th><th>Link</th><th>Your approval</th></tr>
    ${rows.map(r => `<tr><td>${esc(when(r.attempted_at))}</td><td>${esc(r.platform)}<br><span class="muted">${esc(r.account_label)}</span>${r.dry_run ? '<br><span class="chip warn">dry run</span>' : ''}</td>
    <td>${st(r.status)}${r.error ? `<div style="color:var(--bad)">${esc(r.error)}</div>` : ''}</td><td>${esc(r.text_snapshot.slice(0, 140))}</td>
    <td>${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">Open</a>` : ''}</td><td>#${r.approval_id} at ${esc(when(r.approved_at))}</td></tr>`).join('')}</table></div>`
    : '<p class="empty">Nothing has been published.</p>';
}

async function renderAgents(el) {
  const list = await api('/api/agents');
  list.forEach(a => AGENTS[a.id] = a);
  const groups = [['hq', 'Agency HQ'], ...Object.values(SECTOR).map(s => [s.id, s.name])];
  el.innerHTML = groups.map(([sid, name]) => `<h3 class="sec">${esc(name)}</h3><div class="agents-row">${list.filter(a => a.sector === sid).map(a => {
    const live = S && S.agents.find(x => x.id === a.id);
    return `<div class="ag" style="border-left:4px solid ${a.color}"><div class="name">${esc(a.name)}${a.is_lead ? ' (lead)' : ''}</div><div class="muted">${esc(a.role)}</div>
      <div>${live ? esc(live.activity) : ''} · load ${a.load}/${a.workload}</div><div class="actions"><button class="sm" data-show="${a.id}">Show</button><button class="sm" data-edit="${a.id}">Edit</button></div></div>`;
  }).join('')}</div>`).join('');
  el.onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.show) { selAgent = b.dataset.show; city.selected = selAgent; showAgent(selAgent); $('#left').scrollIntoView({ behavior: 'smooth' }); }
    if (b.dataset.edit) editAgent(b.dataset.edit);
  };
}
function editAgent(id) {
  const a = AGENTS[id];
  modal(`<h2>Edit ${esc(a.name)}</h2><p class="muted">Saved to agents.yaml.</p><div class="form">
    <label>Name</label><input id="ea-name" value="${esc(a.name)}"><label>Role</label><input id="ea-role" value="${esc(a.role)}">
    <label>Workload (max tasks at once)</label><input id="ea-wl" type="number" min="1" max="10" value="${a.workload}">
    <label>System prompt</label><textarea id="ea-prompt" rows="6">${esc(a.system_prompt)}</textarea>
    ${['wake', 'breakfast', 'lunch', 'dinner', 'sleep'].map(k => `<label>${k}</label><input type="time" data-sch="${k}" value="${esc(a.schedule[k])}">`).join('')}
    <label>Work start offset (minutes)</label><input id="ea-off" type="number" value="${a.schedule.work_offset_min}"></div>
    <div class="sticky-actions"><button class="primary" id="ea-save">Save</button><button data-close>Cancel</button></div>`, () => {
    $('#ea-save').onclick = () => act(async () => {
      const schedule = { work_offset_min: Number($('#ea-off').value) };
      document.querySelectorAll('[data-sch]').forEach(x => schedule[x.dataset.sch] = x.value);
      await api('/api/agents/' + id, { method: 'PUT', body: { name: $('#ea-name').value, role: $('#ea-role').value, workload: Number($('#ea-wl').value), system_prompt: $('#ea-prompt').value, schedule } });
      closeModal(); await loadAgents();
    }, 'Agent saved.');
  });
}

// ---------------------------------------------------------------- settings
$('#btn-settings').onclick = async () => {
  const s = await api('/api/settings');
  const accs = await api('/api/accounts');
  const opt = (v, list) => list.map(x => `<option ${x === v ? 'selected' : ''}>${x}</option>`).join('');
  const efforts = ['low', 'medium', 'high', 'xhigh', 'max'];
  modal(`<h2>Settings</h2><div class="form">
    <label for="s-dry">Dry run (no API calls, nothing really published)</label><input type="checkbox" id="s-dry" ${s.dry_run ? 'checked' : ''}>
    <span></span><span class="muted">${s.api_key_present ? 'ANTHROPIC_API_KEY is set.' : 'ANTHROPIC_API_KEY is not set: real runs will fail until you set it and restart.'}</span>
    <label for="s-ml">Model: orchestrator, leads and code</label><select id="s-ml">${opt(s.model_lead, s.models)}</select>
    <label for="s-el">Effort for that model</label><select id="s-el">${opt(s.effort_lead, efforts)}</select>
    <label for="s-ms">Model: other specialists</label><select id="s-ms">${opt(s.model_specialist, s.models)}</select>
    <label for="s-es">Effort for specialists</label><select id="s-es">${opt(s.effort_specialist, efforts)}</select>
    <label for="s-pb">Default project limit (USD)</label><input id="s-pb" type="number" min="0" step="0.5" value="${s.default_project_budget}">
    <label for="s-gb">Global limit across projects (USD, blank = none)</label><input id="s-gb" type="number" min="0" step="1" value="${s.global_budget ?? ''}">
    <label for="s-ws">Live web search for research (about $0.01 per search)</label><input type="checkbox" id="s-ws" ${s.web_search ? 'checked' : ''}>
    <label for="s-auto">Run all automatically (skips sector approvals; never skips post approval)</label><input type="checkbox" id="s-auto" ${s.auto_mode ? 'checked' : ''}>
    <label for="s-ws1">Work hours</label><span><input type="time" id="s-w1" value="${s.work_start}"> to <input type="time" id="s-w2" value="${s.work_end}"></span>
    <label for="s-we">Weekends off</label><input type="checkbox" id="s-we" ${s.weekends_off ? 'checked' : ''}>
    <label for="s-sd">Days per season</label><input id="s-sd" type="number" min="1" max="90" value="${s.season_days}"></div>
    <div class="actions"><button class="primary" id="s-save">Save settings</button></div>
    <h3 class="sec">Social media accounts</h3>
    <p class="muted">Credentials are stored in your ${esc(s.secrets_backend)}, never in the database, source code or logs.</p>
    <ul>${accs.map(a => `<li>${esc(a.label)} <span class="muted">(${esc(a.platform)}${a.instance_url ? ', ' + esc(a.instance_url) : ''})</span> ${a.platform !== 'fake' ? `<button class="sm bad" data-rmacc="${a.id}">Disconnect</button>` : ''}</li>`).join('')}</ul>
    <div class="form"><label for="a-pf">Platform</label><select id="a-pf"><option value="mastodon">Mastodon</option><option value="bluesky">Bluesky</option></select>
      <label for="a-label">Label (optional)</label><input id="a-label" placeholder="Bible app Mastodon">
      <label for="a-1" id="a-1l">Instance URL</label><input id="a-1" placeholder="https://mastodon.social">
      <label for="a-2" id="a-2l">Access token</label><input id="a-2" type="password" autocomplete="off"></div>
    <p class="muted" id="a-help"></p>
    <div class="actions"><button id="a-add">Connect account</button></div>
    ${s.login_enabled ? '<p><a href="/logout">Sign out</a></p>' : ''}
    <div class="sticky-actions"><button data-close>Close</button></div>`, () => {
    const help = () => {
      const m = $('#a-pf').value === 'mastodon';
      $('#a-1l').textContent = m ? 'Instance URL' : 'Handle'; $('#a-1').placeholder = m ? 'https://mastodon.social' : 'yourname.bsky.social';
      $('#a-2l').textContent = m ? 'Access token' : 'App password';
      $('#a-help').textContent = m ? 'In Mastodon: Preferences > Development > New application, with scopes write:statuses, write:media and read. Copy “Your access token”.'
        : 'In Bluesky: Settings > Privacy and security > App passwords > Add. Never use your main password.';
    };
    $('#a-pf').onchange = help; help();
    $('#s-save').onclick = () => act(async () => {
      await post('/api/settings', { dry_run: $('#s-dry').checked, model_lead: $('#s-ml').value, effort_lead: $('#s-el').value, model_specialist: $('#s-ms').value,
        effort_specialist: $('#s-es').value, default_project_budget: Number($('#s-pb').value), global_budget: $('#s-gb').value === '' ? null : Number($('#s-gb').value),
        web_search: $('#s-ws').checked, auto_mode: $('#s-auto').checked, work_start: $('#s-w1').value, work_end: $('#s-w2').value,
        weekends_off: $('#s-we').checked, season_days: Number($('#s-sd').value) });
      closeModal();
    }, 'Settings saved.');
    $('#a-add').onclick = () => act(async () => {
      const m = $('#a-pf').value === 'mastodon';
      await post('/api/accounts', { platform: $('#a-pf').value, label: $('#a-label').value, ...(m ? { instance_url: $('#a-1').value, access_token: $('#a-2').value } : { handle: $('#a-1').value, app_password: $('#a-2').value }) });
      closeModal(); renderPosts.accounts = await api('/api/accounts');
    }, 'Account connected.');
    $('#modal-body').querySelectorAll('[data-rmacc]').forEach(b => b.onclick = () => { if (confirmInline(b, 'Disconnect?')) act(async () => { await api('/api/accounts/' + b.dataset.rmacc, { method: 'DELETE' }); closeModal(); renderPosts.accounts = await api('/api/accounts'); }, 'Disconnected; its posts need a new account and approval.'); });
  });
};

// ---------------------------------------------------------------- boot
async function loadAgents() { (await api('/api/agents')).forEach(a => AGENTS[a.id] = a); }
async function refresh() {
  await Promise.all([pollApprovals(), project ? loadProject() : Promise.resolve()]);
}
(async () => {
  const map = await api('/api/city');
  map.sectors.forEach(s => SECTOR[s.id] = s);
  $('#legend').innerHTML = map.sectors.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join('') + '<span><i style="background:#ffb300"></i>Agency HQ</span><span><i style="background:#ff7a1a"></i>! waiting for your approval</span>';
  city.setMap(map);
  await loadAgents();
  renderPosts.accounts = await api('/api/accounts');
  await pollState();
  requestAnimationFrame(loop);
  await loadProjects();
  setInterval(pollState, 1000);
  setInterval(pollApprovals, 2000);
  setInterval(async () => {
    if (dlg.open || document.activeElement?.closest('#panel [data-form], #panel textarea')) return; // don't disturb typing
    if (project) { await loadAgents(); await loadProject(); }
  }, 3000);
  pollApprovals();
})();
}
