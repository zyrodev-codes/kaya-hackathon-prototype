/* Amber frontend — talks only to the existing REST API (/api/v1/...). No backend changes needed. */
(() => {
  'use strict';
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const money = (n) => (typeof n === 'number' ? '$' + n.toLocaleString('en-US', { maximumFractionDigits: 0 }) : '—');
  const fmtDate = (s) => { if (!s) return '—'; const d = new Date(s); return isNaN(d) ? s : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }); };
  const human = (k) => String(k).replace(/_/g, ' ').replace(/\busd\b/i, '(USD)').replace(/^\w/, (c) => c.toUpperCase());

  const S = { project: null, projects: [], prompts: [], job: null, sel: null, approval: null, sources: [], srcOn: 0, polling: null, busy: false, docs: [], docTab: null, mailIdx: 0, auditFilter: 'all' };

  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { 'content-type': 'application/json' }, ...opts });
    let body = null;
    try { body = await res.json(); } catch (_) { /* non-JSON */ }
    if (!res.ok) throw new Error((body && (body.detail || body.title || body.error)) || res.statusText);
    return body && 'data' in body ? body.data : body;
  }
  function toast(msg) { const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 4200); }

  /* ---------- routing ---------- */
  function route() {
    const v = (location.hash || '#home').slice(1);
    const view = ['home', 'workspace', 'documents', 'audit'].includes(v) ? v : 'home';
    document.querySelectorAll('.view').forEach((el) => (el.hidden = el.id !== 'view-' + view));
    document.body.classList.toggle('is-home', view === 'home');
    window.scrollTo(0, 0);
    document.querySelectorAll('.tabs a').forEach((a) => a.classList.toggle('on', a.dataset.view === view));
    if (view === 'documents') loadDocuments();
    if (view === 'audit') loadAudit();
  }
  window.addEventListener('hashchange', route);

  /* ---------- boot ---------- */
  async function boot() {
    try {
      S.projects = await api('/api/v1/projects');
      const sel = $('#project');
      sel.innerHTML = S.projects.map((p) => `<option value="${esc(p.project_id)}">${esc(p.project_name)}</option>`).join('');
      S.project = S.projects[0] && S.projects[0].project_id;
      sel.addEventListener('change', () => { S.project = sel.value; S.job = null; S.docTab = null; loadProject(); route(); });
      await loadProject();
    } catch (e) { toast('Could not reach the Amber server: ' + e.message); }
    route();
  }

  async function loadProject() {
    try {
      S.prompts = await api(`/api/v1/projects/${encodeURIComponent(S.project)}/prompts`);
    } catch (_) { S.prompts = []; }
    $('#examples').innerHTML = S.prompts.map((p, i) => `${i ? '<span class="sep">·</span>' : ''}<button type="button" data-i="${i}">${esc(p.label)}</button>`).join('');
    $('#examples').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { $('#directive').value = S.prompts[b.dataset.i].prompt; $('#directive').focus(); }));
    try {
      const sim = await api('/api/v1/simulation/state');
      const clk = sim && (sim.virtual_clock || sim.current_date || sim.virtual_date);
      $('#clock').textContent = clk ? 'Project date ' + fmtDate(clk) : '';
    } catch (_) { /* optional */ }
    // reopen the latest job of this project
    try {
      const list = await api('/api/v1/jobs?limit=50');
      const mine = (list.items || []).filter((j) => (j.project_id ? j.project_id === S.project : String(j.job_id).includes(S.project)));
      if (mine.length) { await loadJob(mine[0].job_id); return; }
    } catch (_) { /* none */ }
    renderJob();
  }

  /* ---------- run a directive ---------- */
  $('#directive-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const prompt = $('#directive').value.trim();
    if (!prompt || S.busy) return;
    S.busy = true; $('#run').disabled = true; $('#run').textContent = 'Planning…';
    $('#planning-note').hidden = true;
    try {
      const job = await api('/api/v1/jobs', { method: 'POST', body: JSON.stringify({ prompt, project_id: S.project }) });
      const planning = job.planning || {};
      if (planning.status && planning.status !== 'PLANNED') {
        const q = (planning.questions || planning.missing || []).map((x) => (typeof x === 'string' ? x : x.question || x.text || JSON.stringify(x)));
        $('#planning-note').innerHTML = `<strong>Amber needs more information before it can plan this.</strong> ${esc(planning.message || planning.reason || '')}${q.length ? '<ul>' + q.map((x) => `<li>${esc(x)}</li>`).join('') + '</ul>' : ''}`;
        $('#planning-note').hidden = false;
      }
      S.sel = null;
      await loadJob(job.job_id);
      $('#run').textContent = 'Running…';
      startPolling();
      try { await api(`/api/v1/jobs/${job.job_id}/execute`, { method: 'POST', body: '{}' }); }
      catch (e) { toast(e.message); }
      S.sel = null;
      await loadJob(job.job_id);
    } catch (e) { toast(e.message); }
    finally { stopPolling(); S.busy = false; $('#run').disabled = false; $('#run').textContent = 'Run'; }
  });

  function startPolling() { stopPolling(); S.polling = setInterval(() => S.job && loadJob(S.job.job_id, true), 1200); }
  function stopPolling() { if (S.polling) clearInterval(S.polling); S.polling = null; }

  async function loadJob(id, quiet) {
    try {
      S.job = await api(`/api/v1/jobs/${encodeURIComponent(id)}`);
      S.approval = null;
      if (S.job.status === 'WAITING_FOR_APPROVAL' || S.job.active_approval_id) {
        try { S.approval = await api(`/api/v1/jobs/${encodeURIComponent(id)}/approvals/pending`); } catch (_) { S.approval = null; }
      }
      S.escalations = [];
      if ((S.job.open_escalations || []).length || S.job.status === 'WAITING_HUMAN') {
        try { S.escalations = (await api(`/api/v1/jobs/${encodeURIComponent(id)}/escalations`)).filter((e) => e.status === 'OPEN'); } catch (_) { S.escalations = []; }
      }
      if (!S.sel || !S.job.steps.some((s) => s.step_id === S.sel)) S.sel = defaultStep();
      renderJob();
    } catch (e) { if (!quiet) toast(e.message); }
  }

  function defaultStep() {
    const st = S.job.steps;
    const gate = st.find((s) => s.status === 'WAITING_APPROVAL');
    if (gate) return gate.step_id;
    const decide = st.filter((s) => s.status === 'COMPLETED' && s.tool_name === 'select_vendor').pop();
    if (decide) return decide.step_id;
    const done = st.filter((s) => s.status === 'COMPLETED');
    return (done.pop() || st[0] || {}).step_id;
  }

  /* ---------- job header + plan graph ---------- */
  const STATUS = {
    COMPLETED: ['Completed', 'ok'], EXECUTING: ['Running', 'info'], PLANNING: ['Planning', 'info'], WAITING_FOR_APPROVAL: ['Waiting for your approval', 'warn'],
    WAITING_HUMAN: ['Needs your input', 'warn'], WAITING_EVENT: ['Waiting for a vendor reply', 'info'], FAILED: ['Failed', 'bad'], ABORTED: ['Stopped', 'bad'], REJECTED: ['Rejected', 'bad'],
  };
  function nodeClass(st) {
    return ({ COMPLETED: 'done', RUNNING: 'running', EXECUTING: 'running', WAITING_APPROVAL: 'gate', WAITING_HUMAN: 'gate', FAILED: 'failed', SKIPPED: 'todo', PENDING: 'todo', BLOCKED: 'todo' })[st] || 'todo';
  }
  function stepSub(s) {
    const o = s.output || {};
    if (s.status === 'WAITING_APPROVAL') return 'Waiting for you';
    if (s.status !== 'COMPLETED') return s.status === 'FAILED' ? 'Failed' : (s.status === 'RUNNING' ? 'Running…' : 'Not started');
    if (o.winning_vendor) return o.winning_vendor;
    if (o.total_amount_usd) return money(o.total_amount_usd);
    if (o.non_compliant_bid_ids) return o.non_compliant_bid_ids.length ? `${o.non_compliant_bid_ids.length} bid fails spec` : 'All bids comply';
    if (o.bids_evaluated_count) return `${o.bids_evaluated_count} bids leveled`;
    if (typeof o.baseline_float_days === 'number' && o.vendor_evaluations) return `Float checked · ${o.vendor_evaluations.length} vendors`;
    if (o.package_id && o.found !== undefined) return o.package_id;
    const sp = (s.assigned_specialist || s.tool_name || '').replace(/_/g, ' ');
    return typeof s.confidence_score === 'number' ? `${sp} · ${s.confidence_score.toFixed(2)}` : sp;
  }
  const shortTitle = (s) => (s.kind === 'approval_gate' ? 'Your approval' : s.title.replace(/\s*\(.*?\)\s*/g, ' ').trim());

  function renderJob() {
    const j = S.job;
    const meta = $('#job-meta'), status = $('#job-status');
    $('#open-reasoning').disabled = !j;
    if (!j) { status.hidden = true; return; }
    const done = j.steps.filter((s) => s.status === 'COMPLETED').length;
    meta.innerHTML = `${esc(j.prompt.length > 90 ? j.prompt.slice(0, 88) + '…' : j.prompt)} · <span class="mono">${done}/${j.steps.length}</span> steps`;
    const [label, cls] = STATUS[j.status] || [j.status, ''];
    status.textContent = label; status.className = 'status ' + cls; status.hidden = false;
    if (!$('#directive').value) $('#directive').value = j.prompt;
    renderPlan();
    renderEvidence();
  }

  function renderEscalations() {
    const box = $('#escalation');
    const list = S.escalations || [];
    if (!list.length) { box.hidden = true; box.innerHTML = ''; return; }
    const e = list[0];
    const opts = (e.options || []).map((o) => (typeof o === 'string' ? { label: o } : o));
    box.innerHTML = `<div class="esc-kicker">Amber needs your input${e.step_id ? ' · step ' + esc(e.step_id) : ''}</div>
      <div class="esc-q">${esc(e.question || e.blocker)}</div>
      ${e.blocker && e.question ? `<div class="muted small" style="margin-top:6px">${esc(e.blocker)}</div>` : ''}
      ${(e.evidence || []).length ? `<ul class="esc-ev">${e.evidence.map((x) => `<li><strong>${esc(x.what)}</strong> — ${esc(x.why)}</li>`).join('')}</ul>` : ''}
      <form id="esc-form" class="esc-form">
        <div class="esc-opts">${opts.map((o, i) => `<label class="esc-opt"><input type="radio" name="esc-opt" value="${i}" ${i === 0 ? 'checked' : ''}> <span><strong>${esc(o.label)}</strong>${o.effect ? `<br><span class="muted small">${esc(o.effect)}</span>` : ''}</span></label>`).join('')}</div>
        <div class="esc-row">
          <label class="sr" for="esc-value">Your reply</label><input id="esc-value" placeholder="Your reply or extra detail (optional unless the option needs it)">
          <label class="sr" for="esc-who">Your name</label><input id="esc-who" placeholder="Your name" required>
          <button class="btn primary" type="submit">Send answer</button>
        </div>
      </form>`;
    box.hidden = false;
    $('#esc-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const o = opts[+(box.querySelector('input[name=esc-opt]:checked') || {}).value || 0] || {};
      const who = $('#esc-who').value.trim(), value = $('#esc-value').value.trim();
      if (!who) return toast('Type your name: it is logged with the answer.');
      if (o.needs_input && !value) return toast('This option needs a reply in the text box.');
      const body = { answered_by: who };
      if (o.option_id) body.option_id = o.option_id; else if (o.decision) body.decision = o.decision; else body.value = o.label;
      if (value) body.value = value;
      box.querySelectorAll('button,input').forEach((x) => (x.disabled = true));
      try {
        await api(`/api/v1/jobs/${S.job.job_id}/escalations/${e.escalation_id}/answer`, { method: 'POST', body: JSON.stringify(body) });
        toast('Answer sent. Amber is continuing.');
        startPolling();
        try { await api(`/api/v1/jobs/${S.job.job_id}/execute`, { method: 'POST', body: '{}' }); } catch (_) { /* may already be running */ }
        stopPolling(); S.sel = null;
        await loadJob(S.job.job_id);
      } catch (err) { toast(err.message); box.querySelectorAll('button,input').forEach((x) => (x.disabled = false)); }
    });
  }

  function renderPlan() {
    renderEscalations();
    const steps = S.job.steps;
    if (!steps.length) {
      const plan = $('#plan'); plan.style.width = ''; plan.style.height = '';
      plan.innerHTML = `<div class="empty">${S.job.status === 'WAITING_HUMAN' ? 'No plan yet: Amber needs your answer above before it can plan this job.' : 'Planning…'}</div>`;
      return;
    }
    const byId = Object.fromEntries(steps.map((s) => [s.step_id, s]));
    const level = {};
    const lv = (id, seen = new Set()) => {
      if (level[id] !== undefined) return level[id];
      if (seen.has(id)) return 0; seen.add(id);
      const deps = (byId[id].dependencies || []).filter((d) => byId[d]);
      // draw against the latest real dependency only, so a gate sits in its own column
      return (level[id] = deps.length ? 1 + Math.max(...deps.map((d) => lv(d, seen))) : 0);
    };
    steps.forEach((s) => lv(s.step_id));
    const cols = [];
    steps.forEach((s) => (cols[level[s.step_id]] = cols[level[s.step_id]] || []).push(s));
    const card = $('.plan-card');
    const avail = card ? card.clientWidth - 48 : 1000;
    const GX = 22, GY = 12, H = 76;
    const colCount = Math.max(1, new Set(Object.values(level)).size);
    const W = Math.max(112, Math.floor((avail - (colCount - 1) * GX) / colCount));
    const maxRows = Math.max(...cols.map((c) => c.length));
    const height = maxRows * H + (maxRows - 1) * GY;
    const pos = {};
    cols.forEach((c, ci) => {
      const colH = c.length * H + (c.length - 1) * GY;
      c.forEach((s, ri) => (pos[s.step_id] = { x: ci * (W + GX), y: (height - colH) / 2 + ri * (H + GY) }));
    });
    const width = cols.length * W + (cols.length - 1) * GX;
    // only draw edges from the direct (deepest) parents to avoid clutter
    const edges = [];
    steps.forEach((s) => {
      const deps = (s.dependencies || []).filter((d) => byId[d]);
      const maxL = Math.max(-1, ...deps.map((d) => level[d]));
      deps.filter((d) => level[d] === maxL).forEach((d) => edges.push([d, s.step_id]));
    });
    const paths = edges.map(([a, b]) => {
      const p = pos[a], q = pos[b];
      const x1 = p.x + W, y1 = p.y + H / 2, x2 = q.x, y2 = q.y + H / 2, mx = (x1 + x2) / 2;
      return `<path d="M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2 - 4} ${y2}" fill="none" stroke="#C3C9C1" stroke-width="1.3"/><path d="M${x2 - 9} ${y2 - 4} L${x2 - 3} ${y2} L${x2 - 9} ${y2 + 4}" fill="none" stroke="#C3C9C1" stroke-width="1.3"/>`;
    }).join('');
    const nodes = steps.map((s) => {
      const p = pos[s.step_id];
      return `<button type="button" class="node ${nodeClass(s.status)} ${s.step_id === S.sel ? 'sel' : ''}" data-id="${esc(s.step_id)}" style="left:${p.x}px;top:${p.y}px;width:${W}px" title="${esc(s.title)}">
        <span class="t"><span class="dot"></span><span>${esc(shortTitle(s))}</span></span><span class="s">${esc(stepSub(s))}</span></button>`;
    }).join('');
    const plan = $('#plan');
    plan.style.width = width + 'px'; plan.style.height = height + 'px';
    plan.innerHTML = `<svg width="${width}" height="${height}" aria-hidden="true">${paths}</svg>${nodes}`;
    plan.querySelectorAll('.node').forEach((n) => n.addEventListener('click', () => { S.sel = n.dataset.id; S.srcOn = 0; renderPlan(); renderEvidence(); }));
  }

  /* ---------- evidence ---------- */
  function collectSources(obj, out = [], seen = new Set(), depth = 0) {
    if (!obj || typeof obj !== 'object' || depth > 8) return out;
    if (Array.isArray(obj)) { obj.forEach((x) => collectSources(x, out, seen, depth + 1)); return out; }
    const quote = obj.verbatim_snippet || obj.verbatim_quote;
    if (typeof quote === 'string') {
      const doc = obj.document_title || obj.source_document || obj.document_id || 'Source';
      const where = [obj.page_number ? 'p.' + obj.page_number : '', obj.section_code || obj.section_or_article || ''].filter(Boolean).join(' · ');
      const key = doc + '|' + quote;
      if (!seen.has(key)) { seen.add(key); out.push({ doc, where, quote }); }
    }
    Object.values(obj).forEach((v) => collectSources(v, out, seen, depth + 1));
    return out;
  }
  function citeIndex(quoteStartsWith) {
    const i = S.sources.findIndex((s) => s.quote.toLowerCase().includes(quoteStartsWith.toLowerCase()));
    return i >= 0 ? i + 1 : 0;
  }
  const cite = (n) => (n ? `<button type="button" class="cite" data-cite="${n}">${n}</button>` : '');

  function renderEvidence() {
    const s = S.job && S.job.steps.find((x) => x.step_id === S.sel);
    const main = $('#evidence-main');
    if (!s) { main.innerHTML = '<div class="empty">Select a step in the plan.</div>'; $('#sources').innerHTML = ''; $('#evidence-step').textContent = ''; return; }
    $('#evidence-step').textContent = `Step ${s.step_id} · ${s.title}`;
    const o = s.output || {};
    S.sources = collectSources(s.kind === 'approval_gate' && S.approval ? S.approval.sources || S.approval.verifiable_citations || [] : o);
    const head = `<div class="ev-kicker">${esc((s.assigned_specialist || s.tool_name || '').replace(/_/g, ' '))}${typeof s.confidence_score === 'number' ? ' · confidence ' + s.confidence_score.toFixed(2) : ''} · tier ${esc(s.tier)}</div>`;
    let body = '';
    if (s.kind === 'approval_gate' || s.status === 'WAITING_APPROVAL') body = viewApproval(s);
    else if (s.status !== 'COMPLETED') body = `<h3 class="ev-title">${esc(s.title)}</h3><p class="muted">${esc(s.description || '')}</p><div class="empty">${s.status === 'FAILED' ? 'This step failed. See the Audit log for the error.' : 'This step has not run yet.'}</div>`;
    else body = (VIEWS[s.tool_name] || viewGeneric)(s, o);
    main.innerHTML = head + body;
    renderSources();
    main.querySelectorAll('[data-cite]').forEach((b) => b.addEventListener('click', () => { S.srcOn = +b.dataset.cite; renderSources(); }));
    const form = main.querySelector('#approve-form');
    if (form) bindApproval(form);
  }
  function renderSources() {
    const ol = $('#sources');
    if (!S.sources.length) { ol.innerHTML = '<li class="muted small" style="display:block;cursor:default">This step did not quote any document.</li>'; return; }
    ol.innerHTML = S.sources.map((x, i) => `<li class="${S.srcOn === i + 1 ? 'on' : ''}" data-i="${i + 1}"><span class="n">${i + 1}</span><span><div class="doc">${esc(x.doc)}${x.where ? ' · ' + esc(x.where) : ''}</div><div class="q">“${esc(x.quote)}”</div></span></li>`).join('');
    ol.querySelectorAll('li[data-i]').forEach((li) => li.addEventListener('click', () => { S.srcOn = +li.dataset.i; renderSources(); document.querySelectorAll('.cite').forEach((c) => c.classList.toggle('on', +c.dataset.cite === S.srcOn)); }));
    document.querySelectorAll('.cite').forEach((c) => c.classList.toggle('on', +c.dataset.cite === S.srcOn));
    const on = ol.querySelector('li.on'); if (on) on.scrollIntoView({ block: 'nearest' });
  }

  const VIEWS = {
    select_vendor(s, o) {
      const dq = o.disqualified_candidates || [];
      const win = (S.job.steps.find((x) => x.tool_name === 'level_bids') || {}).output || {};
      const wb = (win.normalized_bids || []).find((b) => b.vendor_name === o.winning_vendor) || {};
      const c1 = wb.raw_quote_citation ? citeIndex(wb.raw_quote_citation.verbatim_snippet) : 0;
      return `<p class="ev-lead">Award to <strong>${esc(o.winning_vendor || '—')}</strong> for <strong>${money(o.total_approved_amount_usd)}</strong>${cite(c1)}${typeof o.projected_float_days === 'number' ? `, keeping <strong>${o.projected_float_days} days</strong> of schedule float` : ''}.${dq.length ? ` ${dq.map((d) => `${esc(d.vendor_name)} was ruled out: ${esc(shorten(d.specific_violation || d.disqualification_reason, 140))}`).join(' ')}` : ''}</p>
        <div class="figs">
          ${fig('Award', money(o.total_approved_amount_usd))}${fig('Lead time', o.confirmed_lead_time_weeks ? o.confirmed_lead_time_weeks + ' wk' : '—')}
          ${fig('Float', typeof o.projected_float_days === 'number' ? (o.projected_float_days > 0 ? '+' : '') + o.projected_float_days + ' d' : '—', o.projected_float_days < 0 ? 'bad' : '')}
          ${fig('Confidence', typeof o.decision_confidence === 'number' ? o.decision_confidence.toFixed(2) : '—')}${fig('Approval', o.requires_tier_3_human_gate ? 'Required' : 'Not needed', o.requires_tier_3_human_gate ? 'warn' : '')}
        </div>
        ${o.arbitration_rationale ? `<p class="muted small" style="margin-top:18px;max-width:760px">${esc(shorten(typeof o.arbitration_rationale === 'string' ? o.arbitration_rationale : JSON.stringify(o.arbitration_rationale), 420))}</p>` : ''}`;
    },
    level_bids(s, o) {
      const bids = o.normalized_bids || [];
      const best = o.best_value_vendor;
      return `<h3 class="ev-title">Bids leveled to the same scope</h3>
        <p class="muted small" style="margin:4px 0 0">Budget ${money(o.allocated_budget_usd)} · ${bids.length} bids · best value: <strong style="color:var(--ink)">${esc(best && best.vendor_name ? best.vendor_name : best || '—')}</strong></p>
        <table class="tbl"><thead><tr><th>Vendor</th><th>Base price</th><th>Adjustments</th><th>Leveled total</th><th>Lead</th><th>Warranty</th><th>Budget</th></tr></thead><tbody>
        ${bids.map((b) => {
          const n = b.raw_quote_citation ? citeIndex(b.raw_quote_citation.verbatim_snippet) : 0;
          const adj = (b.scope_adjustments || []).map((a) => `${esc(a.description || a.title || a.parameter_key || 'adder')} ${money(a.amount_usd || a.add_price_usd)}`).join('<br>') || '—';
          const isWin = best && (best.vendor_name || best) === b.vendor_name;
          return `<tr class="${isWin ? 'win' : ''}"><td>${esc(b.vendor_name)}</td><td class="num">${money(b.base_equipment_price_usd)}${cite(n)}</td><td class="small">${adj}</td><td class="num">${money(b.adjusted_total_usd)}</td><td class="num">${esc(b.stated_lead_time_weeks)} wk</td><td class="num">${esc(b.warranty_duration_months)} mo</td><td>${b.is_within_budget ? '<span class="tag ok">Within</span>' : '<span class="tag bad">Over</span>'}</td></tr>`;
        }).join('')}</tbody></table>`;
    },
    spec_audit(s, o) {
      const audits = Object.values(o.audits || {});
      const fails = [];
      audits.forEach((a) => (a.parameter_evaluations || []).forEach((p) => { if (p.is_compliant === false) fails.push({ v: a.vendor_name, p }); }));
      return `<h3 class="ev-title">Every bid checked against the specification</h3>
        <table class="tbl"><thead><tr><th>Vendor</th><th>Result</th><th>Critical failures</th><th>Unverified</th></tr></thead><tbody>
        ${audits.map((a) => `<tr><td>${esc(a.vendor_name)}</td><td>${a.overall_compliant ? '<span class="tag ok">Complies</span>' : '<span class="tag bad">Fails</span>'}</td><td class="num">${esc(a.critical_failure_count)}</td><td class="num">${esc(a.unverified_parameter_count)}</td></tr>`).join('')}
        </tbody></table>
        ${fails.length ? `<ul class="fail-list">${fails.map(({ v, p }) => `<li><strong>${esc(v)}</strong> · ${esc(p.parameter_name)}: offers <strong>${esc(p.vendor_offered)}</strong>, spec requires “${esc(shorten(p.spec_requirement, 120))}”${cite(p.spec_citation ? citeIndex(p.spec_citation.verbatim_snippet) : 0)}</li>`).join('')}</ul>` : ''}`;
    },
    forecast_schedule(s, o) {
      const ev = o.vendor_evaluations || [];
      return `<h3 class="ev-title">Lead time against the critical path</h3>
        <p class="muted small" style="margin:4px 0 0">${esc(o.activity_name || '')} · order by ${fmtDate(o.planned_order_date)} · needed on site ${fmtDate(o.required_on_site_date)}</p>
        <table class="tbl"><thead><tr><th>Vendor</th><th>Lead (likely)</th><th>Delivery</th><th>Float</th><th>Worst case</th><th>Risk</th></tr></thead><tbody>
        ${ev.map((v) => { const f = v.total_float_remaining_days, pf = v.pessimistic_float_remaining_days; const risk = v.schedule_feasibility || ''; return `<tr><td>${esc(v.vendor_name)}</td><td class="num">${esc((v.lead_time_distribution || {}).most_likely_mode_weeks)} wk</td><td class="num">${fmtDate(v.projected_delivery_date_mode)}</td><td class="num" style="color:${f < 0 ? 'var(--bad)' : 'inherit'}">${f > 0 ? '+' : ''}${esc(f)} d</td><td class="num" style="color:${pf < 0 ? 'var(--bad)' : 'inherit'}">${pf > 0 ? '+' : ''}${esc(pf)} d</td><td><span class="tag ${/CRIT|RISK|INFEAS/.test(risk) ? 'warn' : 'ok'}">${esc(human(risk.toLowerCase()))}</span></td></tr>`; }).join('')}
        </tbody></table>`;
    },
    draft_po(s, o) {
      return `<h3 class="ev-title">Purchase order drafted (not sent)</h3>
        <dl class="kv"><dt>PO number</dt><dd class="mono">${esc(o.po_number)}</dd><dt>Vendor</dt><dd>${esc(o.vendor)}</dd><dt>Amount</dt><dd class="mono">${money(o.total_amount_usd)}</dd>
        <dt>Freight</dt><dd>${esc(o.freight_terms)}</dd><dt>Warranty</dt><dd>${esc(o.warranty)}</dd><dt>Delivery target</dt><dd>${fmtDate(o.delivery_target_date)}</dd>
        <dt>Lines</dt><dd>${(o.line_items || []).map((l) => esc(l.description || JSON.stringify(l))).join('<br>')}</dd></dl>`;
    },
  };
  function fig(k, v, cls = '') { return `<div class="fig"><div class="k">${esc(k)}</div><div class="v ${cls}">${esc(v)}</div></div>`; }
  function shorten(t, n) { t = String(t || '').replace(/([^:;.]{3,80}): \1:/g, '$1:'); return t.length > n ? t.slice(0, n - 1) + '…' : t; }

  function viewGeneric(s, o) {
    const rows = Object.entries(o).filter(([, v]) => v !== null && typeof v !== 'object').slice(0, 14);
    const lists = Object.entries(o).filter(([, v]) => Array.isArray(v) && v.length && typeof v[0] === 'object').slice(0, 2);
    return `<h3 class="ev-title">${esc(s.title)}</h3><p class="muted" style="margin:4px 0 0">${esc(s.description || '')}</p>
      ${rows.length ? `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(human(k))}</dt><dd>${typeof v === 'number' && /usd/i.test(k) ? money(v) : esc(v)}</dd>`).join('')}</dl>` : ''}
      ${lists.map(([k, arr]) => { const cols = Object.keys(arr[0]).filter((c) => typeof arr[0][c] !== 'object').slice(0, 6); return `<h4 style="margin:22px 0 0;font-size:13px">${esc(human(k))}</h4><table class="tbl"><thead><tr>${cols.map((c) => `<th>${esc(human(c))}</th>`).join('')}</tr></thead><tbody>${arr.slice(0, 12).map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join('')}</tr>`).join('')}</tbody></table>`; }).join('')}`;
  }

  function viewApproval(s) {
    const a = S.approval;
    if (!a) return `<h3 class="ev-title">${esc(s.title)}</h3><div class="empty">${s.status === 'COMPLETED' ? 'Approved. The decision is in the Audit log.' : 'No approval is waiting right now.'}</div>`;
    const w = a.what_will_happen || {}, amt = a.amount || {}, sched = a.schedule_effect || {};
    const alts = a.alternatives_rejected || [];
    return `<div class="ev-kicker" style="color:var(--warn);font-weight:600;margin-top:6px">Needs a named person · nothing is sent until you approve</div>
      <p class="ev-lead">${esc(w.summary || a.summary || 'Approve this action')}</p>
      <div class="figs">
        ${fig('Amount', money(amt.total_amount_usd))}
        ${typeof amt.budget_variance_usd === 'number' ? fig('Vs budget', (amt.budget_variance_usd <= 0 ? '−' : '+') + money(Math.abs(amt.budget_variance_usd)), amt.budget_variance_usd <= 0 ? 'ok' : 'bad') : ''}
        ${typeof a.schedule_float_impact_days === 'number' ? fig('Float', (a.schedule_float_impact_days > 0 ? '+' : '') + a.schedule_float_impact_days + ' d') : ''}
        ${a.to_whom ? fig('To', typeof a.to_whom === 'string' ? a.to_whom : (a.to_whom.name || a.to_whom.vendor || ''), 'text') : ''}
      </div>
      ${(sched.statement || sched.summary || typeof sched === 'string') ? `<p class="muted small" style="margin-top:16px;max-width:760px">${esc(typeof sched === 'string' ? sched : (sched.statement || sched.summary))}${sched.latest_order_date ? ' Order by ' + esc(fmtDate(sched.latest_order_date)) + '.' : ''}</p>` : ''}
      ${alts.length ? `<ul class="fail-list">${alts.map((x) => `<li><strong>${esc(x.vendor || x.vendor_name || x.option || x.name || '')}</strong> · ${esc(shorten(x.rejection_reason || x.reason || x.why || x.disqualification_reason || '', 200))}</li>`).join('')}</ul>` : ''}
      ${a.human_code ? `<div class="mcp-code-pill"><span><strong>MCP approval code</strong> <span class="muted small">(share only if authorizing an external MCP agent)</span></span><code id="approval-human-code" class="mcp-code-val">${esc(a.human_code)}</code></div>` : ''}
      <form id="approve-form" class="approve">
        <label class="sr" for="approver">Your name</label><input id="approver" placeholder="Your name (logged)" required>
        <label class="sr" for="approve-notes">Note</label><input id="approve-notes" placeholder="Note (required to reject)">
        <button class="btn primary" type="submit" data-d="APPROVE">Approve</button>
        <button class="btn danger" type="submit" data-d="REJECT">Reject</button>
        <span class="mono muted small">payload ${esc(String(a.payload_hash || '').slice(0, 12))}…</span>
      </form>`;
  }
  function bindApproval(form) {
    let decision = 'APPROVE';
    form.querySelectorAll('button[data-d]').forEach((b) => b.addEventListener('click', () => (decision = b.dataset.d)));
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const who = $('#approver').value.trim(), notes = $('#approve-notes').value.trim();
      if (!who) return toast('Type your name: it is logged with the decision.');
      if (decision === 'REJECT' && !notes) return toast('Add a note saying why you reject.');
      form.querySelectorAll('button').forEach((b) => (b.disabled = true));
      try {
        await api(`/api/v1/jobs/${S.job.job_id}/approvals/${S.approval.approval_id}/decision`, { method: 'POST', body: JSON.stringify({ decision, decided_by: who, notes }) });
        toast(decision === 'APPROVE' ? 'Approved. Amber is finishing the job.' : 'Rejected. The action was not taken.');
        S.sel = null;
        startPolling(); setTimeout(stopPolling, 8000);
        await loadJob(S.job.job_id);
      } catch (e) { toast(e.message); form.querySelectorAll('button').forEach((b) => (b.disabled = false)); }
    });
  }

  /* ---------- reasoning pop-up ---------- */
  $('#open-reasoning').addEventListener('click', async () => {
    if (!S.job) return;
    $('#reasoning').hidden = false;
    $('#reasoning-list').innerHTML = '<div class="empty">Loading…</div>';
    try {
      const j = await api(`/api/v1/jobs/${S.job.job_id}/journal?include_thoughts=true`);
      const rows = (j.entries || []).filter((e) => e.event === 'THOUGHT');
      $('#reasoning-list').innerHTML = rows.length ? rows.map((e) => {
        const d = e.data || {}; const flag = ['REASONING', 'APPROVAL_REQUIRED', 'HUMAN_DECISION'].includes(d.thought_type);
        return `<div class="row ${flag ? 'flag' : 'plain'}"><span class="mono small">${esc(e.step_id || '—')}<br><span class="muted" style="font-size:11px">${esc((d.component || e.actor_id || '').replace(/_/g, ' '))}</span></span><span>${esc(d.message || e.summary)}</span></div>`;
      }).join('') : '<div class="empty">No reasoning recorded yet.</div>';
    } catch (e) { $('#reasoning-list').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  });
  document.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', () => ($('#reasoning').hidden = true)));

  /* ---------- Connect MCP modal ---------- */
  function populateMcpModal() {
    const origin = (location.origin && location.origin !== 'null') ? location.origin : 'http://localhost:8000';
    const httpUrl = origin + '/mcp/http';
    const sseUrl = origin + '/mcp/sse';
    $('#mcp-http-url').textContent = httpUrl;
    $('#mcp-sse-url').textContent = sseUrl;
    $('#mcp-snippet-http').textContent = JSON.stringify({ mcpServers: { 'amber-computer': { url: httpUrl } } }, null, 2);
    $('#mcp-snippet-sse').textContent = JSON.stringify({ mcpServers: { 'amber-computer': { command: 'npx', args: ['-y', 'mcp-remote', sseUrl] } } }, null, 2);
  }
  function switchMcpTab(which) {
    const isSse = which === 'sse';
    $('#mcp-tab-http').classList.toggle('on', !isSse);
    $('#mcp-tab-http').setAttribute('aria-selected', String(!isSse));
    $('#mcp-tab-sse').classList.toggle('on', isSse);
    $('#mcp-tab-sse').setAttribute('aria-selected', String(isSse));
    $('#mcp-snippet-http').hidden = isSse;
    $('#mcp-snippet-sse').hidden = !isSse;
  }
  async function copyMcp(text, label) {
    try { await navigator.clipboard.writeText(text); toast(`Copied ${label}.`); }
    catch (_) { toast(`Copy manually from the ${label} box.`); }
  }
  async function verifyLiveMcp() {
    const status = $('#mcp-status');
    status.textContent = 'Testing handshake…';
    try {
      const headers = { 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
      const initRes = await fetch('/mcp/http', {
        method: 'POST', headers,
        body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'amber-ui', version: '1.0.0' } } }),
      });
      if (!initRes.ok) throw new Error('HTTP ' + initRes.status);
      const sid = initRes.headers.get('mcp-session-id');
      const sHeaders = sid ? { ...headers, 'mcp-session-id': sid, 'mcp-protocol-version': '2025-03-26' } : headers;
      await fetch('/mcp/http', { method: 'POST', headers: sHeaders, body: JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) });
      const listRes = await fetch('/mcp/http', { method: 'POST', headers: sHeaders, body: JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} }) });
      const raw = await listRes.text();
      const line = raw.split(/\r?\n/).find((l) => l.startsWith('data: '));
      const parsed = JSON.parse(line ? line.slice(6) : raw);
      const tools = (parsed.result && parsed.result.tools) ? parsed.result.tools : [];
      status.textContent = `Verified live: ${tools.length} tools ready (${tools.slice(0, 3).map((t) => t.name).join(', ')})`;
    } catch (e) { status.textContent = 'Check failed: ' + e.message; }
  }
  $('#open-mcp').addEventListener('click', () => { populateMcpModal(); $('#mcp-modal').hidden = false; });
  document.querySelectorAll('[data-close-mcp]').forEach((b) => b.addEventListener('click', () => ($('#mcp-modal').hidden = true)));
  $('#mcp-tab-http').addEventListener('click', () => switchMcpTab('http'));
  $('#mcp-tab-sse').addEventListener('click', () => switchMcpTab('sse'));
  $('#copy-mcp-http').addEventListener('click', () => copyMcp($('#mcp-http-url').textContent, 'Streamable HTTP URL'));
  $('#copy-mcp-sse').addEventListener('click', () => copyMcp($('#mcp-sse-url').textContent, 'SSE URL'));
  $('#copy-mcp-snippet').addEventListener('click', () => {
    const isSse = $('#mcp-tab-sse').classList.contains('on');
    copyMcp($(isSse ? '#mcp-snippet-sse' : '#mcp-snippet-http').textContent, isSse ? 'Claude Desktop config' : 'Remote MCP config');
  });
  $('#test-mcp').addEventListener('click', verifyLiveMcp);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { $('#reasoning').hidden = true; $('#mcp-modal').hidden = true; } });

  /* ---------- documents ---------- */
  const DOC_LABEL = { spec: 'Specification', bid_set: 'Bids', submittal_log: 'Submittal register', schedule: 'CPM schedule', mailbox: 'Mailbox' };
  async function loadDocuments() {
    try {
      S.docs = await api(`/api/v1/projects/${encodeURIComponent(S.project)}/documents`);
      const order = ['submittal_log', 'spec', 'bid_set', 'schedule', 'mailbox'];
      S.docs.sort((a, b) => order.indexOf(a.type) - order.indexOf(b.type));
      if (!S.docTab || !S.docs.some((d) => d.doc_id === S.docTab)) S.docTab = S.docs[0] && S.docs[0].doc_id;
      $('#doc-tabs').innerHTML = S.docs.map((d) => `<button type="button" role="tab" data-id="${esc(d.doc_id)}" class="${d.doc_id === S.docTab ? 'on' : ''}">${esc(DOC_LABEL[d.type] || d.title)}</button>`).join('');
      $('#doc-tabs').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { S.docTab = b.dataset.id; S.mailIdx = 0; loadDocuments(); }));
      const doc = S.docs.find((d) => d.doc_id === S.docTab);
      if (!doc) { $('#doc-body').innerHTML = '<div class="empty">No documents in this project.</div>'; return; }
      const c = await api(`/api/v1/projects/${encodeURIComponent(S.project)}/documents/${encodeURIComponent(doc.doc_id)}/content`);
      $('#doc-body').innerHTML = (DOCS[doc.type] || docGeneric)(c, doc);
      bindDocs(doc.type, c);
    } catch (e) { $('#doc-body').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }
  const stTag = (st) => { const s = String(st || '').replace(/_/g, ' '); const cls = /late|reject|revise/i.test(s) ? 'bad' : /approved/i.test(s) ? 'ok' : /review/i.test(s) ? 'warn' : ''; return `<span class="tag ${cls}">${esc(s)}</span>`; };
  const DOCS = {
    submittal_log(c) {
      const rows = c.submittals || [];
      const counts = rows.reduce((m, r) => ((m[r.review_status] = (m[r.review_status] || 0) + 1), m), {});
      return `<div class="countbar"><div><span class="k">All</span><span class="v">${rows.length}</span></div>${Object.entries(counts).map(([k, v]) => `<div><span class="k">${esc(String(k).replace(/_/g, ' '))}</span><span class="v">${v}</span></div>`).join('')}</div>
        <div class="table-card"><table class="tbl" style="margin-top:0"><thead><tr><th>ID</th><th>Item</th><th>Vendor</th><th>Due</th><th>Float</th><th>Critical</th><th>Status</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td class="num">${esc(r.submittal_id)}</td><td>${esc(r.description)}</td><td class="muted">${esc(r.responsible_vendor)}</td><td class="num">${esc(r.scheduled_submission_date)}</td><td class="num" style="color:${r.total_float_days <= 8 ? 'var(--bad)' : 'inherit'}">${esc(r.total_float_days)} d</td><td>${r.critical_path_impact ? '<strong>Yes</strong>' : '<span class="muted">—</span>'}</td><td>${stTag(r.review_status)}</td></tr>`).join('')}
        </tbody></table></div>`;
    },
    spec(c) {
      return `<h2 style="margin:0;font-family:var(--serif);font-weight:600;font-size:22px">${esc(c.csi_code)} · ${esc(c.title)} <span class="muted small" style="font-family:var(--sans);font-weight:400">Rev ${esc(c.revision)} · ${esc(c.release_date)}</span></h2>
        ${(c.sections || []).map((p) => `<div class="spec-part"><h3>${esc(p.part_number)} · ${esc(p.part_title)}</h3>${(p.articles || []).map((a) => `<div class="spec-art"><h4>${esc(a.article_code)} ${esc(a.article_title)} <span class="muted" style="font-weight:400">· p.${esc(a.page_number)}</span></h4>${(a.paragraphs || []).map((g) => `<p>${esc(g.text || g.content || (typeof g === 'string' ? g : ''))}</p>`).join('')}</div>`).join('')}</div>`).join('')}`;
    },
    bid_set(c) {
      return `<div class="cards">${(c.bids || []).map((b) => `<div class="card"><div class="muted small">${esc(b.doc_title || b.bid_id)}</div><h3>${esc(b.vendor_name)}</h3><div class="muted small">${esc(b.contact_person || '')}</div>
        <div class="price">${money((b.base_equipment_price_usd || {}).value)}</div>
        <div class="row"><span class="muted">Lead time</span><span>${esc((b.lead_time_weeks || {}).most_likely)} wk (${esc((b.lead_time_weeks || {}).optimistic)}–${esc((b.lead_time_weeks || {}).pessimistic)})</span></div>
        <div class="row"><span class="muted">Freight</span><span>${esc((b.freight_terms || {}).value)}</span></div>
        <div class="row"><span class="muted">Warranty</span><span>${esc((b.warranty_months || {}).value)} months</span></div>
        ${Object.entries(b.parameters || {}).filter(([, p]) => p && p.value !== undefined && typeof p.value !== 'boolean').slice(0, 3).map(([k, p]) => `<div class="row"><span class="muted">${esc(human(k))}</span><span>${esc(p.value)}${p.unit ? ' ' + esc(p.unit) : ''}</span></div>`).join('')}
        <div class="row"><span class="muted">Exclusions / options</span><span style="text-align:right">${(b.exclusions_and_options || []).map((x) => `${esc(x.title)} +${money(x.add_price_usd)}`).join('<br>') || 'None'}</span></div></div>`).join('')}</div>`;
    },
    schedule(c) {
      const acts = c.activities || [];
      const start = Date.parse(c.project_start_date || (acts[0] || {}).early_start);
      const end = Math.max(...acts.map((a) => Date.parse(a.early_finish || a.early_start))) || start + 1;
      const span = Math.max(1, end - start);
      return `<p class="muted small" style="margin:0 0 12px">${esc(c.schedule_title)} · data date ${esc(c.data_date)} · target finish ${esc(c.target_finish_date)}</p>
        <div class="table-card"><table class="tbl" style="margin-top:0"><thead><tr><th>ID</th><th>Activity</th><th>Start</th><th>Days</th><th>Float</th><th style="width:40%">Timeline <span class="muted">· yellow = critical path</span></th></tr></thead><tbody>
        ${acts.map((a) => { const l = ((Date.parse(a.early_start) - start) / span) * 100; const w = Math.max(0.8, ((a.duration_days || 0) * 864e5 / span) * 100); return `<tr><td class="num">${esc(a.activity_id)}</td><td>${esc(a.activity_name)}</td><td class="num">${esc(a.early_start)}</td><td class="num">${esc(a.duration_days)}</td><td class="num">${esc(a.total_float)}</td><td><div class="gantt-bar"><span class="${a.is_critical ? 'crit' : ''}" style="left:${l.toFixed(2)}%;width:${w.toFixed(2)}%"></span></div></td></tr>`; }).join('')}
        </tbody></table></div>`;
    },
    mailbox(c) {
      const m = c.initial_inbox || [];
      const cur = m[S.mailIdx] || {};
      return `<div class="mail"><div class="mail-list">${m.map((x, i) => `<button type="button" data-i="${i}" class="${i === S.mailIdx ? 'on' : ''}"><div style="display:flex;justify-content:space-between;gap:8px"><strong style="font-weight:600">${esc(x.sender_name)}</strong><span class="mono muted small">${esc(String(x.timestamp || '').slice(0, 10))}</span></div><div class="small" style="margin-top:3px">${esc(x.subject)}</div></button>`).join('')}
        <div class="muted small" style="padding:14px 18px">${(c.simulated_future_events || []).length} more messages arrive as the project clock advances.</div></div>
        <article class="mail-read"><div class="muted small">${esc(cur.message_id)} · ${esc(String(cur.timestamp || '').slice(0, 10))}</div><h2>${esc(cur.subject)}</h2><div class="muted small">From <strong style="color:var(--ink)">${esc(cur.sender_name)}</strong> · ${esc(cur.sender_email)}</div><div class="body">${esc(cur.body)}</div></article></div>`;
    },
  };
  function docGeneric(c, doc) { return `<h2 style="margin:0">${esc(doc.title)}</h2><pre class="mono small" style="white-space:pre-wrap;background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:16px">${esc(JSON.stringify(c, null, 2).slice(0, 20000))}</pre>`; }
  function bindDocs(type) {
    if (type === 'mailbox') $('#doc-body').querySelectorAll('.mail-list button[data-i]').forEach((b) => b.addEventListener('click', () => { S.mailIdx = +b.dataset.i; loadDocuments(); }));
  }

  /* ---------- audit ---------- */
  const GROUP = (ev) => (/APPROV|REJECT|HUMAN/.test(ev) ? 'approvals' : /ACTION|PO_|EMAIL|SEND|COMMIT/.test(ev) ? 'actions' : /STEP|SPECIALIST|TOOL/.test(ev) ? 'steps' : /ERROR|FAIL|ESCAL|RETRY/.test(ev) ? 'problems' : 'job');
  async function loadAudit() {
    try {
      const list = await api('/api/v1/jobs?limit=50');
      const jobs = (list.items || []).filter((j) => (j.project_id ? j.project_id === S.project : String(j.job_id).includes(S.project)));
      const sel = $('#audit-job');
      const cur = sel.value && jobs.some((j) => j.job_id === sel.value) ? sel.value : (S.job && jobs.some((j) => j.job_id === S.job.job_id) ? S.job.job_id : (jobs[0] || {}).job_id);
      sel.innerHTML = jobs.map((j) => `<option value="${esc(j.job_id)}" ${j.job_id === cur ? 'selected' : ''}>${esc(shorten(j.prompt, 60))}</option>`).join('');
      sel.onchange = loadAudit;
      const hasJobs = !!cur;
      ['#audit-job', '#export-md', '#export-json', '#audit-stats', '#audit-filters'].forEach((q) => ($(q).hidden = !hasJobs));
      if (!hasJobs) { $('#audit-table').innerHTML = '<div class="empty">No jobs yet for this project. Go to <a href="#workspace">Workspace</a>, pick an example and press Run. Every step, decision and approval of that job will be listed here.</div>'; return; }
      $('#export-md').href = `/api/v1/jobs/${cur}/journal/export?format=md`;
      $('#export-json').href = `/api/v1/jobs/${cur}/journal/export?format=json`;
      const j = await api(`/api/v1/jobs/${cur}/journal`);
      let usage = null; try { usage = await api(`/api/v1/jobs/${cur}/usage`); } catch (_) { /* optional */ }
      const t = j.totals || {};
      const billed = usage && (usage.cost_usd_billed ?? usage.billed_cost_usd ?? usage.total_cost_usd);
      $('#audit-stats').innerHTML = [['Entries', t.entries], ['Specialist calls', t.specialist_calls], ['Failed calls', t.failed_calls], ['Model calls', t.llm_calls], ['Billed', typeof billed === 'number' ? '$' + billed.toFixed(2) : '—']].map(([k, v]) => `<div><div class="k">${k}</div><div class="v">${esc(v ?? '—')}</div></div>`).join('');
      const groups = ['all', 'job', 'steps', 'actions', 'approvals', 'problems'];
      $('#audit-filters').innerHTML = groups.map((g) => `<button type="button" class="chip ${S.auditFilter === g ? 'on' : ''}" data-g="${g}">${g[0].toUpperCase() + g.slice(1)}</button>`).join('');
      $('#audit-filters').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { S.auditFilter = b.dataset.g; loadAudit(); }));
      const rows = (j.entries || []).filter((e) => S.auditFilter === 'all' || GROUP(e.event) === S.auditFilter);
      $('#audit-table').innerHTML = `<table class="tbl" style="margin-top:0"><thead><tr><th>#</th><th>Time (UTC)</th><th>Event</th><th>Tier</th><th>Actor</th><th>Step</th><th>Detail</th></tr></thead><tbody>
        ${rows.map((e) => { const g = GROUP(e.event); const cls = g === 'approvals' ? 'warn' : g === 'problems' ? 'bad' : g === 'actions' ? 'ok' : ''; return `<tr><td class="num muted">${esc(e.seq ?? '')}</td><td class="num">${esc(String(e.timestamp || '').slice(11, 19))}</td><td><span class="tag ${cls}">${esc(String(e.event).replace(/_/g, ' '))}</span></td><td class="num">T${esc(e.tier)}</td><td class="small muted">${esc(e.actor_type)} · ${esc(e.actor_id)}</td><td class="num">${esc(e.step_id || '')}</td><td class="small">${esc(shorten(e.summary && e.summary !== e.event ? e.summary : safeDetail(e.data), 160))}</td></tr>`; }).join('')}
        </tbody></table>`;
    } catch (e) { $('#audit-table').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }
  function safeDetail(d) { try { return auditDetail(d); } catch (_) { return ''; } }
  function auditDetail(d) {
    if (!d) return '';
    if (d.prompt) return d.prompt;
    if (Array.isArray(d.steps)) return 'Plan: ' + d.steps.join(' → ');
    if (typeof d.steps === 'number') return `${d.steps} step(s) run`;
    return Object.entries(d).filter(([, v]) => typeof v !== 'object').slice(0, 4).map(([k, v]) => `${human(k)}: ${v}`).join(' · ');
  }

  let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => S.job && S.job.steps.length && renderPlan(), 150); });
  boot();
})();
