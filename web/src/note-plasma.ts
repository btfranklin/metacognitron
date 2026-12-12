import * as THREE from 'three';

/** Bind the ribbon to the same moving control points as the write particles. */
export function notePlasma(curve: THREE.QuadraticBezierCurve3, color: THREE.Color) {
  const material = new THREE.ShaderMaterial({
    uniforms: {
      start: { value: curve.v0 }, bend: { value: curve.v1 }, endPoint: { value: curve.v2 },
      tint: { value: color.clone().lerp(new THREE.Color(0x56ecff), 0.48) },
      age: { value: 0 }, intensity: { value: 0 },
    },
    vertexShader: `
      uniform vec3 start, bend, endPoint;
      varying vec2 vUv;
      void main() {
        vUv = uv;
        vec3 a = mix(start, bend, uv.x);
        vec3 b = mix(bend, endPoint, uv.x);
        vec4 p = modelViewMatrix * vec4(mix(a, b, uv.x), 1.);
        vec2 tangent = (modelViewMatrix * vec4(b - a, 0.)).xy;
        p.xy += vec2(-tangent.y, tangent.x) / max(length(tangent), 0.001) * position.y * 0.38;
        gl_Position = projectionMatrix * p;
      }
    `,
    fragmentShader: `
      uniform vec3 tint;
      uniform float age, intensity;
      varying vec2 vUv;
      void main() {
        float x = vUv.x;
        float phase = x * 18.0 - age * 10.0;
        float spread = sin(3.14159 * x);
        float y = vUv.y * 2.0 - 1.0;
        float wave = sin(phase + 0.9 * sin(phase * 1.6)) + 0.35 * sin(phase * 3.1);
        float core = abs(y - spread * 0.11 * wave);
        float thread = abs(y + spread * 0.26 * sin(phase * 0.76 + wave * 0.48));
        float spark = pow(0.5 + 0.5 * cos(phase * 1.3), 8.0);
        float light = exp(-core * 24.0) + 0.56 * exp(-thread * 32.0);
        float glow = (0.44 + spark * 0.54) * exp(-core * 4.2);
        gl_FragColor = vec4(tint * (glow + light) + vec3(0.7 * light), intensity * (1.0 - smoothstep(0.48, 1.0, abs(y))));
        #include <colorspace_fragment>
      }
    `,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    side: THREE.DoubleSide, toneMapped: false,
  });
  material.forceSinglePass = true;
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1, 64, 1), material);
  mesh.frustumCulled = false;
  return mesh;
}
