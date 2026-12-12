import './style.css';
import './task-console.css';
import { EvidenceView } from './evidence';
import { SwarmScene } from './scene';
import { openArtifactDialog } from './artifact-dialog';
import { MutationJournal, UnknownOutcomeError } from './mutations';
import { peerTransfer, peerTransferColors } from './peer-transfer';
import { publishedNote } from './shared-shelves';
import type { MutationRecord, Resolution } from './mutations';
import type { Agent, AgentContext, AgentStatus, ExpensesResponse, SharedEntry, SwarmEvent, SwarmState } from './types';

const icon = (name: string): string => {
  const paths: Record<string, string> = {
    grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    nodes: '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="m10.8 7.2-4.5 8.6m7-8.6 4.5 8.6M7.5 18h9"/>',
    wallet: '<path d="M4 6.5A2.5 2.5 0 0 1 6.5 4H20v16H6a2 2 0 0 1-2-2z"/><path d="M4 7h13a3 3 0 0 1 3 3v2h-5a2 2 0 0 0 0 4h5"/><circle cx="15" cy="14" r=".6"/>',
    inspector: '<rect x="3" y="5" width="18" height="14" rx="1"/><path d="M14 5v14m3-10h2m-2 4h2"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="m19.4 15 .1.1 1.1.9-1.1 1.9-1.4-.5a7.8 7.8 0 0 1-1.5.9l-.2 1.5h-2.2l-.3-1.5a7.8 7.8 0 0 1-1.5-.9l-1.4.5-1.1-1.9 1.1-.9a7 7 0 0 1 0-1.8l-1.1-.9 1.1-1.9 1.4.5a7.8 7.8 0 0 1 1.5-.9l.3-1.5h2.2l.2 1.5a7.8 7.8 0 0 1 1.5.9l1.4-.5 1.1 1.9-1.1.9a7 7 0 0 1 0 1.8Z" transform="translate(-1 -1)"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>',
    pause: '<path d="M8 5v14M16 5v14"/>',
    play: '<path d="m7 4 13 8-13 8z"/>',
    stop: '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    edit: '<path d="m4 16.5-.8 4.3 4.3-.8L19 8.5 15.5 5z"/><path d="m13.8 6.7 3.5 3.5"/>',
    download: '<path d="M12 3v12m-5-5 5 5 5-5M5 20h14"/>',
    reset: '<path d="M5 9a8 8 0 1 1 0 6m0-6V4m0 5h5"/>',
    orbit: '<circle cx="12" cy="12" r="2"/><ellipse cx="12" cy="12" rx="9" ry="4.5" transform="rotate(-32 12 12)"/><path d="M12 3v1"/>',
    'zoom-out': '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 4.5 4.5M7.5 10.5h6"/>',
    'zoom-in': '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 4.5 4.5M7.5 10.5h6m-3-3v6"/>',
  };
  return `<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${paths[name] ?? ''}</svg>`;
};
const statusColor: Record<AgentStatus, string> = {
  idle: 'var(--color-faint)', thinking: 'var(--color-accent)', reading: 'var(--color-cyan)', writing: 'var(--color-green)',
  running: 'var(--color-amber)', editing_context: 'var(--color-magenta)', sharing: 'var(--color-cyan)', paused: 'var(--color-amber)',
  completed: 'var(--color-green)', cancelled: 'var(--color-faint)', error: 'var(--color-red)', blocked: 'var(--color-red)',
};
const $ = <T extends HTMLElement>(selector: string): T => document.querySelector<T>(selector)!;
const escapeHtml = (value: unknown): string => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]!));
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

root.innerHTML = `
<div class="app-shell">
  <nav class="edge-nav" aria-label="Workbench navigation">
    <img class="brand-mark" src="/favicon.svg" width="36" height="36" alt="" />
    <div class="nav-bank">
      <button class="nav-action" data-view="agents" aria-label="Agents" aria-current="page" title="Agents">${icon('nodes')}</button>
      <button class="nav-action" data-view="shared" aria-label="Shared context" title="Shared context">${icon('grid')}</button>
      <button class="nav-action" data-view="costs" aria-label="Expenses" title="Expenses">${icon('wallet')}</button>
    </div>
    <span class="nav-spacer"></span>
    <button class="nav-action" data-action="workspace" aria-label="Workspace settings" title="Workspace settings">${icon('settings')}</button>
  </nav>
  <main class="main-frame">
    <header class="topbar">
      <div class="topbar-left">
        <div class="topbar-title">Metacognitron</div>
      </div>
      <div class="topbar-right">
        <button class="button secondary small" data-action="outcomes" aria-label="Action outcomes">Outcomes</button>
        <span class="connection" id="connection" data-ready="false">
          <span class="connection-dot"></span>
          <span id="connection-text">Connecting</span>
        </span>
        <span class="provider-state" id="provider-state" data-ready="false" aria-label="Provider status">—</span>
      </div>
    </header>
    <div class="error-banner" id="error-banner" role="alert" aria-live="assertive"><span id="error-text"></span><button class="dismiss-error" data-action="dismiss-error" aria-label="Dismiss error">${icon('close')}</button></div>
    <section class="workbench" aria-label="Agent swarm workbench">
      <aside class="agent-rail" aria-label="Agent roster">
        <div class="rail-head"><span class="rail-heading">Agents <span id="agent-count">0</span></span><button class="icon-button" data-action="create-agent" aria-label="Create agent" title="Create agent">${icon('plus')}</button></div>
        <div class="agent-list" id="agent-list" role="listbox" aria-label="Select agent"></div>
      </aside>
      <section class="scene-panel" aria-label="Three-dimensional agent workspace">
        <div class="scene-topline">
          <div class="scene-controls scene-modes" role="group" aria-label="Workbench views">
            <button class="scene-control" id="evidence-orbit" aria-label="Orbit" aria-pressed="true" title="Orbit">${icon('orbit')}<span>Orbit</span></button>
            <button class="scene-control" id="evidence-focus" aria-pressed="false" disabled>Cross-section</button>
          </div>
          <div class="scene-controls scene-instruments" role="group" aria-label="Camera and inspector">
            <button class="scene-control" data-scene="rotation" aria-label="Automatic rotation" aria-pressed="true" title="Stop rotation">${icon('pause')}</button>
            <button class="scene-control" data-scene="zoom-out" aria-label="Zoom out" title="Zoom out">${icon('zoom-out')}</button>
            <button class="scene-control" data-scene="reset" aria-label="Reset camera" title="Reset camera">${icon('reset')}</button>
            <button class="scene-control" data-scene="zoom-in" aria-label="Zoom in" title="Zoom in">${icon('zoom-in')}</button>
            <button class="scene-control" data-action="toggle-inspector" aria-controls="agent-inspector" aria-label="Agent details" aria-pressed="true" title="Agent details">${icon('inspector')}</button>
          </div>
        </div>
        <canvas class="scene-canvas" id="scene" tabindex="0" aria-label="Interactive 3D scene. Drag horizontally or use Left and Right arrow keys to rotate. Shift-drag to pan. Use the wheel to zoom."></canvas>
        <section class="scene-start" id="scene-start" aria-label="Start workbench" hidden>
          <div class="scene-start-actions">
            <button class="button" data-action="create-agent">${icon('plus')} New agent</button>
            <button class="button secondary" data-action="create-team">${icon('nodes')} Create team</button>
            <button class="button secondary" data-action="workspace">${icon('settings')} Choose workspace</button>
          </div>
          <p id="provider-help" hidden>Set a provider key in <code>.env</code> and restart the workbench to run a task.</p>
        </section>
        <div class="scene-empty" id="scene-empty" data-visible="false"><div class="scene-empty-card"><div class="scene-empty-title" id="scene-empty-title">3D view unavailable</div></div></div>
      </section>
      <aside class="inspector" id="agent-inspector" aria-label="Agent details and activity"><div class="inspector-content" id="inspector"></div></aside>
    </section>
  </main>
  <footer class="footer-line"><span class="footer-label" id="footer-workspace">—</span></footer>
</div>
<dialog class="dialog" id="dialog" aria-labelledby="dialog-title"><form class="dialog-form" id="dialog-form" method="dialog"><div id="dialog-content"></div></form></dialog>
`;

let state: SwarmState | null = null;
let selectedId: string | null = null;
let currentTab = 'agent';
let inspectorPreference: boolean | undefined;
let inspectedTransfer: SwarmEvent | undefined;
const contextCache = new Map<string, { runId: Agent["run_id"]; context: AgentContext }>();
let expensesCache: ExpensesResponse | null = null;
let eventSource: EventSource | null = null;
let lastEventId = 0;
let scene: SwarmScene;
const canvas = $('#scene') as HTMLCanvasElement;
scene = new SwarmScene(canvas, selectAgent, syncRotationControl);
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
function showError(message: string): void {
  $('#error-text').textContent = message;
  $('#error-banner').dataset.visible = 'true';
}
function clearError(): void {
  $('#error-text').textContent = '';
  $('#error-banner').dataset.visible = 'false';
}
function syncConnection(): void {
  const open = eventSource?.readyState === EventSource.OPEN;
  $('#connection-text').textContent = open ? 'Live' : state ? 'Reconnecting' : 'API offline';
  $('#connection').dataset.ready = String(open);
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
    throw new Error(detail || `${response.status} ${response.statusText}`);
  }
  return body as T;
}
async function loadState(): Promise<void> {
  try {
    const next = await api<SwarmState>('/api/state');
    state = next;
    clearError();
    if (!state.agents.some((agent) => agent.id === selectedId)) selectedId = state.agents[0]?.id ?? null;
    if (currentTab === 'costs' && !expensesCache) void loadExpenses();
    render();
  } catch (error) {
    showError(`Cannot load swarm: ${error instanceof Error ? error.message : String(error)}`);
    syncConnection();
    render();
  }
}
function connectEvents(): void {
  eventSource?.close();
  eventSource = new EventSource('/api/events');
  eventSource.addEventListener('open', syncConnection);
  eventSource.addEventListener('error', syncConnection);
  eventSource.addEventListener('state', (raw) => {
    try {
      state = JSON.parse((raw as MessageEvent<string>).data) as SwarmState;
      lastEventId = state.events.reduce((latest, event) => Math.max(latest, event.id), lastEventId);
      clearError();
      if (!state.agents.some((agent) => agent.id === selectedId)) selectedId = state.agents[0]?.id ?? null;
      render();
    } catch { showError('The server sent an invalid state update.'); }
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
            scene.updateSharedNotes(state.shared);
          }
          scene.notePublished(note, event.id);
        }
        scene.consumeEvent(event);
        evidence.update(selectedAgent(), [event], state?.agents, state?.shared.length);
        if (state && !state.events.some((item) => item.id === event.id)) state.events = [...state.events, event].slice(-150);
        if (['workspace.read', 'workspace.write', 'shared.read', 'shared.write'].includes(event.kind)) renderInspector();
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
  $('#agent-count').textContent = String(state.agents.length);
  const noAgents = state.agents.length === 0;
  $('.workbench').dataset.empty = String(noAgents);
  syncInspector();
  $('#scene-start').hidden = !noAgents;
  $('#provider-help').hidden = state.provider_ready;
  $('#agent-list').innerHTML = state.agents.length ? state.agents.map((agent) => `
    <button class="agent-row" role="option" aria-selected="${agent.id === selectedId}" aria-current="${agent.id === selectedId}" data-agent="${escapeHtml(agent.id)}" style="--status-color:${statusColor[agent.status] ?? 'var(--color-faint)'}">
      <span class="status-led" aria-hidden="true"></span><span><span class="agent-row-name">${escapeHtml(agent.name)}</span><span class="agent-row-role">${escapeHtml(agent.role)} · ${escapeHtml(prettyState(agent.status))}</span></span><i class="agent-row-status" aria-hidden="true"></i>
    </button>`).join('') : '';
  const empty = $('#scene-empty');
  const webglUnavailable = scene.isUnavailable();
  empty.dataset.visible = String(webglUnavailable);
  $('#scene-empty-title').textContent = webglUnavailable ? '3D view unavailable' : '';
  scene.updateAgents(state.agents);
  scene.updateSharedNotes(state.shared);
  scene.setSelected(selectedId);
  evidence.update(selectedAgent(), state.events, state.agents, state.shared.length);
  syncWorkbenchNavigation();
  renderInspector();
}
function selectAgent(id: string): void {
  selectedId = id;
  currentTab = 'agent';
  inspectedTransfer = undefined;
  scene.setSelected(id);
  render();
}
function showWorkbenchView(view: string, fromNavigation: boolean): void {
  if (fromNavigation) {
    evidence.setView('orbit');
    showInspector(true);
  }
  currentTab = view === 'agents' ? 'agent' : view;
  if (currentTab !== 'events') inspectedTransfer = undefined;
  renderInspector();
  if (view === 'costs' && !expensesCache) void loadExpenses();
  syncWorkbenchNavigation();
}

function syncWorkbenchNavigation(): void {
  const active = currentTab === 'shared' || currentTab === 'costs' ? currentTab : 'agents';
  document.querySelectorAll<HTMLButtonElement>('button[data-view]').forEach((button) => {
    button.setAttribute('aria-current', button.dataset.view === active ? 'page' : 'false');
  });
}

const inspectorTabs = [['agent', 'Agent'], ['shared', 'Shared'], ['events', 'Events'], ['costs', 'Costs']] as const;

function renderTabs(): string {
  return `<div class="inspector-tabs" role="tablist" aria-label="Workspace details">
    ${inspectorTabs.map(([id, label]) => `<button class="tab" role="tab" id="tab-${id}" aria-controls="inspector-panel"
      aria-selected="${currentTab === id}" tabindex="${currentTab === id ? 0 : -1}" data-tab="${id}">${label}</button>`).join('')}
  </div>`;
}
let inspectorKey = '';
let inspectorMarkup = '';

function renderInspector(): void {
  const inspector = $('#inspector');
  const agent = selectedAgent();
  const key = currentTab === 'agent' ? `agent:${agent?.id ?? ''}:${agent?.run_id ?? ''}` : currentTab;
  let body = '';
  if (currentTab === 'shared') body = renderShared();
  else if (currentTab === 'events') body = renderEvents();
  else if (currentTab === 'costs') body = renderCosts();
  else if (agent) body = renderAgent(agent) + (!state?.provider_ready
    ? '<p class="provider-help">Set a provider key in <code>.env</code> and restart the workbench to run a task.</p>' : '');
  const markup = `${renderTabs()}<div role="tabpanel" id="inspector-panel" aria-labelledby="tab-${currentTab}">${body}</div>`;
  const samePanel = inspectorKey === key;
  if (samePanel && markup === inspectorMarkup) return;

  const foldName = (fold: HTMLDetailsElement) => fold.dataset.foldKey ?? fold.querySelector('summary')?.textContent?.split(' · ')[0] ?? '';
  const focusKey = (control: HTMLElement) => control.id || control.dataset.focusKey
    || (control.parentElement instanceof HTMLDetailsElement
      && control.matches('summary') ? foldName(control.parentElement) : '');
  const previous = document.activeElement;
  const focus = samePanel && previous instanceof HTMLElement && inspector.contains(previous) ? focusKey(previous) : '';
  const scrollTop = samePanel ? inspector.scrollTop : 0;
  const eventScroll = samePanel ? inspector.querySelector('.event-list')?.scrollTop : undefined;
  const openFolds = samePanel ? new Set(Array.from(inspector.querySelectorAll<HTMLDetailsElement>('details[open]'), foldName)) : new Set<string>();
  inspector.innerHTML = markup;
  inspector.querySelectorAll<HTMLDetailsElement>('details').forEach((fold) => { fold.open = openFolds.has(foldName(fold)); });
  inspector.scrollTop = scrollTop;
  const eventList = inspector.querySelector('.event-list');
  if (eventList && eventScroll !== undefined) eventList.scrollTop = eventScroll;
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
  const name = escapeHtml(agent.name);
  const color = statusColor[agent.status];
  const canPause = ['thinking', 'reading', 'writing', 'running', 'editing_context', 'sharing'].includes(agent.status);
  const canResume = agent.status === 'paused';
  const canCancel = canPause || canResume || agent.status === 'blocked';
  const run = agent.run_options;
  const activity = canPause ? agent.activity : '';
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
    <section class="agent-console" aria-label="Controls for ${name}" style="--status-color:${color}">
      <div class="agent-detail-head">
        <div class="agent-title-wrap">
          <h2 class="agent-title">${name}</h2>
          <div class="agent-identity"><span>${escapeHtml(agent.role)}</span>${agent.model ?
            `<span title="Model">${escapeHtml(agent.model)}</span>` : ''}</div>
        </div>
        <div class="agent-state"><i class="status-led" aria-hidden="true"></i><span>${escapeHtml(prettyState(agent.status))}</span></div>
      </div>
      ${activity ? `<p class="agent-activity">${escapeHtml(activity)}</p>` : ''}
      <div class="agent-controls" role="group" aria-label="Task controls">
        <button class="button" data-focus-key="task" data-action="task" data-agent-id="${agentId}"
          ${!state?.provider_ready ? 'disabled title="Configure the model provider first"' : ''}>Assign task</button>
        <button class="button secondary" data-focus-key="message" data-action="message" data-agent-id="${agentId}">Message</button>
        ${canPause || canResume ? `
          <button class="button secondary" data-focus-key="pause-resume" data-control="${canPause ? 'pause' : 'resume'}"
            data-agent-id="${agentId}" aria-label="${canPause ? 'Pause' : 'Resume'} ${name}" title="${canPause ? 'Pause' : 'Resume'}">
            ${icon(canPause ? 'pause' : 'play')}
          </button>` : ''}
        ${canCancel ? `
          <button class="button danger" data-focus-key="cancel" data-control="cancel" data-agent-id="${agentId}"
            aria-label="Cancel ${name}" title="Cancel">${icon('stop')}</button>` : ''}
      </div>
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
    </section>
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
      </details>` : ''}`;
}
function renderShared(): string {
  const entries = state?.shared ?? [];
  return `<button class="button small" data-action="add-shared">${icon('plus')} Add note</button>
    ${entries.length ? `<div class="shared-list" style="margin-top:13px">${entries.map((entry) => renderSharedEntry(entry)).join('')}</div>` : ''}`;
}
function renderSharedEntry(entry: SharedEntry): string {
  const owner = state?.agents.find((agent) => agent.id === entry.owner)?.name ?? (entry.owner === 'user' ? 'User' : 'Agent unavailable');
  return `<article class="shared-item" tabindex="-1" data-focus-key="shared:${escapeHtml(entry.key)}" data-shared-key="${escapeHtml(entry.key)}"><div class="shared-item-head"><strong class="shared-key">${escapeHtml(entry.key)}</strong><span class="shared-owner">rev ${entry.revision} · ${escapeHtml(owner)}</span></div><div class="shared-text">${escapeHtml(entry.text)}</div><div class="shared-actions"><button class="button secondary small" data-action="edit-shared" data-key="${escapeHtml(entry.key)}">${icon('edit')} Edit</button></div></article>`;
}
function renderEvents(): string {
  const events = (state?.events ?? []).slice(-60).reverse();
  if (inspectedTransfer && !events.some((event) => event.id === inspectedTransfer?.id)) {
    events.unshift(inspectedTransfer);
  }
  const names = new Map(state?.agents.map((agent) => [agent.id, agent.name]));
  return `
    ${events.length ? `<div class="event-list">${events.map((event) => {
      const transfer = peerTransfer(event);
      if (transfer) {
        const sender = names.get(transfer.sender) ?? 'Agent unavailable';
        const recipient = names.get(transfer.recipient) ?? 'Agent unavailable';
        return `<article class="event-item" style="--event-tone:#${peerTransferColors[transfer.kind].toString(16)}">
          <div class="event-meta"><span class="event-kind">${transfer.kind}</span><time>${timeLabel(event.time)}</time></div>
          <details class="inspect-fold" data-fold-key="event-${event.id}">
            <summary>${escapeHtml(sender)} → ${escapeHtml(recipient)}</summary>
            <div class="inspect-content">${escapeHtml(transfer.text)}</div>
          </details></article>`;
      }
      const agent = event.agent_id ? names.get(event.agent_id) : undefined;
      return `<article class="event-item"><div class="event-meta"><span class="event-kind">${escapeHtml(event.kind)}</span><time>${timeLabel(event.time)}</time></div><div class="event-text">${escapeHtml(event.text)}${agent ? ` · ${escapeHtml(agent)}` : ''}</div></article>`;
    }).join('')}</div>` : '<div class="data-block empty">No events</div>'}`;
}

function inspectTransfer(id: number): void {
  inspectedTransfer = state?.events.find((event) => event.id === id);
  showWorkbenchView('events', true);
  const fold = document.querySelector<HTMLDetailsElement>(`.event-item [data-fold-key="event-${id}"]`);
  if (!fold) {
    $('#tab-events').focus();
    return;
  }
  fold.open = true;
  fold.querySelector('summary')?.focus({ preventScroll: true });
  fold.scrollIntoView({ block: 'nearest' });
}
function renderCosts(): string {
  const summary = state?.expenses;
  const records = expensesCache?.records ?? [];
  const budget = Number(state?.limits.swarm_budget_usd);
  const spent = Number(summary?.total_usd);
  const ratio = Number.isFinite(budget) && budget > 0 && Number.isFinite(spent) ? Math.min(100, spent / budget * 100) : 0;
  return `<div class="cost-total">${money(summary?.total_usd)}</div><div class="cost-note">${summary?.calls ?? 0} calls${summary?.unpriced_calls ? ` · ${summary.unpriced_calls} unpriced` : ''}</div>
    <div class="budget-line"><span>Budget</span><span>${money(summary?.total_usd)} / ${money(state?.limits.swarm_budget_usd)}</span></div><div class="budget-track" aria-label="Budget used"><div class="budget-fill" style="width:${ratio}%"></div></div>
    <div class="cost-row"><span>Input tokens</span><span>${summary?.input_tokens.toLocaleString() ?? '—'}</span></div><div class="cost-row"><span>Cached input</span><span>${summary?.cached_input_tokens.toLocaleString() ?? '—'}</span></div><div class="cost-row"><span>Output tokens</span><span>${summary?.output_tokens.toLocaleString() ?? '—'}</span></div>
    <div class="control-row" style="margin-top:14px"><a class="button secondary small" href="/api/expenses.csv" download aria-label="Download expenses CSV">CSV</a><button class="button secondary small" data-action="refresh-costs">${expensesCache ? 'Refresh' : 'Load calls'}</button></div>
    ${expensesCache ? (records.length ? `<details class="inspect-fold"><summary>Calls · ${records.length}</summary><div class="inspect-content record-list">${records.slice(-12).reverse().map((record) => renderExpenseRecord(record)).join('')}</div></details>` : '<div class="data-block empty">No records</div>') : ''}`;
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
  try {
    expensesCache = await api<ExpensesResponse>('/api/expenses');
    if (currentTab === 'costs') renderInspector();
  } catch (error) {
    showError(`Cannot load expense details: ${error instanceof Error ? error.message : String(error)}`);
  }
}
function openDialog(
  title: string,
  description: string,
  fields: string,
  submitLabel: string,
  onSubmit: (data: FormData) => Promise<void>,
  layout: 'center' | 'task' = 'center',
): void {
  const dialog = $('#dialog') as HTMLDialogElement;
  const content = $('#dialog-content');
  dialog.dataset.layout = layout;
  content.innerHTML = `
    <div class="dialog-header">
      <div>
        <h2 class="dialog-title" id="dialog-title">${escapeHtml(title)}</h2>
        ${description ? `<p class="dialog-copy">${escapeHtml(description)}</p>` : ''}
      </div>
      <button class="dialog-close" type="button" data-close-dialog aria-label="Close dialog">${icon('close')}</button>
    </div>
    <div class="dialog-body">${fields}</div>
    <div class="dialog-footer">
      <div class="form-error" id="form-error" aria-live="polite"></div>
      <div class="dialog-actions">
        ${submitLabel === 'Close' ? '' : '<button class="button secondary" type="button" data-close-dialog>Close</button>'}
        <button class="button" type="submit" id="dialog-submit">${escapeHtml(submitLabel)}</button>
      </div>
    </div>`;
  const form = $('#dialog-form') as HTMLFormElement;
  const submit = $('#dialog-submit') as HTMLButtonElement;
  const errorText = $('#form-error');
  form.onsubmit = async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = 'Working…';
    errorText.textContent = '';
    try {
      await onSubmit(new FormData(form));
      if (submit.isConnected) dialog.close();
    } catch (error) {
      errorText.textContent = error instanceof Error ? error.message : String(error);
      submit.disabled = false;
      submit.textContent = submitLabel;
    }
  };
  dialog.showModal();
  content.querySelector<HTMLInputElement | HTMLTextAreaElement>('input:not([type=checkbox]), textarea')?.focus();
}

async function openOutcomes(): Promise<void> {
  try {
    // A fresh snapshot supports inspection; it never resolves a record on its own.
    const snapshot = await api<SwarmState>('/api/state');
    state = snapshot;
    render();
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

function textField(
  id: string,
  label: string,
  placeholder: string,
  value = '',
  multiline = false,
  required = false,
): string {
  const attributes = `name="${id}" id="${id}" placeholder="${escapeHtml(placeholder)}" ${required ? 'required' : ''}`;
  const control = multiline
    ? `<textarea class="field" ${attributes}>${escapeHtml(value)}</textarea>`
    : `<input class="field" ${attributes} value="${escapeHtml(value)}" />`;
  return `
    <div class="form-field">
      <label for="${id}">${escapeHtml(label)}</label>
      ${control}
      <span class="helper-slot"></span>
    </div>`;
}

function openCreateAgent(): void {
  const fields = `
    ${textField('name', 'Name', 'e.g. Atlas', '', false, true)}
    ${textField('role', 'Role', 'e.g. Builder', '', false, true)}`;
  openDialog('Create agent', '', fields, 'Create agent', async (data) => {
    const result = await api<Agent>('/api/agents', {
      method: 'POST',
      body: JSON.stringify({
        name: String(data.get('name') ?? '').trim(),
        role: String(data.get('role') ?? '').trim(),
      }),
    });
    await loadState();
    selectedId = result.id;
    showInspector(true);
    currentTab = 'agent';
    render();
  });
}

function openCreateTeam(): void {
  const defaults = [
    { name: 'Atlas', role: 'Builder' },
    { name: 'Sage', role: 'Researcher' },
    { name: 'Relay', role: 'Reviewer' },
  ];
  const fields = `
    <p class="dialog-copy">
      ${defaults.map((agent) => `<strong>${agent.name}</strong> · ${agent.role}`).join('<br>')}
    </p>`;
  openDialog('Create team', '', fields, 'Create team', async () => {
    if (!state) throw new Error('The API state is not available.');
    for (const agent of defaults) {
      await api('/api/agents', { method: 'POST', body: JSON.stringify(agent) });
    }
    await loadState();
  });
}

function openTask(agent: Agent): void {
  const options = state?.task_options;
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
    ${controls ? `<div class="task-controls">${controls}</div>` : ''}`;
  openDialog(`Assign task · ${agent.name}`, '', fields, 'Start task', async (data) => {
    const model = data.get('model');
    const maxCalls = data.get('max_calls');
    const maxCost = data.get('max_cost_usd');
    await api(`/api/agents/${encodeURIComponent(agent.id)}/task`, {
      method: 'POST',
      body: JSON.stringify({
        text: String(data.get('text') ?? '').trim(),
        ...(model && { model }),
        web_search: data.has('web_search'),
        ...(maxCalls && { max_calls: Number(maxCalls) }),
        ...(maxCost && { max_cost_usd: maxCost }),
      }),
    });
    await loadState();
  }, 'task');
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

function openMessage(agent: Agent): void {
  const fields = textField('text', 'Message', 'Add an instruction.', '', true, true);
  openDialog(`Message · ${agent.name}`, '', fields, 'Send message', async (data) => {
    await api(`/api/agents/${encodeURIComponent(agent.id)}/message`, {
      method: 'POST',
      body: JSON.stringify({ text: String(data.get('text') ?? '').trim() }),
    });
    await loadState();
  });
}

function openSharedEditor(entry?: SharedEntry): void {
  const title = entry ? `Edit · ${entry.key}` : 'Add note';
  const submitLabel = entry ? 'Save changes' : 'Add note';
  const fields = `
    ${textField('key', 'Key', 'e.g. decisions', entry?.key ?? '', false, true)}
    ${textField('text', 'Shared note', 'Note text', entry?.text ?? '', true, true)}
    ${entry ? `<input type="hidden" name="revision" value="${entry.revision}" />` : ''}`;
  openDialog(title, '', fields, submitLabel, async (data) => {
    const key = String(data.get('key') ?? '').trim();
    const text = String(data.get('text') ?? '').trim();
    const revision = Number(data.get('revision') ?? 0);
    await api('/api/shared', {
      method: 'POST',
      body: JSON.stringify({ key, text, revision }),
    });
    await loadState();
    currentTab = 'shared';
    renderInspector();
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

async function controlAgent(agentId: string, action: 'pause' | 'resume' | 'cancel'): Promise<void> {
  try {
    await api(`/api/agents/${encodeURIComponent(agentId)}/control`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    });
    await loadState();
  } catch (error) {
    showError(`Cannot ${action} agent: ${error instanceof Error ? error.message : String(error)}`);
    renderInspector();
  }
}

root.addEventListener('keydown', (event) => {
  const tab = (event.target as HTMLElement).closest<HTMLButtonElement>('[data-tab]');
  if (!tab) return;
  const index = inspectorTabs.findIndex(([id]) => id === tab.dataset.tab);
  let target: number;
  switch (event.key) {
    case 'ArrowLeft': target = (index - 1 + inspectorTabs.length) % inspectorTabs.length; break;
    case 'ArrowRight': target = (index + 1) % inspectorTabs.length; break;
    case 'Home': target = 0; break;
    case 'End': target = inspectorTabs.length - 1; break;
    default: return;
  }
  event.preventDefault();
  const [view] = inspectorTabs[target];
  showWorkbenchView(view, false);
  $(`#tab-${view}`).focus({ preventScroll: true });
});

root.addEventListener('click', (event) => {
  const selector = '[data-action], [data-agent], [data-tab], [data-view], [data-control], [data-artifact], [data-scene], [data-close-dialog]';
  const target = (event.target as HTMLElement).closest<HTMLElement>(selector);
  if (!target) return;
  if (target.matches('[data-close-dialog]')) {
    ($('#dialog') as HTMLDialogElement).close();
    return;
  }
  if (target.dataset.agent) {
    selectAgent(target.dataset.agent);
    return;
  }
  if (target.dataset.tab || target.dataset.view) {
    const view = target.dataset.tab ?? target.dataset.view!;
    showWorkbenchView(view, Boolean(target.dataset.view));
    const control = target.dataset.tab ? $(`#tab-${view}`) : target;
    const sharedKey = target.dataset.sharedKey;
    const note = sharedKey && Array.from(document.querySelectorAll<HTMLElement>('.shared-item'))
      .find((entry) => entry.dataset.sharedKey === sharedKey);
    if (note) note.scrollIntoView({ block: 'nearest' });
    (note || control).focus({ preventScroll: true });
    return;
  }
  if (target.dataset.control) {
    void controlAgent(target.dataset.agentId!, target.dataset.control as 'pause' | 'resume' | 'cancel');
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
  else if (action === 'inspect-transfer') inspectTransfer(Number(target.dataset.eventId));
  else if (action === 'create-team') openCreateTeam();
  else if (action === 'task' && agent) openTask(agent);
  else if (action === 'message' && agent) openMessage(agent);
  else if (action === 'refresh-context' && agent) void loadContext(agent.id);
  else if (action === 'add-shared') openSharedEditor();
  else if (action === 'edit-shared') {
    const entry = state?.shared.find((item) => item.key === target.dataset.key);
    if (entry) openSharedEditor(entry);
  } else if (action === 'workspace') openWorkspace();
  else if (action === 'outcomes') void openOutcomes();
  else if (action === 'refresh-costs') {
    expensesCache = null;
    void loadExpenses();
  } else if (action === 'dismiss-error') clearError();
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
  rows[next]?.focus(); rows[next]?.click();
});
window.addEventListener('beforeunload', () => { eventSource?.close(); evidence.dispose(); scene.dispose(); });

void loadState();
connectEvents();
window.setInterval(() => { if (document.visibilityState === 'visible') void loadState(); }, 30000);
