import { $, escapeHtml as esc } from './dom';
import { openDialog } from './dialogs';
import { describe, row, short, type Entry } from './mission';
import { searchFrom } from './evidence-records';
import type { Mission, SwarmEvent } from './types';

type Page = {events:SwarmEvent[]; next_before:number|null};
type Evidence = {
  event:SwarmEvent; before?:string; after?:string; source?:SwarmEvent;
  requests?:SwarmEvent[]; record?:Record<string, unknown>; text?:string; unavailable?:string;
};
const url = (id:string) => '/api/missions/' + encodeURIComponent(id);
const block = (title:string, text:unknown) => typeof text === 'string'
  ? `<h3>${esc(title)}</h3><pre>${esc(text || 'Empty')}</pre>` : '';

function detail(data:Evidence, names:Map<string,string>) {
  const {event:e,source,requests,record} = data;
  const p = e.payload;
  const text = typeof p.text === 'string' ? p.text : (p.entry as {text?:string})?.text;
  const edit = e.kind === 'context.edited';
  const sources = searchFrom(e)?.sources ?? [];
  const file = source?.kind === 'tool.completed' ? short(source.payload.path,90) : '';
  const sourceLabel = source && (file || describe(source,names).label);
  const button = (event:SwarmEvent,label:string) =>
    `<button type="button" data-record="${event.id}" class="record-link">${esc(label)} ↗</button>`;
  return `<div class="record-detail">
    ${data.unavailable ? `<p>${esc(data.unavailable)}</p>` : ''}
    ${source ? button(source,'Source · ' + sourceLabel) : ''}
    ${(requests ?? []).map(r => button(r,'Included in request · ' + new Date(r.time).toLocaleTimeString())).join('')}
    ${edit ? block('Added',p.added || undefined) + block('Removed',p.removed || undefined) : ''}
    ${edit ? `<details class="inspect-fold"><summary>Compare working context</summary>
      ${block(data.before == null ? 'Before · excerpt' : 'Before',data.before ?? p.before)}
      ${block(data.after == null ? 'After · excerpt' : 'After',data.after ?? p.after)}</details>` : ''}
    ${block('Assignment',p.task)}${block('Message',p.result_excerpt ? undefined : text)}
    ${block('Result',data.text ?? p.result ?? p.excerpt)}${block('Error',p.error)}
    ${sources.map(s=>`<a class="record-link" target="_blank" rel="noopener noreferrer" href="${esc(s.url)}">${esc(s.title || s.domain)} ↗</a>`).join('')}
    ${record ? `<details class="inspect-fold"><summary>Recorded details</summary>
      <pre>${esc(JSON.stringify(record,null,2))}</pre></details>` : ''}
    <details class="inspect-fold"><summary>Event data</summary><pre>${esc(JSON.stringify(e,null,2))}</pre></details>
  </div>`;
}

export class History {
  private current?:Mission;
  private records = new Map<number,SwarmEvent>();
  private before:number|null = null;
  private request?:AbortController;
  private opening = 0;
  private session = 0;
  private markup = '';
  private names = new Map<string,string>();
  private colors = new Map<string,string>();
  private status = '';
  private filter = 'Highlights';
  private who = '';
  private archive: Mission[] = [];
  private live: SwarmEvent[] = [];
  private pending = false;

  constructor(private get:<T>(path:string, init?:RequestInit)=>Promise<T>) {
    $('#dialog').addEventListener('close', () => { this.opening++; });
    $('#history-filter').onchange = e => { this.filter = (e.target as HTMLSelectElement).value; this.draw(); };
    $('#history-agent').onchange = e => { this.who = (e.target as HTMLSelectElement).value; this.draw(); };
    $('#history-mission').onchange = e => {
      const target = this.archive.find(m => m.id === (e.target as HTMLSelectElement).value);
      if (target) this.show(target);
    };
    $('#history-more').onclick = () => void this.load(true);
    $('#history-list').onclick = e => {
      const id = (e.target as HTMLElement).closest<HTMLElement>('[data-event-id]')?.dataset.eventId;
      if (id) { e.stopPropagation(); void this.open(Number(id),this.current,this.events()); }
    };
  }

  private events() {
    return [...this.records.values()].sort((a,b)=> b.id - a.id);
  }

  update(names:Map<string,string>, colors:Map<string,string>, live:SwarmEvent[]) {
    this.colors = colors;
    this.names = names;
    this.live = live;
    if (this.current && !$('#history').hidden) {
      for (const e of live) if (e.payload.root_run_id === this.current.id) this.records.set(e.id,e);
      this.draw();
    }
  }

  async start(mission:Mission|undefined) {
    const ticket = ++this.session;
    $('#history').hidden = false;
    this.archive = mission ? [mission] : [];
    this.show(mission);
    try {
      const {missions} = await this.get<{missions:Mission[]}>('/api/missions');
      if (ticket !== this.session) return;
      this.archive = missions;
      if (!this.current && missions.length) this.show(missions[0]);
      else this.fillMenu();
    } catch {
      if (ticket !== this.session) return;
      this.status = 'Saved missions unavailable.';
      this.draw();
    }
  }

  stop() {
    this.session++;
    this.opening++;
    $('#history').hidden = true;
    this.request?.abort();
    this.current = undefined;
    this.records.clear();
  }

  private fillMenu() {
    const menu = $<HTMLSelectElement>('#history-mission');
    menu.innerHTML = this.archive.map(m => `<option value="${esc(m.id)}">${esc(short(m.task,80))} · ${esc(m.status)} · ${esc(new Date(m.updated_at).toLocaleString())}</option>`).join('');
    menu.value = this.current?.id ?? '';
    menu.hidden = !this.archive.length;
  }

  private show(m?:Mission) {
    this.request?.abort();
    this.opening++;
    this.pending = false;
    this.current = m;
    this.fillMenu();
    this.records.clear();
    this.who = '';
    this.before = null;
    this.status = '';
    if (m) for (const e of this.live) if (e.payload.root_run_id === m.id) this.records.set(e.id,e);
    const names = new Map(m?.agents.map(a=>[a.id,a.name]) ?? this.names);
    $('#history-agent').innerHTML = '<option value="">All agents</option>' +
      [...names].map(([id,n])=>`<option value="${esc(id)}">${esc(n)}</option>`).join('');
    $('#history').scrollTop = 0;
    this.draw();
    if (m) void this.load(false);
  }

  private async load(more:boolean) {
    if (!this.current) return;
    this.request?.abort();
    const controller = this.request = new AbortController();
    this.pending = true;
    this.status = 'Loading…';
    this.draw();
    try {
      const before = more && this.before ? '&before=' + this.before : '';
      const page = await this.get<Page>(url(this.current.id)+'/history?limit=100'+before,{signal:controller.signal});
      if (controller.signal.aborted) return;
      for (const e of page.events) this.records.set(e.id,e);
      this.before = page.next_before;
      this.status = '';
    } catch {
      if (controller.signal.aborted) return;
      this.status = 'Cannot load saved events.';
    } finally {
      if (!controller.signal.aborted) { this.pending = false; this.draw(); }
    }
  }

  private draw() {
    const names = this.current ? new Map(this.current.agents.map(a=>[a.id,a.name])) : this.names;
    const include = (entry:Entry) => (!this.who || entry.agentId === this.who) &&
      (this.filter === 'All events' || (this.filter === 'Highlights' ? entry.category !== 'Technical' : entry.category === this.filter));
    const rows = this.events().map(e=>describe(e,names,this.records)).filter(include);
    const list = $('#history-list');
    const active = (document.activeElement as HTMLElement)?.dataset?.eventId;
    const markup = rows.map(e=>row(e,this.colors,true)).join('');
    if (this.markup !== markup) {
      this.markup = markup;
      list.innerHTML = markup;
      if (active && /^\d+$/.test(active)) list.querySelector<HTMLButtonElement>(`[data-event-id="${active}"]`)?.focus({preventScroll:true});
    }
    $('#history-status').textContent = this.status || (!rows.length ? 'No matching events in the loaded records.' : '');
    $('#history-more').hidden = !this.before || this.pending;
  }

  async open(id:number, mission?:Mission, events=this.live) {
    const ticket = ++this.opening;
    const local = events.find(e=>e.id === id);
    const names = new Map(mission?.agents.map(a=>[a.id,a.name]) ?? this.names);
    let data:Evidence|undefined;
    if (mission) {
      try {
        data = await this.get<Evidence>(url(mission.id)+'/evidence/'+id);
      } catch { /* Keep the original excerpt when full records are unavailable. */ }
    }
    if (ticket !== this.opening) return;
    if (!data?.event && local) data = {event:local,unavailable:mission ? 'Showing the saved event only.' : undefined};
    if (!data?.event) {
      openDialog('Evidence unavailable','The original event could not be loaded.','','Close',async()=>{});
      return;
    }
    const entry = describe(data.event,names);
    const heading = data.event.kind === 'tool.completed' && data.event.payload.path
      ? short(data.event.payload.path) : entry.label;
    openDialog(heading,entry.name+' · '+new Date(data.event.time).toLocaleString(),detail(data,names),'Close',async()=>{});
    $('#dialog').scrollTop = 0;
    $('#dialog').querySelectorAll<HTMLButtonElement>('[data-record]').forEach(el=>{
      el.onclick = () => void this.open(Number(el.dataset.record),mission,events);
    });
  }
}
