import { expect, test } from '@playwright/test';
import { type Mesh, type MeshBasicMaterial, Texture, Vector3 } from 'three';
import { layoutOrbitLabels, type OrbitAnchor } from '../src/orbit-labels';
import type { PaneBox } from '../src/orbit-readout-placement';
import { SharedShelves } from '../src/shared-shelves';

function anchor(id: string, x: number, y: number, priority = 0): OrbitAnchor {
  return { id, x, y, priority, radius: 48, color: '#fff' };
}

const viewport = {
  width: 1000, height: 660, top: 100, readout: { width: 160, height: 36 },
  controls: [{ left: 838, top: 610, width: 162, height: 50 }],
};
const column = { left: 435, top: 195, width: 130, height: 310 };
const footing = { x: 500, y: 505 };
const size = { width: 142, height: 44 };

test('a label follows its crystal below the glow and holds its route near the column', () => {
  const place = (x: number, previous?: PaneBox) => layoutOrbitLabels(
    [anchor('agent', x, 305, 2)], footing, column, viewport, () => ({ ...size, previous }),
  ).get('agent')!.box;
  const free = place(190);
  expect(free.left + free.width / 2).toBe(190);
  expect(free.top).toBeGreaterThan(305 + 48);
  const left = place(485, free);
  expect(left.left + left.width).toBeLessThan(column.left);
  expect(place(501, left)).toEqual(left);
  expect(place(770, left).left).toBeGreaterThan(column.left + column.width);
});

test('the selected label and alerts take precedence during a full orbit', () => {
  const previous = new Map<string, PaneBox>();
  for (let degrees = 0; degrees < 360; degrees += 3) {
    const agents = Array.from({ length: 8 }, (_, index) => {
      const angle = (degrees + index * 45) * Math.PI / 180;
      return anchor(String(index), 500 + 305 * Math.cos(angle), 330 + 118 * Math.sin(angle),
        index === 7 ? 2 : index === 6 ? 1 : 0);
    });
    const labels = layoutOrbitLabels(agents, footing, column, viewport,
      (id) => ({ ...size, previous: previous.get(id) }));
    expect([...labels.keys()].slice(0, 2)).toEqual(['7', '6']);
    const occupied = [column, { left: 420, top: 523, width: 160, height: 36 }];
    previous.clear();
    for (const [id, { box }] of labels) {
      expect(box.top >= viewport.top && box.top + box.height < viewport.height).toBe(true);
      expect(box.left > 0 && box.left + box.width < viewport.width).toBe(true);
      expect(occupied.some(b => b.left < box.left + box.width && b.left + b.width > box.left &&
        b.top < box.top + box.height && b.top + b.height > box.top)).toBe(false);
      occupied.push(box);
      previous.set(id, box);
    }
  }
});

test('phone labels fit beside the shared notes button without covering another agent', () => {
  const labels = layoutOrbitLabels([
    { ...anchor('vega', 315, 196, 2), radius: 41 },
    { ...anchor('orion', 250, 113), radius: 25 },
    { ...anchor('atlas', 72, 167), radius: 28 },
  ], { x: 195, y: 253 }, { left: 170, width: 50, top: 145, height: 108 }, {
    width: 390, height: 388, top: 8, readout: { width: 132, height: 32 },
    controls: [{ left: 326, top: 356, width: 59, height: 28 }],
  }, id => id === 'vega' ? { width: 102, height: 52 } : { width: 55, height: 24 });
  expect(labels.size).toBe(3);
  const vega = labels.get('vega')!.box;
  expect(vega.left).toBeGreaterThan(261);
  expect(vega.top).toBeGreaterThan(237);
});

test('a crowded phone view retains selection and excludes agents outside the viewport', () => {
  const labels = layoutOrbitLabels([
    anchor('offscreen', -60, 90), ...Array.from({ length: 12 }, (_, i) => anchor(String(i), 210, 120)),
    anchor('selected', 210, 120, 2),
  ], { x: 180, y: 245 }, { left: 150, top: 100, width: 60, height: 145 },
  { width: 360, height: 330, top: 8 }, () => ({ width: 96, height: 40 }));
  expect(labels.has('selected')).toBe(true);
  expect(labels.has('offscreen')).toBe(false);
  expect(labels.size).toBeLessThan(13);
});

test('shelves prioritize the active mission and never pulse for unrelated notes', () => {
  const shelves = new SharedShelves(new Texture());
  const notes = Array.from({ length: 12 }, (_, i) => ({
    key: String(i), text: 'Saved finding', revision: 1, owner: 'peer', run_id: i < 10 ? 'old' : 'worker',
  }));
  const point = new Vector3();
  shelves.updateNotes(notes, new Set(['lead', 'worker']));
  expect(shelves.projectKey('11', point)).toBe(true);
  expect(shelves.projectKey('9', point)).toBe(false);
  shelves.publish(notes[9], 1, 10);
  expect(shelves.render(1.2, 1, false)).toBe(0);
  const opacity = (index: number) => ((shelves.group.children[index].children[0] as Mesh).material as MeshBasicMaterial).opacity;
  expect(opacity(0)).toBeGreaterThan(opacity(2));
  shelves.publish(notes[10], 2, 11);
  expect(shelves.render(2.1, 1, false)).toBeGreaterThan(0);
  shelves.updateNotes(notes, new Set(['old']));
  expect(shelves.currentWrite(2.2)).toBeUndefined();
  expect(shelves.projectKey('11', point)).toBe(false);
});
