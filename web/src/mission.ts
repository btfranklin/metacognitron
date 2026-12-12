import type { Agent, Mission, SwarmEvent, SwarmState } from './types';
import { peerTransfer } from './peer-transfer';
import { escapeHtml as esc } from './dom';

export const short = (value: unknown, length = 105) => {
  if (typeof value !== 'string') return '';
  const line = value.replace(/\s+/g, ' ').trim();
  return line.length > length ? Array.from(line).slice(0, length - 1).join('').trimEnd() + '…' : line;
};
export const agentMission = (a: Agent) => a.root_run_id || a.run_id || '';
export const needsHelp = (status: string) => status === 'blocked' || status === 'error';
export const running = (a: Agent) => ['thinking', 'editing_context', 'reading', 'running', 'writing', 'sharing'].includes(a.status);

export function members(state: SwarmState, mission: string) {
  return state.agents.filter(a => agentMission(a) === mission);
}

export function belongs(event: SwarmEvent, mission: Mission | undefined) {
  if (!mission) return false;
  return event.payload.root_run_id ? event.payload.root_run_id === mission.id :
    mission.agents.some(a => a.run_id === event.payload.run_id);
}

export function activity(a: Agent, events: SwarmEvent[]): string {
  const last = events.find(e => e.agent_id === a.id && e.payload.run_id === a.run_id &&
    ['tool.started','tool.completed','team.waiting','model.request'].includes(e.kind));
  if (running(a) && last?.kind === 'team.waiting') return 'Waiting for results';
  if (running(a) && last?.kind === 'tool.started') {
    const tool = String(last.payload.tool);
    const file = String(last.payload.path ?? '').split('/').pop();
    const labels: Record<string,string> = {
      read_file: file ? `Reading ${file}` : 'Reading a file', write_file: file ? `Writing ${file}` : 'Writing a file',
      search_files: 'Searching files', list_files: 'Checking files', apply_patch: 'Editing files', replace_text: 'Editing files',
      publish_context: 'Sharing a note', read_shared_context: 'Reading shared notes', delegate_task: 'Creating a worker',
      message_agent: 'Sending a message', assign_task: 'Assigning work', wait_for_agent: 'Waiting for results',
      read_team: 'Checking team status', inspect_agent: 'Checking a teammate', run_command: 'Running a command',
    };
    if (Object.hasOwn(labels, tool)) return short(labels[tool], 38);
  }
  const labels = {
    idle:'Ready for a task', completed:'Finished', cancelled:'Cancelled', paused:'Paused', blocked:'Needs attention',
    error:'Task failed', thinking:'Working', reading:'Reading files', writing:'Editing files',
    running:'Running a command', editing_context:'Updating notes', sharing:'Coordinating work',
  };
  return labels[a.status] ?? 'Status unavailable';
}

export function progress(agents: Agent[]) {
  const count = agents.length;
  if (!count) return '';
  const done = agents.filter(a => a.status === 'completed');
  const working = agents.filter(running);
  const attention = agents.filter(a => needsHelp(a.status));
  if (attention.length) return `${attention.map(a => a.name).join(', ')} · Needs attention`;
  if (done.length === count) return short(done.find(a => a.run_id === a.root_run_id)?.result || done[0].result) || 'Mission complete';
  if (agents.every(a => !a.run_id)) return 'Select an agent to assign a task.';
  const counts = [
    [working.length, 'working'], [done.length, 'finished'],
    [agents.filter(a => a.status === 'paused').length, 'paused'],
    [agents.filter(a => a.status === 'cancelled').length, 'cancelled'],
  ] as const;
  return counts.filter(([n]) => n).map(([n,label]) => `${n} ${label}`).join(' · ');
}

export type Category = 'Context' | 'Team' | 'Work' | 'Web' | 'Status' | 'Technical';
export type Entry = { event: SwarmEvent; name: string; agentId: string | null; label: string; category: Category };
const changes: Record<string, string> = {
  added: 'Added to working context', revised: 'Revised working context',
  removed: 'Removed from working context', unchanged: 'Kept working context unchanged',
};
export function describe(event: SwarmEvent, names: Map<string,string>, records?:Map<number,SwarmEvent>): Entry {
  const { payload: p, kind } = event;
  const transfer = peerTransfer(event);
  const agentId = transfer?.sender ?? event.agent_id;
  const name = agentId ? names.get(agentId) ?? 'Agent' : 'Project';
  const entry = (category: Category, label: string) => ({ event, name, agentId, label, category });
  if (transfer) {
    const to = names.get(transfer.recipient) ?? 'a teammate';
    if (transfer.kind === 'Assignment') return entry('Team', `Assigned work to ${to} · ${short(transfer.text)}`);
    if (transfer.kind === 'Result') return entry('Team', `Reported back to ${to}`);
    return entry('Team', `Messaged ${to} · ${short(transfer.text)}`);
  }
  if (kind === 'context.edited' && p.change !== 'unchanged') {
    const source = records?.get(Number(p.source_event_id));
    const file = source?.kind === 'tool.completed' && source.payload.run_id === p.run_id
      ? short(source.payload.path,55) : '';
    const label = changes[String(p.change)] || 'Updated working context';
    return entry('Context', label + (file ? ' · ' + file : ''));
  }
  if (kind === 'shared.write') return entry('Team', `Shared a note · ${short((p.entry as {key?:string})?.key)}`);
  if (kind === 'web.search') {
    if (p.status === 'failed') return entry('Web', 'Web search failed');
    return entry('Web', short(event.text) || 'Received a web report');
  }
  if (kind === 'agent.finished') {
    const status = p.status === 'completed' ? 'Finished the task' : short(event.text) || 'Task ended';
    return entry('Status',status);
  }
  if (kind === 'tool.completed') {
    const path = p.path ? ` · ${short(p.path)}` : '';
    if (p.tool === 'apply_patch' || p.tool === 'write_file' || p.tool === 'replace_text') return entry('Work', 'Updated workspace' + path);
    if (p.tool === 'run_command') return entry('Work', 'Finished a command');
  }
  const statuses: Record<string,string> = {
    'agent.task':'Started an assignment', 'agent.message':'Received a user message', 'agent.woken':'Continued work',
    'agent.pause':'Paused', 'agent.cancel':'Cancelled', 'agent.resume':'Resumed', 'agent.blocked':'Needs attention',
    'team.waiting':'Waiting for results', 'tool.unknown':'Action needs inspection',
  };
  if (Object.hasOwn(statuses, kind)) return entry('Status', statuses[kind]);
  return entry('Technical', short(event.text) || kind);
}

export function journal(entries: Entry[]) {
  const rows: Entry[] = [];
  for (const item of entries) {
    if (item.category === 'Technical') continue;
    const previous = rows.at(-1);
    if (previous?.agentId === item.agentId && previous.label === item.label) continue;
    rows.push(item);
    if (rows.length === 3) break;
  }
  return rows;
}

export function row({ event, label, name, agentId }: Entry, colors: Map<string,string>, date = false) {
  const time = new Date(event.time);
  const stamp = Number.isNaN(time.getTime()) ? '—' : time.toLocaleString([], {
    ...(date && { month:'short', day:'numeric' }), hour:'2-digit',minute:'2-digit',second:'2-digit', hourCycle:'h23',
  });
  return `<button class="journal-row" data-action="event" data-event-id="${event.id}">
    <time>${stamp}</time><strong style="color:${colors.get(agentId ?? '') ?? '#e4cead'}">${esc(name)}</strong>
    <span>${esc(label)}</span><i aria-hidden="true">›</i></button>`;
}

export function workingNotes(events: SwarmEvent[]) {
  const latest = events.find(e => e.kind === 'context.edited' && e.payload.change !== 'unchanged');
  if (!latest) return '';
  const p = latest.payload;
  const change = p.change;
  const primary = short(change === 'removed' ? p.removed : p.added || p.after, 145).replace(/^[-*# ]+/, '');
  const marker = change === 'removed' ? '−' : change === 'added' ? '+' : change === 'revised' ? '↻' : '';
  const title = change === 'removed' ? 'Removed' : change === 'revised' ? 'Revised' : '';
  const others = String(p.after ?? '').split('\n').map(s => s.replace(/^[-*# ]+/, '').trim())
    .filter(s => s && !primary.includes(s) && !s.includes(primary) && !s.startsWith('artifact:'));
  return `<section class="brief"><h3>Working context</h3>
    <button class="context-change" data-action="event" data-event-id="${latest.id}" data-focus-key="edit">
      <span>${marker}</span><strong>${title ? title + ' · ' : ''}${esc(primary || 'Context updated')}</strong>
      <small>${p.source_event_id ? 'View source' : 'View change'} ↗</small>
    </button>
    ${[...new Set(others)].slice(0,2).map(s=>`<button class="fact" data-action="event" data-event-id="${latest.id}">${esc(short(s,90))}</button>`).join('')}
    </section>`;
}

export function collaboration(agent: Agent, events: SwarmEvent[], names: Map<string,string>) {
  for (const e of events) {
    const transfer = peerTransfer(e);
    let title = '', text = '';
    if (transfer && transfer.senderRun === agent.run_id && transfer.sender === agent.id) {
      const to = names.get(transfer.recipient) ?? 'team';
      title = (transfer.kind === 'Assignment' ? 'Assigned to ' : 'Shared with ') + to;
      text = transfer.excerpt || transfer.text;
    } else if (e.kind === 'shared.write' && e.payload.run_id === agent.run_id) {
      title = 'Shared with team';
      text = String((e.payload.entry as {text?:string})?.text ?? '');
    }
    if (title && text) return `<section class="brief"><h3>${esc(title)}</h3>
      <button class="fact" data-action="event" data-event-id="${e.id}">${esc(short(text, 145))}</button></section>`;
  }
  return '';
}
