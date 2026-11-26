import * as THREE from 'three';

const vertexShader = `
  uniform float uTime;
  uniform float uSeed;
  uniform float uWidth;
  attribute vec3 aTangent;
  varying vec2 vUv;
  void main() {
    vUv = uv;
    vec3 radial = normalize(vec3(position.x, 0.0, position.z));
    float ripple = sin(uv.x * 27.0 + uTime * 1.3 + uSeed) * 0.0035
                 + sin(uv.x * 11.0 - uTime * 0.8 + uSeed) * 0.002;
    vec3 drift = radial * ripple + vec3(0.0, sin(uv.x * 17.0 - uTime * 1.1 + uSeed) * 0.006, 0.0);
    vec4 center = modelViewMatrix * vec4(position + drift, 1.0);
    vec3 tangent = mat3(modelViewMatrix) * aTangent;
    vec2 side = normalize(vec2(-tangent.y, tangent.x) + vec2(0.0001, 0.0002));
    float width = uWidth * (0.9 + 0.1 * sin(uv.x * 19.0 - uTime * 1.8 + uSeed));
    center.xy += side * (uv.y - 0.5) * width;
    gl_Position = projectionMatrix * center;
  }
`;

const fragmentShader = `
  uniform vec3 uColor;
  uniform float uTime;
  uniform float uSeed;
  uniform float uSelection;
  varying vec2 vUv;

  float hash(vec2 p) {
    return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
  }
  float noise(vec2 p) {
    vec2 cell = floor(p);
    vec2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(cell), hash(cell + vec2(1.0, 0.0)), f.x),
               mix(hash(cell + vec2(0.0, 1.0)), hash(cell + vec2(1.0)), f.x), f.y);
  }
  float turbulence(vec2 p) {
    float value = 0.0;
    float weight = 0.57;
    for (int i = 0; i < 3; i++) {
      value += noise(p) * weight;
      p = p * 2.13 + vec2(7.1, 3.7);
      weight *= 0.48;
    }
    return value;
  }
  void main() {
    float across = (vUv.y - 0.5) * 2.0;
    vec2 flow = vec2(vUv.x * 19.0 - uTime * 0.9 + uSeed, across * 2.8);
    float eddies = turbulence(flow);
    float warped = across + (eddies - 0.5) * 0.8;
    float envelope = pow(max(0.0, 1.0 - abs(across)), 1.4);
    float gas = exp(-warped * warped * 4.0) * (0.5 + eddies * 0.85) * envelope;
    float filament = warped + sin(vUv.x * 31.0 - uTime * 1.4 + uSeed) * 0.065;
    float hot = exp(-filament * filament * 65.0);
    float strandOffset = warped - 0.2 + eddies * 0.12;
    float strand = exp(-strandOffset * strandOffset * 170.0) * 0.32;
    float surge = noise(vec2(vUv.x * 18.0 - uTime * 1.6 + uSeed, uSeed));
    float heat = surge * surge * surge * 1.2 + 0.1;
    float taper = smoothstep(0.0, 0.08, vUv.x) * smoothstep(0.0, 0.14, 1.0 - vUv.x);
    vec3 emission = uColor * (0.65 + gas * 0.7 + strand * 2.0)
                  + vec3(1.0, 1.02, 1.05) * hot * heat * 1.2;
    float alpha = uSelection * taper * min(0.9, gas * 0.85 + hot * (0.2 + heat * 0.6));
    gl_FragColor = vec4(emission, alpha);
    #include <colorspace_fragment>
  }
`;

export class SelectionPlasma {
  readonly group = new THREE.Group();
  private color: THREE.Color;
  private streams: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial>[] = [];

  constructor(color: number, private phase: number) {
    this.color = new THREE.Color(color);
    for (let index = 0; index < 2; index++) {
      const geometry = this.streamGeometry(index);
      const material = new THREE.ShaderMaterial({
        uniforms: {
          uColor: { value: this.color },
          uTime: { value: 0 },
          uSeed: { value: phase * 3.7 + index * 8.13 },
          uWidth: { value: index ? 0.09 : 0.135 },
          uSelection: { value: 0 },
        },
        vertexShader, fragmentShader,
        transparent: true,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        side: THREE.DoubleSide,
        toneMapped: false,
      });
      const stream = new THREE.Mesh(geometry, material);
      this.streams.push(stream);
      this.group.add(stream);
    }
    this.group.visible = false;
  }

  setColor(color: number): void { this.color.setHex(color); }

  update(time: number, selection: number, reducedMotion: boolean): void {
    this.group.visible = selection > 0;
    if (!this.group.visible) return;
    const t = reducedMotion ? 0 : time;
    this.group.rotation.set(0.2, t * 0.62 + this.phase * 0.16, 0.06);
    for (const stream of this.streams) {
      stream.material.uniforms.uTime.value = t;
      stream.material.uniforms.uSelection.value = selection;
    }
  }

  dispose(): void {
    this.group.removeFromParent();
    for (const stream of this.streams) { stream.geometry.dispose(); stream.material.dispose(); }
    this.group.clear();
  }

  private streamGeometry(index: number): THREE.BufferGeometry {
    const samples = 96;
    const positions = new Float32Array((samples + 1) * 6);
    const tangents = new Float32Array(positions.length);
    const uvs = new Float32Array((samples + 1) * 4);
    const indices: number[] = [];
    let radius = 0;
    const tilt = new THREE.Euler(index ? -0.16 : 0.14, 0, index ? 0.07 : -0.04);
    const pointAt = (t: number): THREE.Vector3 => {
      const angle = index * 2.7 + t * (index ? 4.6 : 5.1);
      const radius = 0.413 + index * 0.007 + Math.sin(angle * 3 + index) * 0.006;
      return new THREE.Vector3(Math.cos(angle) * radius, Math.sin(angle * 2 + index) * 0.012, Math.sin(angle) * radius).applyEuler(tilt);
    };
    for (let step = 0; step <= samples; step++) {
      const t = step / samples;
      const point = pointAt(t);
      radius = Math.max(radius, point.length());
      const tangent = pointAt(t + 1 / samples).sub(pointAt(t - 1 / samples)).normalize();
      for (let side = 0; side < 2; side++) {
        const vertex = step * 2 + side;
        positions.set([point.x, point.y, point.z], vertex * 3);
        tangents.set([tangent.x, tangent.y, tangent.z], vertex * 3);
        uvs.set([t, side], vertex * 2);
      }
      if (step < samples) {
        const a = step * 2;
        indices.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute('aTangent', new THREE.BufferAttribute(tangents, 3));
    geometry.setAttribute('uv', new THREE.BufferAttribute(uvs, 2));
    geometry.setIndex(indices);
    geometry.boundingSphere = new THREE.Sphere(new THREE.Vector3(), radius + (index ? 0.054 : 0.076));
    return geometry;
  }
}
