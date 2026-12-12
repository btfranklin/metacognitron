import { openDialog } from './dialogs';
import { escapeHtml as esc } from './dom';
import type { TaskModel } from './types';

type Statement = {text:string; event_ids:number[]};
type SummaryState = {
  enabled:boolean; model:string|null; max_cost_usd:string; spent_usd:string; notice:string|null;
  summary: null | Statement & {event_id:number;agent_updates:(Statement & {agent_id:string})[]};
};

export function citations(statement: Statement) {
  return `<span class="citations">AI summary ${statement.event_ids.map((id,i)=>
    `<button type="button" aria-label="Summary source ${i+1}" data-action="event" data-event-id="${id}">[${i+1}]</button>`).join('')}</span>`;
}

export class Summaries {
  private id = '';
  private latest = 0;
  private generation = 0;
  private timer?:number;
  state?:SummaryState;

  constructor(private render:()=>void) {
    document.addEventListener('visibilitychange',()=>{
      window.clearTimeout(this.timer);
      if (!document.hidden && this.id) void this.refresh(false);
    });
  }

  select(id:string, latest:number) {
    if (this.id === id) {
      if (this.latest !== latest && this.state?.summary) this.state.summary = null;
      this.latest = latest;
      return;
    }
    window.clearTimeout(this.timer);
    this.id = id;
    this.latest = latest;
    this.generation++;
    this.state = undefined;
    if (id && !document.hidden) void this.refresh(false);
  }

  private async refresh(generate:boolean, settings?:object) {
    if (!this.id || (document.hidden && !settings)) return;
    if (generate && document.querySelector('.scene-panel')?.getAttribute('data-evidence-view') !== 'orbit') {
      this.timer = window.setTimeout(()=>void this.refresh(true),30000);
      return;
    }
    const ticket = ++this.generation;
    const latest = this.latest;
    window.clearTimeout(this.timer);
    try {
      const response = await fetch(`/api/missions/${encodeURIComponent(this.id)}/summary`, {
        method:settings ? 'PUT' : generate ? 'POST' : 'GET',
        headers:{'Content-Type':'application/json'},
        body:settings || generate ? JSON.stringify(settings ?? {}) : undefined,
      });
      const value = await response.json();
      if (!response.ok) throw new Error(value.detail || 'Summary settings unavailable.');
      if (ticket !== this.generation) return;
      if (latest !== this.latest) value.summary = null;
      this.state = value;
      this.render();
    } catch (err) {
      if (settings) throw err;
      if (ticket === this.generation && this.state) {
        this.state.summary = null;
        this.state.notice = 'Summary unavailable. Showing recorded activity.';
        this.render();
      }
    }
    if (ticket === this.generation && this.state?.enabled && !document.hidden) {
      this.timer = window.setTimeout(()=>void this.refresh(true),generate ? 30000 : 100);
    }
  }

  configure(models:TaskModel[]) {
    const id = this.id;
    const state = this.state;
    const fixed = models.filter(m=>m.route && m.id!=='openrouter/auto-code');
    const preferred = state?.model ?? fixed.find(m=>m.id.endsWith('gpt-6-luna'))?.id ?? fixed[0]?.id;
    const fields = `<div class="form-field"><label><input name="enabled" type="checkbox"
      ${state?.enabled?'checked':''} ${!fixed.length && !state?.enabled?'disabled':''}> Enable for this mission</label></div>
      <div class="form-field"><label for="summary-model">Model and provider</label>
      <select class="field" id="summary-model" name="model">${fixed.map(m=>`<option value="${esc(m.id)}"
        ${m.id===preferred?'selected':''}>${esc(m.id)} via ${esc(m.route)}</option>`).join('') || '<option disabled>No fixed model available</option>'}</select></div>
      <div class="form-field"><label for="summary-cap">Separate mission limit in USD</label>
      <input name="cost" class="field" id="summary-cap" type="number" step="any" min="0.000001"
        value="${esc(state?.max_cost_usd ?? '0.10')}"></div>
      <p>Spent $${esc(state?.spent_usd ?? '0')} on summaries.</p>
      <p class="dialog-copy">New summaries run at most every 30 seconds while this mission is visible. The agent budget is separate.</p>
      ${state?.notice?`<p>${esc(state.notice)}</p>`:''}`;
    openDialog('Mission summaries','The selected provider receives short excerpts from assignments, working notes, results and recorded actions.',fields,'Save settings',async data=>{
      if (!id || this.id !== id) throw new Error('Select this mission again.');
      const enabled = data.has('enabled');
      if (enabled && (!data.get('model') || !(Number(data.get('cost'))>0))) throw new Error('Choose a model and a positive limit.');
      await this.refresh(false,enabled ? {enabled,model:data.get('model'),max_cost_usd:data.get('cost')} : {enabled});
    });
  }
}
