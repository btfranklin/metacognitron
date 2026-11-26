import * as THREE from 'three';
import { SelectionPlasma } from './plasma';
import type { Agent, AgentStatus, SwarmEvent } from './types';

type AgentShape = 'cube' | 'octahedron' | 'dodecahedron' | 'icosahedron' | 'tetrahedron' | 'prism';
type AgentForm = { root: THREE.Group; visual: THREE.Group; shape: AgentShape; body: THREE.Mesh; material: THREE.ShaderMaterial; edges: THREE.LineSegments; core: THREE.Group; coreLight: THREE.Sprite; coreGlow: THREE.Sprite; halo: THREE.Sprite; fieldRings: THREE.Mesh[]; interior: THREE.Points; plasma: SelectionPlasma; agent: Agent; base: THREE.Vector3; phase: number; selection: number };
type Beam = { line: THREE.Line; particles: THREE.Points; curve: THREE.QuadraticBezierCurve3; agentId: string; created: number };
const roleShapes: Record<string, AgentShape> = {
  builder: 'cube', researcher: 'octahedron', reviewer: 'dodecahedron',
  coordinator: 'icosahedron', tester: 'tetrahedron', designer: 'prism',
};
const statusColors: Record<AgentStatus, number> = {
  idle: 0x8e8ba7, thinking: 0x9b7bff, reading: 0x52c8ee, writing: 0x57dca7,
  running: 0xffbf66, editing_context: 0xe783ec, sharing: 0x64d2ff, paused: 0xffd878,
  completed: 0x63d7a0, cancelled: 0x858199, error: 0xff6d84, blocked: 0xff9b61,
};

export class SwarmScene {
  private renderer!: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera;
  private raycaster = new THREE.Raycaster();
  private pointer = new THREE.Vector2();
  private root = new THREE.Group();
  private agentGroup = new THREE.Group();
  private forms: AgentForm[] = [];
  private hitTargets: THREE.Object3D[] = [];
  private beams: Beam[] = [];
  private stars!: THREE.Points;
  private contextPoints!: THREE.Points;
  private contextColumn = new THREE.Group();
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
  private onRotationChange: (enabled: boolean) => void;
  private pointerDown = { x: 0, y: 0 };
  private pointerMoved = false;
  private dragging = false;
  private pointerId = -1;
  private yaw = -0.08;
  private pitch = 0.08;
  private initialZoom = 1;
  private zoom = 1;
  private pan = new THREE.Vector3();
  private canvas: HTMLCanvasElement;
  private unavailable = false;
  private resizeObserver: ResizeObserver;
  private listeners = new AbortController();

  constructor(canvas: HTMLCanvasElement, onSelect: (id: string) => void, onRotationChange: (enabled: boolean) => void = () => {}) {
    this.canvas = canvas;
    this.onSelect = onSelect;
    this.onRotationChange = onRotationChange;
    this.resizeObserver = new ResizeObserver(() => this.resize());
    const rect = canvas.getBoundingClientRect();
    this.initialZoom = rect.width <= 650 ? 1.2 : 1;
    this.zoom = this.initialZoom;
    this.camera = new THREE.PerspectiveCamera(43, Math.max(1, rect.width) / Math.max(1, rect.height), 0.1, 100);
    this.camera.position.set(0, 0.3, 11);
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
    this.scene.fog = new THREE.FogExp2(0x11111c, 0.038);
    this.scene.add(new THREE.AmbientLight(0x9385bd, 1.4));
    const key = new THREE.PointLight(0x8e73ff, 20, 20);
    key.position.set(0, 4, 5);
    this.scene.add(key);
    const fill = new THREE.PointLight(0x42d6ee, 12, 18);
    fill.position.set(-6, 1, -1);
    this.scene.add(fill);
    const grid = new THREE.GridHelper(24, 30, 0x514274, 0x2b2940);
    grid.position.y = -2.5;
    const gridMaterial = grid.material as THREE.Material;
    gridMaterial.transparent = true;
    gridMaterial.opacity = 0.26;
    this.scene.add(grid);
    this.scene.add(this.root);
    this.root.add(this.agentGroup);
    this.makeStars();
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
    this.agentGroup.clear();
    this.forms = [];
    this.hitTargets = [];
    const positions = this.agentPositions(agents.length);
    agents.forEach((agent, index) => {
      const previous = old.get(agent.id);
      const point = positions[index] ?? new THREE.Vector3();
      const form = previous ?? this.makeForm(agent, point, index);
      old.delete(agent.id);
      const shape = this.shapeForRole(agent.role);
      if (form.shape !== shape) {
        const geometry = this.shapeGeometry(shape);
        form.body.geometry.dispose();
        form.edges.geometry.dispose();
        form.body.geometry = geometry;
        form.edges.geometry = new THREE.EdgesGeometry(geometry, 20);
        form.shape = shape;
      }
      form.agent = agent;
      form.base.copy(point);
      form.root.position.copy(point);
      const color = statusColors[agent.status] ?? 0x9b7bff;
      (form.material.uniforms.uColor.value as THREE.Color).setHex(color);
      form.material.uniforms.uIntensity.value = ['idle', 'paused', 'completed', 'cancelled'].includes(agent.status) ? 0.22 : 0.8;
      form.halo.material.color.setHex(color);
      (form.edges.material as THREE.LineBasicMaterial).color.copy(new THREE.Color(color).lerp(new THREE.Color(0xffffff), 0.25));
      form.coreGlow.material.color.copy(new THREE.Color(color).lerp(new THREE.Color(0xfff1dd), 0.55));
      (form.interior.material as THREE.PointsMaterial).color.setHex(color);
      form.fieldRings.forEach((field) => ((field.material as THREE.MeshBasicMaterial).color.setHex(color)));
      form.plasma.setColor(color);
      this.agentGroup.add(form.root);
      this.forms.push(form);
      this.hitTargets.push(form.body);
    });
    old.forEach((form) => this.disposeForm(form));
    this.updateColumn(agents);
  }

  consumeEvent(event: SwarmEvent): void {
    const beamKinds: Record<string, number> = {
      'workspace.read': 0x51d2ed, 'workspace.write': 0x74dda6,
      'shared.read': 0x9a7cff, 'shared.write': 0xe38cf0,
    };
    const color = beamKinds[event.kind];
    if (color && event.agent_id) this.makeBeam(event.agent_id, color);
    if (event.kind === 'context.edited' && event.agent_id) {
      const form = this.forms.find((item) => item.agent.id === event.agent_id);
      if (form) form.phase = -Math.PI / 2;
    }
  }

  dispose(): void {
    cancelAnimationFrame(this.frame);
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
    textures.forEach((texture) => texture.dispose());
    materials.forEach((material) => material.dispose());
    geometries.forEach((geometry) => geometry.dispose());
    if (!this.unavailable) this.renderer.dispose();
  }

  private makeStars(): void {
    const positions = new Float32Array(1500 * 3);
    for (let i = 0; i < 1500; i += 1) {
      positions[i * 3] = (Math.random() - 0.5) * 34;
      positions[i * 3 + 1] = (Math.random() - 0.5) * 18;
      positions[i * 3 + 2] = -Math.random() * 20 - 3;
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    const material = new THREE.PointsMaterial({ color: 0x9e9bc2, size: 0.018, transparent: true, opacity: 0.52, sizeAttenuation: true });
    this.stars = new THREE.Points(geometry, material);
    this.scene.add(this.stars);
  }

  private makeContextColumn(): void {
    const positions = new Float32Array(23 * 3);
    for (let i = 0; i < 23; i += 1) {
      const angle = i * 2.399;
      const radius = 0.05 + (i % 4) * 0.035;
      positions[i * 3] = Math.cos(angle) * radius;
      positions[i * 3 + 1] = i * 0.18 - 2.05;
      positions[i * 3 + 2] = Math.sin(angle) * radius;
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    const material = new THREE.PointsMaterial({ map: this.glowTexture(), color: 0xd5caff, size: 0.25, transparent: true, opacity: 1, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true, toneMapped: false });
    this.contextPoints = new THREE.Points(geometry, material);
    this.contextColumn.add(this.contextPoints);
    this.columnMaterial = new THREE.ShaderMaterial({
      uniforms: { uTime: { value: 0 } },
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
        varying vec2 vUv;
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        void main() {
          float rim = pow(1.0 - abs(dot(normalize(vNormalView), normalize(vViewDirection))), 2.4);
          float scan = pow(0.5 + 0.5 * sin(vUv.y * 420.0 - uTime * 0.8), 10.0);
          float rails = pow(0.5 + 0.5 * cos(vUv.x * 50.2655), 80.0);
          float band = exp(-pow((fract(vUv.y - uTime * 0.055) - 0.5) / 0.035, 2.0));
          float ends = smoothstep(0.0, 0.035, vUv.y) * smoothstep(0.0, 0.035, 1.0 - vUv.y);
          vec3 color = mix(vec3(0.48, 0.28, 1.0), vec3(0.22, 0.88, 1.0), 0.5 + 0.5 * sin(vUv.y * 4.2 + uTime * 0.15));
          float density = 0.025 + rim * 0.3 + scan * 0.045 + rails * 0.08 + band * 0.1;
          gl_FragColor = vec4(color * (1.1 + rim * 0.45), density * ends);
        }
      `,
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    });
    const shell = new THREE.Mesh(new THREE.CylinderGeometry(0.52, 0.52, 4.25, 72, 1, true), this.columnMaterial);
    shell.position.y = -0.07;
    this.contextColumn.add(shell);
    const ringGeo = new THREE.TorusGeometry(0.52, 0.007, 6, 96);
    const glowGeo = new THREE.TorusGeometry(0.52, 0.026, 8, 96);
    for (const y of [-2.195, -0.75, 0.55, 2.055]) {
      const end = y < -2 || y > 2;
      const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color: end ? 0x9eacff : 0x65dfff, transparent: true, opacity: end ? 0.85 : 0.4, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
      ring.position.y = y;
      ring.rotation.x = Math.PI / 2;
      this.contextColumn.add(ring);
      const glow = new THREE.Mesh(glowGeo, new THREE.MeshBasicMaterial({ color: 0x777aff, transparent: true, opacity: end ? 0.13 : 0.055, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
      glow.position.copy(ring.position);
      glow.rotation.copy(ring.rotation);
      this.contextColumn.add(glow);
    }
    this.contextColumn.position.set(0, 0.1, 0.5);
    this.root.add(this.contextColumn);
  }

  private agentPositions(count: number): THREE.Vector3[] {
    if (!count) return [];
    const positions: THREE.Vector3[] = [];
    const spacing = count === 1 ? 0 : Math.min(2.1, 6.2 / (count - 1));
    for (let i = 0; i < count; i += 1) {
      const progress = count === 1 ? 0.5 : i / (count - 1);
      const x = count === 1 ? 2.3 : (i - (count - 1) / 2) * spacing;
      const y = Math.sin(progress * Math.PI) * 0.55 - 0.12;
      const centerForm = count > 2 && i === Math.floor(count / 2);
      positions.push(new THREE.Vector3(x, y, centerForm ? 1.55 : 0.35 + Math.cos(progress * Math.PI * 2) * 0.13));
    }
    return positions;
  }

  private shapeForRole(role: string): AgentShape {
    const name = role.trim().toLowerCase();
    if (Object.hasOwn(roleShapes, name)) return roleShapes[name];
    let hash = 0;
    for (const letter of name) hash = (hash * 31 + letter.charCodeAt(0)) >>> 0;
    const shapes = Object.values(roleShapes);
    return shapes[hash % shapes.length];
  }

  private shapeGeometry(shape: AgentShape): THREE.BufferGeometry {
    let geometry: THREE.BufferGeometry;
    switch (shape) {
      case 'cube': geometry = new THREE.BoxGeometry(0.5, 0.5, 0.5).rotateX(0.24).rotateY(0.62); break;
      case 'octahedron': geometry = new THREE.OctahedronGeometry(0.4).scale(0.8, 1.14, 0.8).rotateY(0.2); break;
      case 'dodecahedron': geometry = new THREE.DodecahedronGeometry(0.4).rotateX(0.08).rotateY(0.28); break;
      case 'icosahedron': geometry = new THREE.IcosahedronGeometry(0.4).rotateY(0.45); break;
      case 'tetrahedron': geometry = new THREE.TetrahedronGeometry(0.4).rotateX(0.18).rotateY(0.45); break;
      case 'prism': geometry = new THREE.CylinderGeometry(0.31, 0.31, 0.62, 3).rotateY(-0.3); break;
    }
    if (geometry.index) {
      const indexed = geometry;
      geometry = indexed.toNonIndexed();
      indexed.dispose();
    }
    geometry.computeVertexNormals();
    geometry.computeBoundingSphere();
    const scale = 0.375 / geometry.boundingSphere!.radius;
    geometry.scale(scale, scale, scale);
    geometry.computeBoundingSphere();
    return geometry;
  }

  private makeForm(agent: Agent, position: THREE.Vector3, index: number): AgentForm {
    const root = new THREE.Group();
    const visual = new THREE.Group();
    const shape = this.shapeForRole(agent.role);
    const color = statusColors[agent.status] ?? 0x9b7bff;
    const material = new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(color) },
        uTime: { value: 0 },
        uIntensity: { value: ['idle', 'paused', 'completed', 'cancelled'].includes(agent.status) ? 0.22 : 0.8 },
      },
      vertexShader: `
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        varying vec3 vSurface;
        void main() {
          vec4 viewPosition = modelViewMatrix * vec4(position, 1.0);
          vNormalView = normalize(normalMatrix * normal);
          vViewDirection = normalize(-viewPosition.xyz);
          vSurface = position;
          gl_Position = projectionMatrix * viewPosition;
        }
      `,
      fragmentShader: `
        uniform vec3 uColor;
        uniform float uTime;
        uniform float uIntensity;
        varying vec3 vNormalView;
        varying vec3 vViewDirection;
        varying vec3 vSurface;
        void main() {
          float facing = abs(dot(normalize(vNormalView), normalize(vViewDirection)));
          float rim = pow(1.0 - facing, 2.0);
          float shimmer = 0.94 + 0.06 * sin(uTime * 1.6 + vSurface.y * 9.0);
          float innerLight = 1.0 - smoothstep(0.1, 0.46, length(vSurface));
          float alpha = (0.07 + rim * 0.15 + uIntensity * 0.025) * shimmer;
          vec3 energy = uColor * (0.38 + rim * 0.75 + innerLight * 0.5);
          gl_FragColor = vec4(energy, alpha);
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
    const core = new THREE.Group();
    const coreLight = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.orbTexture(), color: 0xfff4df, transparent: true, opacity: 0.96, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
    coreLight.scale.setScalar(0.24);
    const coreGlow = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.glowTexture(), color: new THREE.Color(color).lerp(new THREE.Color(0xfff1dd), 0.55), transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
    coreGlow.scale.setScalar(0.62);
    core.add(coreGlow, coreLight);
    const haloMaterial = new THREE.SpriteMaterial({ map: this.glowTexture(), color, transparent: true, opacity: 0.32, depthWrite: false, blending: THREE.AdditiveBlending });
    const halo = new THREE.Sprite(haloMaterial);
    halo.scale.set(2.2, 2.2, 1);
    const fieldRings: THREE.Mesh[] = [];
    for (let i = 0; i < 2; i += 1) {
      const field = new THREE.Mesh(new THREE.TorusGeometry(0.44 + i * 0.035, 0.0035, 4, 88), new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.2, blending: THREE.AdditiveBlending, depthWrite: false }));
      field.rotation.set(0.75 + i * 0.64, 0.4 + i * 0.82, 0.3 + i * 0.58);
      fieldRings.push(field);
    }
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
    visual.add(body, edges, interior, core);
    root.add(halo, ...fieldRings, visual, plasma.group);
    root.position.copy(position);
    return { root, visual, shape, body, material, edges, core, coreLight, coreGlow, halo, fieldRings, interior, plasma, agent, base: position.clone(), phase: index * 0.76, selection: 0 };
  }

  private disposeForm(form: AgentForm): void {
    form.body.geometry.dispose();
    form.material.dispose();
    form.halo.material.map?.dispose();
    form.halo.material.dispose();
    for (const ring of form.fieldRings) { ring.geometry.dispose(); (ring.material as THREE.Material).dispose(); }
    form.edges.geometry.dispose();
    (form.edges.material as THREE.Material).dispose();
    form.coreLight.material.map?.dispose();
    form.coreLight.material.dispose();
    form.coreGlow.material.map?.dispose();
    form.coreGlow.material.dispose();
    form.interior.geometry.dispose();
    (form.interior.material as THREE.Material).dispose();
    ((form.interior.material as THREE.PointsMaterial).map)?.dispose();
    form.plasma.dispose();
  }

  private glowTexture(): THREE.Texture {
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
    return new THREE.CanvasTexture(canvas);
  }

  private orbTexture(): THREE.Texture {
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
    return new THREE.CanvasTexture(canvas);
  }

  private makeBeam(agentId: string, colorValue: number): void {
    const source = this.forms.find((form) => form.agent.id === agentId);
    if (!source) return;
    const curve = new THREE.QuadraticBezierCurve3(new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3());
    const lineGeometry = new THREE.BufferGeometry();
    lineGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(65 * 3), 3));
    const color = new THREE.Color(colorValue);
    const lineMaterial = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.78, blending: THREE.AdditiveBlending, depthWrite: false });
    const line = new THREE.Line(lineGeometry, lineMaterial);
    const particlePositions = new Float32Array(14 * 3);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3));
    const particles = new THREE.Points(geometry, new THREE.PointsMaterial({ map: this.glowTexture(), color, size: 0.08, transparent: true, opacity: 0.9, blending: THREE.AdditiveBlending, depthWrite: false }));
    this.root.add(line, particles);
    const beam = { line, particles, curve, agentId, created: this.clock.getElapsed() };
    this.root.updateMatrixWorld(true);
    this.updateBeam(beam, source);
    this.beams.push(beam);
    if (this.beams.length > 8) this.removeBeam(this.beams.shift()!);
  }

  private removeBeam(beam: Beam): void {
    this.root.remove(beam.line, beam.particles);
    beam.line.geometry.dispose();
    (beam.line.material as THREE.Material).dispose();
    beam.particles.geometry.dispose();
    (beam.particles.material as THREE.PointsMaterial).map?.dispose();
    (beam.particles.material as THREE.Material).dispose();
  }

  private updateBeam(beam: Beam, source: AgentForm): void {
    this.root.worldToLocal(source.core.getWorldPosition(beam.curve.v0));
    this.root.worldToLocal(this.contextColumn.getWorldPosition(beam.curve.v2));
    beam.curve.v2.y += 0.05;
    beam.curve.v1.copy(beam.curve.v0).lerp(beam.curve.v2, 0.5);
    beam.curve.v1.y += 0.34;
    const positions = beam.line.geometry.attributes.position as THREE.BufferAttribute;
    for (let i = 0; i < positions.count; i += 1) {
      beam.curve.getPoint(i / (positions.count - 1), this.beamPoint);
      positions.setXYZ(i, this.beamPoint.x, this.beamPoint.y, this.beamPoint.z);
    }
    positions.needsUpdate = true;
    beam.line.geometry.computeBoundingSphere();
  }

  private updateColumn(agents: Agent[]): void {
    const points = this.contextPoints.geometry.attributes.position as THREE.BufferAttribute;
    const array = points.array as Float32Array;
    const count = Math.min(agents.length, 23);
    for (let i = 0; i < array.length / 3; i += 1) {
      const active = i < count * 3 + 2;
      const angle = i * 2.399;
      const radius = active ? 0.09 + (i % 4) * 0.04 : 0.025;
      array[i * 3] = Math.cos(angle) * radius;
      array[i * 3 + 1] = i * 0.18 - 2.05;
      array[i * 3 + 2] = Math.sin(angle) * radius;
    }
    points.needsUpdate = true;
  }

  private bindControls(): void {
    this.canvas.addEventListener('pointerdown', (event) => {
      this.pointerDown = { x: event.clientX, y: event.clientY };
      this.pointerMoved = false;
      this.pointerId = event.pointerId;
      this.dragging = true;
      this.canvas.setPointerCapture(event.pointerId);
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('pointermove', (event) => {
      if (!this.dragging || this.pointerId !== event.pointerId) return;
      const dx = event.clientX - this.pointerDown.x;
      const dy = event.clientY - this.pointerDown.y;
      if (Math.hypot(dx, dy) > 4) this.pointerMoved = true;
      if (event.buttons === 1) {
        if (event.shiftKey || event.button === 1) {
          this.pan.x += dx * 0.008 / this.zoom;
          this.pan.y -= dy * 0.008 / this.zoom;
        } else {
          this.yaw += dx * 0.003;
          this.pitch = THREE.MathUtils.clamp(this.pitch + dy * 0.0025, -0.58, 0.58);
        }
      }
      this.pointerDown = { x: event.clientX, y: event.clientY };
    }, { signal: this.listeners.signal });
    this.canvas.addEventListener('pointerup', (event) => {
      this.dragging = false;
      this.pointerId = -1;
      if (this.pointerMoved) return;
      const rect = this.canvas.getBoundingClientRect();
      this.pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
      this.raycaster.setFromCamera(this.pointer, this.camera);
      const hit = this.raycaster.intersectObjects(this.hitTargets, false)[0]?.object;
      const form = this.forms.find((item) => item.body === hit);
      if (form) this.onSelect(form.agent.id);
    }, { signal: this.listeners.signal });
    for (const event of ['pointercancel', 'lostpointercapture']) {
      this.canvas.addEventListener(event, () => { this.dragging = false; this.pointerId = -1; }, { signal: this.listeners.signal });
    }
    this.canvas.addEventListener('wheel', (event) => {
      event.preventDefault();
      this.zoom = THREE.MathUtils.clamp(this.zoom * Math.exp(-event.deltaY * 0.001), 0.64, 1.75);
    }, { passive: false, signal: this.listeners.signal });
    this.canvas.addEventListener('dblclick', () => { this.yaw = 0; this.pitch = 0.08; this.pan.set(0, 0, 0); this.zoom = this.initialZoom; }, { signal: this.listeners.signal });
    this.canvas.addEventListener('keydown', (event) => {
      if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', '+', '=', '-', '0'].includes(event.key)) event.preventDefault();
      if (event.key === 'ArrowLeft') this.yaw -= 0.08;
      if (event.key === 'ArrowRight') this.yaw += 0.08;
      if (event.key === 'ArrowUp') this.pitch = THREE.MathUtils.clamp(this.pitch - 0.06, -0.58, 0.58);
      if (event.key === 'ArrowDown') this.pitch = THREE.MathUtils.clamp(this.pitch + 0.06, -0.58, 0.58);
      if (event.key === '+' || event.key === '=') this.zoom = Math.min(1.75, this.zoom + 0.1);
      if (event.key === '-') this.zoom = Math.max(0.64, this.zoom - 0.1);
      if (event.key === '0') { this.yaw = 0; this.pitch = 0.08; this.pan.set(0, 0, 0); this.zoom = this.initialZoom; }
    }, { signal: this.listeners.signal });
  }

  private resize(): void {
    if (this.unavailable) return;
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    this.camera.aspect = rect.width / rect.height;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(rect.width, rect.height, false);
  }

  private animate = (timestamp: number): void => {
    if (this.unavailable) return;
    this.frame = requestAnimationFrame(this.animate);
    this.clock.update(timestamp);
    const time = this.clock.getElapsed();
    const delta = this.clock.getDelta();
    if (this.autoRotate) this.yaw += Math.min(delta, 0.05) * 0.025;
    this.camera.position.x = this.pan.x;
    this.camera.position.y = 0.3 + this.pan.y;
    this.camera.position.z = 11 / this.zoom;
    this.root.rotation.y = this.yaw;
    this.root.rotation.x = this.pitch;
    this.contextColumn.rotation.y = this.reducedMotion ? 0 : time * 0.08;
    this.columnMaterial.uniforms.uTime.value = this.reducedMotion ? 0 : time;
    if (!this.reducedMotion) this.stars.rotation.y += delta * 0.003;
    for (const form of this.forms) {
      const active = !['idle', 'paused', 'completed', 'cancelled'].includes(form.agent.status);
      const pulse = !this.reducedMotion && active ? 1 + Math.sin(time * 2.4 + form.phase) * 0.06 : 1;
      const selected = this.selectedId === form.agent.id;
      const target = selected ? 1 : 0;
      form.selection = this.reducedMotion ? target : THREE.MathUtils.damp(form.selection, target, 12, Math.min(delta, 0.05));
      if (Math.abs(form.selection - target) < 0.001) form.selection = target;
      const scale = pulse * (1 + form.selection * 0.04);
      form.root.position.y = form.base.y + (!this.reducedMotion && active ? Math.sin(time * 0.85 + form.phase) * 0.07 : 0);
      form.root.scale.setScalar(scale);
      form.material.uniforms.uTime.value = this.reducedMotion ? 0 : time;
      form.material.uniforms.uIntensity.value = active ? 0.8 : 0.42;
      const life = this.reducedMotion ? 0 : Math.sin(time * 1.7 + form.phase);
      form.visual.rotation.y = form.phase * 0.16 + (this.reducedMotion ? 0 : time * 0.12);
      form.visual.rotation.x = this.reducedMotion ? 0 : Math.sin(time * 0.3 + form.phase) * 0.04;
      form.core.rotation.y = this.reducedMotion ? 0 : time * 0.35;
      form.core.scale.setScalar(1 + life * (active ? 0.12 : 0.055));
      form.coreLight.material.opacity = 0.91 + life * 0.04;
      form.coreGlow.material.opacity = (active ? 0.96 : 0.82) + life * 0.05;
      (form.edges.material as THREE.LineBasicMaterial).opacity = 0.62 + form.selection * 0.12 + (active ? 0.1 : 0);
      form.halo.scale.setScalar(2.2 + form.selection * 0.2);
      form.halo.material.opacity = (active ? 0.38 : 0.24) + form.selection * 0.08;
      form.fieldRings.forEach((ring) => {
        ring.visible = form.selection < 1;
        (ring.material as THREE.MeshBasicMaterial).opacity = 0.2 * (1 - form.selection);
      });
      form.plasma.update(time, form.selection, this.reducedMotion);
      form.fieldRings.slice(1).forEach((ring, index) => { ring.rotation.z += this.reducedMotion ? 0 : delta * (index ? -0.12 : 0.16); });
      form.interior.rotation.y += this.reducedMotion ? 0 : delta * 0.22;
    }
    this.root.updateMatrixWorld(true);
    const expired: Beam[] = [];
    for (const beam of this.beams) {
      const age = time - beam.created;
      const source = this.forms.find((form) => form.agent.id === beam.agentId);
      if (age > 3.6 || !source) { expired.push(beam); continue; }
      this.updateBeam(beam, source);
      const lineMaterial = beam.line.material as THREE.LineBasicMaterial;
      lineMaterial.opacity = Math.max(0, 0.78 * (1 - age / 3.6));
      const linePositions = beam.line.geometry.attributes.position.array as Float32Array;
      const points = beam.line.geometry.attributes.position.count;
      const positions = beam.particles.geometry.attributes.position as THREE.BufferAttribute;
      (beam.particles.material as THREE.PointsMaterial).opacity = 0.9 * (1 - age / 3.6);
      for (let i = 0; i < positions.count; i += 1) {
        const t = (i / positions.count + (this.reducedMotion ? 0 : age * 0.29)) % 1;
        const index = Math.min(points - 1, Math.floor(t * (points - 1)));
        positions.setXYZ(i, linePositions[index * 3], linePositions[index * 3 + 1], linePositions[index * 3 + 2]);
      }
      positions.needsUpdate = true;
      beam.particles.geometry.computeBoundingSphere();
    }
    for (const beam of expired) { this.beams.splice(this.beams.indexOf(beam), 1); this.removeBeam(beam); }
    this.renderer.render(this.scene, this.camera);
  };
}
