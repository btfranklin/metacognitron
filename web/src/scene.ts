import * as THREE from 'three';
import { ConvexGeometry } from 'three/addons/geometries/ConvexGeometry.js';
import {
  crystalCoreMaterial, crystalInnerMaterial, crystalNoise, cutFaceGeometry, deskPedestal, deskWall,
  floorHeight, observatoryFloor, plateGeometry, plateHalfDepth, plateHalfWidth,
  plateSurfaceHeight, sectionCrystalMaterial, sectionDisplacement, sectionGlassMaterial,
} from './optics';
import { observatoryRoom } from './observatory-room';
import { agentPositions, firstAgentPosition, orbitAimY, orbitRise, orbitSphereDistance } from './orbit-framing';
import { OrbitLabels, type AgentLabel, type OrbitAnchor } from './orbit-labels';
import './orbit-labels.css';
import { peerTransfer, peerTransferColors, type PeerTransfer } from './peer-transfer';
import { displayModel, modelColor, shapeForAgent, type AgentShape } from './agent-appearance';
import { notePlasma } from './note-plasma';
import { SelectionPlasma } from './plasma';
import { gatewayRadius, reportsWebReturn, webGateway } from './web-gateway';
import { SharedShelves } from './shared-shelves';
import type { Agent, SharedEntry, SwarmEvent } from './types';

type HitTarget = AgentForm | 'column' | { noteKey: string };
type AgentForm = {
  edit?: EditFragments;
  root: THREE.Group;
  visual: THREE.Group;
  shape: AgentShape;
  body: THREE.Mesh;
  material: THREE.ShaderMaterial;
  edges: THREE.LineSegments;
  core: THREE.Group;
  coreBody: THREE.Mesh<THREE.PlaneGeometry, THREE.ShaderMaterial>;
  inner: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>;
  halo: THREE.Sprite;
  plates: THREE.Mesh<THREE.ExtrudeGeometry, THREE.ShaderMaterial>[];
  sectionShell: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>;
  cutFaces: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>;
  opening: number;
  interior: THREE.Points;
  plasma: SelectionPlasma;
  agent: Agent;
  base: THREE.Vector3;
  position: THREE.Vector3;
  arrival: number;
  phase: number;
  selection: number;
  color: THREE.Color;
};
type SceneView = 'orbit' | 'desk' | 'section';
const columnFootY = -2.14;
const crystalRadius = 0.375;
const orbitScaleBase = 1.94;
const selectedGrowth = 0.53;
const defaultYaw = -0.08;

type BeamTarget = 'column' | 'web' | 'peer';
type Beam = {
  target: BeamTarget;
  duration: number;
  line: THREE.Line<THREE.BufferGeometry, THREE.LineBasicMaterial>;
  glow: THREE.Points<THREE.BufferGeometry, THREE.PointsMaterial>;
  particles: THREE.Points<THREE.BufferGeometry, THREE.PointsMaterial>;
  curve: THREE.QuadraticBezierCurve3;
  agentId: string;
  runId: Agent['run_id'];
  requestId?: string;
  peer?: PeerTransfer;
  noteKey?: string;
  plasma?: ReturnType<typeof notePlasma>;
  inward: boolean;
  created: number;
};

/** Show an accepted context change. Gold fragments enter and blue fragments leave. */
class EditFragments {
  private mesh = new THREE.InstancedMesh(new THREE.OctahedronGeometry(0.026),
    new THREE.MeshBasicMaterial({
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false,
    }), 10);
  private change: 'added' | 'removed' | 'revised' = 'added';
  private created = 0;
  private point = new THREE.Vector3();
  private matrix = new THREE.Matrix4();

  constructor(parent: THREE.Group) {
    this.mesh.frustumCulled = false;
    parent.add(this.mesh);
  }

  start(change: typeof this.change, time: number) {
    this.change = change;
    this.created = time;
    this.mesh.visible = true;
    const color = new THREE.Color();
    for (let i = 0; i < this.mesh.count; i++) {
      this.mesh.setColorAt(i, color.setHex(this.outgoing(i) ? 0x8ad6da : 0xffd284));
    }
    this.mesh.instanceColor!.needsUpdate = true;
  }

  private outgoing(index: number) {
    return this.change === 'removed' || (this.change === 'revised' && index % 2 === 0);
  }

  render(time: number, visibility: number, reducedMotion: boolean) {
    if (!this.mesh.visible) return;
    const progress = (time - this.created) / 2.4;
    if (progress >= 1) return this.reset();
    const t = reducedMotion ? 0.42 : progress;
    this.mesh.material.opacity = visibility * Math.sin(Math.PI * t);
    for (let i = 0; i < this.mesh.count; i++) {
      const outward = this.outgoing(i);
      const radius = 0.34 + 0.35 * (outward ? t : 1 - t);
      const angle = (outward ? -1 : 1) * (i * 2.4 + t * 2.8);
      this.point.set(Math.sin(angle) * radius, 0.44 * Math.sin(i * 3.9 + t * 2), Math.cos(angle) * radius);
      this.mesh.setMatrixAt(i, this.matrix.makeRotationZ(angle).setPosition(this.point));
    }
    this.mesh.instanceMatrix.needsUpdate = true;
  }

  reset() { this.mesh.visible = false; }
  dispose() {
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
    this.mesh.dispose();
  }
}

export class SwarmScene {
  private labels?: OrbitLabels;
  private renderer!: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera;
  private view: SceneView = 'orbit';
  private deskAmount = 0;
  private sectionAmount = 0;
  private deskWall!: ReturnType<typeof deskWall>;
  private deskPedestal!: ReturnType<typeof deskPedestal>;
  private deskContext!: ReturnType<SwarmScene['makeDeskContext']>;
  private deskContextAvailable = false;
  private deskContextSource?: 'tool' | 'web';
  private deskLink = new THREE.QuadraticBezierCurve3();
  private deskOrigin = new THREE.Vector3();
  private floor!: ReturnType<typeof observatoryFloor>;
  private room!: ReturnType<typeof observatoryRoom>;
  private gateway!: ReturnType<typeof webGateway>;
  private webSourcesAvailable = false;
  private energyColor = new THREE.Color();
  private focusPoint = new THREE.Vector3();
  private trackedPoint = new THREE.Vector3();
  private projection = new THREE.Vector3();
  private focusAmount = 0;
  private raycaster = new THREE.Raycaster();
  private pointer = new THREE.Vector2();
  private intersections: THREE.Intersection[] = [];
  private hoverPoint: THREE.Vector2 | null = null;
  private hovered?: HitTarget;
  private root = new THREE.Group();
  private agentGroup = new THREE.Group();
  private forms: AgentForm[] = [];
  private hasRoster = false;
  private launchLight = 0;
  private columnTargets: THREE.Mesh[] = [];
  private hitTargets: THREE.Object3D[] = [];
  private beams: Beam[] = [];
  private contextColumn = new THREE.Group();
  private shelves!: SharedShelves;
  private glowMap?: THREE.CanvasTexture;
  private orbMap?: THREE.CanvasTexture;
  private columnMaterial!: THREE.ShaderMaterial;
  private beamPoint = new THREE.Vector3();
  private clock = new THREE.Timer();
  private frame = 0;
  private motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  private reducedMotion = this.motionQuery.matches;
  private autoRotate = !this.reducedMotion;
  private rotationOverridden = false;
  private selectedId: string | null = null;
  private onSelect: (id: string) => void;
  private onOpenShared: (key?: string) => void;
  private onRotationChange: (enabled: boolean) => void;
  private pointerDown = { x: 0, y: 0 };
  private pointerMoved = false;
  private dragging = false;
  private pointerId = -1;
  private yaw = defaultYaw;
  private zoom = 1;
  private orbitDistance = 0;
  private pan = new THREE.Vector3();
  private canvas: HTMLCanvasElement;
  private unavailable = false;
  private resizeObserver: ResizeObserver;
  private viewportChanged = false;
  private listeners = new AbortController();

  constructor(
    canvas: HTMLCanvasElement, onSelect: (id: string) => void, onOpenShared: (key?: string) => void,
    onRotationChange: (enabled: boolean) => void,
  ) {
    this.canvas = canvas;
    this.onSelect = onSelect;
    this.onOpenShared = onOpenShared;
    this.onRotationChange = onRotationChange;
    this.resizeObserver = new ResizeObserver(() => { this.viewportChanged = true; });
    const rect = canvas.getBoundingClientRect();
    this.camera = new THREE.PerspectiveCamera(43, Math.max(1, rect.width) / Math.max(1, rect.height), 0.1, 100);
    this.camera.position.set(0, 1.75, 10);
    try {
      this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
      this.renderer.setSize(rect.width, rect.height, false);
      this.renderer.outputColorSpace = THREE.SRGBColorSpace;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.24;
      this.renderer.setClearColor(0x000000, 0);
    } catch {
      this.unavailable = true;
      canvas.dataset.unavailable = 'true';
      return;
    }
    this.labels = new OrbitLabels(canvas);
    this.scene.fog = new THREE.FogExp2(0x05060a, 0.028);
    this.scene.add(new THREE.AmbientLight(0x9385bd, 1.4));
    const key = new THREE.PointLight(0x8e73ff, 20, 20);
    key.position.set(0, 4, 5);
    this.scene.add(key);
    const fill = new THREE.PointLight(0x42d6ee, 12, 18);
    fill.position.set(-6, 1, -1);
    this.scene.add(fill);
    this.scene.add(this.root);
    this.root.add(this.agentGroup);
    this.floor = observatoryFloor();
    this.scene.add(this.floor.surface);
    this.room = observatoryRoom(floorHeight);
    this.scene.add(this.room.group);
    this.deskWall = deskWall();
    this.scene.add(this.deskWall);
    this.deskPedestal = deskPedestal();
    this.scene.add(this.deskPedestal.group);
    this.deskContext = this.makeDeskContext();
    this.scene.add(this.deskContext.group, this.deskContext.link, this.deskContext.glow);
    this.gateway = webGateway(this.glowTexture());
    this.scene.add(this.gateway.group);
    this.makeContextColumn();
    this.bindControls();
    this.motionQuery.addEventListener('change', (event) => {
      this.reducedMotion = event.matches;
      if (!this.rotationOverridden) {
        this.autoRotate = !event.matches;
        this.onRotationChange(this.autoRotate);
      }
    }, { signal: this.listeners.signal });
    this.clock.connect(document);
    this.resizeObserver.observe(canvas);
    if (!this.unavailable) this.frame = requestAnimationFrame(this.animate);
  }

  isUnavailable(): boolean { return this.unavailable; }
  setSelected(id: string | null): void { this.selectedId = id; }
  setView(view: SceneView): void { this.view = view; }
  setDeskContext(visible: boolean, source?: 'tool' | 'web'): void {
    this.deskContextAvailable = visible;
    this.deskContextSource = source;
  }

  projectDeskContext(): { x: number; y: number } | null {
    if (this.unavailable || this.view !== 'desk' || !this.deskContext.group.visible) return null;
    return this.projectPoint(this.deskContext.group.getWorldPosition(this.projection));
  }

  projectEvidenceLayers(): { x: number; y: number; width: number; height: number; angle: number }[] {
    if (this.view !== 'section' || this.unavailable) return [];
    const form = this.forms.find((item) => item.agent.id === this.selectedId);
    if (!form || form.opening < 0.70) return [];
    const layers = [];
    for (const plate of form.plates) {
      const project = (x: number, z: number) =>
        this.projectPoint(plate.localToWorld(this.projection.set(x, plateSurfaceHeight, z)));
      const center = project(0, 0);
      const left = project(-plateHalfWidth, 0);
      const right = project(plateHalfWidth, 0);
      const front = project(0, plateHalfDepth);
      const back = project(0, -plateHalfDepth);
      if (!center || !left || !right || !front || !back) return [];
      const width = Math.hypot(right.x - left.x, right.y - left.y);
      if (width < 142 || center.y < 10 || center.y > this.canvas.clientHeight - 10) return [];
      const angle = Math.atan2(right.y - left.y, right.x - left.x);
      const height = Math.abs(
        Math.cos(angle) * (front.y - back.y) - Math.sin(angle) * (front.x - back.x),
      );
      layers.push({ ...center, width, height, angle });
    }
    return layers;
  }

  setWebSourcesAvailable(value: boolean): void { this.webSourcesAvailable = value; }

  projectColumnBase(): { x: number; y: number } | null {
    if (this.unavailable || this.view !== 'orbit') return null;
    return this.projectPoint(this.contextColumn.localToWorld(this.projection.set(0, columnFootY, 0)));
  }

  agentColor(agent: Agent): string {
    const color = modelColor(displayModel(agent));
    return '#' + color.toString(16).padStart(6, '0');
  }

  updateLabels(labels: readonly AgentLabel[]): void {
    this.labels?.update(labels);
  }

  updateSharedNotes(notes: readonly SharedEntry[], missionRuns?: ReadonlySet<string>): void {
    if (!this.unavailable) this.shelves.updateNotes(notes, missionRuns);
  }

  selectSharedNote(key?: string): void {
    if (!this.unavailable) this.shelves.selectedKey = key;
  }

  notePublished(note: SharedEntry, eventId: number): void {
    if (!this.unavailable) this.shelves.publish(note, this.clock.getElapsed(), eventId);
  }

  projectSharedWrite() {
    if (this.unavailable || this.view !== 'orbit') return null;
    const write = this.shelves.currentWrite(this.clock.getElapsed());
    if (!write || !this.shelves.projectKey(write.note.key, this.projection)) return null;
    const anchor = this.projectPoint(this.projection);
    return anchor ? { ...write, anchor } : null;
  }

  projectSelected(): { x: number; y: number } | null {
    const form = this.forms.find((item) => item.agent.id === this.selectedId);
    if (!form || this.unavailable) return null;
    return this.projectPoint(form.core.getWorldPosition(this.projection));
  }

  projectLabelBoxes() {
    return this.labels?.boxes() ?? [];
  }

  projectPeerTransfer() {
    if (this.unavailable || this.view !== 'orbit') return null;
    for (let index = this.beams.length - 1; index >= 0; index -= 1) {
      const beam = this.beams[index];
      const age = this.clock.getElapsed() - beam.created;
      if (!beam.peer || age >= beam.duration) continue;
      const sender = this.forms.find((form) => form.agent.id === beam.agentId && form.agent.run_id === beam.runId);
      const recipient = this.peerRecipient(beam.peer);
      if (!sender || !recipient) continue;
      const anchor = this.projectPoint(this.root.localToWorld(beam.curve.getPoint(0.49, this.projection)));
      if (!anchor) continue;
      return { anchor, id: beam.peer.id, kind: beam.peer.kind, text: beam.peer.excerpt ?? beam.peer.text,
        sender: sender.agent.name, recipient: recipient.agent.name,
        opacity: this.reducedMotion ? 1 : THREE.MathUtils.clamp((beam.duration - age) * 2, 0, 1) };
    }
    return null;
  }

  private projectPoint(point: THREE.Vector3): { x: number; y: number } | null {
    point.project(this.camera);
    if (Math.abs(point.z) > 1) return null;
    return {
      x: (point.x + 1) * this.canvas.clientWidth / 2,
      y: (1 - point.y) * this.canvas.clientHeight / 2,
    };
  }

  isAutoRotating(): boolean { return this.autoRotate && !this.unavailable; }
  setAutoRotate(enabled: boolean): void {
    if (this.unavailable) return;
    this.rotationOverridden = true;
    this.autoRotate = enabled;
    this.onRotationChange(enabled);
  }

  updateAgents(agents: Agent[]): void {
    if (this.unavailable) return;
    const old = new Map(this.forms.map((form) => [form.agent.id, form]));
    this.forms = [];
    this.hitTargets = [...this.columnTargets];
    const positions = agentPositions(agents.length);
    agents.forEach((agent, index) => {
      const previous = old.get(agent.id);
      const point = positions[index] ?? new THREE.Vector3();
      const form = previous ?? this.makeForm(agent, point, index);
      if (!previous) {
        if (this.hasRoster && !this.reducedMotion) form.arrival = 0;
        this.agentGroup.add(form.root);
      }
      old.delete(agent.id);
      const shape = shapeForAgent(agent);
      if (form.shape !== shape) {
        const geometry = this.shapeGeometry(shape);
        form.body.geometry.dispose();
        form.edges.geometry.dispose();
        form.body.geometry = geometry;
        form.inner.geometry = geometry;
        form.edges.geometry = new THREE.EdgesGeometry(geometry, 20);
        form.sectionShell.geometry = geometry;
        form.cutFaces.geometry.dispose();
        form.cutFaces.geometry = cutFaceGeometry(geometry);
        form.shape = shape;
      }
      if (form.agent.run_id !== agent.run_id) form.edit?.reset();
      form.agent = agent;
      form.base.copy(point);
      const color = modelColor(displayModel(agent));
      form.color.setHex(color);
      (form.interior.material as THREE.PointsMaterial).color.setHex(color);
      form.plasma.setColor(0xffab40);
      this.forms.push(form);
      this.hitTargets.push(form.body);
    });
    this.hasRoster = true;
    old.forEach((form) => this.disposeForm(form));
  }

  consumeEvent(event: SwarmEvent): void {
    const transfer = peerTransfer(event);
    if (transfer) {
      const sender = this.forms.find((form) => form.agent.id === transfer.sender);
      if (sender && transfer.sender !== transfer.recipient && transfer.senderRun === (sender.agent.run_id ?? null)) {
        this.makeBeam(transfer.sender, peerTransferColors[transfer.kind], false, 'peer', { duration: 4.8, peer: transfer });
      }
      return;
    }
    const agentId = event.agent_id;
    if (!agentId) return;
    const form = this.forms.find((item) => item.agent.id === agentId);
    if (!form || (event.payload.run_id && event.payload.run_id !== form.agent.run_id)) return;
    if (event.kind === 'shared.read') this.makeBeam(agentId, 0x9a7cff, true, 'column');
    if (event.kind === 'shared.write') {
      const write = this.shelves.currentWrite(this.clock.getElapsed());
      if (write?.eventId === event.id) this.makeBeam(agentId, 0x7bf4ff, false, 'column', { noteKey: write.note.key });
    }
    if (reportsWebReturn(event)) {
      const requestId = typeof event.payload.request_id === 'string' ? event.payload.request_id : undefined;
      const alreadyShown = requestId && this.beams.some((beam) =>
        beam.target === 'web' && beam.runId === form.agent.run_id && beam.requestId === requestId);
      if (!alreadyShown) this.makeBeam(agentId, 0x75ffde, true, 'web', { duration: 2.65, requestId });
    }
    const change = event.payload.change;
    if (event.kind === 'context.edited' && event.payload.run_id === form.agent.run_id
      && (change === 'added' || change === 'removed' || change === 'revised')) {
      form.edit ??= new EditFragments(form.root);
      form.edit.start(change, this.clock.getElapsed());
    }
  }

  dispose(): void {
    cancelAnimationFrame(this.frame);
    this.labels?.dispose();
    for (const form of this.forms) this.disposeForm(form);
    this.listeners.abort();
    this.resizeObserver.disconnect();
    this.clock.dispose();
    const geometries = new Set<THREE.BufferGeometry>();
    const materials = new Set<THREE.Material>();
    const textures = new Set<THREE.Texture>();
    this.scene.traverse((object) => {
      if ('geometry' in object && object.geometry instanceof THREE.BufferGeometry) geometries.add(object.geometry);
      if ('material' in object) {
        const objectMaterials = Array.isArray(object.material) ? object.material : [object.material];
        objectMaterials.forEach((material) => {
          if (!material || !('dispose' in material)) return;
          materials.add(material as THREE.Material);
          Object.values(material).forEach((value) => { if (value instanceof THREE.Texture) textures.add(value); });
        });
      }
    });
    if (this.glowMap) textures.add(this.glowMap);
    if (this.orbMap) textures.add(this.orbMap);
    textures.forEach((texture) => texture.dispose());
    materials.forEach((material) => material.dispose());
    geometries.forEach((geometry) => geometry.dispose());
    if (!this.unavailable) {
      this.floor.surface.getRenderTarget().dispose();
      this.renderer.dispose();
    }
  }

  private makeDeskContext() {
    const group = new THREE.Group();
    const facets = new THREE.IcosahedronGeometry(0.44)
      .scale(0.96, 1.15, 0.85).rotateZ(0.14).rotateY(0.40);
    const shell = new THREE.Mesh(facets, new THREE.MeshPhongMaterial({
      color: 0xdfefd1, emissive: 0x346c59, specular: 0xd6fff8, shininess: 38,
      flatShading: true, transparent: true, opacity: 0.59, depthWrite: false, side: THREE.DoubleSide,
    }));
    const faces = new THREE.Mesh(facets, new THREE.MeshBasicMaterial({
      color: 0xdefce4, transparent: true, opacity: 0.23, depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    faces.scale.setScalar(0.64);
    faces.rotation.set(0.22, -0.1, 0.42);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(facets), new THREE.LineBasicMaterial({
      color: 0xa4ddd9, transparent: true, opacity: 0.21, depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    const coreLight = {
      color: { value: new THREE.Color(0x8be2e7) }, fade: { value: 0 }, activity: { value: 0.42 },
      time: { value: 0 }, opening: { value: 0 }, desk: { value: 1 },
    };
    const core = new THREE.Mesh(new THREE.PlaneGeometry(0.64, 0.64), crystalCoreMaterial(coreLight));
    core.renderOrder = 2;
    core.frustumCulled = false;
    group.add(shell, faces, edges, core);

    const curveGeometry = new THREE.BufferGeometry();
    curveGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(120 * 3), 3));
    const link = new THREE.Line(curveGeometry, new THREE.LineBasicMaterial({
      color: 0x70fff3, transparent: true, opacity: 0.73, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    const glow = new THREE.Points(curveGeometry, new THREE.PointsMaterial({
      map: this.glowTexture(), size: 0.14, color: 0x48eddf,
      transparent: true, opacity: 0.14, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    group.visible = link.visible = glow.visible = false;
    return { group, shell, faces, edges, coreLight, link, glow };
  }

  private placeDeskStage(origin: THREE.Vector3, time: number): void {
    const visibility = this.deskAmount;
    const pedestal = this.deskPedestal;
    pedestal.group.visible = visibility > 0.035;
    pedestal.visibility.value = visibility;
    pedestal.group.position.set(origin.x + 0.94, origin.y - 1.55, origin.z - 0.47);

    const { group, shell, faces, edges, coreLight, link, glow } = this.deskContext;
    group.visible = pedestal.group.visible && this.deskContextAvailable;
    link.visible = glow.visible = group.visible && Boolean(this.deskContextSource);
    if (!group.visible) return;
    group.position.set(origin.x + 1.87, origin.y - 0.26, origin.z - 0.10);
    group.rotation.y = this.reducedMotion ? 0 : 0.18 * Math.sin(time * 0.35);
    shell.material.opacity = visibility * 0.48;
    faces.material.opacity = visibility * 0.16;
    edges.material.opacity = visibility * 0.32;
    coreLight.fade.value = visibility;
    coreLight.time.value = this.reducedMotion ? 0 : time;

    if (!link.visible) return;
    const web = this.deskContextSource === 'web';
    link.material.color.setHex(web ? 0x7effcb : 0x70fff3);
    glow.material.color.setHex(web ? 0x3de9a5 : 0x48eddf);
    this.deskLink.v0.copy(origin);
    this.deskLink.v2.copy(group.position);
    this.deskLink.v1.copy(this.deskLink.v0).lerp(this.deskLink.v2, 0.47);
    this.deskLink.v1.y += 0.20;
    this.deskLink.v1.z += 0.17;
    const position = link.geometry.getAttribute('position') as THREE.BufferAttribute;
    for (let i = 0; i < position.count; i += 1) {
      this.deskLink.getPoint(i / (position.count - 1), this.beamPoint);
      position.setXYZ(i, this.beamPoint.x, this.beamPoint.y, this.beamPoint.z);
    }
    position.needsUpdate = true;
    link.geometry.computeBoundingSphere();
    link.material.opacity = visibility * 0.72;
    glow.material.opacity = visibility * 0.21;
  }

  private makeContextColumn(): void {
    this.columnMaterial = new THREE.ShaderMaterial({
      uniforms: { uTime: { value: 0 }, uFade: { value: 1 } },
      vertexShader: `
        varying vec2 vUv;
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        void main() {
          vUv = uv;
          vec4 viewPosition = modelViewMatrix * vec4(position, 1.0);
          vNormalView = normalize(normalMatrix * normal);
          vViewDirection = normalize(-viewPosition.xyz);
          gl_Position = projectionMatrix * viewPosition;
        }
      `,
      fragmentShader: `
        uniform float uTime;
        uniform float uFade;
        varying vec2 vUv;
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        void main() {
          float rim = pow(1.0 - abs(dot(normalize(vNormalView), normalize(vViewDirection))), 2.4);
          float scan = pow(0.5 + 0.5 * sin(vUv.y * 420.0 - uTime * 0.8), 10.0);
          float rails = pow(0.5 + 0.5 * cos(vUv.x * 50.2655), 80.0);
          float band = exp(-pow((fract(vUv.y - uTime * 0.055) - 0.5) / 0.035, 2.0));
          float ends = smoothstep(0.0, 0.035, vUv.y) * smoothstep(0.0, 0.035, 1.0 - vUv.y);
          vec3 color = mix(vec3(1.0, 0.43, 0.09), vec3(1.0, 0.79, 0.42), 0.5 + 0.5 * sin(vUv.y * 4.2 + uTime * 0.15));
          float density = 0.018 + rim * 0.45 + scan * 0.020 + rails * 0.20 + band * 0.075;
          gl_FragColor = vec4(color * (1.1 + rim * 0.45), density * ends * uFade);
        }
      `,
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    });
    const profile = [
      new THREE.Vector2(0.44, -2.15),
      new THREE.Vector2(0.56, -1.99),
      new THREE.Vector2(0.56, 1.91),
      new THREE.Vector2(0.44, 2.08),
    ];
    const shell = new THREE.Mesh(new THREE.LatheGeometry(profile, 8, Math.PI / 8), this.columnMaterial);
    this.contextColumn.add(shell);
    const ringGeo = new THREE.TorusGeometry(0.56, 0.011, 6, 8);
    const glowGeo = new THREE.TorusGeometry(0.56, 0.030, 6, 8);
    for (const y of [-1.99, 1.91]) {
      const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color: 0xffe7b9, transparent: true, opacity: 0.85, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
      ring.position.y = y;
      ring.rotation.set(Math.PI / 2, 0, 0);
      this.contextColumn.add(ring);
      const glow = new THREE.Mesh(glowGeo, new THREE.MeshBasicMaterial({ color: 0xff993c, transparent: true, opacity: 0.13, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
      glow.position.copy(ring.position);
      glow.rotation.copy(ring.rotation);
      this.contextColumn.add(glow);
    }
    const pedestalProfile = [
      [0, -0.12], [0.91, -0.12], [0.98, -0.062], [0.98, -0.018],
      [0.89, 0.010], [0.85, 0.057], [0.79, 0.092], [0.75, 0.128], [0, 0.128],
    ].map(([radius, height]) => new THREE.Vector2(radius, height));
    const pedestal = new THREE.Mesh(new THREE.LatheGeometry(pedestalProfile, 96),
      new THREE.MeshStandardMaterial({ color: 0x66636a, metalness: 0.65, roughness: 0.32, transparent: true }));
    pedestal.position.y = columnFootY;
    this.contextColumn.add(pedestal);
    // Only the solid surfaces take clicks. The glow extends beyond the column.
    this.columnTargets = [shell, pedestal];
    const collar = new THREE.Mesh(new THREE.TorusGeometry(0.80, 0.014, 8, 96),
      new THREE.MeshBasicMaterial({ color: 0xffbd68, toneMapped: false, transparent: true }));
    collar.rotation.x = Math.PI / 2;
    collar.position.y = columnFootY + 0.093;
    this.contextColumn.add(collar);
    const columnGlow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: this.glowTexture(), color: 0xff9a31, transparent: true, opacity: 0.25,
      depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    columnGlow.scale.set(1.70, 6.4, 1);
    columnGlow.position.y = -0.18;
    this.contextColumn.add(columnGlow);
    const emitterGlow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: columnGlow.material.map, color: 0xff8530, transparent: true, opacity: 0.66,
      depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
    }));
    emitterGlow.scale.set(1.38, 1.27, 1);
    emitterGlow.position.y = -2.03;
    this.contextColumn.add(emitterGlow);
    this.contextColumn.traverse((object) => {
      if (object instanceof THREE.Mesh || object instanceof THREE.Sprite) {
        const material = object.material as THREE.Material;
        object.userData.opacity = material.opacity;
      }
    });
    this.shelves = new SharedShelves(this.orbTexture());
    this.contextColumn.add(this.shelves.group);
    this.contextColumn.scale.set(1.06, 0.64, 1.06);
    this.contextColumn.position.y = floorHeight + 1.38;
    this.scene.add(this.contextColumn);
  }

  private shapeGeometry(shape: AgentShape): THREE.BufferGeometry {
    let geometry: THREE.BufferGeometry;
    switch (shape) {
      case 'cube': geometry = new THREE.BoxGeometry(0.49, 0.49, 0.49).rotateX(0.33).rotateY(0.52); break;
      case 'shard': geometry = new ConvexGeometry([
        [-0.14, 0.38, -0.06], [0.18, 0.26, -0.13], [0.34, 0.09, 0.10],
        [0.23, -0.21, 0.08], [-0.02, -0.37, -0.04], [-0.30, -0.16, 0.12],
        [-0.33, 0.08, -0.07], [-0.13, 0.14, 0.28], [0.14, -0.08, 0.27],
        [-0.07, -0.13, -0.28], [0.15, 0.09, -0.23],
      ].map(([x, y, z]) => new THREE.Vector3(x, y, z))); break;
      case 'octahedron': geometry = new THREE.OctahedronGeometry(0.4).scale(0.86, 1.11, 0.8).rotateX(0.23).rotateY(0.48).rotateZ(-0.17); break;
      case 'dodecahedron': geometry = new THREE.DodecahedronGeometry(0.4).scale(0.97, 1.09, 0.91).rotateX(0.31).rotateY(0.26).rotateZ(-0.30); break;
      case 'icosahedron': geometry = new THREE.IcosahedronGeometry(0.4).rotateY(0.45); break;
      case 'tetrahedron': geometry = new THREE.TetrahedronGeometry(0.4).rotateX(0.18).rotateY(0.45); break;
      case 'prism': geometry = new THREE.CylinderGeometry(0.31, 0.31, 0.62, 3).rotateY(-0.3); break;
    }
    if (geometry.index) {
      const indexed = geometry;
      geometry = indexed.toNonIndexed();
      indexed.dispose();
    }
    // Split each flat face at the equator. The shader can then lift both
    // halves without stretching triangles across the opening.
    const original = geometry;
    const pos = original.getAttribute('position');
    const vertices: number[] = [];
    const halves: number[] = [];
    for (let i = 0; i < pos.count; i += 3) {
      const tri = [0, 1, 2].map((j) => new THREE.Vector3().fromBufferAttribute(pos, i + j));
      for (const half of [-1, 1]) {
        const polygon: THREE.Vector3[] = [];
        for (let j = 0; j < 3; j++) {
          const a = tri[j], b = tri[(j + 1) % 3];
          if (half * a.y >= 0) polygon.push(a);
          if (a.y * b.y < 0) polygon.push(a.clone().lerp(b, a.y / (a.y - b.y)));
        }
        for (let j = 1; j < polygon.length - 1; j++) {
          for (const v of [polygon[0], polygon[j], polygon[j + 1]]) {
            vertices.push(v.x, v.y, v.z);
            halves.push(half);
          }
        }
      }
    }
    geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
    geometry.setAttribute('aHalf', new THREE.Float32BufferAttribute(halves, 1));
    geometry.computeVertexNormals();
    original.dispose();
    geometry.computeBoundingSphere();
    const scale = crystalRadius / geometry.boundingSphere!.radius;
    geometry.scale(scale, scale, scale);
    geometry.computeBoundingSphere();
    return geometry;
  }

  private makeForm(agent: Agent, position: THREE.Vector3, index: number): AgentForm {
    const root = new THREE.Group();
    const visual = new THREE.Group();
    const shape = shapeForAgent(agent);
    const color = modelColor(displayModel(agent));
    const opening = { value: 0 };
    const material = new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(color) },
        uOpening: opening,
        uFade: { value: 1 },
        uDesk: { value: 0 },
        uArrival: { value: 1 },
        uTime: { value: 0 },
        uIntensity: { value: ['idle', 'paused', 'completed', 'cancelled'].includes(agent.status) ? 0.22 : 0.8 },
      },
      vertexShader: `
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        varying vec3 vSurface;
        varying vec3 vToCore;
        varying float vOpticScale;
        uniform float uOpening;
        attribute float aHalf;
        ${sectionDisplacement}
        void main() {
          vec3 displaced = sectionPosition(position, aHalf, uOpening);
          vec4 viewPosition = modelViewMatrix * vec4(displaced, 1.0);
          vNormalView = normalize(normalMatrix * normal);
          vViewDirection = normalize(-viewPosition.xyz);
          vSurface = position;
          vToCore = (modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz - viewPosition.xyz;
          vOpticScale = length(modelViewMatrix[0].xyz);
          gl_Position = projectionMatrix * viewPosition;
        }
      `,
      fragmentShader: `
        uniform vec3 uColor;
        uniform float uTime;
        uniform float uIntensity;
        uniform float uOpening;
        uniform float uFade;
        uniform float uDesk;
        uniform float uArrival;
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        varying vec3 vSurface;
        varying vec3 vToCore;
        varying float vOpticScale;
        ${crystalNoise}
        void main() {
          vec3 normalView = normalize(vNormalView);
          vec3 viewer = normalize(vViewDirection);
          float facing = abs(dot(normalView, viewer));
          float rim = pow(1.0 - facing, 2.4);
          vec3 outward = dot(normalView, viewer) >= 0.0 ? normalView : -normalView;
          vec3 throughFacet = refract(-viewer, outward, 0.74);
          float miss = length(cross(throughFacet, vToCore)) / vOpticScale;
          float scatter = exp(-47.0 * miss * miss);
          vec3 face = normalize(cross(dFdx(vSurface), dFdy(vSurface)));
          vec3 grain = vSurface * 13.0 + face * 0.13;
          float cloud = noiseCrystal(grain);
          float folds = noiseCrystal(grain * 3.1 + vec3(cloud * 2.5));
          float grainFine = noiseCrystal(grain * 10.0);
          float veins = pow(1.0 - abs(2.0 * folds - 1.0), 13.0) * cloud * cloud;
          float fractures = pow(1.0 - abs(2.0 * cloud - 1.0), 21.0) * (0.16 + folds * folds);
          float lamp = pow(abs(dot(face, normalize(vec3(0.25, 0.86, 0.44)))), 8.0);
          float facet = pow(abs(dot(face, normalize(vec3(-0.56, 0.28, 0.76)))), 8.0);
          float sheen = lamp * (0.12 + rim * 0.46 + fractures * 0.57);
          float reflectedKey = pow(max(0.0, dot(normalView, vec3(-0.50, 0.69, 0.52))), 10.0);
          float reflectedFill = pow(max(0.0, dot(normalView, vec3(0.58, -0.27, 0.77))), 13.0);
          float flicker = 0.95 + 0.05 * sin(uTime * 1.3 + vSurface.y * 9.0);
          vec3 tinted = mix(uColor, vec3(0.34, 0.10, 0.68), uOpening * 0.69);
          vec3 warm = vec3(1.0, 0.34, 0.052);
          vec3 prism = mix(vec3(0.25, 0.52, 1.0), vec3(1.0, 0.73, 0.31), smoothstep(0.15, 0.82, face.y));
          float caustic = scatter * (0.22 + folds * 0.42) * (0.35 + reflectedKey * 0.65);
          float internalGlow = exp(-12.0 * abs(vSurface.y)) * uOpening;
          vec3 energy = tinted * (0.28 + rim * 0.86 + cloud * 0.38 + veins * 1.49)
                        + vec3(0.86, 0.8, 1.0) * sheen * (0.64 + 0.46 * cloud)
                        + tinted * (facet * (0.17 + 0.33 * grainFine) + reflectedKey * 0.92 + reflectedFill * 0.33)
                        + warm * internalGlow * (0.07 + veins * 0.54 + fractures * 0.35)
                        + mix(tinted, prism, 0.31) * (caustic + rim * fractures * 0.92);
          float opacity = 0.035 + rim * 0.19 + sheen * 0.20 + veins * 0.29 + fractures * 0.22
                          + cloud * cloud * uOpening * 0.22 + grainFine * uOpening * 0.13
                          + uIntensity * 0.045 + facet * 0.055 + reflectedKey * 0.20 + reflectedFill * 0.13
                          + caustic * 0.62;
          vec3 reflected = reflect(-viewer, outward);
          float deskKey = pow(max(0.0, dot(reflected, normalize(vec3(-0.56, 0.51, 0.65)))), 9.0);
          float deskFill = pow(max(0.0, dot(reflected, normalize(vec3(0.38, 0.37, 0.85)))), 6.0);
          float glassRim = pow(1.0 - facing, 3.2);
          vec3 deskEnergy = vec3(0.29, 0.35, 0.43) * (0.40 + cloud * 0.21);
          deskEnergy += vec3(1.0, 0.77, 0.48) * (deskKey * 0.91 + glassRim * 0.37);
          deskEnergy += vec3(0.53, 0.72, 1.0) * deskFill * 0.68;
          deskEnergy += mix(tinted, prism, 0.34) * (scatter * 0.43 + fractures * 0.66);
          float deskOpacity = 0.079 + glassRim * 0.20 + deskKey * 0.23 + deskFill * 0.16 + caustic * 0.36;
          energy = mix(energy, deskEnergy, uDesk * 0.95);
          opacity = mix(opacity, deskOpacity, uDesk * 0.89);
          if (uArrival < 1.0) {
            float position = mix(-0.42, 0.42, uArrival);
            float sweep = exp(-45.0 * abs(vSurface.y - position)) * (1.0 - uArrival);
            energy += mix(tinted, vec3(0.78, 0.93, 1.0), 0.44) * sweep * 0.86;
            opacity += sweep * 0.37;
          }
          gl_FragColor = vec4(energy, opacity * flicker * uFade * (1.0 - uOpening));
          #include <colorspace_fragment>
        }
      `,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    const geometry = this.shapeGeometry(shape);
    const body = new THREE.Mesh(geometry, material);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 20), new THREE.LineBasicMaterial({ color: new THREE.Color(color).lerp(new THREE.Color(0xffffff), 0.25), transparent: true, opacity: 0.75, blending: THREE.AdditiveBlending, depthWrite: false }));
    const sectionShell = new THREE.Mesh(geometry, sectionCrystalMaterial(opening, false));
    const cutFaces = new THREE.Mesh(cutFaceGeometry(geometry), sectionCrystalMaterial(opening, true));
    sectionShell.visible = cutFaces.visible = false;
    const core = new THREE.Group();
    const coreBody = new THREE.Mesh(new THREE.PlaneGeometry(1.23, 1.24), crystalCoreMaterial({
      opening: material.uniforms.uOpening, color: material.uniforms.uColor, fade: material.uniforms.uFade,
      activity: material.uniforms.uIntensity, time: material.uniforms.uTime, desk: material.uniforms.uDesk,
    }));
    coreBody.frustumCulled = false;
    coreBody.renderOrder = 2;
    core.add(coreBody);
    const inner = new THREE.Mesh(geometry, crystalInnerMaterial(material));
    inner.scale.setScalar(0.64);
    inner.rotation.set(0.17, -0.35, 0.10);
    const haloMaterial = new THREE.SpriteMaterial({ map: this.glowTexture(), color, transparent: true, opacity: 0.32, depthWrite: false, blending: THREE.AdditiveBlending });
    const halo = new THREE.Sprite(haloMaterial);
    halo.scale.set(2.2, 2.2, 1);
    const particlePositions = new Float32Array(20 * 3);
    for (let i = 0; i < 20; i += 1) {
      const angle = i * 2.399;
      const radius = 0.015 + (i % 5) * 0.015;
      const vertical = ((i * 17) % 19) / 19 * 0.13 - 0.065;
      particlePositions[i * 3] = Math.cos(angle) * radius;
      particlePositions[i * 3 + 1] = vertical;
      particlePositions[i * 3 + 2] = Math.sin(angle) * radius;
    }
    const interiorGeometry = new THREE.BufferGeometry();
    interiorGeometry.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3));
    const interior = new THREE.Points(interiorGeometry, new THREE.PointsMaterial({ map: this.glowTexture(), color, size: 0.035, transparent: true, opacity: 0.74, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true }));
    const plasma = new SelectionPlasma(color, index * 0.76);
    const plates = [1, 0, -1].map((level) => {
      const plate = new THREE.Mesh(plateGeometry(), sectionGlassMaterial(opening, level === 0));
      plate.visible = false;
      plate.rotation.x = -0.003;
      plate.rotation.y = level * 0.034;
      plate.position.set(level * 0.015, level * 0.137, 0.093);
      plate.scale.x = 0.87;
      plate.renderOrder = 3;
      return plate;
    });
    visual.add(body, inner, sectionShell, cutFaces, edges, interior, core, ...plates);
    root.add(halo, visual, plasma.group);
    root.position.copy(position);
    return { root, visual, shape, body, material, edges, core, coreBody, inner, halo, plates, sectionShell, cutFaces,
      opening: 0, interior, plasma, agent, base: position.clone(), position: position.clone(),
      arrival: 1, phase: index * 0.76, selection: 0, color: new THREE.Color(color) };
  }

  private disposeForm(form: AgentForm): void {
    form.root.removeFromParent();
    form.body.geometry.dispose();
    form.material.dispose();
    form.inner.material.dispose();
    form.halo.material.dispose();
    for (const plate of form.plates) { plate.geometry.dispose(); plate.material.dispose(); }
    form.sectionShell.material.dispose();
    form.cutFaces.geometry.dispose();
    form.cutFaces.material.dispose();
    form.edges.geometry.dispose();
    (form.edges.material as THREE.Material).dispose();
    form.coreBody.geometry.dispose();
    (form.coreBody.material as THREE.Material).dispose();
    form.interior.geometry.dispose();
    (form.interior.material as THREE.Material).dispose();
    form.plasma.dispose();
    form.edit?.dispose();
  }

  private glowTexture(): THREE.Texture {
    if (this.glowMap) return this.glowMap;
    const canvas = document.createElement('canvas');
    canvas.width = 128; canvas.height = 128;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      const gradient = ctx.createRadialGradient(64, 64, 2, 64, 64, 64);
      gradient.addColorStop(0, 'rgba(255,255,255,0.8)');
      gradient.addColorStop(0.2, 'rgba(255,255,255,0.38)');
      gradient.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.fillStyle = gradient; ctx.fillRect(0, 0, 128, 128);
    }
    this.glowMap = new THREE.CanvasTexture(canvas);
    return this.glowMap;
  }

  private orbTexture(): THREE.Texture {
    if (this.orbMap) return this.orbMap;
    const canvas = document.createElement('canvas');
    canvas.width = 128; canvas.height = 128;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      const gradient = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
      for (const [radius, alpha] of [[0, 1], [0.16, 0.93], [0.32, 0.62], [0.5, 0.26], [0.72, 0.055], [1, 0]]) {
        gradient.addColorStop(radius, `rgba(255,255,255,${alpha})`);
      }
      ctx.fillStyle = gradient; ctx.fillRect(0, 0, 128, 128);
    }
    this.orbMap = new THREE.CanvasTexture(canvas);
    return this.orbMap;
  }

  private makeBeam(
    agentId: string, colorValue: number, inward: boolean, target: BeamTarget,
    { duration = 3.8, requestId, peer, noteKey }: { duration?: number; requestId?: string; peer?: PeerTransfer; noteKey?: string } = {},
  ): void {
    const source = this.forms.find((form) => form.agent.id === agentId);
    const recipient = this.peerRecipient(peer);
    if (!source || (target === 'peer' && !recipient)) return;
    const curve = new THREE.QuadraticBezierCurve3(new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3());
    const lineGeometry = new THREE.BufferGeometry();
    lineGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(65 * 3), 3));
    const color = new THREE.Color(colorValue);
    const lineMaterial = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.78, blending: THREE.AdditiveBlending, depthWrite: false });
    const line = new THREE.Line(lineGeometry, lineMaterial);
    const glow = new THREE.Points(lineGeometry, new THREE.PointsMaterial({
      map: this.glowTexture(), color, size: target === 'web' || target === 'peer' ? 0.25 : 0.19,
      transparent: true, opacity: 0.12, depthWrite: false, blending: THREE.AdditiveBlending,
      toneMapped: false,
    }));
    const particlePositions = new Float32Array(14 * 3);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3));
    const particles = new THREE.Points(geometry, new THREE.PointsMaterial({ map: this.glowTexture(), color, size: target === 'web' || target === 'peer' ? 0.16 : 0.10, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false }));
    const plasma = noteKey ? notePlasma(curve, source.color) : undefined;
    if (plasma) this.root.add(plasma);
    this.root.add(glow, line, particles);
    const beam: Beam = {
      target, duration, line, glow, particles, curve, agentId, runId: source.agent.run_id, requestId, peer, noteKey, plasma,
      inward, created: this.clock.getElapsed(),
    };
    this.root.updateMatrixWorld(true);
    this.updateBeam(beam, source, recipient);
    this.beams.push(beam);
    if (this.beams.length > 8) this.removeBeam(this.beams.shift()!);
  }

  private peerRecipient(transfer?: PeerTransfer): AgentForm | undefined {
    if (!transfer) return;
    return this.forms.find((form) => form.agent.id === transfer.recipient
      && transfer.recipientRun === (form.agent.run_id ?? null));
  }

  private removeBeam(beam: Beam): void {
    if (beam.plasma) {
      this.root.remove(beam.plasma);
      beam.plasma.geometry.dispose();
      beam.plasma.material.dispose();
    }
    this.root.remove(beam.glow, beam.line, beam.particles);
    beam.line.geometry.dispose();
    beam.line.material.dispose();
    beam.glow.material.dispose();
    beam.particles.geometry.dispose();
    beam.particles.material.dispose();
  }

  private updateBeam(beam: Beam, source: AgentForm, recipient?: AgentForm): void {
    this.root.worldToLocal(source.core.getWorldPosition(beam.curve.v0));
    if (recipient) {
      this.root.worldToLocal(recipient.core.getWorldPosition(beam.curve.v2));
    } else if (beam.target === 'web') {
      this.root.worldToLocal(this.gateway.group.getWorldPosition(beam.curve.v2));
    } else if (beam.noteKey && this.shelves.projectKey(beam.noteKey, beam.curve.v2)) {
      this.root.worldToLocal(beam.curve.v2);
    } else {
      this.root.worldToLocal(this.contextColumn.getWorldPosition(beam.curve.v2));
      beam.curve.v2.y += 0.10;
    }
    beam.curve.v1.copy(beam.curve.v0).lerp(beam.curve.v2, 0.5);
    beam.curve.v1.y += recipient ? 0.50 + Math.min(0.5, beam.curve.v0.distanceTo(beam.curve.v2) * 0.14)
      : beam.target === 'web' ? 0.55 : 0.34;
    const positions = beam.line.geometry.attributes.position as THREE.BufferAttribute;
    for (let i = 0; i < positions.count; i += 1) {
      beam.curve.getPoint(i / (positions.count - 1), this.beamPoint);
      positions.setXYZ(i, this.beamPoint.x, this.beamPoint.y, this.beamPoint.z);
    }
    positions.needsUpdate = true;
    beam.line.geometry.computeBoundingSphere();
  }

  private bindControls(): void {
    this.canvas.addEventListener('pointerdown', (event) => {
      if (this.view !== 'orbit') return;
      if (event.pointerType === 'touch') this.hoverPoint = null;
      this.pointerDown = { x: event.clientX, y: event.clientY };
      this.pointerMoved = false;
      this.pointerId = event.pointerId;
      this.dragging = true;
      this.canvas.setPointerCapture(event.pointerId);
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('pointermove', (event) => {
      if (event.pointerType === 'mouse' || event.pointerType === 'pen') {
        this.hoverPoint ??= new THREE.Vector2();
        this.hoverPoint.set(event.clientX, event.clientY);
      }
      if (!this.dragging || this.pointerId !== event.pointerId) return;
      const dx = event.clientX - this.pointerDown.x;
      const dy = event.clientY - this.pointerDown.y;
      if (!this.pointerMoved && Math.hypot(dx, dy) <= 4) return;
      this.pointerMoved = true;
      if (event.buttons === 1) {
        if (event.shiftKey || event.button === 1) {
          this.pan.x += dx * 0.008 / this.zoom;
          this.pan.y -= dy * 0.008 / this.zoom;
        } else {
          this.yaw += dx * 0.003;
        }
      }
      this.pointerDown = { x: event.clientX, y: event.clientY };
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('pointerup', (event) => {
      if (this.pointerId !== event.pointerId) return;
      this.dragging = false;
      this.pointerId = -1;
      if (this.pointerMoved || this.view !== 'orbit' || event.button !== 0) return;
      const target = this.pickTarget(event.clientX, event.clientY);
      if (target === 'column') this.onOpenShared();
      else if (target && 'noteKey' in target) this.onOpenShared(target.noteKey);
      else if (target) this.onSelect(target.agent.id);
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('pointerleave', () => { this.hoverPoint = null; }, { signal: this.listeners.signal });
    for (const event of ['pointercancel', 'lostpointercapture']) {
      this.canvas.addEventListener(event, () => { this.dragging = false; this.pointerId = -1; }, { signal: this.listeners.signal });
    }
    this.canvas.addEventListener('wheel', (event) => {
      if (this.view !== 'orbit') return;
      event.preventDefault();
      this.zoom = THREE.MathUtils.clamp(this.zoom * Math.exp(-event.deltaY * 0.001), 0.64, 1.75);
    }, { passive: false, signal: this.listeners.signal });
    this.canvas.addEventListener('dblclick', () => {
      if (this.view !== 'orbit') return;
      this.resetOrbit();
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('keydown', (event) => {
      if (this.view !== 'orbit') return;
      if (['ArrowLeft', 'ArrowRight', '+', '=', '-', '0'].includes(event.key)) event.preventDefault();
      if (event.key === 'ArrowLeft') this.yaw -= 0.08;
      if (event.key === 'ArrowRight') this.yaw += 0.08;
      if (event.key === '+' || event.key === '=') this.zoom = Math.min(1.75, this.zoom + 0.1);
      if (event.key === '-') this.zoom = Math.max(0.64, this.zoom - 0.1);
      if (event.key === '0') this.resetOrbit();
    }, { signal: this.listeners.signal });
  }

  private pickTarget(x: number, y: number): HitTarget | undefined {
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height || x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) return;
    this.pointer.set(((x - rect.left) / rect.width) * 2 - 1, 1 - ((y - rect.top) / rect.height) * 2);
    this.raycaster.setFromCamera(this.pointer, this.camera);
    this.intersections.length = 0;
    this.raycaster.intersectObjects(this.hitTargets, false, this.intersections);
    for (const hit of this.intersections) {
      if (hit.object.parent === this.contextColumn && this.contextColumn.visible) {
        const noteKey = this.shelves.pick(this.raycaster);
        return noteKey ? { noteKey } : 'column';
      }
      const form = this.forms.find((item) => item.body === hit.object && item.root.visible);
      if (form) return form;
    }
  }

  private resetOrbit(): void {
    this.yaw = defaultYaw;
    this.pan.set(0, 0, 0);
    this.zoom = 1;
    this.orbitDistance = 0;
  }

  private resize(): void {
    if (this.unavailable) return;
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    this.camera.aspect = rect.width / rect.height;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(rect.width, rect.height, false);
    this.orbitDistance = 0;
  }

  private drawLabels(): void {
    const base = this.projectColumnBase();
    if (!this.labels || !base || this.focusAmount > 0.08) return this.labels?.hide();
    const top = this.projectPoint(this.contextColumn.localToWorld(this.projection.set(0, 2.02, 0)));
    const side = this.projectPoint(this.contextColumn.localToWorld(this.projection.set(0.62, 0, 0)));
    if (!top || !side) return this.labels.hide();
    const pixels = this.canvas.clientHeight * this.camera.projectionMatrix.elements[5] / 2;
    const anchors: OrbitAnchor[] = [];
    for (const form of this.forms) {
      const point = this.projection.setFromMatrixPosition(form.core.matrixWorld);
      const depth = -point.applyMatrix4(this.camera.matrixWorldInverse).z;
      const center = this.projectPoint(this.projection.setFromMatrixPosition(form.core.matrixWorld));
      if (!center) continue;
      const selected = form.agent.id === this.selectedId;
      const attention = form === this.hovered || form.agent.status === 'blocked' || form.agent.status === 'error';
      anchors.push({
        id: form.agent.id, ...center, color: '#' + form.color.getHexString(),
        // Follow the selection scale without moving the label on each light pulse.
        radius: crystalRadius * (orbitScaleBase + selectedGrowth * form.selection) * pixels / depth,
        priority: selected ? 2 : attention ? 1 : 0,
      });
    }
    this.labels.render(anchors, base, {
      left: 2 * base.x - side.x, top: top.y, width: 2 * (side.x - base.x), height: base.y - top.y,
    }, this.reducedMotion);
  }

  private fitOrbit(delta: number, aimY: number): number {
    const verticalSlope = Math.tan(THREE.MathUtils.degToRad(this.camera.fov) / 2);
    const horizontalSlope = verticalSlope * this.camera.aspect * 0.94;
    const upperSlope = verticalSlope * 0.86;
    const lowerSlope = verticalSlope * 0.96;
    let distance = 7.4;
    const include = (center: THREE.Vector3, radius: number) => {
      distance = Math.max(distance, orbitSphereDistance(center, radius, horizontalSlope, upperSlope, lowerSlope, aimY));
    };
    for (const form of this.forms) {
      // Keep room for the full plasma ring before it fades in.
      const selection = form.agent.id === this.selectedId ? 1 : form.selection;
      const radius = THREE.MathUtils.lerp(0.91, 1.36, selection);
      include(this.projection.copy(form.position).applyMatrix4(this.root.matrixWorld), radius);
    }
    include(this.projection.set(0, 1.60, 0).applyMatrix4(this.contextColumn.matrixWorld), 0.64);
    include(this.projection.set(0, -1.26, 0).applyMatrix4(this.contextColumn.matrixWorld), 0.91);
    if (this.hasRoster && !this.forms.length) {
      include(this.projection.copy(firstAgentPosition).applyMatrix4(this.root.matrixWorld).setY(floorHeight), 1.10);
    }
    if (this.webSourcesAvailable || this.beams.some(({ target }) => target === 'web')) {
      include(this.gateway.group.position, gatewayRadius);
    }
    // Pull back at once to prevent clipping. Move in gently as space opens.
    this.orbitDistance = this.reducedMotion || !this.orbitDistance ? distance
      : Math.max(distance, THREE.MathUtils.damp(this.orbitDistance, distance, 5, Math.min(delta, 0.05)));
    return this.orbitDistance / this.zoom;
  }

  private animate = (timestamp: number): void => {
    if (this.unavailable) return;
    this.frame = requestAnimationFrame(this.animate);
    if (this.viewportChanged) {
      // Resizing clears the drawing buffer. Draw the new view in the same frame.
      this.resize();
      this.viewportChanged = false;
    }
    this.clock.update(timestamp);
    const time = this.clock.getElapsed();
    const delta = this.clock.getDelta();
    if (this.autoRotate && this.view === 'orbit' && !this.dragging) this.yaw += Math.min(delta, 0.05) * 0.025;
    const ease = this.reducedMotion ? 1 : 1 - Math.exp(-5.5 * Math.min(delta, 0.05));
    const hasSelection = this.forms.some((form) => form.agent.id === this.selectedId);
    this.deskAmount += ((this.view === 'desk' && hasSelection ? 1 : 0) - this.deskAmount) * ease;
    this.sectionAmount += ((this.view === 'section' && hasSelection ? 1 : 0) - this.sectionAmount) * ease;
    this.root.rotation.y = this.yaw;
    this.columnMaterial.uniforms.uTime.value = this.reducedMotion ? 0 : time;
    const columnFade = (1 - this.deskAmount) * (1 - this.sectionAmount);
    this.room.visibility.value = columnFade;
    this.room.group.visible = columnFade > 0.015;
    this.contextColumn.visible = columnFade > 0.012;
    this.contextColumn.traverse((object) => {
      if (typeof object.userData.opacity === 'number' && (object instanceof THREE.Mesh || object instanceof THREE.Sprite)) {
        (object.material as THREE.Material).opacity = object.userData.opacity * columnFade;
      }
    });
    const writeEnergy = this.shelves.render(time, columnFade, this.reducedMotion);
    this.columnMaterial.uniforms.uFade.value = columnFade;
    this.deskWall.visible = this.deskAmount > 0.02;
    this.deskWall.material.uniforms.visibility.value = this.deskAmount;
    this.floor.setView(this.deskAmount, this.sectionAmount);
    for (const form of this.forms) {
      const active = !['idle', 'paused', 'completed', 'cancelled', 'error', 'blocked'].includes(form.agent.status);
      const pulse = !this.reducedMotion && active ? 1 + Math.sin(time * 2.4 + form.phase) * 0.06 : 1;
      const selected = this.selectedId === form.agent.id;
      form.position.lerp(form.base, ease);
      form.arrival = this.reducedMotion ? 1 : Math.min(1, form.arrival + delta / 1.15);
      const settled = THREE.MathUtils.smoothstep(form.arrival, 0, 1);
      const visibility = selected ? 1 : (1 - this.sectionAmount) * (1 - this.deskAmount);
      const visible = visibility * THREE.MathUtils.lerp(0.24, 1, settled);
      form.root.visible = visible > 0.016;
      form.material.uniforms.uFade.value = visible;
      form.material.uniforms.uDesk.value = this.deskAmount;
      form.material.uniforms.uArrival.value = form.arrival;
      const target = selected ? 1 : 0;
      form.selection = this.reducedMotion ? target : THREE.MathUtils.damp(form.selection, target, 12, Math.min(delta, 0.05));
      if (Math.abs(form.selection - target) < 0.001) form.selection = target;
      const opened = this.view === 'section' && selected ? 1 : 0;
      form.opening = this.reducedMotion ? opened : THREE.MathUtils.damp(form.opening, opened, 6.8, Math.min(delta, 0.1));
      if (Math.abs(form.opening - opened) < 0.02) form.opening = opened;
      form.material.uniforms.uOpening.value = form.opening;
      form.body.visible = form.opening < 0.995;
      form.inner.visible = form.opening < 0.42;
      form.edges.visible = form.opening < 0.15;
      form.sectionShell.visible = form.cutFaces.visible = form.opening > 0.025;
      form.sectionShell.material.depthWrite = form.cutFaces.material.depthWrite = form.opening > 0.54;
      for (const plate of form.plates) plate.visible = form.opening > 0.02;
      const orbitScale = 1 - Math.max(this.deskAmount, this.sectionAmount);
      const growth = THREE.MathUtils.lerp(0.20, selectedGrowth, orbitScale) + 0.31 * this.deskAmount;
      const scale = pulse * (orbitScaleBase + form.selection * growth + form.opening * 0.64);
      (form.material.uniforms.uColor.value as THREE.Color).copy(form.color);
      (form.edges.material as THREE.LineBasicMaterial).color.copy(form.color).lerp(this.energyColor.set(0xffffff), 0.035);
      form.halo.material.color.copy(form.color);
      form.root.position.copy(form.position);
      form.root.position.y += (1 - settled) * 0.28
        + (!this.reducedMotion && active ? Math.sin(time * 0.85 + form.phase) * 0.07 : 0);
      form.root.scale.setScalar(scale * THREE.MathUtils.lerp(0.63, 1, settled));
      form.material.uniforms.uTime.value = this.reducedMotion ? 0 : time;
      form.material.uniforms.uIntensity.value = active ? 0.8 : 0.42;
      const life = this.reducedMotion ? 0 : Math.sin(time * 1.7 + form.phase);
      const drift = form.phase * 0.16 + (this.reducedMotion ? 0 : (Math.sin(time * 0.20 + form.phase) * 0.36));
      form.visual.rotation.y = THREE.MathUtils.lerp(drift, -this.yaw - 0.050, form.opening);
      const tilt = this.reducedMotion ? 0 : Math.sin(time * 0.30 + form.phase) * 0.04;
      form.visual.rotation.x = THREE.MathUtils.lerp(tilt, 0, form.opening);
      form.visual.rotation.z = form.opening * 0.035;
      form.core.scale.setScalar(1 + life * (active ? 0.12 : 0.055));
      (form.edges.material as THREE.LineBasicMaterial).opacity = (0.42 + form.selection * 0.21 + (active ? 0.08 : 0)) * visible * (1 - 0.45 * this.deskAmount);
      form.halo.scale.setScalar(1.7 + form.selection * 0.16);
      form.halo.material.opacity = ((active ? 0.38 : 0.24) + form.selection * 0.08) * visible
        * (1 - form.opening * 0.84) * (1 - this.deskAmount * 0.55);
      form.plasma.update(time, form.selection * settled * (1 - form.opening) * (1 - this.deskAmount), this.reducedMotion);
      (form.interior.material as THREE.PointsMaterial).opacity = visible * 0.75 * (1 - this.deskAmount * 0.68);
      form.edit?.render(time, orbitScale, this.reducedMotion);
      form.interior.rotation.y += this.reducedMotion ? 0 : delta * 0.22;
    }
    this.root.updateMatrixWorld(true);
    const footing = this.contextColumn.localToWorld(this.projection.set(0, columnFootY, 0));
    this.floor.setColumnLight(footing, writeEnergy * columnFade);
    const berth = this.projection.copy(firstAgentPosition).applyMatrix4(this.root.matrixWorld);
    this.launchLight += ((this.hasRoster && !this.forms.length ? 1 : 0) - this.launchLight) * ease;
    this.floor.setLaunchLight(berth, this.launchLight);
    const hero = this.view !== 'orbit' ? this.forms.find((form) => form.agent.id === this.selectedId) : undefined;
    this.trackedPoint.set(0, 0, 0);
    if (hero) {
      hero.core.getWorldPosition(this.trackedPoint);
      this.deskOrigin.copy(this.trackedPoint);
    }
    this.placeDeskStage(this.deskOrigin, time);
    this.focusPoint.lerp(this.trackedPoint, ease);
    this.focusAmount += ((hero ? 1 : 0) - this.focusAmount) * ease;
    const orbitAmount = 1 - this.focusAmount;
    const focusDistance = THREE.MathUtils.lerp(3.10, 5.6, this.deskAmount);
    // The mission heading shares the upper part of the canvas on desktop.
    const orbitAim = orbitAimY + (window.innerWidth > 650 && this.forms.length
      ? THREE.MathUtils.clamp((630 - this.canvas.clientHeight) * 0.0028, 0.14, 0.38) : 0);
    const distance = THREE.MathUtils.lerp(this.fitOrbit(delta, orbitAim), focusDistance * Math.max(1, 0.78 / this.camera.aspect), this.focusAmount);
    const cameraPanX = this.pan.x * orbitAmount + this.camera.aspect * distance
      * (this.deskAmount * 0.194 - this.sectionAmount * 0.027);
    const cameraPanY = this.pan.y * orbitAmount - this.deskAmount * 0.25;
    const aimY = this.focusPoint.y + cameraPanY + orbitAim * orbitAmount;
    const rise = THREE.MathUtils.lerp(0.169, orbitRise, orbitAmount) + this.sectionAmount * 0.030 + this.deskAmount * 0.044;
    this.camera.position.copy(this.focusPoint);
    this.camera.position.x += cameraPanX;
    this.camera.position.y = aimY + distance * rise;
    this.camera.position.z += distance;
    this.camera.lookAt(this.focusPoint.x + cameraPanX, aimY, this.focusPoint.z);
    this.camera.updateMatrixWorld();
    this.hovered = this.view === 'orbit' && this.hoverPoint && !this.dragging
      ? this.pickTarget(this.hoverPoint.x, this.hoverPoint.y) : undefined;
    this.canvas.classList.toggle('orbit-target', Boolean(this.hovered));
    const hovered = this.hovered === 'column' ? undefined : this.hovered;
    this.shelves.hoveredKey = hovered && 'noteKey' in hovered ? hovered.noteKey : undefined;
    if (hovered && 'edges' in hovered) {
      const edge = hovered.edges.material as THREE.LineBasicMaterial;
      edge.color.lerp(this.energyColor.set(0xffeccf), 0.38);
      edge.opacity = Math.min(1, edge.opacity + 0.20);
    }
    const expired: Beam[] = [];
    let webIntensity = 0;
    for (const beam of this.beams) {
      const age = time - beam.created;
      const source = this.forms.find((form) => form.agent.id === beam.agentId);
      const recipient = this.peerRecipient(beam.peer);
      if (age > beam.duration || !source || source.agent.run_id !== beam.runId || (beam.peer && !recipient)) {
        expired.push(beam);
        continue;
      }
      beam.line.visible = beam.glow.visible = beam.particles.visible = age >= 0 && this.view === 'orbit';
      if (beam.plasma) {
        beam.plasma.visible = beam.line.visible;
        beam.plasma.material.uniforms.age.value = this.reducedMotion ? 0 : age;
        beam.plasma.material.uniforms.intensity.value = Math.min(1, beam.duration - age);
      }
      if (!beam.line.visible) continue;
      const strength = 1 - age / beam.duration;
      const web = beam.target === 'web';
      const packet = web || Boolean(beam.peer);
      if (web) webIntensity = Math.max(webIntensity, strength * strength);
      this.updateBeam(beam, source, recipient);
      beam.line.material.opacity = (packet ? 0.48 : 0.68) * strength;
      beam.glow.material.opacity = (packet ? 0.10 : 0.13) * strength;
      beam.particles.material.opacity = 0.9 * strength;
      const positions = beam.particles.geometry.attributes.position as THREE.BufferAttribute;
      const advance = this.reducedMotion ? (packet ? 0.62 : 0.7) : age * (packet ? 0.70 : 0.41);
      for (let i = 0; i < positions.count; i += 1) {
        const offset = i / positions.count;
        const t = packet ? THREE.MathUtils.clamp(advance - offset * 0.34, 0, 1) : (offset * 0.64 + advance) % 1;
        beam.curve.getPoint(beam.inward ? 1 - t : t, this.beamPoint);
        positions.setXYZ(i, this.beamPoint.x, this.beamPoint.y, this.beamPoint.z);
      }
      positions.needsUpdate = true;
      beam.particles.geometry.computeBoundingSphere();
    }
    for (const beam of expired) { this.beams.splice(this.beams.indexOf(beam), 1); this.removeBeam(beam); }
    this.gateway.render(this.webSourcesAvailable, webIntensity, orbitAmount, this.reducedMotion);
    this.renderer.setClearColor(0x07050b, this.sectionAmount * 0.985);
    this.renderer.render(this.scene, this.camera);
    this.drawLabels();
  };
}
