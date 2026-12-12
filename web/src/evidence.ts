import { evidenceFrom, plateExcerpt, searchFrom, type Layer, type Plate, type Search, type Source } from './evidence-records';
import { openArtifactDialog } from './artifact-dialog';
import { resolvePaneTop, type PaneBox } from './orbit-readout-placement';
import { peerTransferColors } from './peer-transfer';
import type { SwarmScene } from './scene';
import type { Agent, SwarmEvent } from './types';
import './evidence.css';

type View = 'orbit' | 'desk' | 'section';
type Point = { x: number; y: number };
const labels: Record<Layer, string> = {
  tool: 'Tool result',
  context: 'Working context',
  request: 'Model request',
};
const layers: Layer[] = ['tool', 'context', 'request'];
function element<K extends keyof HTMLElementTagNameMap>(tag: K, cls: string, value?: string) {
  const node = document.createElement(tag);
  node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
}

function sourceLink(source: Source): HTMLAnchorElement {
  const link = element('a', 'evidence-source-link');
  link.href = source.url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  const { pathname, search } = new URL(source.url);
  const label = source.title || (pathname === '/' && !search ? source.domain : pathname + search);
  link.title = source.url;
  link.append(element('span', 'evidence-source-title', label));
  if (label !== source.domain) link.append(element('span', 'evidence-source-domain', source.domain));
  return link;
}

function previewSources(sources: Source[]): Source[] {
  // Prefer different pages in the two preview slots. Keep alternate addresses in the full list.
  const first = sources[0];
  if (!first) return sources;
  const address = (source: Source) => {
    const url = new URL(source.url);
    url.hostname = url.hostname.replace(/^www\./, '');
    return url.href;
  };
  const firstAddress = address(first);
  const next = sources.findIndex((source, index) => index > 0 && address(source) !== firstAddress);
  return next < 2 ? sources : [first, sources[next], ...sources.slice(1, next), ...sources.slice(next + 1)];
}

function linePath(tone: 'agent' | 'retained' | 'web' | 'peer' | 'record' | 'identity') {
  const stem = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  stem.setAttribute('aria-hidden', 'true');
  stem.classList.add(`evidence-line-${tone}`);
  const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  stem.append(line);
  return { stem, line };
}

export class EvidenceView {
  private agent: Agent | null = null;
  private current = new Map<Layer, Plate>();
  private searches = new Map<string, Search>();
  private pinned: { plates: Map<Layer, Plate>; search?: Search } | null = null;
  private view: View = 'orbit';
  private frame = 0;
  private paneTops = new WeakMap<HTMLElement, number>();
  private origin: HTMLElement | null = null;
  private root = element('div', 'evidence-view');
  private compactViewport = window.matchMedia('(max-width: 650px)');
  private shared = element('button', 'column-readout');
  private sharedCount = 0;
  private showColumn = false;
  private columnCount = element('span', 'column-count');
  private webDock = element('details', 'orbit-web');
  private webToggle = element('summary', 'orbit-web-toggle', 'Web sources');
  private webCount = element('span', 'orbit-web-count');
  private perimeter = element('nav', 'evidence-perimeter');
  private transfer = element('aside', 'evidence-peer');
  private openTransfer = element('button', 'evidence-peer-action');
  private transferWire = linePath('peer');
  private detail = element('section', 'evidence-section');
  private plates = element('div', 'evidence-plates');
  private pin = element('button', 'evidence-command', 'Pin');
  private switchView = element('button', 'evidence-command');
  private heading = element('h2', 'evidence-heading');
  private deskToggle = element('button', 'scene-control', 'Evidence');
  private deskAgent = element('div', 'desk-readout desk-agent');
  private deskContext = element('div', 'desk-readout desk-context');
  private deskAgentName = element('span', 'desk-readout-name');
  private deskAgentStatus = element('span', 'desk-readout-detail');
  private deskRevision = element('span', 'desk-readout-detail');
  private deskAgentWire = linePath('agent');
  private deskContextWire = linePath('retained');
  private deskRecordWire = linePath('record');
  private deskRecord: HTMLElement | undefined;
  private deskPort = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
  private perimeterEvent: Search | undefined;
  private resize = new ResizeObserver(() => this.syncProjection());

  constructor(
    private scene: SwarmScene, private orbit: HTMLButtonElement, private toggle: HTMLButtonElement, private panel: HTMLElement,
  ) {
    this.perimeter.setAttribute('aria-label', 'Web sources at the perimeter');
    this.webToggle.append(this.webCount);
    this.webDock.append(this.webToggle, this.perimeter);
    const readouts = element('div', 'orbit-readouts');
    readouts.append(this.shared, this.webDock);
    this.root.append(this.transferWire.stem, this.deskAgentWire.stem, this.deskContextWire.stem,
      this.deskRecordWire.stem, readouts, this.transfer, this.deskAgent, this.deskContext, this.detail);
    this.deskPort.setAttribute('r', '3');
    this.deskRecordWire.stem.append(this.deskPort);
    this.deskRecordWire.stem.setAttribute('hidden', '');
    this.transfer.hidden = true;
    this.transferWire.stem.setAttribute('hidden', '');
    this.transfer.setAttribute('aria-label', 'Agent transfer');
    this.openTransfer.type = 'button';
    this.openTransfer.dataset.action = 'inspect-transfer';
    this.openTransfer.setAttribute('aria-haspopup', 'dialog');
    this.openTransfer.setAttribute('aria-describedby', 'transfer-preview');
    this.transfer.append(this.openTransfer);
    this.deskAgent.append(this.deskAgentName, this.deskAgentStatus);
    this.deskContext.append(element('span', 'desk-readout-name', 'Working context'), this.deskRevision);
    this.deskAgent.setAttribute('aria-hidden', 'true');
    this.deskContext.setAttribute('aria-hidden', 'true');
    this.shared.dataset.view = 'shared';
    this.shared.setAttribute('aria-label', 'Inspect shared context');
    this.shared.append(element('span', 'column-label', 'Shared notes · '), this.columnCount);
    panel.append(this.root);
    this.resize.observe(this.root);
    this.compactViewport.addEventListener('change', this.syncProjection);
    this.setViewAttribute(this.view);
    this.orbit.after(this.deskToggle);
    this.deskToggle.disabled = this.toggle.disabled;
    this.deskToggle.setAttribute('aria-pressed', 'false');
    const bar = element('div', 'evidence-bar');
    this.heading.tabIndex = -1;
    bar.append(this.heading, this.pin, this.switchView);
    this.detail.append(bar, this.plates);
    this.pin.onclick = () => {
      this.pinned = this.pinned ? null : {
        plates: new Map(this.current),
        search: this.agent ? this.searches.get(this.agent.id) : undefined,
      };
      this.render();
    };
    this.orbit.onclick = () => {
      this.orbit.focus({ preventScroll: true });
      this.setView('orbit');
    };
    this.switchView.onclick = () => this.setView('desk');
    this.deskToggle.onclick = () => this.setView('desk');
    this.toggle.onclick = () => this.setView('section');
    document.addEventListener('keydown', this.keydown);
    this.render();
  }

  private keydown = (event: KeyboardEvent) => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    if (this.view !== 'orbit') {
      this.setView('orbit');
    } else if (this.webDock.open && !this.webDock.hidden) {
      this.webDock.open = false;
      this.webToggle.focus({ preventScroll: true });
    }
  };

  private setViewAttribute(view: View): void {
    this.root.dataset.evidenceView = view;
    this.panel.dataset.evidenceView = view;
  }

  setView(value: View): void {
    if ((value !== 'orbit' && !this.agent) || value === this.view) return;
    const previous = this.view;
    this.view = value;
    this.paneTops = new WeakMap();
    this.setViewAttribute(value);
    this.scene.setView(value);
    this.panel.dispatchEvent(new Event('viewchange'));
    this.orbit.setAttribute('aria-pressed', String(value === 'orbit'));
    this.toggle.setAttribute('aria-pressed', String(value === 'section'));
    this.deskToggle.setAttribute('aria-pressed', String(value === 'desk'));
    if (previous === 'orbit' && document.activeElement instanceof HTMLElement) this.origin = document.activeElement;
    if (value === 'orbit') this.pinned = null;
    this.render();
    if (previous === 'orbit' && this.origin !== this.deskToggle && this.origin !== this.toggle) {
      this.heading.focus({ preventScroll: true });
    }
    if (value === 'orbit' && document.activeElement !== this.orbit) {
      const target = this.origin?.isConnected && !this.origin.closest('[hidden]')
        ? this.origin : this.deskToggle;
      target.focus({ preventScroll: true });
    }
  }

  update(
    agent: Agent | null, events: SwarmEvent[], agents: readonly Agent[] = agent ? [agent] : [],
    sharedCount = this.sharedCount,
  ): void {
    const changed = agent?.id !== this.agent?.id || agent?.run_id !== this.agent?.run_id;
    // The status is live even when the user pins evidence.
    if (agent?.status !== this.agent?.status) {
      this.deskAgentStatus.textContent = agent?.status.replaceAll('_', ' ') ?? '';
    }
    this.agent = agent;
    if (changed) {
      this.current.clear();
      this.pinned = null;
      this.paneTops = new WeakMap();
    }
    if (!agent && this.view !== 'orbit') this.setView('orbit');
    this.toggle.disabled = !agent;
    this.deskToggle.disabled = !agent;
    const runs = new Map(agents.map((member) => [member.id, member.run_id]));
    let dirty = changed;
    for (const [agentId, search] of this.searches) {
      if (runs.has(agentId) && runs.get(agentId) === search.runId) continue;
      this.searches.delete(agentId);
      dirty = true;
    }
    for (const event of events) {
      if (!event.agent_id || event.payload.run_id !== runs.get(event.agent_id)) continue;
      const search = searchFrom(event);
      const previousSearch = this.searches.get(event.agent_id);
      // One search can produce separate citations and consulted-source items.
      if (search?.sources.length && (!previousSearch || search.id > previousSearch.id)) {
        if (previousSearch && search.requestId && search.requestId === previousSearch.requestId) {
          const known = new Set(search.sources.map((source) => source.url));
          search.sources.push(...previousSearch.sources.filter((source) => !known.has(source.url)));
          search.relatedIds.push(...previousSearch.relatedIds);
        }
        this.searches.set(event.agent_id, search);
        dirty = true;
      }
      if (event.agent_id !== agent?.id || !agent.run_id) continue;
      const plate = evidenceFrom(event);
      if (!plate || (this.current.get(plate.layer)?.id ?? -1) >= plate.id) continue;
      this.current.set(plate.layer, plate);
      dirty = true;
    }
    const showColumn = Boolean((agents?.length ?? Number(Boolean(agent))) || sharedCount);
    if (this.sharedCount !== sharedCount || this.showColumn !== showColumn) {
      this.sharedCount = sharedCount;
      this.showColumn = showColumn;
      dirty = true;
    }
    if (dirty && !this.pinned) this.render();
  }

  private render(): void {
    const displayed = this.pinned?.plates ?? this.current;
    const retained = displayed.get('context');
    this.shared.hidden = this.view !== 'orbit' || this.scene.isUnavailable() || !this.showColumn;
    this.columnCount.textContent = String(this.sharedCount);
    this.deskAgentName.textContent = this.agent?.name ?? '';
    this.deskRevision.textContent = retained?.detail ?? '';
    this.detail.hidden = this.view === 'orbit';
    this.perimeterEvent = this.view === 'orbit'
      ? [...this.searches.values()].reduce<Search | undefined>((latestSearch, search) =>
        !latestSearch || latestSearch.id < search.id ? search : latestSearch, undefined)
      : undefined;
    this.scene.setWebSourcesAvailable(this.perimeterEvent !== undefined);
    this.webDock.hidden = !this.perimeterEvent || this.scene.isUnavailable();
    if (this.webDock.hidden) this.webDock.open = false;
    if (this.perimeterEvent && !this.webDock.hidden
      && this.perimeter.dataset.searchId !== String(this.perimeterEvent.id)) {
      this.perimeter.dataset.searchId = String(this.perimeterEvent.id);
      this.webCount.textContent = String(this.perimeterEvent.sources.length);
      this.perimeter.replaceChildren(element('span', 'evidence-perimeter-title', 'Web sources'),
        ...previewSources(this.perimeterEvent.sources).map(sourceLink));
    }
    if (!this.detail.hidden) this.renderDetail(displayed);
    this.syncProjection();
  }

  private renderDetail(displayed: Map<Layer, Plate>): void {
    const section = this.view === 'section';
    this.detail.setAttribute('aria-label', section ? 'Context cross-section' : 'Evidence desk');
    if (this.agent) this.detail.setAttribute('aria-description', `Evidence for ${this.agent.name}`);
    this.heading.textContent = section ? this.agent?.name ?? '' : 'Evidence';
    this.switchView.textContent = 'Inspect';
    this.switchView.hidden = !section;
    const search = this.pinned ? this.pinned.search : this.agent ? this.searches.get(this.agent.id) : undefined;
    this.pin.textContent = this.pinned ? 'Unpin' : 'Pin';
    this.pin.setAttribute('aria-label', 'Pin evidence');
    this.pin.setAttribute('aria-pressed', String(Boolean(this.pinned)));
    this.pin.disabled = displayed.size === 0 && !search;
    const previousScroll = this.plates.scrollTop;
    const active = document.activeElement;
    const activeRow = active instanceof HTMLElement && this.plates.contains(active)
      ? active.closest<HTMLElement>('.evidence-plate') : null;
    const activeLayer = activeRow?.dataset.layer as Layer | undefined;
    const activeControl = active?.classList.contains('evidence-layer-open');
    const openDisclosures = new Set(
      Array.from(this.plates.querySelectorAll<HTMLDetailsElement>('details[open]'), (item) => item.dataset.detail),
    );
    const sources = search ? this.renderSources(search, openDisclosures) : undefined;
    const rows = new Map<Layer, HTMLElement>();
    const context = displayed.get('context');
    const tool = displayed.get('tool');
    const request = displayed.get('request');
    const retainedFrom = context?.sourceEventId;
    const fromWeb = retainedFrom !== undefined && search?.relatedIds.includes(retainedFrom);
    const fromTool = retainedFrom !== undefined && retainedFrom === tool?.id;
    const carriesEdit = context !== undefined && request?.sourceEventId === context.id;
    this.scene.setDeskContext(Boolean(context), fromWeb ? 'web' : fromTool ? 'tool' : undefined);

    for (const layer of layers) {
      const plate = displayed.get(layer);
      if (!plate) continue;
      const row = element('article', 'evidence-plate');
      row.dataset.layer = layer;
      row.tabIndex = -1;
      const title = plate.heading ?? labels[layer];
      const header = element('header', 'evidence-plate-head');
      header.append(element('h3', 'evidence-plate-name', title),
        element('span', 'evidence-plate-meta', plate.layer === 'tool' ? plate.title : plate.detail));
      row.append(header);
      const sample = plateExcerpt(plate, context?.text);
      const repeatedEdit = layer === 'request' && carriesEdit && context?.text === plate.text;
      if (!repeatedEdit && (plate.text || !plate.before)) {
        row.append(element('pre', 'evidence-value', sample || 'Empty result'));
      }
      if (plate.layer === 'context' && (fromWeb || fromTool)) {
        row.append(element('p', 'evidence-provenance', fromWeb ? 'Retained from web search' : 'Retained from tool result'));
      }
      if (plate.layer === 'request' && carriesEdit) {
        row.append(element('p', repeatedEdit ? 'evidence-provenance evidence-repeat' : 'evidence-provenance',
          'Uses the context edit above'));
      }
      if (repeatedEdit) {
        row.append(this.disclosure('request', 'Request excerpt',
          element('pre', 'evidence-value', plate.text), openDisclosures));
      }
      if (plate.before) {
        row.append(this.disclosure('before', 'Before edit',
          element('pre', 'evidence-before', plate.before), openDisclosures));
      }
      if (plate.artifact && this.agent) {
        const open = element('button', 'evidence-artifact', 'Open saved output');
        const agentId = this.agent.id;
        const artifact = plate.artifact;
        open.onclick = () => openArtifactDialog(agentId, artifact);
        row.append(open);
      } else if (sample !== plate.text) {
        row.append(this.disclosure('result', 'Full tool result',
          element('pre', 'evidence-value', plate.text), openDisclosures));
      }
      if (!section) {
        const record = element('button', 'evidence-artifact', 'Full record ↗');
        record.dataset.action = 'event';
        record.dataset.eventId = String(plate.id);
        row.append(record);
      }
      if (section) {
        const inspect = element('button', 'evidence-layer-open', '↗');
        inspect.setAttribute('aria-label', `Inspect ${title.toLowerCase()}`);
        inspect.title = `Inspect ${title.toLowerCase()} at the desk`;
        inspect.onclick = () => this.inspectLayer(layer);
        row.append(inspect);
      }
      rows.set(layer, row);
    }

    const independent = [sources, ...rows.values()].filter((row): row is HTMLElement => row !== undefined);
    // Draw a continuous rail only when saved event references connect the displayed excerpts.
    this.deskRecord = section ? undefined : rows.get('context');
    if (!section && (fromWeb || fromTool || carriesEdit)) {
      const chain = element('div', 'evidence-chain');
      const chainSource = fromWeb ? sources : fromTool ? rows.get('tool') : undefined;
      const connected = [chainSource, rows.get('context'), carriesEdit ? rows.get('request') : undefined]
        .filter((row): row is HTMLElement => row !== undefined);
      chain.append(...connected);
      this.plates.replaceChildren(chain, ...independent.filter((row) => !connected.includes(row)));
    } else {
      this.plates.replaceChildren(...independent);
    }
    if (!independent.length) this.plates.append(element('p', 'evidence-empty', 'No recorded evidence for this run.'));
    this.plates.scrollTop = previousScroll;
    const nextRow = activeLayer ? rows.get(activeLayer) : undefined;
    if (activeControl) nextRow?.querySelector<HTMLButtonElement>('.evidence-layer-open')?.focus({ preventScroll: true });
    else if (activeRow && activeRow === active) nextRow?.focus({ preventScroll: true });
  }

  private inspectLayer(layer: Layer): void {
    this.setView('desk');
    const row = this.plates.querySelector<HTMLElement>(`.evidence-plate[data-layer="${layer}"]`);
    if (!row) return;
    if (layer === 'request') {
      const request = row.querySelector<HTMLDetailsElement>('details[data-detail="request"]');
      if (request) request.open = true;
    }
    row.scrollIntoView({ block: 'nearest' });
    row.focus({ preventScroll: true });
  }

  private renderSources(search: Search, open: Set<string | undefined>): HTMLElement {
    const links = element('nav', 'evidence-sources');
    links.setAttribute('aria-label', 'Recorded web sources');
    const sources = previewSources(search.sources);
    const frame = element('div', 'evidence-source-frame');
    frame.append(...sources.slice(0, 2).map(sourceLink));
    links.append(element('h3', 'evidence-plate-name', 'Web sources'), frame);
    const remaining = sources.slice(2);
    if (remaining.length) {
      const list = element('div', 'evidence-source-list');
      list.append(...remaining.map(sourceLink));
      links.append(this.disclosure('sources', `More sources (${remaining.length})`, list, open));
    }
    return links;
  }

  private disclosure(key: string, title: string, child: HTMLElement, open: Set<string | undefined>): HTMLDetailsElement {
    const details = element('details', 'evidence-disclosure');
    details.dataset.detail = key;
    details.open = open.has(key);
    details.append(element('summary', '', title), child);
    return details;
  }

  private syncProjection = (): void => {
    const projectsLayers = this.view === 'section' && this.root.clientWidth >= 650 && !this.scene.isUnavailable();
    if (!projectsLayers) this.root.classList.remove('projected');
    const deskVisible = this.view === 'desk' && this.root.clientWidth >= 780 && !this.scene.isUnavailable();
    this.deskAgent.hidden = !deskVisible || !this.agent;
    this.deskContext.hidden = !deskVisible || !this.deskRecord;
    if (this.deskContext.hidden) this.deskRecordWire.stem.setAttribute('hidden', '');
    this.deskAgentWire.stem.toggleAttribute('hidden', this.deskAgent.hidden);
    this.deskContextWire.stem.toggleAttribute('hidden', this.deskContext.hidden);
    if (this.view !== 'orbit') {
      this.transfer.hidden = true;
      this.transferWire.stem.setAttribute('hidden', '');
    }
    if (!this.frame && (!this.webDock.hidden || !this.shared.hidden || deskVisible || projectsLayers)) {
      this.frame = requestAnimationFrame(this.track);
    }
  };

  private track = (): void => {
    this.frame = 0;
    const column = this.shared.hidden ? undefined : this.placeColumn();
    this.placeTransfer(this.compactViewport.matches, [column, ...this.scene.projectLabelBoxes()]);
    if (!this.deskAgent.hidden) this.placeDeskLabel(this.deskAgent, this.deskAgentWire, this.scene.projectSelected(), false);
    if (!this.deskContext.hidden) {
      const context = this.scene.projectDeskContext();
      this.placeDeskLabel(this.deskContext, this.deskContextWire, context, true);
      this.placeDeskRecord(context);
    }
    if (this.view === 'section') this.placeLayers();
    this.syncProjection();
  };

  private placeTransfer(docked: boolean, occupied: (PaneBox | undefined)[]): PaneBox | undefined {
    const transfer = this.scene.projectPeerTransfer();
    const event = transfer ? String(transfer.id) : '';
    const reading = !this.transfer.hidden && this.openTransfer === document.activeElement && this.view === 'orbit';
    const holding = reading && this.openTransfer.dataset.eventId !== event;
    this.transfer.hidden = !transfer && !holding;
    this.transferWire.stem.toggleAttribute('hidden', docked || holding || !transfer);
    if (holding) {
      this.transfer.style.opacity = '1';
      return;
    }
    if (!transfer) return;
    if (this.openTransfer.dataset.eventId !== event) {
      const color = `#${peerTransferColors[transfer.kind].toString(16)}`;
      this.openTransfer.dataset.eventId = event;
      this.openTransfer.setAttribute('aria-label', `Inspect ${transfer.kind.toLowerCase()} from ${transfer.sender} to ${transfer.recipient}`);
      this.transfer.style.setProperty('--transfer-color', color);
      this.transferWire.stem.style.setProperty('--transfer-color', color);
      const preview = element('span', 'evidence-preview', Array.from(transfer.text.trim()).slice(0, 250).join(''));
      preview.id = 'transfer-preview';
      this.openTransfer.replaceChildren(
        element('span', 'evidence-peer-route', `${transfer.sender} → ${transfer.recipient}`),
        element('span', 'evidence-peer-kind', transfer.kind),
        preview,
      );
    }
    this.transfer.style.opacity = reading ? '1' : String(transfer.opacity);
    this.transferWire.stem.style.opacity = String(transfer.opacity);
    if (docked) {
      this.transfer.style.removeProperty('transform');
      this.transfer.style.removeProperty('visibility');
      return;
    }
    const {x,y} = transfer.anchor;
    const width = this.transfer.offsetWidth, height = this.transfer.offsetHeight;
    const left = Math.max(8,Math.min(this.root.clientWidth-width-8,x-width/2));
    const top = resolvePaneTop({left,top:y-height-36,width,height},occupied,100,
      this.root.clientHeight-height-42,this.paneTops.get(this.transfer));
    this.transfer.style.visibility = top === undefined ? 'hidden' : 'visible';
    this.transferWire.stem.toggleAttribute('hidden',top === undefined);
    if (top === undefined) return;
    this.paneTops.set(this.transfer,top);
    this.transfer.style.transform = `translate3d(${left}px,${top}px,0)`;
    this.transferWire.line.setAttribute('d',`M${x},${y} L${left+width/2},${top > y ? top : top+height}`);
    return { left, top, width, height };
  }

  private placeLayers(): void {
    const points = this.scene.projectEvidenceLayers();
    const projected = this.root.clientWidth >= 650 && points.length === layers.length;
    this.root.classList.toggle('projected', projected);
    if (!projected) return;
    for (const card of this.plates.querySelectorAll<HTMLElement>('.evidence-plate')) {
      const point = points[layers.indexOf(card.dataset.layer as Layer)];
      card.style.setProperty('--plate-x', `${point.x}px`);
      card.style.setProperty('--plate-y', `${point.y}px`);
      card.style.setProperty('--plate-angle', `${Math.max(-0.2, Math.min(point.angle, 0.2))}rad`);
      card.style.setProperty('--plate-width', `${Math.min(point.width * 0.91, this.root.clientWidth - 36)}px`);
      card.style.setProperty('--plate-height', `${point.height}px`);
    }
  }

  private placeDeskLabel(
    label: HTMLElement, wire: ReturnType<typeof linePath>, point: { x: number; y: number } | null, right: boolean,
  ): void {
    const laneEnd = this.detail.offsetLeft - label.offsetWidth - 14;
    const visible = Boolean(point && point.x < this.detail.offsetLeft && laneEnd >= 16);
    label.style.visibility = wire.stem.style.visibility = visible ? 'visible' : 'hidden';
    if (!visible || !point) return;
    const left = Math.max(16, Math.min(laneEnd, point.x + (right ? 24 : -label.offsetWidth - 24)));
    const top = Math.max(62, point.y - (right ? 116 : 156));
    const edge = right ? left + 10 : left + label.offsetWidth - 10;
    const bottom = top + label.offsetHeight;
    label.style.transform = `translate3d(${left}px,${top}px,0)`;
    wire.line.setAttribute('d', `M${point.x},${point.y} L${edge},${bottom + 12} V${bottom}`);
  }

  private placeDeskRecord(point: Point | null): void {
    const wire = this.deskRecordWire;
    if (!point || !this.deskRecord) {
      wire.stem.setAttribute('hidden', '');
      return;
    }
    const rowTop = this.deskRecord.getBoundingClientRect().top;
    const scrollArea = this.plates.getBoundingClientRect();
    const portY = rowTop + 11;
    const end = this.detail.offsetLeft - 4;
    const visible = portY >= scrollArea.top && portY <= scrollArea.bottom && point.x < end - 18;
    wire.stem.toggleAttribute('hidden', !visible);
    if (!visible) return;
    const y = portY - this.root.getBoundingClientRect().top;
    const turn = end - 18;
    const lead = Math.min(18, (turn - point.x) / 2);
    wire.line.setAttribute('d', `M${point.x},${point.y} H${turn - lead} Q${turn},${point.y} ${turn},${y} H${end}`);
    this.deskPort.setAttribute('cx', String(end));
    this.deskPort.setAttribute('cy', String(y));
  }

  private placeColumn(): PaneBox | undefined {
    const point = this.scene.projectColumnBase();
    this.shared.style.visibility = point ? 'visible' : 'hidden';
    if (!point) return;
    const write = this.scene.projectSharedWrite();
    if (write) this.shared.dataset.sharedKey = write.note.key;
    else delete this.shared.dataset.sharedKey;
    const width = this.shared.offsetWidth, height = this.shared.offsetHeight;
    const left = Math.max(6, Math.min(this.root.clientWidth - width - 6, point.x - width / 2));
    const top = Math.min(this.root.clientHeight - height - 8, point.y + 18);
    this.shared.style.transform = `translate3d(${left}px,${top}px,0)`;
    return { left, top, width, height };
  }

  dispose(): void {
    document.removeEventListener('keydown', this.keydown);
    this.compactViewport.removeEventListener('change', this.syncProjection);
    this.resize.disconnect();
    cancelAnimationFrame(this.frame);
  }
}
