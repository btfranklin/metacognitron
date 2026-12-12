import * as THREE from 'three';
import type { SwarmEvent } from './types';

export const gatewayRadius = 0.87;

export function reportsWebReturn(event: SwarmEvent): boolean {
  if (event.kind !== 'web.search') return false;
  const { action, status, sources, citations } = event.payload;
  const hasSource = [sources, citations].some((items) => Array.isArray(items) && items.length > 0);
  if (action === 'citations') return (status == null || status === 'completed') && hasSource;
  if (action !== 'search' && action !== 'open_page' && action !== 'find_in_page') return false;
  return status === 'completed' || (status == null && hasSource);
}

/** A fixed station at the edge of the chamber. The light rises on receipt. */
export function webGateway(glowTexture: THREE.Texture) {
  const group = new THREE.Group();
  group.position.set(3.93, 1.25, -2.25);
  group.rotation.set(-0.13, -0.30, 0.23);
  group.visible = false;

  const arcSize = Math.PI / 6 - 0.079;
  const panel = new THREE.Shape();
  panel.absarc(0, 0, gatewayRadius - 0.02, -arcSize, arcSize, false);
  panel.absarc(0, 0, 0.68, arcSize, -arcSize, true);
  panel.closePath();
  const shell = new THREE.ExtrudeGeometry(panel, {
    depth: 0.092, bevelEnabled: true, bevelThickness: 0.012, bevelSize: 0.012,
    bevelSegments: 2, curveSegments: 16,
  });
  const alloy = new THREE.MeshStandardMaterial({
    color: 0x6d898d, emissive: 0x142b36, emissiveIntensity: 0.82,
    metalness: 0.56, roughness: 0.35, transparent: true, depthWrite: false,
  });
  const traces: number[] = [];
  const node = (radius: number, angle: number, z: number) => [radius * Math.cos(angle), radius * Math.sin(angle), z];
  const arc = (radius: number, start: number, size: number, z: number) => {
    for (let segment = 0; segment < 12; segment += 1) {
      const from = start + segment * size / 12;
      const to = from + size / 12;
      traces.push(...node(radius, from, z), ...node(radius, to, z));
    }
  };
  for (let side = 0; side < 6; side += 1) {
    const angle = side * Math.PI / 3;
    const housing = new THREE.Mesh(shell, alloy);
    housing.position.z = -0.035;
    housing.rotation.z = angle;
    group.add(housing);
    arc(0.68, angle - 0.49, 0.98, 0.073);
    arc(0.82, angle - 0.39, 0.78, 0.067);
    arc(0.54, angle - 0.29, 0.58, 0.11);
    traces.push(...node(0.54, angle, 0.11), ...node(0.66, angle, 0.072));
  }
  for (let tick = 0; tick < 36; tick += 1) {
    const angle = tick * Math.PI / 18;
    traces.push(...node(0.71, angle, 0.073), ...node(tick % 3 ? 0.745 : 0.78, angle, 0.073));
  }
  traces.push(-0.23, 0, 0.16, -0.11, 0, 0.16, 0.11, 0, 0.16, 0.23, 0, 0.16);
  traces.push(0, -0.23, 0.16, 0, -0.11, 0.16, 0, 0.11, 0.16, 0, 0.23, 0.16);
  const geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(traces, 3));
  const frame = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
    color: 0x74ebd9, opacity: 0.4, transparent: true, depthWrite: false,
    blending: THREE.AdditiveBlending, toneMapped: false,
  }));
  const aperture = new THREE.Mesh(new THREE.CircleGeometry(0.665, 64), new THREE.ShaderMaterial({
    name: 'Web gateway aperture',
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    side: THREE.DoubleSide,
    uniforms: { fade: { value: 0 }, signal: { value: 0 }, progress: { value: 0 } },
    vertexShader: `
      varying vec2 face;
      void main() {
        face = 2.0 * uv - 1.0;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      uniform float fade;
      uniform float signal;
      uniform float progress;
      varying vec2 face;
      void main() {
        float radius = length(face);
        float angle = atan(face.y, face.x);
        float edge = 1.0 - smoothstep(0.92, 1.0, radius);
        float rings = exp(-24.0 * abs(radius - 0.74)) + 0.28 * exp(-24.0 * abs(radius - 0.45));
        float arcs = smoothstep(-0.36, 0.64, cos(angle * 6.0 + radius * 4.0));
        float lines = 1.0 - smoothstep(0.07, 0.19 + fwidth(face.y) * 55.0,
          abs(fract((face.y + face.x * 0.16) * 32.0) - 0.5));
        float deflection = radius - mix(0.21, 0.94, progress);
        float wave = exp(-260.0 * deflection * deflection) * signal;
        float center = exp(-9.1 * radius * radius);
        vec3 color = mix(vec3(0.07, 0.24, 0.72), vec3(0.18, 0.86, 0.69),
          0.47 + 0.43 * cos(radius * 5.8 - angle * 2.0));
        vec3 light = color * (0.59 + 0.21 * rings + 0.28 * signal);
        light += vec3(0.55, 1.0, 0.87) * (wave * 0.74 + center * signal * 0.58);
        float opacity = 0.026 + rings * (0.08 + arcs * 0.10) + lines * 0.085
                      + center * 0.15 + signal * (0.08 + 0.26 * center) + wave * 0.62;
        gl_FragColor = vec4(light, opacity * edge * fade);
        #include <colorspace_fragment>
      }
    `,
  }));
  aperture.position.z = 0.044;
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTexture, color: 0x78ffe3, opacity: 0,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false,
  }));
  glow.position.z = 0.17;
  glow.scale.set(1.65, 1.65, 1);
  group.add(aperture, frame, glow);
  return {
    group,
    render(hasSources: boolean, signal: number, orbit: number, reducedMotion: boolean): void {
      const visibility = (hasSources ? 1 : signal) * orbit;
      group.visible = visibility > 0.01;
      alloy.opacity = visibility * (0.67 + 0.28 * signal);
      alloy.emissiveIntensity = 0.82 + signal * 0.75;
      frame.material.opacity = visibility * (0.52 + 0.43 * signal);
      aperture.material.uniforms.fade.value = visibility;
      aperture.material.uniforms.signal.value = signal;
      aperture.material.uniforms.progress.value = reducedMotion ? 0.54 : 1 - Math.sqrt(signal);
      glow.material.opacity = visibility * (0.065 + signal * 0.59);
    },
  };
}
