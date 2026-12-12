import { resolvePaneTop, type PaneBox } from './orbit-readout-placement';

export type AgentLabel = { id: string; name: string; activity: string };
export type OrbitAnchor = { id: string; x: number; y: number; radius: number; color: string; priority: number };
type Point = { x: number; y: number };
type Viewport = {
  width: number; height: number; top: number;
  readout?: { width: number; height: number };
  controls?: PaneBox[];
};

const clamp = (n: number, low: number, high: number) => Math.min(high, Math.max(n, low));

/** Prefer the space below the crystal. Keep a clear route when two sides are equally close. */
function placeOrbitLabel(
  anchor: OrbitAnchor, width: number, height: number, view: Viewport, column: PaneBox,
  occupied: PaneBox[], previous?: PaneBox,
): PaneBox | undefined {
  const { x, y, radius } = anchor;
  if (x < 0 || x > view.width || y < 0 || y > view.height || !width || !height) return;
  const left = x - width / 2;
  const top = y + radius + 11;
  const maxTop = view.height - height - 8;
  const options = [left, column.left - width - 11, column.left + column.width + 11,
    x - radius - width - 11, x + radius + 11];
  if (previous) options.push(previous.left);
  for (const other of occupied) {
    if (other.top > top + height + 10 || other.top + other.height < top - 10) continue;
    if (Math.abs(other.left - width - left) < 80) options.push(other.left - width - 11);
    if (Math.abs(other.left + other.width - left) < 80) options.push(other.left + other.width + 11);
  }
  let best: PaneBox | undefined;
  let score = Infinity;
  for (const start of new Set(options)) {
    const box = { left: clamp(start, 8, view.width - width - 8), top: Math.min(top, maxTop), width, height };
    // These small labels can also slide sideways. Only resolve vertically for actual crossings.
    const crossing = occupied.filter((b) => box.left + width + 10 >= b.left && box.left <= b.left + b.width + 10);
    const resolved = resolvePaneTop(box, crossing, view.top, maxTop);
    if (resolved === undefined) continue;
    box.top = resolved;
    const distance = Math.hypot(box.left - left, box.top - top);
    const travel = previous ? Math.hypot(box.left - previous.left, box.top - previous.top) : 0;
    const cost = distance + Math.min(95, travel * 0.75);
    if (cost < score) {
      score = cost;
      best = box;
      if (cost < 1) break;
    }
  }
  return best;
}

/** Two bands allow labels into empty corners of the projected crystal. */
function silhouette({ x, y, radius }: OrbitAnchor) {
  return [
    { left: x - radius * 0.86, top: y - radius * 0.65, width: radius * 1.72, height: radius * 1.30 },
    { left: x - radius * 0.50, top: y - radius, width: radius, height: radius * 2 },
  ];
}

export function layoutOrbitLabels(
  anchors: readonly OrbitAnchor[], base: Point, column: PaneBox, view: Viewport,
  measure: (id: string) => { width: number; height: number; previous?: PaneBox } | undefined,
) {
  const { width, height, readout, controls = [] } = view;
  const occupied = [column, ...controls];
  if (readout) occupied.push({
    ...readout, left: clamp(base.x - readout.width / 2, 6, width - readout.width - 6),
    top: Math.min(height - readout.height - 8, base.y + 18),
  });
  const crystals = anchors.flatMap(silhouette);
  const ordered = [...anchors].sort((a, b) => b.priority - a.priority);
  const placed = new Map<string, { box: PaneBox; anchor: OrbitAnchor }>();
  for (const anchor of ordered) {
    const item = measure(anchor.id);
    if (!item) continue;
    const { width: w, height: h } = item;
    const place = (obstacles: PaneBox[]) => placeOrbitLabel(anchor, w, h, view, column, obstacles, item.previous);
    const distance = (box?: PaneBox) => box
      ? Math.hypot(anchor.x - box.left - w / 2, anchor.y - box.top - h / 2) - anchor.radius - h / 2
      : Infinity;
    let box = place(occupied.concat(crystals));
    if (anchor.priority && distance(box) > 65) {
      // In a crowded view allow the glow to overlap a label. Keep each core clear.
      const cores = anchors.map(({ x, y, radius }) => ({
        left: x - radius / 2, top: y - radius / 2, width: radius, height: radius,
      }));
      const near = place(occupied.concat(cores)) ?? (!box ? place(occupied) : undefined);
      if (distance(near) + 20 < distance(box)) box = near;
    }
    if (!box || (!anchor.priority && distance(box) > Math.min(128, width * 0.20))) continue;
    occupied.push(box);
    placed.set(anchor.id, { box, anchor });
  }
  return placed;
}

function createLabel(id: string, root: HTMLElement) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'orbit-label';
  button.dataset.agent = id;
  button.style.visibility = 'hidden';
  const name = document.createElement('strong');
  const activity = document.createElement('span');
  const line = document.createElement('div');
  line.className = 'orbit-leader';
  button.append(name, activity);
  root.append(line, button);
  return { button, name, activity, line, previous: undefined as PaneBox | undefined };
}

function drawLeader(line: HTMLElement, { x, y, radius, color }: OrbitAnchor, box: PaneBox) {
  const dx = clamp(x, box.left, box.left + box.width) - x;
  const dy = clamp(y, box.top, box.top + box.height) - y;
  const distance = Math.hypot(dx, dy);
  line.hidden = distance < 8 || (distance < radius + 17 && Math.abs(box.left + box.width / 2 - x) < box.width * .4);
  if (line.hidden) return;
  line.style.color = color;
  line.style.width = (distance - 4) + 'px';
  line.style.transform = 'translate(' + x + 'px,' + y + 'px) rotate(' +
    Math.atan2(dy, dx) + 'rad)';
}

export class OrbitLabels {
  private root = document.createElement('div');
  private elements = new Map<string, ReturnType<typeof createLabel>>();

  constructor(private canvas: HTMLCanvasElement) {
    this.root.className = 'orbit-labels';
    canvas.after(this.root);
  }

  update(labels: readonly AgentLabel[]) {
    const ids = new Set(labels.map(({ id }) => id));
    for (const [id, { button, line }] of this.elements) {
      if (!ids.has(id)) {
        button.remove();
        line.remove();
        this.elements.delete(id);
      }
    }
    for (const label of labels) {
      const item = this.elements.get(label.id) ?? createLabel(label.id, this.root);
      this.elements.set(label.id, item);
      if (item.name.textContent !== label.name) item.name.textContent = label.name;
      if (item.activity.textContent !== label.activity) item.activity.textContent = label.activity;
      const description = label.name + ' · ' + label.activity;
      if (item.button.title !== description) {
        item.button.title = description;
        item.button.setAttribute('aria-label', description);
      }
    }
  }

  boxes(): PaneBox[] {
    return [...this.elements.values()].flatMap(item => item.previous ? [item.previous] : []);
  }

  hide() {
    if (this.root.hidden) return;
    this.root.hidden = true;
    for (const item of this.elements.values()) item.previous = undefined;
  }

  render(anchors: OrbitAnchor[], base: Point, column: PaneBox, reducedMotion: boolean) {
    if (!anchors.length) return this.hide();
    if (this.root.hidden) this.root.hidden = false;
    const width = this.canvas.clientWidth;
    const height = this.canvas.clientHeight;
    const panel = this.canvas.parentElement!;
    const readout = panel.querySelector<HTMLElement>('.column-readout');
    const controls = Array.from(panel.querySelectorAll<HTMLElement>('.scene-instruments, .orbit-web:not([hidden])'),
      el => ({ left: el.offsetLeft, top: el.offsetTop, width: el.offsetWidth, height: el.offsetHeight }));
    const view = {
      width, height, top: window.innerWidth > 650 ? 100 : 8, controls,
      readout: readout?.offsetWidth ? { width: readout.offsetWidth, height: readout.offsetHeight } : undefined,
    };
    const placed = layoutOrbitLabels(anchors, base, column, view, (id) => {
      const item = this.elements.get(id);
      if (!item) return;
      return { width: item.button.offsetWidth, height: item.button.offsetHeight, previous: item.previous };
    });
    this.root.style.transform = 'translate(' + this.canvas.offsetLeft + 'px,' + this.canvas.offsetTop + 'px)';
    for (const [id, item] of this.elements) {
      const { button, previous, line } = item;
      const placement = placed.get(id);
      item.previous = placement?.box;
      if (!placement) {
        button.style.visibility = 'hidden';
        line.hidden = true;
        continue;
      }
      const { box, anchor } = placement;
      const last = button.style.transform;
      button.style.visibility = 'visible';
      button.style.setProperty('--agent-light', anchor.color);
      const selected = String(anchor.priority === 2);
      if (button.getAttribute('aria-pressed') !== selected) button.setAttribute('aria-pressed', selected);
      button.style.transform = 'translate3d(' + box.left + 'px,' + box.top + 'px,0)';
      if (!reducedMotion && previous && Math.hypot(box.left - previous.left, box.top - previous.top) > 28) {
        // When a route closes, fade across the obstacle instead of dragging text through it.
        button.animate([
          { transform: last, opacity: 1 }, { transform: last, opacity: 0, offset: 0.35 },
          { transform: button.style.transform, opacity: 0, offset: 0.55 }, { opacity: 1 },
        ], { duration: 200 });
      }
      drawLeader(line, anchor, box);
    }
  }

  dispose() { this.root.remove(); }
}
