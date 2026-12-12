import { $, escapeHtml, icon } from './dom';
import { openDialog, textField } from './dialogs';
import './style.css';
import './task-console.css';
import { EvidenceView } from './evidence';
import { SwarmScene } from './scene';
import { openArtifactDialog } from './artifact-dialog';
import { MutationJournal, UnknownOutcomeError } from './mutations';
import { shell } from './shell';
import { History } from './history';
import { Summaries, citations } from './summaries';
import { activity, agentMission, belongs, collaboration, describe, journal, members, needsHelp, progress, row, running, short, workingNotes } from './mission';
import './mission.css';
import { displayModel } from './agent-appearance';
import { publishedNote } from './shared-shelves';
import type { MutationRecord, Resolution } from './mutations';
import type { Agent, AgentContext, AgentStatus, ExpenseSnapshot, SharedEntry, SwarmEvent, SwarmState } from './types';

const statusColor: Record<AgentStatus, string> = {
  idle: 'var(--color-faint)', thinking: 'var(--color-accent)', reading: 'var(--color-cyan)', writing: 'var(--color-green)',
  running: 'var(--color-amber)', editing_context: 'var(--color-magenta)', sharing: 'var(--color-cyan)', paused: 'var(--color-amber)',
  completed: 'var(--color-green)', cancelled: 'var(--color-faint)', error: 'var(--color-red)', blocked: 'var(--color-red)',
};
const prettyState = (value: string): string => value.replaceAll('_', ' ');
const timeLabel = (value: string): string => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'time unavailable' : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
};
const money = (value: string | number | undefined): string => {
  if (value === undefined || value === null) return '—';
  const number = Number(value);
  return Number.isFinite(number) ? `$${number.toFixed(6)}` : 'Unknown';
};
const root = $('#app');
const mutations = new MutationJournal();

root.innerHTML = shell;
const taskDraft = $<HTMLTextAreaElement>('#first-task');
taskDraft.value = new URLSearchParams(location.search).get('task') ?? '';
let showLinkedTask = Boolean(taskDraft.value.trim());

let state: SwarmState | null = null;
let selectedId = localStorage.getItem('metacognitron.agent');
let missionId = localStorage.getItem('metacognitron.mission') ?? '';
let timeline: SwarmEvent[] = [];
let names = new Map<string,string>();
let boardRuns = new Set<string>();
const history = new History(api);
const summaries = new Summaries(render);
function mission() { return state?.missions?.find(m => m.id === missionId); }

let currentTab = 'agent';
let selectedNoteKey: string | undefined;
let inspectorPreference: boolean | undefined;
const contextCache = new Map<string, { runId: Agent["run_id"]; context: AgentContext }>();
const expenseRecordLimit = 12;
let expensesCache: ExpenseSnapshot | null = null;
let expenseRequest = 0;
let eventSource: EventSource | null = null;
let lastEventId = 0;
let scene: SwarmScene;
const canvas = $('#scene') as HTMLCanvasElement;
scene = new SwarmScene(canvas, selectAgent, (key) => {
  if (key) showWorkbenchView('shared', key);
  else $('.column-readout:not([hidden])')?.click();
}, syncRotationControl);
const evidence = new EvidenceView(scene, $('#evidence-orbit'), $('#evidence-focus'), $('.scene-panel'));
syncRotationControl(scene.isAutoRotating());

function syncRotationControl(enabled: boolean): void {
  const control = $('[data-scene="rotation"]') as HTMLButtonElement;
  control.setAttribute('aria-pressed', String(enabled));
  control.title = enabled ? 'Stop rotation' : 'Start rotation';
  control.innerHTML = icon(enabled ? 'pause' : 'play');
  control.disabled = scene.isUnavailable();
}

function showInspector(visible: boolean): void {
  inspectorPreference = visible;
  syncInspector();
}

function syncInspector(): void {
  const visible = inspectorPreference ?? Boolean(state?.agents.length);
  $('.workbench').dataset.inspector = visible ? 'open' : 'closed';
  $('[data-action="toggle-inspector"]').setAttribute('aria-pressed', String(visible));
}
function selectedAgent(): Agent | null {
  return state?.agents.find((agent) => agent.id === selectedId) ?? null;
}
let stateError = false;
function showError(message: string, fromState = false): void {
  stateError = fromState;
  $('#error-text').textContent = message;
  $('#error-banner').dataset.visible = 'true';
}
function clearError(): void {
  stateError = false;
  $('#error-text').textContent = '';
  $('#error-banner').dataset.visible = 'false';
}
function syncConnection(): void {
  const open = eventSource?.readyState === EventSource.OPEN;
  $('#connection-text').textContent = open ? 'Live' : state ? 'Reconnecting' : 'API offline';
  $('#connection').dataset.ready = String(open);
}
class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}
async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const mutating = (init.method ?? 'GET').toUpperCase() === 'POST';
  const record = mutating ? mutations.begin(path, String(init.body ?? '')) : null;
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init.headers ?? {}) },
    });
  } catch (error) {
    if (record) {
      mutations.finish(record.id);
      throw new UnknownOutcomeError('The connection ended before confirmation. Open Action outcomes to inspect the saved request.');
    }
    throw error;
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    if (record) {
      mutations.finish(record.id);
      throw new UnknownOutcomeError('The response could not be read. Open Action outcomes to inspect the saved request.');
    }
    throw new Error('The server sent an unreadable response.');
  }
  if (record) mutations.finish(record.id);
  if (record && response.status >= 500) {
    throw new UnknownOutcomeError(`The server returned ${response.status}. The action may be complete. Open Action outcomes to inspect it.`);
  }
  if (record) mutations.confirm(record.id);
  if (!response.ok) {
    const detail = body && typeof body === 'object' && 'detail' in body ? String(body.detail) : '';
    throw new ApiError(response.status, detail || `${response.status} ${response.statusText}`);
  }
  return body as T;
}
// A slow HTTP snapshot can arrive after a newer stream update.
function acceptSnapshot(next: SwarmState): boolean {
  const latest = next.events.reduce((last, event) => Math.max(last, event.id), 0);
  if (latest < lastEventId) return false;
  lastEventId = latest;
  const previous = state?.expenses;
  const expensesChanged = previous?.calls !== next.expenses.calls
    || previous?.unpriced_calls !== next.expenses.unpriced_calls
    || previous?.total_usd !== next.expenses.total_usd
    || state?.summary_expense_revision !== next.summary_expense_revision;
  state = next;
  if (currentTab === 'costs' && expensesChanged) void loadExpenses();
  return true;
}

async function loadState(): Promise<void> {
  try {
    const next = await api<SwarmState>('/api/state');
    if (!acceptSnapshot(next)) return;
    if (stateError) clearError();
    render();
  } catch (error) {
    showError(`Cannot load swarm: ${error instanceof Error ? error.message : String(error)}`, true);
    syncConnection();
    render();
  }
}
function connectEvents(): void {
  eventSource?.close();
  eventSource = new EventSource('/api/events');
  eventSource.addEventListener('open', () => {
    syncConnection();
    if (currentTab === 'costs') void loadExpenses();
  });
  eventSource.addEventListener('error', syncConnection);
  eventSource.addEventListener('state', (raw) => {
    try {
      if (!acceptSnapshot(JSON.parse((raw as MessageEvent<string>).data))) return;
      if (stateError) clearError();
      render();
    } catch { showError('The server sent an invalid state update.', true); }
  });
  eventSource.addEventListener('activity', (raw) => {
    try {
      const event = JSON.parse((raw as MessageEvent<string>).data) as SwarmEvent;
      if (event.id > lastEventId) {
        lastEventId = event.id;
        const note = publishedNote(event);
        const existing = note && state?.shared.find((entry) => entry.key === note.key);
        if (state && note && (!existing || existing.revision <= note.revision)) {
          if (existing?.revision !== note.revision) {
            state.shared = [...state.shared.filter((entry) => entry.key !== note.key), note]
              .sort((left, right) => left.key < right.key ? -1 : left.key > right.key ? 1 : 0);
            scene.updateSharedNotes(state.shared, boardRuns.size ? boardRuns : undefined);
          }
          if (!mission() || belongs(event, mission())) scene.notePublished(note, event.id);
        }
        if (!mission() || belongs(event,mission())) {
          scene.consumeEvent(event);
        }
        if (state && !state.events.some((item) => item.id === event.id)) state.events = [...state.events, event].slice(-150);
        render();
      }
    } catch { /* Preserve the last valid state while the stream reconnects. */ }
  });
}
function render(): void {
  if (!state) { renderInspector(); return; }
  syncConnection();
  const provider = $('#provider-state');
  provider.textContent = state.routing_policy === 'auto-code' ? 'Auto Code' : state.model;
  provider.dataset.ready = String(state.provider_ready);
  provider.title = state.provider_ready ? 'Provider ready' : 'Provider not configured';
  provider.setAttribute('aria-label', provider.title);
  $('#footer-workspace').textContent = state.workspace;
  const missions = state.missions ?? [];
  const noAgents = !state.agents.length;
  const idle = state.agents.some(a => !a.run_id);
  if (!mission() && !(missionId === '' && idle && selectedAgent()?.status === 'idle')) {
    missionId = missions[0]?.id ?? '';
  }
  const current = mission();
  const agents = missions.length ? members(state,missionId) : state.agents;
  if (!agents.some(a=>a.id===selectedId)) selectedId = agents.find(a=>a.run_id===missionId)?.id ?? agents[0]?.id ?? null;
  if (!noAgents) {
    localStorage.setItem('metacognitron.mission',missionId);
    if (selectedId) localStorage.setItem('metacognitron.agent',selectedId);
  }
  const webglUnavailable = scene.isUnavailable();
  $('.workbench').dataset.empty = String(noAgents);
  syncInspector();
  const firstProject = state.missions?.length === 0;
  $('#scene-start').hidden = !firstProject;
  if (firstProject) {
    const lead = selectedAgent();
    $('.scene-start-actions').hidden = !noAgents;
    const review = $<HTMLButtonElement>('#review-task');
    review.disabled = !state.provider_ready;
    review.dataset.agentId = lead?.id ?? '';
    $('#first-step').textContent = lead
      ? `${lead.name} will receive this task.`
      : 'Start with one lead agent. It can add specialists as needed.';
    $('#provider-help').hidden = state.provider_ready;
  }
  $('#scene-empty').dataset.visible = String(webglUnavailable && !noAgents);
  $('#scene-empty-title').textContent = webglUnavailable ? '3D view unavailable' : '';
  scene.updateAgents(agents);
  scene.setSelected(selectedId);
  boardRuns = new Set(agents.flatMap(a => a.run_id ? [a.run_id] : []));
  scene.updateSharedNotes(state.shared, boardRuns.size ? boardRuns : undefined);
  const events = state.events.filter(e => current ? belongs(e,current) : !missions.length);
  timeline = [...events].sort((a,b)=>b.id-a.id);
  names = new Map(state.agents.map(a=>[a.id,a.name]));
  const colors = new Map(state.agents.map(a=>[a.id,scene.agentColor(a)]));
  const labels = agents.map(a=>({id:a.id,name:a.name,activity:activity(a,timeline)}));
  scene.updateLabels(labels);
  if (webglUnavailable) replaceMarkup($('#fallback-agents'), labels.map(l=>
    `<button data-agent="${escapeHtml(l.id)}">${escapeHtml(l.name)} · ${escapeHtml(l.activity)}</button>`).join(''));
  evidence.update(selectedAgent(),events,agents,state.shared.length);
  $('#agent-count').textContent = String(state.agents.length);
  replaceMarkup($('#agent-list'),state.agents.map(a=>`<button class="agent-row" role="option"
    aria-selected="${a.id===selectedId}" aria-current="${a.id===selectedId}" data-agent="${escapeHtml(a.id)}">
    <i class="status-led" style="--status-color:${statusColor[a.status]}"></i><span class="agent-row-name">${escapeHtml(a.name)}
    <span class="agent-row-role">${escapeHtml(a.role)} · ${escapeHtml(prettyState(a.status))}</span></span></button>`).join(''));
  $('#mission').hidden = noAgents || firstProject;
  const title = current?.task || agents[0]?.task || 'Your team';
  $('#mission-title span').textContent = short(title,90);
  $('#mission-title').title = title;
  const others = missions.filter(m=>m.id !== missionId && (needsHelp(m.status) || m.status === 'active'));
  $('#alerts').textContent = others.some(m=>needsHelp(m.status)) ? 'Needs attention' : others.length ? `${others.length} more active` : '';
  replaceMarkup($('#mission-list'),missions.map(m=>`<button data-action="mission" data-mission="${escapeHtml(m.id)}"
    aria-current="${m.id===missionId}"><span>${escapeHtml(short(m.task,72))}</span><small>${escapeHtml(m.status)}</small></button>`).join('') +
    (idle ? '<button data-action="mission" data-mission="">Unassigned agents</button>' : '') +
    '<button data-action="history">Mission history ↗</button>');
  $<HTMLButtonElement>('[data-action=summaries]').disabled = !current || !$('#history').hidden;
  const byId = new Map(timeline.map(e=>[e.id,e]));
  const actions = timeline.map(e=>describe(e,names,byId));
  const rows = journal(actions);
  if ($('#history').hidden) summaries.select(current?.id ?? '',rows[0]?.event.id ?? 0);
  const report = summaries.state?.summary;
  let sentence = progress(agents);
  if (agents.some(running) && rows[0] && !agents.some(a=>needsHelp(a.status))) {
    const { name, label, event } = rows[0];
    const update = event.kind === 'context.edited' && event.payload.added
      ? 'kept “' + short(event.payload.added,65) + '”'
      : label.charAt(0).toLowerCase() + short(label.slice(1),68);
    sentence += ' · ' + name + ' ' + update;
  }
  replaceMarkup($('#progress'),report ? escapeHtml(report.text)+' '+citations(report) : escapeHtml(sentence));
  $('#journal').hidden = noAgents || !agents.some(a=>a.run_id);
  replaceMarkup($('#journal-rows'),rows.map(e=>row(e,colors)).join('') || '<p>No recorded milestones yet.</p>');
  history.update(names,colors,state.events);
  syncWorkbenchNavigation();
  renderInspector();

  if (showLinkedTask) {
    showLinkedTask = false;
    const available = state.agents.filter(a => ['idle', 'completed', 'cancelled', 'error'].includes(a.status));
    openTask(available.find(a => a.id === selectedId) ?? available.find(a => a.status === 'idle') ?? available[0]);
  }
}

const rendered = new WeakMap<HTMLElement,string>();
function replaceMarkup(target:HTMLElement, html:string) {
  if (rendered.get(target) === html) return;
  const focused = document.activeElement as HTMLElement;
  const key = target.contains(focused) && (focused.dataset.eventId || focused.dataset.agent || focused.dataset.mission);
  target.innerHTML = html;
  rendered.set(target,html);
  if (key) Array.from(target.querySelectorAll('button')).find(b=>
    (b.dataset.eventId || b.dataset.agent || b.dataset.mission) === key)?.focus({preventScroll:true});
}

function selectAgent(id: string): void {
  exitHistory();
  const agent = state?.agents.find(a=>a.id===id);
  if (!agent) return;
  missionId = agentMission(agent);
  selectedId = id;
  currentTab = 'agent';
  showInspector(true);
  render();
  if (window.matchMedia('(max-width: 1050px)').matches) $('#agent-inspector').scrollIntoView({block:'nearest'});
}

function showWorkbenchView(view: string, sharedKey?: string): void {
  exitHistory();
  evidence.setView('orbit');
  showInspector(true);
  currentTab = view === 'agents' ? 'agent' : view;
  selectedNoteKey = view === 'shared' ? sharedKey : undefined;
  renderInspector();
  if (view === 'costs') void loadExpenses();
  syncWorkbenchNavigation();
  const note = $('#inspector .shared-item[aria-current="true"]');
  if (view === 'shared') {
    $('#inspector').scrollTop = 0;
    if (window.matchMedia('(max-width: 1050px)').matches) $('#agent-inspector').scrollIntoView({ block: 'start' });
  }
  (note || $('#inspector button'))?.focus({ preventScroll: Boolean(note) });
}

function syncWorkbenchNavigation(): void {
  const active = currentTab === 'shared' || currentTab === 'costs' ? currentTab : 'agents';
  document.querySelectorAll<HTMLButtonElement>('button[data-view]').forEach((button) => {
    button.setAttribute('aria-current', button.dataset.view === active ? 'page' : 'false');
  });
}

let inspectorKey = '';
let inspectorMarkup = '';

function renderInspector(): void {
  const inspector = $('#inspector');
  if (currentTab !== 'shared') selectedNoteKey = undefined;
  scene.selectSharedNote(selectedNoteKey);
  const agent = selectedAgent();
  const key = currentTab === 'agent' ? `agent:${agent?.id ?? ''}:${agent?.run_id ?? ''}` : currentTab;
  let body = '';
  if (currentTab === 'shared') body = renderShared();
  else if (currentTab === 'costs') body = renderCosts();
  else if (agent) body = renderAgent(agent) + (!state?.provider_ready
    ? '<p class="provider-help">Set a provider key in <code>.env</code> and restart the workbench to run a task.</p>' : '');
  const markup = `<div id="inspector-panel">
    ${currentTab === 'agent' ? '' : `<div class="brief-head"><h2>${currentTab==='shared'?'Shared notes':'Expenses'}</h2>
      <button class="instrument" data-view="agents" aria-label="Back to agent">${icon('close')}</button></div>`}
    ${body}</div>`;
  const samePanel = inspectorKey === key;
  if (samePanel && markup === inspectorMarkup) return;

  const foldName = (fold: HTMLDetailsElement) => fold.dataset.foldKey ?? fold.querySelector('summary')?.textContent?.split(' · ')[0] ?? '';
  const focusKey = (control: HTMLElement) => control.id || control.dataset.focusKey
    || (control.parentElement instanceof HTMLDetailsElement
      && control.matches('summary') ? foldName(control.parentElement) : '');
  const previous = document.activeElement;
  const focus = samePanel && previous instanceof HTMLElement && inspector.contains(previous) ? focusKey(previous) : '';
  const scrollTop = samePanel ? inspector.scrollTop : 0;

  const openFolds = samePanel ? new Set(Array.from(inspector.querySelectorAll<HTMLDetailsElement>('details[open]'), foldName)) : new Set<string>();
  inspector.innerHTML = markup;
  inspector.querySelectorAll<HTMLDetailsElement>('details').forEach((fold) => { fold.open = openFolds.has(foldName(fold)); });
  inspector.scrollTop = scrollTop;
  if (focus) {
    const preserved = Array.from(inspector.querySelectorAll<HTMLElement>('button, summary, [data-focus-key]'))
      .find((control) => focusKey(control) === focus);
    const runControl = focus === 'pause-resume' || focus === 'cancel';
    const fallback = runControl ? inspector.querySelector<HTMLElement>('[data-focus-key="message"]') : null;
    (preserved ?? fallback)?.focus({ preventScroll: true });
  }
  inspectorKey = key;
  inspectorMarkup = markup;
}
function renderAgent(agent: Agent): string {
  const cached = contextCache.get(agent.id);
  const context = cached?.runId === agent.run_id ? cached?.context : undefined;
  const agentId = escapeHtml(agent.id);
  const runId = escapeHtml(agent.run_id);
  const name = escapeHtml(agent.name);
  const color = statusColor[agent.status];
  const canPause = ['thinking', 'reading', 'writing', 'running', 'editing_context', 'sharing'].includes(agent.status);
  const canResume = agent.status === 'paused';
  const canCancel = canPause || canResume || agent.status === 'blocked';
  const run = agent.run_options;
  const model = displayModel(agent);
  const modelTitle = agent.model !== model ? `Last reply via Auto Code · ${model}` : model;
  const runEvents = timeline.filter(e=>e.agent_id===agent.id && e.payload.run_id===agent.run_id);
  const update = summaries.state?.summary?.agent_updates?.find(a=>a.agent_id===agent.id);
  const now = agent.status === 'completed' ? short(agent.result,190) || 'Finished' :
    agent.error ? short(agent.error,180) : (canPause && update ? update.text : activity(agent, timeline));
  const heading = agent.status === 'completed' ? 'Result' : needsHelp(agent.status) ? 'Needs attention' : 'Now';
  const messages = (agent.messages ?? []).slice(-8).map((message) => `
    <article class="message-item ${message.role}">
      <div class="message-head">
        <span class="message-role">${escapeHtml(message.role)}</span>
        <time>${timeLabel(message.time)}</time>
      </div>
      <div class="message-text">${escapeHtml(message.text)}</div>
    </article>`).join('');
  const artifacts = context?.artifacts?.length ? `
    <details class="inspect-fold">
      <summary>Artifacts · ${context.artifacts.length}</summary>
      <div class="inspect-content">
        ${context.artifacts.map((reference) => `
          <button class="artifact-link" data-artifact="${escapeHtml(reference)}" data-agent-id="${agentId}">
            ${escapeHtml(reference)}
          </button>`).join('')}
      </div>
    </details>` : '';
  return `
    <div class="brief-head">
      <div><h2 class="agent-title"><span aria-hidden="true" style="color:${scene.agentColor(agent)}">◇</span> ${name}</h2>
      <div class="agent-role">${escapeHtml(agent.role)}${model ? ` · <span class="agent-model"
        title="${escapeHtml(modelTitle)}" style="--model-color:${scene.agentColor(agent)}">${escapeHtml(model.split('/').pop())}</span>` : ''}</div></div>
      <button class="instrument" data-action="close-inspector" aria-label="Close agent details">${icon('close')}</button>
    </div>
    <section class="brief"><div class="now"><h3>${heading}</h3>
      ${canPause || canResume ? `<button class="instrument" data-control="${canPause?'pause':'resume'}"
        data-focus-key="pause-resume" data-agent-id="${agentId}" data-run-id="${runId}" aria-label="${canPause?'Pause':'Resume'} ${name}">${icon(canPause?'pause':'play')}</button>` : ''}
      ${canCancel ? `<button class="instrument" data-control="cancel" data-focus-key="cancel" data-agent-id="${agentId}" data-run-id="${runId}" aria-label="Cancel ${name}">${icon('stop')}</button>` : ''}</div>
      <p class="now-text">${escapeHtml(now)} ${canPause && update?citations(update):''}</p>
      ${canPause && agent.task ? `<p class="assignment">${escapeHtml(short(agent.task,125))}</p>`:''}
    </section>
    ${workingNotes(runEvents)}
    ${collaboration(agent,timeline,names)}
    <details class="inspect-fold technical">
      <summary>Details</summary>
      <div class="agent-state" style="--status-color:${color}"><i class="status-led"></i>${prettyState(agent.status)}</div>
      ${agent.run_id ? `
        <dl class="agent-readouts">
          <div class="context-readout">
            <dt>Context</dt><dd>${agent.context_tokens.toLocaleString()} / ${agent.context_limit.toLocaleString()}
              <meter aria-label="Context tokens" min="0" max="${agent.context_limit}" value="${agent.context_tokens}"></meter>
            </dd>
          </div>
          <div><dt>Calls</dt><dd>${agent.calls}${run ? ` / ${run.max_calls}` : ''}</dd></div>
          <div><dt>Cost</dt><dd>${money(agent.cost_usd)}${agent.unpriced_calls ? ` · ${agent.unpriced_calls} unpriced` : ''}</dd></div>
        </dl>` : ''}
    ${agent.error ? `
      <div class="data-block" role="alert" style="border-color:var(--color-red);color:var(--color-red)">
        ${escapeHtml(agent.error)}
      </div>` : ''}
    <details class="inspect-fold">
      <summary>Task</summary>
      <div class="inspect-content">${agent.task ? escapeHtml(agent.task) : 'No task'}</div>
    </details>
    ${agent.result ? `
      <details class="inspect-fold">
        <summary>Result</summary>
        <div class="inspect-content">${escapeHtml(agent.result)}</div>
      </details>` : ''}
    ${context ? `
      <details class="inspect-fold" id="context-fold">
        <summary>Context</summary>
        <div class="inspect-content">
          <div class="context-label">Protected</div>
          <div class="data-block context-locked">${escapeHtml(context.protected || '—')}</div>
          <div class="context-label">Working</div>
          <div class="data-block">${escapeHtml(context.working || '—')}</div>
          <button class="button secondary small context-refresh" data-focus-key="context" data-action="refresh-context" data-agent-id="${agentId}">Refresh</button>
        </div>
      </details>` : `
      <button class="button secondary small context-load" data-focus-key="context" data-action="refresh-context" data-agent-id="${agentId}">Load context</button>`}
    ${artifacts}
    ${messages ? `
      <details class="inspect-fold">
        <summary>Messages · ${Math.min(agent.messages.length, 8)}</summary>
        <div class="inspect-content message-list">${messages}</div>
      </details>` : ''}
    </details>
    <div class="brief-actions">
      ${agent.run_id ? '<button class="button" data-action="inspect" data-focus-key="inspect">Inspect evidence</button>' : ''}
      ${!canPause && !canResume ? `<button class="button ${agent.run_id?'secondary':''}" data-focus-key="task" data-action="task" data-agent-id="${agentId}"
        ${!state?.provider_ready ? 'disabled title="Configure the model provider first"' : ''}>Assign task</button>` : ''}
      <button class="button secondary" data-focus-key="message" data-action="message" data-agent-id="${agentId}" aria-label="Message">Message ${name}</button>
    </div>`;
}
function renderShared(): string {
  const entries = [...(state?.shared ?? [])];
  const index = entries.findIndex(note => note.key === selectedNoteKey);
  if (index > 0) entries.unshift(...entries.splice(index, 1));
  return `<button class="button small" data-action="add-shared">${icon('plus')} Add note</button>
    ${entries.length ? `<div class="shared-list" style="margin-top:13px">${entries.map((entry) => renderSharedEntry(entry)).join('')}</div>` : ''}`;
}
function renderSharedEntry(entry: SharedEntry): string {
  const owner = state?.agents.find((agent) => agent.id === entry.owner)?.name ?? (entry.owner === 'user' ? 'User' : 'Agent unavailable');
  const key = escapeHtml(entry.key);
  const title = entry.key.replace(/-[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i, '');
  return `<article class="shared-item" aria-current="${entry.key === selectedNoteKey}" tabindex="-1"
    data-focus-key="shared:${key}" data-shared-key="${key}">
    <div class="shared-item-head">
      <strong class="shared-key" title="${key}">${escapeHtml(title || entry.key)}</strong>
      <span class="shared-owner">rev ${entry.revision} · ${escapeHtml(owner)}</span>
    </div>
    <div class="shared-text">${escapeHtml(entry.text)}</div>
    <div class="shared-actions">
      <button class="button secondary small" data-action="edit-shared" data-key="${escapeHtml(encodeURIComponent(entry.key))}">${icon('edit')} Edit</button>
    </div>
  </article>`;
}
function renderCosts(): string {
  const summary = expensesCache?.summary;
  const records = expensesCache?.records ?? [];
  const summaryCosts = expensesCache?.summary_expenses;
  const budget = Number(state?.limits.swarm_budget_usd);
  const spent = Number(summary?.total_usd);
  const ratio = Number.isFinite(budget) && budget > 0 && Number.isFinite(spent) ? Math.min(100, spent / budget * 100) : 0;
  return `<div class="cost-total">${expensesCache?.combined_usd === null ? 'Unknown total' : money(expensesCache?.combined_usd)}</div>
    ${summaryCosts?`<div class="cost-row"><span>Summaries</span><span>${money(summaryCosts.summary.total_usd)} · ${summaryCosts.summary.calls} calls${summaryCosts.summary.unpriced_calls ? ` · ${summaryCosts.summary.unpriced_calls} unpriced` : ''}</span></div>
    <details class="inspect-fold"><summary>Summary charges</summary>${summaryCosts.records.map(renderExpenseRecord).join('') || 'None'}</details>`:''}
    <h3>Agents</h3><div class="cost-note">${summary?.calls ?? 0} calls${summary?.unpriced_calls ? ` · ${summary.unpriced_calls} unpriced` : ''}</div>
    <div class="budget-line"><span>Budget</span><span>${money(summary?.total_usd)} / ${money(state?.limits.swarm_budget_usd)}</span></div><div class="budget-track" aria-label="Budget used"><div class="budget-fill" style="width:${ratio}%"></div></div>
    <div class="cost-row"><span>Input tokens</span><span>${summary?.input_tokens.toLocaleString() ?? '—'}</span></div><div class="cost-row"><span>Cached input</span><span>${summary?.cached_input_tokens.toLocaleString() ?? '—'}</span></div><div class="cost-row"><span>Output tokens</span><span>${summary?.output_tokens.toLocaleString() ?? '—'}</span></div>
    <div class="control-row" style="margin-top:14px"><a class="button secondary small" href="/api/expenses.csv" download aria-label="Download expenses CSV">CSV</a><button class="button secondary small" data-action="refresh-costs" data-focus-key="refresh-costs">${expensesCache ? 'Refresh' : 'Load calls'}</button></div>
    ${expensesCache ? (records.length ? `<details class="inspect-fold"><summary>Calls · ${summary?.calls ?? 0}</summary><div class="inspect-content record-list">${[...records].reverse().map((record) => renderExpenseRecord(record)).join('')}</div></details>` : '<div class="data-block empty">No records</div>') : ''}`;
}
function renderExpenseRecord(record: Record<string, unknown>): string {
  const owner = state?.agents.find((agent) => agent.id === record.agent_id);
  const label = String(record.agent_name ?? owner?.name ?? record.agent_id ?? record.model ?? 'Model call');
  const cost = record.cost_usd == null ? 'Unknown price' : money(String(record.cost_usd));
  const tokens = record.input_tokens == null || record.output_tokens == null
    ? 'Usage unavailable' : `${record.input_tokens} in / ${record.output_tokens} out`;
  const time = record.recorded_at ?? record.time;
  const stamp = typeof time === 'string' && Number.isFinite(Date.parse(time))
    ? new Date(time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'Time unknown';
  return `<article class="record-item"><div class="record-meta"><span>${escapeHtml(label)}</span><span>${escapeHtml(cost)}</span></div><div class="message-text">${escapeHtml([record.kind === 'selection' ? 'Selection' : '', record.model, record.route].filter(Boolean).join(' · '))} · ${escapeHtml(tokens)} · ${escapeHtml(stamp)}</div></article>`;
}
async function loadContext(agentId: string): Promise<void> {
  const runId = state?.agents.find((agent) => agent.id === agentId)?.run_id;
  try {
    const context = await api<AgentContext>(`/api/agents/${encodeURIComponent(agentId)}/context`);
    if (state?.agents.find((agent) => agent.id === agentId)?.run_id === runId) {
      contextCache.set(agentId, { runId, context });
      const focused = document.activeElement instanceof HTMLElement && document.activeElement.dataset.focusKey === 'context';
      renderInspector();
      if (currentTab === 'agent' && selectedId === agentId) {
        const fold = document.querySelector<HTMLDetailsElement>('#context-fold');
        if (fold) fold.open = true;
        if (focused) fold?.querySelector<HTMLButtonElement>('[data-focus-key="context"]')?.focus({ preventScroll: true });
      }
    }
  } catch (error) {
    showError(`Cannot load agent context: ${error instanceof Error ? error.message : String(error)}`);
  }
}
async function loadExpenses(): Promise<void> {
  const request = ++expenseRequest;
  try {
    const expenses = await api<ExpenseSnapshot>(`/api/expenses?limit=${expenseRecordLimit}`);
    if (request !== expenseRequest) return;
    expensesCache = expenses;
    if (currentTab === 'costs') renderInspector();
  } catch (error) {
    if (request === expenseRequest && currentTab === 'costs') {
      showError(`Cannot load expense details: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
}
async function openOutcomes(): Promise<void> {
  try {
    // A fresh snapshot supports inspection; it never resolves a record on its own.
    const snapshot = await api<SwarmState>('/api/state');
    if (acceptSnapshot(snapshot)) render();
    let records: MutationRecord[];
    try {
      records = mutations.records();
    } catch {
      openUnreadableOutcomes(snapshot, mutations.raw());
      return;
    }
    const inspected = mutations.inspectedRecords().map((record) => `
      <details class="inspect-fold">
        <summary>Inspected saved records · ${escapeHtml(record.resolvedAt)}</summary>
        <pre class="data-block artifact-output">${escapeHtml(record.raw)}</pre>
        <p>${escapeHtml(record.result)}</p>
      </details>`).join('');
    const fields = records.map((record) => `
      <article class="data-block">
        <p>${escapeHtml(record.submittedAt)} · ${escapeHtml(record.status)}</p>
        <pre class="artifact-output">${escapeHtml(`POST ${record.path}\n${record.body}`)}</pre>
        ${record.status === 'unknown' ? `
          <button type="button" class="button secondary small" data-resolve="${escapeHtml(record.id)}">
            Record inspected outcome
          </button>` : `<p>Resolved ${escapeHtml(record.resolvedAt)}</p>`}
      </article>`).join('');
    openDialog('Action outcomes',
      'These requests have no confirmed response. Inspect the current state before recording an outcome. No action is sent again.',
      `${fields || '<p>No unknown actions.</p>'}${inspected}
       <details class="inspect-fold"><summary>Current server state</summary>
         <pre class="data-block artifact-output">${escapeHtml(JSON.stringify(snapshot, null, 2))}</pre>
       </details>`,
      'Close', async () => undefined);
    $('#dialog-content').querySelectorAll<HTMLButtonElement>('[data-resolve]').forEach((button) => {
      button.addEventListener('click', () => openResolution(button.dataset.resolve!));
    });
  } catch (error) {
    showError(error instanceof Error ? error.message : String(error));
  }
}

function openUnreadableOutcomes(snapshot: SwarmState, raw: string): void {
  openDialog('Inspect saved action records',
    'These records do not contain complete requests. The original data are shown below. Check each action in the current state before recording its result. No action is sent again.',
    `<pre class="data-block artifact-output">${escapeHtml(raw)}</pre>
     <details class="inspect-fold"><summary>Current server state</summary>
       <pre class="data-block artifact-output">${escapeHtml(JSON.stringify(snapshot, null, 2))}</pre>
     </details>
     ${textField('result', 'Confirmed outcomes', 'Describe the result of each saved action.', '', true, true)}
     <label class="checkbox-line">
       <input type="checkbox" required />
       <span>I checked every saved action and confirmed its outcome.</span>
     </label>`,
    'Save inspected outcomes', async (data) => {
      mutations.archiveInspected(raw, String(data.get('result') ?? ''));
    });
}

function openResolution(id: string): void {
  const record = mutations.records().find((item) => item.id === id)!;
  openDialog('Record action outcome',
    'Use server state, messages, or saved files to confirm the result. Close this dialog if the result is still unknown.',
    `<pre class="data-block artifact-output">${escapeHtml(`POST ${record.path}\n${record.body}`)}</pre>
     <div class="form-field">
       <label for="resolution">Confirmed result</label>
       <select class="field" name="resolution" id="resolution" required>
         <option value="">Select a result</option>
         <option value="completed">The action completed</option>
         <option value="not-applied">The action did not occur</option>
       </select>
     </div>
     <label class="checkbox-line">
       <input type="checkbox" required />
       <span>I checked the current state and confirmed this result.</span>
     </label>`,
    'Save outcome', async (data) => {
      mutations.resolve(id, data.get('resolution') as Resolution);
    });
}

function createAgent(name: string, role: string): Promise<Agent> {
  return api<Agent>('/api/agents', {
    method: 'POST',
    body: JSON.stringify({ name, role }),
  });
}

function openCreateAgent(): void {
  const fields = `
    ${textField('name', 'Name', 'e.g. Model reviewer', '', false, true)}
    ${textField('role', 'Role', 'e.g. Reviewer', '', false, true)}`;
  openDialog('Create agent', '', fields, 'Create agent', async (data) => {
    const result = await createAgent(
      String(data.get('name') ?? '').trim(), String(data.get('role') ?? '').trim(),
    );
    await loadState();
    selectAgent(result.id);
  });
}

function openTask(agent?: Agent): void {
  if (!state) return;
  const options = state.task_options;
  const unavailable = !state.provider_ready ? 'Set a provider key in .env and restart the workbench.'
    : !agent && state.agents.length ? 'All agents are busy. Wait for an agent to finish.' : '';
  const title = agent ? `Assign task · ${agent.name}` : 'New task';
  const leadField = agent || state.agents.length ? '' : `
    <div class="form-field">
      <label for="lead-name">Lead agent name</label>
      <input class="field" id="lead-name" name="lead-name" maxlength="48" value="Task lead" required>
    </div>`;
  const routeNames: Record<string, string> = { openai: 'OpenAI', google: 'Google', openrouter: 'OpenRouter' };
  const modelOptions = options?.models.map(({ id }) => {
    const name = id === 'openrouter/auto-code' ? 'Auto Code' : id;
    return `<option value="${escapeHtml(id)}" ${id === options.default_model ? 'selected' : ''}>${escapeHtml(name)}</option>`;
  }).join('') ?? '';
  const controls = modelOptions && options ? `
    <div class="task-model">
      <div class="task-control-head">
        <label for="task-model">Model</label>
        <span class="task-route" id="task-route" aria-live="polite"></span>
      </div>
      <select class="field" name="model" id="task-model" aria-describedby="task-route">${modelOptions}</select>
    </div>
    <div class="task-search">
      <label for="task-search">Hosted web search</label>
      <input type="checkbox" name="web_search" id="task-search" aria-describedby="task-search-status">
      <span id="task-search-status" hidden>Unavailable for this route</span>
    </div>
    <details class="task-limits"><summary>Run limits</summary>
      <div class="task-limit-fields">
        <div class="form-field"><label for="task-call-limit">Model calls</label>
          <input class="field" id="task-call-limit" name="max_calls" type="number" min="1"
            max="${options.max_calls}" placeholder="${options.max_calls}">
        </div>
        <div class="form-field"><label for="task-cost-limit">Budget in USD</label>
          <input class="field" id="task-cost-limit" name="max_cost_usd" type="number" min="0"
            step="any" max="${escapeHtml(options.max_cost_usd)}" placeholder="${escapeHtml(options.max_cost_usd)}">
        </div>
      </div>
    </details>` : '';
  const fields = `<div class="task-entry">${textField('text', 'Task', 'Describe the work and expected result.', '', true, true)}</div>
    ${controls ? `<div class="task-controls">${leadField}${controls}</div>` : leadField}`;
  openDialog(title, unavailable, fields, 'Start task', async (data) => {
    const text = String(data.get('text') ?? '').trim();
    if (unavailable) throw new Error(unavailable);
    if (!text || text.length > 24000) throw new Error('Use task text from 1 to 24000 characters.');
    if (!agent) {
      if (state?.agents.length) throw new Error('The team changed. Close the form and select an agent.');
      const name = String(data.get('lead-name') ?? '').trim();
      if (!name) throw new Error('Enter a name for the lead agent.');
      agent = await createAgent(name, 'Coordinator');
    }
    const model = data.get('model');
    const maxCalls = data.get('max_calls');
    const maxCost = data.get('max_cost_usd');
    await api(`/api/agents/${encodeURIComponent(agent.id)}/task`, {
      method: 'POST',
      body: JSON.stringify({
        text,
        ...(model && { model }),
        web_search: data.has('web_search'),
        ...(maxCalls && { max_calls: Number(maxCalls) }),
        ...(maxCost && { max_cost_usd: maxCost }),
      }),
    });
    taskDraft.value = '';
    const url = new URL(location.href);
    if (url.searchParams.has('task')) {
      url.searchParams.delete('task');
      window.history.replaceState(window.history.state, '', url);
    }
    await loadState();
    selectAgent(agent.id);
  }, 'task');
  const field = $<HTMLTextAreaElement>('#dialog textarea[name="text"]');
  field.value = taskDraft.value;
  if (!state.missions?.length) field.oninput = () => { taskDraft.value = field.value; };
  $<HTMLButtonElement>('#dialog-submit').disabled = Boolean(unavailable);
  if (!modelOptions || !options) return;
  const model = $<HTMLSelectElement>('#task-model');
  const search = $<HTMLInputElement>('#task-search');
  const updateSearch = () => {
    const choice = options.models.find(({ id }) => id === model.value);
    const route = choice?.route;
    $('#task-route').textContent = route ? `Via ${routeNames[route] ?? route}` : '';
    search.disabled = !choice?.web_search;
    if (search.disabled) search.checked = false;
    $('#task-search-status').hidden = !search.disabled;
  };
  model.addEventListener('change', updateSearch);
  updateSearch();
}

async function sendRunAction(
  agentId: string, route: 'message' | 'control', runId: string | null, body: object,
): Promise<void> {
  try {
    await api(`/api/agents/${encodeURIComponent(agentId)}/${route}`, {
      method: 'POST',
      body: JSON.stringify({ ...body, expected_run_id: runId }),
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) await loadState();
    throw error;
  }
  await loadState();
}

function openMessage(agent: Agent): void {
  const runId = agent.run_id ?? null;
  const fields = textField('text', 'Message', 'Add an instruction.', '', true, true);
  openDialog(`Message · ${agent.name}`, '', fields, 'Send message', async (data) => {
    await sendRunAction(agent.id, 'message', runId, { text: String(data.get('text') ?? '').trim() });
  });
}

function openSharedEditor(entry?: SharedEntry): void {
  const title = entry ? `Edit · ${entry.key}` : 'Add note';
  const submitLabel = entry ? 'Save changes' : 'Add note';
  const fields = `
    ${textField('key', 'Key', 'e.g. decisions', entry?.key ?? '', false, true, { readOnly: Boolean(entry) })}
    ${textField('text', 'Shared note', 'Note text', entry?.text ?? '', true, true)}`;
  openDialog(title, '', fields, submitLabel, async (data) => {
    const key = entry?.key ?? String(data.get('key') ?? '').trim();
    const text = String(data.get('text') ?? '').trim();
    const revision = entry?.revision ?? 0;
    await api('/api/shared', {
      method: 'POST',
      body: JSON.stringify({ key, text, revision }),
    });
    await loadState();
    showWorkbenchView('shared', key);
  });
}

function openWorkspace(): void {
  if (!state) {
    showError('Workspace settings are unavailable until the API responds.');
    return;
  }
  const fields = `
    ${textField('path', 'Workspace path', '/absolute/path/to/workspace', state.workspace, false, true)}
    <label class="checkbox-line">
      <input type="checkbox" name="allow_shell" ${state.allow_shell ? 'checked' : ''} />
      <span title="Commands run with your local user permissions.">Allow shell commands</span>
    </label>`;
  const description = 'Stop all agents before changing the workspace.';
  openDialog('Workspace settings', description, fields, 'Save workspace', async (data) => {
    await api('/api/workspace', {
      method: 'POST',
      body: JSON.stringify({
        path: String(data.get('path') ?? '').trim(),
        allow_shell: data.get('allow_shell') === 'on',
      }),
    });
    await loadState();
  });
}

async function controlAgent(
  agentId: string, action: 'pause' | 'resume' | 'cancel', runId: string | null,
): Promise<void> {
  try {
    await sendRunAction(agentId, 'control', runId, { action });
  } catch (error) {
    showError(`Cannot ${action} agent: ${error instanceof Error ? error.message : String(error)}`);
    renderInspector();
  }
}

root.addEventListener('click', (event) => {
  const selector = '[data-action], [data-agent], [data-view], [data-control], [data-artifact], [data-scene], [data-close-dialog]';
  const target = (event.target as HTMLElement).closest<HTMLElement>(selector);
  if (!target) return;
  if (target.matches('[data-close-dialog]')) {
    ($('#dialog') as HTMLDialogElement).close();
    return;
  }
  target.closest<HTMLElement>('[popover]')?.hidePopover();
  if (target.dataset.agent) {
    evidence.setView('orbit');
    selectAgent(target.dataset.agent);
    return;
  }
  if (target.dataset.view) {
    showWorkbenchView(target.dataset.view, target.dataset.sharedKey);
    return;
  }
  if (target.dataset.control) {
    void controlAgent(target.dataset.agentId!, target.dataset.control as 'pause' | 'resume' | 'cancel', target.dataset.runId || null);
    return;
  }
  if (target.dataset.artifact) {
    openArtifactDialog(target.dataset.agentId!, target.dataset.artifact);
    return;
  }
  if (target.dataset.scene) {
    if (target.dataset.scene === 'rotation') scene.setAutoRotate(!scene.isAutoRotating());
    if (target.dataset.scene === 'zoom-in') canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, cancelable: true }));
    if (target.dataset.scene === 'zoom-out') canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: 120, cancelable: true }));
    if (target.dataset.scene === 'reset') canvas.dispatchEvent(new MouseEvent('dblclick'));
    return;
  }
  const action = target.dataset.action;
  const agent = state?.agents.find((item) => item.id === target.dataset.agentId);
  if (action === 'toggle-inspector') {
    evidence.setView('orbit');
    showInspector($('.workbench').dataset.inspector === 'closed');
  } else if (action === 'create-agent') openCreateAgent();
  else if (action === 'inspect-transfer' || action === 'event') void history.open(Number(target.dataset.eventId),mission(),timeline);
  else if (action === 'close-inspector') showInspector(false);
  else if (action === 'inspect') evidence.setView('desk');
  else if (action === 'summaries') summaries.configure(state?.task_options?.models ?? []);
  else if (action === 'mission') {
    const team = state && members(state,target.dataset.mission ?? '');
    if (team?.length) selectAgent((team.find(a=>a.run_id===target.dataset.mission) ?? team[0]).id);
  }
  else if (action === 'history') {
    if (!$('#history').hidden) return;
    $<HTMLButtonElement>('[data-action=summaries]').disabled = true;
    evidence.setView('orbit');
    $('#history-toggle').setAttribute('aria-pressed','true');
    $('#evidence-orbit').setAttribute('aria-pressed','false');
    summaries.select('',0);
    void history.start(mission());
  }
  else if (action === 'task' && (agent || target.id === 'review-task')) openTask(agent);
  else if (action === 'message' && agent) openMessage(agent);
  else if (action === 'refresh-context' && agent) void loadContext(agent.id);
  else if (action === 'add-shared') openSharedEditor();
  else if (action === 'edit-shared') {
    const key = decodeURIComponent(target.dataset.key ?? '');
    const entry = state?.shared.find((item) => item.key === key);
    if (entry) openSharedEditor(entry);
  } else if (action === 'workspace') openWorkspace();
  else if (action === 'outcomes') void openOutcomes();
  else if (action === 'refresh-costs') void loadExpenses();
  else if (action === 'dismiss-error') clearError();
});
$('#dialog').addEventListener('click', (event) => { if (event.target === $('#dialog')) ($('#dialog') as HTMLDialogElement).close(); });
$('#dialog').addEventListener('close', () => { $('#dialog-form').onsubmit = null; });
$('#agent-list').addEventListener('keydown', (event) => {
  const current = (event.target as HTMLElement).closest<HTMLElement>('[data-agent]');
  if (!current || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes((event as KeyboardEvent).key)) return;
  event.preventDefault();
  const rows = [...document.querySelectorAll<HTMLButtonElement>('#agent-list [data-agent]')];
  const index = rows.indexOf(current as HTMLButtonElement);
  const key = (event as KeyboardEvent).key;
  const next = key === 'Home' ? 0 : key === 'End' ? rows.length - 1 : (index + (key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length;
  rows[next]?.focus();
});
function exitHistory() {
  if ($('#history').hidden) return;
  history.stop();
  $('#history-toggle').setAttribute('aria-pressed','false');
  $('#evidence-orbit').setAttribute('aria-pressed',String($('.scene-panel').dataset.evidenceView==='orbit'));
  render();
}
$('#evidence-orbit').addEventListener('click',exitHistory);
$('.scene-panel').addEventListener('viewchange',exitHistory);
document.addEventListener('keydown', e=>{
  if (e.key==='Escape' && !document.querySelector('dialog[open],:popover-open')) exitHistory();
});
$('#collapse').onclick=()=>{
  $('#journal-rows').hidden = !$('#journal-rows').hidden;
  $('#collapse').setAttribute('aria-expanded',String(!$('#journal-rows').hidden));
};
window.addEventListener('beforeunload' , () => { eventSource?.close(); evidence.dispose(); scene.dispose(); });

void loadState();
connectEvents();
window.setInterval(() => { if (document.visibilityState === 'visible') void loadState(); }, 30000);
