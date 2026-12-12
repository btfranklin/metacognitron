import * as THREE from 'three';
import type { SharedEntry, SwarmEvent } from './types';

const capacity = 7;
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

/** A shelf represents one saved note. Layout stays stable until the board changes. */
export class SharedShelves {
  readonly group = new THREE.Group();
  private slots: ReturnType<SharedShelves['makeSlot']>[];
  private notes: readonly SharedEntry[] = [];
  private missionRuns?: ReadonlySet<string>;
  private visible: readonly SharedEntry[] = [];
  private lastWrite?: { note: SharedEntry; time: number; eventId: number };

  constructor(texture: THREE.Texture) {
    const plate = new THREE.CylinderGeometry(0.46, 0.50, 0.029, 8);
    const lip = new THREE.TorusGeometry(0.48, 0.009, 5, 8);
    this.slots = Array.from({ length: capacity }, () => this.makeSlot(plate, lip, texture));
    this.layout();
  }

  private inMission(note: SharedEntry): boolean {
    return !this.missionRuns || Boolean(note.run_id && this.missionRuns.has(note.run_id));
  }

  updateNotes(notes: readonly SharedEntry[], missionRuns?: ReadonlySet<string>): void {
    this.notes = notes;
    this.missionRuns = missionRuns;
    if (this.lastWrite && !this.inMission(this.lastWrite.note)) this.lastWrite = undefined;
    this.layout();
  }

  publish(note: SharedEntry, time: number, eventId: number): void {
    if (!this.inMission(note)) return;
    this.lastWrite = { note, time, eventId };
    this.layout();
  }

  currentWrite(time: number) {
    const write = this.lastWrite;
    if (!write || time - write.time > flashSeconds) return undefined;
    const note = this.notes.find((entry) => entry.key === write.note.key && entry.revision === write.note.revision);
    if (note) return { note, eventId: write.eventId, strength: Math.max(0, 1 - (time - write.time) / flashSeconds) };
  }

  projectKey(key: string, target: THREE.Vector3): boolean {
    const index = this.visible.findIndex((note) => note.key === key);
    if (index < 0) return false;
    this.slots[index].group.getWorldPosition(target);
    return true;
  }

  render(time: number, fade: number, reducedMotion: boolean): number {
    const write = this.currentWrite(time);
    const writeEnergy = write ? (reducedMotion ? 0.60 : write.strength) : 0;
    this.slots.forEach(({ group, plate, rim, glow }, index) => {
      if (!group.visible) return;
      const strength = write?.note.key === this.visible[index]?.key ? writeEnergy : 0;
      const light = this.inMission(this.visible[index]) ? fade : fade * 0.23;
      plate.material.opacity = (0.15 + strength * 0.48) * light;
      rim.material.opacity = (0.43 + strength * 0.57) * light;
      glow.material.opacity = (0.35 + strength * 0.65) * light;
      glow.scale.set(1.04 + strength * 0.28, 0.23 + strength * 0.19, 1);
    });
    return writeEnergy;
  }

  private layout(): void {
    const latest = this.lastWrite && this.notes.find((note) => note.key === this.lastWrite?.note.key &&
      note.revision === this.lastWrite.note.revision && this.inMission(note));
    const visible = this.notes.filter((note) => this.inMission(note)).slice(0, capacity);
    if (visible.length < capacity && this.missionRuns) {
      visible.push(...this.notes.filter((note) => !this.inMission(note)).slice(0, capacity - visible.length));
    }
    if (latest && !visible.includes(latest)) visible[visible.length - 1] = latest;
    this.visible = visible;
    this.slots.forEach(({ group }, index) => {
      group.visible = index < visible.length;
      group.position.y = (index - (visible.length - 1) / 2) * 0.51;
    });
  }

  private makeSlot(plateGeometry: THREE.BufferGeometry, rimGeometry: THREE.BufferGeometry, texture: THREE.Texture) {
    const material = (color: number) => new THREE.MeshBasicMaterial({
      color, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
    });
    const group = new THREE.Group();
    const plate = new THREE.Mesh(plateGeometry, material(0xffa457));
    const rim = new THREE.Mesh(rimGeometry, material(0xffd7a1));
    rim.rotation.x = -Math.PI / 2;
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      color: 0xffa24b, map: texture, transparent: true, depthWrite: false,
      blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    group.add(plate, rim, glow);
    this.group.add(group);
    return { group, plate, rim, glow };
  }
}
