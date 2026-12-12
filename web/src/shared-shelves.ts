import * as THREE from 'three';
import type { SharedEntry, SwarmEvent } from './types';

const flashSeconds = 4.2;

export function publishedNote(event: SwarmEvent): SharedEntry | undefined {
  const entry = event.payload.entry;
  if (event.kind !== 'shared.write' || !entry || typeof entry !== 'object') return;
  const note = entry as Partial<SharedEntry>;
  if (typeof note.key !== 'string' || !note.key || typeof note.text !== 'string'
    || (note.owner !== null && typeof note.owner !== 'string')
    || typeof note.revision !== 'number' || !Number.isInteger(note.revision) || note.revision < 1) return;
  return { key: note.key, text: note.text, owner: note.owner, revision: note.revision, run_id: note.run_id };
}

type Write = { note: SharedEntry; time: number; eventId: number };

/** Each saved note has a physical face. Its key also anchors transfers and selection. */
export class SharedShelves {
  readonly group = new THREE.Group();
  selectedKey?: string;
  hoveredKey?: string;
  private slots: ReturnType<SharedShelves['makeSlot']>[] = [];
  private plates: THREE.Mesh[] = [];
  private index = new Map<string, number>();
  private notes: SharedEntry[] = [];
  private missionRuns?: ReadonlySet<string>;
  private writes = new Map<string, Write>();
  private face: THREE.ExtrudeGeometry;
  private trim: THREE.BufferGeometry;

  constructor(private texture: THREE.Texture) {
    const profile = new THREE.Shape();
    profile.moveTo(-0.42, -0.22);
    profile.lineTo(-0.35, -0.32);
    profile.lineTo(0.42, -0.32);
    profile.lineTo(0.42, 0.18);
    profile.lineTo(0.32, 0.32);
    profile.lineTo(-0.42, 0.32);
    profile.closePath();
    this.face = new THREE.ExtrudeGeometry(profile, { depth: 0.11, bevelEnabled: false });
    const position = this.face.getAttribute('position');
    const normal = this.face.getAttribute('normal');
    const colors = [];
    for (let i = 0; i < position.count; i++) {
      const light = normal.getZ(i) < 0.5 ? 1.2 : 0.19 + position.getY(i) * 0.25 - position.getX(i) * 0.18;
      colors.push(light, light, light);
    }
    this.face.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
    const points: THREE.Vector3[] = [];
    const outline = profile.getPoints();
    for (let i = 1; i < outline.length; i++) {
      for (const point of [outline[i - 1], outline[i]]) points.push(new THREE.Vector3(point.x, point.y, 0.115));
    }
    // The folded corner and three strokes identify the object at a small scale.
    for (const [x, y, endX, endY] of [
      [0.29, 0.32, 0.29, 0.15], [0.29, 0.15, 0.42, 0.15],
      [-0.30, 0.15, 0.14, 0.15], [-0.30, 0, 0.30, 0], [-0.30, -0.15, 0.02, -0.15],
    ]) points.push(new THREE.Vector3(x, y, 0.115), new THREE.Vector3(endX, endY, 0.115));
    this.trim = new THREE.BufferGeometry().setFromPoints(points);
  }

  private inMission(note: SharedEntry): boolean {
    return !this.missionRuns || Boolean(note.run_id && this.missionRuns.has(note.run_id));
  }

  updateNotes(notes: readonly SharedEntry[], missionRuns?: ReadonlySet<string>): void {
    this.missionRuns = missionRuns;
    this.notes = [...notes.filter(n => this.inMission(n)), ...notes.filter(n => !this.inMission(n))];
    this.index.clear();
    const columns = Math.max(1, Math.ceil(Math.sqrt(notes.length / 7)));
    const rows = Math.ceil(notes.length / columns);
    const spacing = Math.min(0.98, 3.65 / rows);
    const scale = Math.min(1 / columns, spacing / 0.81);
    this.notes.forEach((note, i) => {
      this.index.set(note.key, i);
      if (!this.slots[i]) this.slots.push(this.makeSlot());
      this.slots[i].plate.name = note.key;
      const group = this.slots[i].group;
      const row = Math.floor(i / columns);
      const count = Math.min(columns, notes.length - row * columns);
      group.position.set((i % columns - (count - 1) / 2) * 0.94 / columns,
        ((rows - 1) / 2 - row) * spacing - 0.04, 0);
      group.scale.set(scale, Math.min(spacing / 0.81, scale * 1.22), scale);
    });
    while (this.slots.length > notes.length) {
      const slot = this.slots.pop()!;
      this.plates.pop();
      this.group.remove(slot.group);
      slot.plate.material.dispose();
      slot.rim.material.dispose();
      slot.glow.material.dispose();
    }
    for (const [key, write] of this.writes) {
      const current = this.notes[this.index.get(key) ?? -1];
      if (!current || current.revision !== write.note.revision || !this.inMission(current)) this.writes.delete(key);
    }
  }

  publish(note: SharedEntry, time: number, eventId: number): void {
    const saved = this.notes[this.index.get(note.key) ?? -1];
    if (!saved || saved.revision !== note.revision || !this.inMission(saved)) return;
    this.writes.set(note.key, { note: saved, time, eventId });
  }

  currentWrite(time: number) {
    let latest: Write | undefined;
    for (const [key, write] of this.writes) {
      if (time - write.time >= flashSeconds) this.writes.delete(key);
      else if (!latest || write.eventId > latest.eventId) latest = write;
    }
    if (latest) return { ...latest, strength: 1 - (time - latest.time) / flashSeconds };
  }

  pick(ray: THREE.Raycaster): string | undefined {
    return ray.intersectObjects(this.plates, false)[0]?.object.name;
  }

  projectKey(key: string, target: THREE.Vector3): boolean {
    const index = this.index.get(key);
    if (index === undefined) return false;
    this.slots[index].group.getWorldPosition(target);
    return true;
  }

  render(time: number, fade: number, reducedMotion: boolean): number {
    const latest = this.currentWrite(time);
    this.slots.forEach(({ plate, rim, glow }, i) => {
      const note = this.notes[i];
      const write = this.writes.get(note.key);
      const selected = note.key === this.selectedKey;
      const hovered = note.key === this.hoveredKey;
      const strength = write ? (reducedMotion ? 0.6 : 1 - (time - write.time) / flashSeconds) : 0;
      const light = selected || hovered || this.inMission(note) ? fade : fade * 0.42;
      const color = selected ? 0xffcc66 : hovered ? 0xffffff : 0x63ecff;
      plate.material.color.setHex(selected ? 0xff9f2d : hovered ? 0x85faff : 0x077eaa);
      plate.material.opacity = 0.80 * light;
      rim.material.color.setHex(color).lerp(white, strength);
      rim.material.opacity = light;
      glow.material.color.setHex(color);
      glow.material.opacity = (0.27 + strength * 0.63 + (selected || hovered ? 0.40 : 0)) * light;
      glow.scale.set(1.32 + strength * 0.34, 0.98 + strength * 0.44, 1);
    });
    return latest ? (reducedMotion ? 0.60 : latest.strength) : 0;
  }

  private makeSlot() {
    const group = new THREE.Group();
    const base = { transparent: true, depthWrite: false, toneMapped: false };
    const plate = new THREE.Mesh(this.face, new THREE.MeshBasicMaterial({ ...base, vertexColors: true }));
    const rim = new THREE.LineSegments(this.trim, new THREE.LineBasicMaterial(base));
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      ...base, map: this.texture, blending: THREE.AdditiveBlending,
    }));
    group.rotation.y = -0.24;
    glow.position.z = 0.13;
    rim.renderOrder = 1;
    this.plates.push(plate);
    group.add(plate, rim, glow);
    this.group.add(group);
    return { group, plate, rim, glow };
  }
}

const white = new THREE.Color(0xffffff);
