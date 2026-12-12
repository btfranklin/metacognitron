import * as THREE from 'three';
import { Reflector } from 'three/addons/objects/Reflector.js';

export const floorHeight = -1.59;

export function observatoryFloor() {
  // Render a smaller mirror image and sample it along the grain of the metal.
  const floor = new Reflector(new THREE.PlaneGeometry(28, 28), {
    textureWidth: 640,
    textureHeight: 384,
    multisample: 0,
    clipBias: 0.003,
    shader: {
      name: 'Observatory floor',
      uniforms: {
        tDiffuse: { value: null },
        textureMatrix: { value: null },
        color: { value: null },
        desk: { value: 0 },
        section: { value: 0 },
        columnOrigin: { value: new THREE.Vector2() },
        writeEnergy: { value: 0 },
        launchOrigin: { value: new THREE.Vector2() },
        launchReady: { value: 0 },
      },
      vertexShader: `
        uniform mat4 textureMatrix;
        varying vec4 mirrorPoint;
        varying vec2 floorPoint;
        varying vec3 viewPoint;
        varying vec3 viewNormal;
        void main() {
          floorPoint = position.xy;
          mirrorPoint = textureMatrix * vec4(position, 1.0);
          vec4 view = modelViewMatrix * vec4(position, 1.0);
          viewPoint = view.xyz;
          viewNormal = normalize(normalMatrix * normal);
          gl_Position = projectionMatrix * view;
        }`,
      fragmentShader: `
        uniform sampler2D tDiffuse;
        uniform float desk;
        uniform float section;
        uniform vec2 columnOrigin;
        uniform float writeEnergy;
        uniform vec2 launchOrigin;
        uniform float launchReady;
        varying vec4 mirrorPoint;
        varying vec2 floorPoint;
        varying vec3 viewPoint;
        varying vec3 viewNormal;
        float groove(float r, float radius, float width) {
          return 1.0 - smoothstep(width, width + fwidth(r), abs(r - radius));
        }
        float hash(vec2 p) {
          return fract(sin(dot(p, vec2(41.9, 17.12))) * 43758.54);
        }
        void main() {
          float r = length(floorPoint);
          float angle = atan(floorPoint.y, floorPoint.x);
          float grain = hash(floor(floorPoint * vec2(380.0, 135.0)));
          float brushPhase = r * 280.0;
          float brushes = 0.5 + 0.5 * sin(brushPhase + grain * 0.9) * exp(-fwidth(brushPhase));
          float incidence = clamp(dot(normalize(-viewPoint), viewNormal), 0.0, 1.0);
          float grazing = pow(1.0 - incidence, 2.4);
          vec2 uv = mirrorPoint.xy / mirrorPoint.w;
          vec2 blur = vec2(mix(0.009, 0.004, grazing), mix(0.022, 0.014, grazing));
          uv.x += (brushes - 0.5) * blur.x * 0.55;
          vec3 reflection = texture2D(tDiffuse, uv).rgb * 0.24;
          reflection += texture2D(tDiffuse, uv + blur * vec2(1.0, 0.48)).rgb * 0.15;
          reflection += texture2D(tDiffuse, uv - blur * vec2(1.0, 0.48)).rgb * 0.15;
          reflection += texture2D(tDiffuse, uv + vec2(0.0, blur.y)).rgb * 0.15;
          reflection += texture2D(tDiffuse, uv - vec2(0.0, blur.y)).rgb * 0.15;
          vec3 spill = texture2D(tDiffuse, uv + vec2(blur.x * 0.46, blur.y * 2.7)).rgb
                     + texture2D(tDiffuse, uv - vec2(blur.x * 0.46, blur.y * 2.7)).rgb;
          reflection += spill * 0.08;
          vec3 amber = vec3(1.0, 0.36, 0.048);
          vec3 blue = vec3(0.035, 0.30, 0.64);
          float turn = 0.5 + 0.5 * cos(angle + 0.6);
          float rings = 0.80 * groove(r, 3.44, 0.004) + 0.20 * groove(r, 3.51, 0.006)
                      + 0.54 * groove(r, 4.55, 0.004) + 0.16 * groove(r, 5.66, 0.006);
          float glint = pow(0.5 + 0.5 * cos(angle - 0.08), 21.0)
                      + 0.65 * pow(0.5 + 0.5 * cos(angle + 2.38), 26.0);
          float engraved = groove(r, 3.44, 0.045) + groove(r, 4.55, 0.035);
          vec3 light = (rings * (0.10 + 0.92 * glint) + engraved * (0.014 + 0.036 * glint))
                     * mix(blue, amber, turn);
          vec2 emitterPoint = floorPoint - columnOrigin;
          float emitter = length(emitterPoint);
          float emitterAngle = atan(emitterPoint.y, emitterPoint.x);
          float collar = groove(emitter, 0.94, 0.018) + 0.60 * groove(emitter, 1.08, 0.006)
                       + 0.30 * groove(emitter, 1.31, 0.004);
          float ticks = groove(emitter, 1.18, 0.034) * smoothstep(0.92, 0.99, cos(emitterAngle * 78.0));
          float lobe = 0.5 + 0.5 * cos(emitterAngle * 8.0 + emitter * 7.0);
          float rimDistance = emitter - 1.04;
          float caustic = exp(-7.0 * rimDistance * rimDistance) * (0.055 + 0.12 * pow(lobe, 5.0));
          float progress = clamp((1.0 - writeEnergy) * 2.45, 0.0, 1.0);
          float front = mix(1.06, 2.13, progress);
          float wave = (1.0 - progress) * groove(emitter, front, 0.015 + progress * 0.026);
          light += amber * (0.45 * exp(-4.7 * emitter) + caustic * (1.0 + writeEnergy)
                           + ticks * 0.11 + collar * (0.50 + 0.20 * writeEnergy) + wave * 0.38);
          if (launchReady > 0.002) {
            vec2 bay = floorPoint - launchOrigin;
            float distance = length(bay);
            float bearing = atan(bay.y, bay.x);
            float sectors = smoothstep(-0.67, -0.42, cos(bearing * 4.0));
            float bracket = groove(distance, 1.05, 0.016) + 0.46 * groove(distance, 0.92, 0.008);
            float contacts = groove(distance, 0.82, 0.026) * smoothstep(0.82, 0.98, cos(bearing * 24.0));
            float bed = (1.0 - smoothstep(0.45, 1.25, distance)) * 0.078;
            light += vec3(0.16, 0.56, 0.76) * launchReady * (bed + bracket * sectors * 0.35);
            light += amber * launchReady * contacts * 0.24;
          }
          float distanceFade = 1.0 - smoothstep(5.6, 12.8, r);
          float brightReflection = smoothstep(0.06, 0.75, max(reflection.r, max(reflection.g, reflection.b)));
          float reflectionStrength = (0.15 + 0.40 * grazing + 0.20 * brightReflection) * (0.24 + 0.76 * distanceFade);
          vec3 reflected = reflection * reflectionStrength * (0.76 + brushes * 0.24);
          // The column throws a warm streak toward the camera across the floor plane.
          vec2 approach = vec2(cameraPosition.x, -cameraPosition.z) - columnOrigin;
          approach *= inversesqrt(max(dot(approach, approach), 0.001));
          float along = dot(emitterPoint, approach);
          float across = dot(emitterPoint, vec2(-approach.y, approach.x));
          float travel = max(along, 0.0);
          float spread = 0.30 + 0.092 * travel;
          float streak = exp(-pow(across / spread, 2.0)) * smoothstep(0.0, 0.78, along)
                       * exp(-0.52 * travel);
          float diffusion = exp(-pow(across / (spread * 1.65), 2.0)) * smoothstep(0.33, 1.28, along);
          reflected *= 1.0 - diffusion * 0.61;
          reflected += amber * streak * (0.17 + brightReflection * 0.25 + writeEnergy * 0.12);
          float fade = (1.0 - smoothstep(12.86, 13.19, r)) * (1.0 - section) * (1.0 - desk);
          vec3 metal = (vec3(0.0045, 0.0065, 0.011) * (0.62 + 0.38 * brushes) + 0.0017 * grain)
                     * (0.51 + 0.49 * distanceFade);
          gl_FragColor = vec4(metal + light * (1.0 - desk * 0.68) + reflected, fade);
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }`,
    },
  });
  const material = floor.material as THREE.ShaderMaterial;
  material.transparent = true;
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = floorHeight;
  floor.renderOrder = -2;
  const floorPoint = new THREE.Vector3();
  return {
    surface: floor,
    setView(desk: number, section: number): void {
      // Skip the reflection pass once the floor leaves the close-up.
      floor.visible = section < 0.95 && desk < 0.95;
      material.uniforms.desk.value = desk;
      material.uniforms.section.value = section;
    },
    setColumnLight(worldPoint: THREE.Vector3, writeEnergy: number): void {
      floor.worldToLocal(floorPoint.copy(worldPoint));
      material.uniforms.columnOrigin.value.set(floorPoint.x, floorPoint.y);
      material.uniforms.writeEnergy.value = writeEnergy;
    },
    setLaunchLight(worldPoint: THREE.Vector3, ready: number): void {
      material.uniforms.launchReady.value = ready;
      if (ready <= 0.002) return;
      floor.worldToLocal(floorPoint.copy(worldPoint));
      material.uniforms.launchOrigin.value.set(floorPoint.x, floorPoint.y);
    },
  };
}

export const crystalNoise = `
  float hashCrystal(vec3 grid) {
    grid = fract(grid * 0.3183099 + vec3(0.13, 0.31, 0.73)) * 17.0;
    return fract(grid.x * grid.y * grid.z * (grid.x + grid.y + grid.z));
  }
  float noiseCrystal(vec3 p) {
    vec3 i = floor(p);
    vec3 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(
      mix(mix(hashCrystal(i), hashCrystal(i + vec3(1,0,0)), f.x),
          mix(hashCrystal(i + vec3(0,1,0)), hashCrystal(i + vec3(1,1,0)), f.x), f.y),
      mix(mix(hashCrystal(i + vec3(0,0,1)), hashCrystal(i + vec3(1,0,1)), f.x),
          mix(hashCrystal(i + vec3(0,1,1)), hashCrystal(i + vec3(1,1,1)), f.x), f.y),
      f.z
    );
  }
`;

export const sectionDisplacement = `
  vec3 sectionPosition(vec3 point, float halfShell, float opening) {
    vec3 carved = point * vec3(1.0 + 1.18 * opening, 1.0, 1.0 + 0.41 * opening);
    float seam = exp(-9.0 * abs(point.y));
    carved.y += opening * (halfShell * (0.233 + seam * (0.36 * point.x
              + 0.024 * sin(point.x * 24.0 + point.z * 17.0))) + 0.07 * point.x);
    carved.x += halfShell * opening * 0.042;
    return carved;
  }
`;
export const plateHalfWidth = 0.58;
export const plateHalfDepth = 0.176;
export const plateSurfaceHeight = 0.006;

export function cutFaceGeometry(shell: THREE.BufferGeometry): THREE.BufferGeometry {
  const positions = shell.getAttribute('position');
  const boundary = new Map<string, THREE.Vector3>();
  for (let i = 0; i < positions.count; i += 1) {
    if (Math.abs(positions.getY(i)) > 0.00001) continue;
    const point = new THREE.Vector3(positions.getX(i), 0, positions.getZ(i));
    boundary.set(`${point.x.toFixed(5)}/${point.z.toFixed(5)}`, point);
  }
  const rim = [...boundary.values()].sort((a, b) => Math.atan2(a.z, a.x) - Math.atan2(b.z, b.x));
  const vertices: number[] = [];
  const halves: number[] = [];
  const edges: number[] = [];
  for (const half of [-1, 1]) {
    const basin = rim.map((point, index) =>
      point.clone().multiplyScalar(0.70 + 0.085 * Math.sin(index * 2.4))
        .setY(half * (0.032 + 0.027 * Math.sin(index * 2.2 + half))));
    const center = new THREE.Vector3(0, half * 0.062, 0);
    const triangle = (a: THREE.Vector3, b: THREE.Vector3, c: THREE.Vector3, ea: number, eb: number, ec: number) => {
      for (const point of [a, b, c]) {
        vertices.push(point.x, point.y, point.z);
        halves.push(half);
      }
      edges.push(ea, eb, ec);
    };
    rim.forEach((point, i) => {
      const next = (i + 1) % rim.length;
      triangle(point, rim[next], basin[i], 1, 1, 0);
      triangle(basin[i], rim[next], basin[next], 0, 1, 0);
      triangle(basin[i], basin[next], center, 0, 0, 0);
    });
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  geometry.setAttribute('aHalf', new THREE.Float32BufferAttribute(halves, 1));
  geometry.setAttribute('aCutRim', new THREE.Float32BufferAttribute(edges, 1));
  geometry.computeVertexNormals();
  return geometry;
}

export function sectionCrystalMaterial(opening: { value: number }, cut: boolean): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    defines: cut ? { CUT_FACE: 1 } : {},
    uniforms: { opening },
    transparent: true,
    side: cut ? THREE.DoubleSide : THREE.FrontSide,
    vertexShader: `
      uniform float opening;
      attribute float aHalf;
      #ifdef CUT_FACE
        attribute float aCutRim;
        varying float rimDistance;
      #endif
      varying vec3 stone;
      varying vec3 eye;
      varying vec3 face;
      ${sectionDisplacement}
      void main() {
        stone = position;
        vec3 carved = sectionPosition(position, aHalf, opening);
        vec4 view = modelViewMatrix * vec4(carved, 1.0);
        eye = -view.xyz;
        face = normalize(normalMatrix * normal);
        #ifdef CUT_FACE
          rimDistance = aCutRim;
        #endif
        gl_Position = projectionMatrix * view;
      }`,
    fragmentShader: `
      uniform float opening;
      varying vec3 stone;
      varying vec3 eye;
      varying vec3 face;
      #ifdef CUT_FACE
        varying float rimDistance;
      #endif
      ${crystalNoise}
      void main() {
        vec3 n = normalize(cross(dFdx(eye), dFdy(eye)));
        if (dot(n, face) < 0.0) n = -n;
        vec3 v = normalize(eye);
        #ifdef CUT_FACE
          if (dot(n, v) < 0.0) n = -n;
        #endif
        float grazing = pow(1.0 - abs(dot(n, v)), 2.15);
        vec3 p = stone * vec3(23.0, 12.0, 23.0);
        float strata = noiseCrystal(p * 0.75);
        vec3 bands = vec3(p.x - p.y * 1.5, p.y * 2.0 + p.x * 0.35, p.z * 1.33);
        float folds = noiseCrystal(bands * 2.08 + vec3(strata * 1.8));
        float grain = noiseCrystal(bands * 8.0 + vec3(folds * 0.7));
        float fine = noiseCrystal(bands * 23.0);
        float fault = abs(fract((p.y + p.x * 0.32 + p.z * 0.29) * 2.5 + folds * 0.51) - 0.5);
        float crack = (1.0 - smoothstep(0.006, 0.053 + fwidth(fault), fault)) * pow(strata, 1.8);
        float filigree = pow(1.0 - abs(grain * 2.0 - 1.0), 12.0) * pow(folds, 2.25);
        float flakes = pow(max(grain + fine * 0.32 - 0.66, 0.0) * 1.79, 1.58);
        float splinters = pow(noiseCrystal(p * vec3(14.0, 5.0, 9.0)), 5.0)
                        * (0.12 + 1.8 * flakes);
        vec3 lightA = normalize(vec3(-0.67, 0.56, 0.65));
        vec3 lightB = normalize(vec3(0.72, -0.37, 0.57));
        float frost = pow(max(dot(n, lightA), 0.0), 3.6) * 0.88
                    + pow(max(dot(n, lightB), 0.0), 5.5) * 0.56;
        float bevel = exp(-22.0 * abs(stone.y));
        float center = exp(-9.8 * length(stone.xz * vec2(0.72, 1.0)));
        float hue = hashCrystal(floor(normalize(face) * 18.0 + vec3(0.5)));
        vec3 violet = mix(vec3(0.10, 0.044, 0.35), vec3(0.36, 0.033, 0.40), hue);
        vec3 lavender = mix(vec3(0.38, 0.30, 0.79), vec3(0.84, 0.34, 0.85), hue);
        vec3 cobalt = vec3(0.15, 0.26, 0.79);
        vec3 gold = vec3(1.35, 0.44, 0.055);
        vec3 energy = vec3(0.011, 0.003, 0.023);
        energy += violet * (0.056 + 0.27 * strata * frost + 0.21 * grazing);
        energy += lavender * (grazing * (0.043 + 0.24 * folds)
                  + (0.22 + frost) * (0.041 * folds + 0.27 * crack + 0.37 * flakes + 0.21 * filigree + 0.63 * splinters));
        float turn = pow(max(dot(reflect(-lightA, n), v), 0.0), 17.0);
        energy += lavender * turn * (0.69 * crack + 2.4 * splinters + 0.46 * filigree);
        energy += cobalt * 0.23 * pow(max(dot(n, lightB), 0.0), 3.0) * (0.3 + 0.7 * grain);
        energy += gold * bevel * (0.051 * center + (center * 0.64 + 0.075) * crack + 0.28 * filigree + 0.21 * splinters);
        #ifdef CUT_FACE
          float sharp = pow(rimDistance, 8.0);
          energy += lavender * (0.07 + frost * 0.26) * (strata + 0.82 * filigree + 1.5 * flakes);
          energy += gold * (0.16 * center + 0.21 * crack + sharp * 0.16) * (0.21 + strata + grain * 0.42);
          energy += lavender * sharp * (0.08 + 0.32 * grain);
        #endif
        gl_FragColor = vec4(energy, smoothstep(0.025, 0.86, opening) * 0.98);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`,
  });
}

export function plateGeometry(): THREE.ExtrudeGeometry {
  const shape = new THREE.Shape();
  shape.moveTo(-plateHalfWidth + 0.115, -plateHalfDepth + 0.012);
  shape.lineTo(plateHalfWidth - 0.12, -plateHalfDepth);
  shape.lineTo(plateHalfWidth + 0.036, -0.041);
  shape.lineTo(plateHalfWidth - 0.046, plateHalfDepth - 0.022);
  shape.lineTo(-plateHalfWidth + 0.06, plateHalfDepth);
  shape.lineTo(-plateHalfWidth - 0.021, 0.026);
  shape.closePath();
  return new THREE.ExtrudeGeometry(shape, {
    depth: plateSurfaceHeight, bevelEnabled: true, bevelThickness: 0.003, bevelSize: 0.007, bevelSegments: 1,
  }).rotateX(-Math.PI / 2);
}

export function sectionGlassMaterial(opening: { value: number }, warm: boolean): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    uniforms: { opening, warm: { value: warm ? 1 : 0 } },
    transparent: true,
    depthWrite: false,
    vertexShader: `
      varying vec3 glass;
      varying vec3 face;
      void main() {
        glass = position;
        face = normal;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      uniform float opening;
      uniform float warm;
      varying vec3 glass;
      varying vec3 face;
      ${crystalNoise}
      void main() {
        float ledge = abs(glass.z) / ${plateHalfDepth};
        float side = 1.0 - max(0.0, face.y);
        float center = exp(-3.9 * pow(glass.x + 0.04, 2.0));
        float grain = noiseCrystal(glass * vec3(17.0, 5.0, 44.0));
        float bevel = max(smoothstep(0.82, 1.02, ledge) * 0.62, side);
        float shimmer = mix(0.16, 1.0, pow(grain, 2.4));
        vec3 violet = vec3(0.40, 0.085, 0.56);
        vec3 orange = vec3(1.0, 0.42, 0.095);
        vec3 energy = vec3(0.018, 0.004, 0.024) + violet * (0.15 + shimmer * 0.11);
        energy += mix(violet, orange, 0.16 + warm * 0.37)
                * (bevel * (0.14 + 0.74 * shimmer) + center * 0.09);
        energy += orange * (bevel * 0.23 + (1.0 - ledge) * 0.053) * center;
        gl_FragColor = vec4(energy, smoothstep(0.025, 0.85, opening) * (0.46 + 0.36 * bevel));
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`,
  });
}

export function crystalInnerMaterial(surface: THREE.ShaderMaterial): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    name: 'Inner crystal facets',
    uniforms: { color: surface.uniforms.uColor, fade: surface.uniforms.uFade, opening: surface.uniforms.uOpening },
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      varying vec3 normalView;
      varying vec3 sightline;
      varying vec3 localPoint;
      void main() {
        vec4 view = modelViewMatrix * vec4(position, 1.0);
        normalView = normalize(normalMatrix * normal);
        sightline = -view.xyz;
        localPoint = position;
        gl_Position = projectionMatrix * view;
      }`,
    fragmentShader: `
      uniform vec3 color;
      uniform float fade;
      uniform float opening;
      varying vec3 normalView;
      varying vec3 sightline;
      varying vec3 localPoint;
      void main() {
        vec3 normal = normalize(normalView);
        float rim = pow(1.0 - abs(dot(normal, normalize(sightline))), 2.8);
        float lamp = pow(max(dot(normal, normalize(vec3(-0.51, 0.65, 0.55))), 0.0), 4.0);
        float conduction = 1.0 - smoothstep(-0.22, 0.25, localPoint.y);
        vec3 tint = mix(color, vec3(0.91, 0.91, 1.0), lamp * 0.62 + rim * 0.1);
        float visibility = fade * (1.0 - smoothstep(0.02, 0.42, opening));
        gl_FragColor = vec4(tint, visibility * (0.022 + lamp * 0.17 + conduction * 0.036 + rim * 0.15));
        #include <colorspace_fragment>
      }`,
  });
}

type CoreLight = {
  color: { value: THREE.Color };
  fade: { value: number };
  activity: { value: number };
  time: { value: number };
  opening: { value: number };
  desk: { value: number };
};

export function crystalCoreMaterial(light: CoreLight): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    name: 'Crystal core light',
    uniforms: light,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: `
      varying vec2 field;
      varying vec3 crystalRight;
      varying vec3 crystalUp;
      varying vec3 crystalDepth;
      void main() {
        field = position.xy;
        vec4 view = modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0);
        float scale = length(modelViewMatrix[0].xyz);
        crystalRight = vec3(modelViewMatrix[0].x, modelViewMatrix[1].x, modelViewMatrix[2].x) / scale;
        crystalUp = vec3(modelViewMatrix[0].y, modelViewMatrix[1].y, modelViewMatrix[2].y) / scale;
        crystalDepth = vec3(modelViewMatrix[0].z, modelViewMatrix[1].z, modelViewMatrix[2].z) / scale;
        view.xy += position.xy * scale;
        gl_Position = projectionMatrix * view;
      }`,
    fragmentShader: `
      uniform float opening;
      uniform vec3 color;
      uniform float fade;
      uniform float activity;
      uniform float time;
      uniform float desk;
      varying vec2 field;
      varying vec3 crystalRight;
      varying vec3 crystalUp;
      varying vec3 crystalDepth;
      ${crystalNoise}
      vec4 soul() {
        vec2 ray = field / mix(0.183, 0.166, desk);
        float radiusSq = dot(ray, ray);
        if (radiusSq > 2.35) return vec4(0.0);
        float depth = sqrt(max(0.0, 1.0 - radiusSq));
        vec3 base = ray.x * crystalRight + ray.y * crystalUp;
        float gas = 0.0;
        float sparks = 0.0;
        if (depth > 0.0) {
          for (int step = 0; step < 4; step++) {
            float z = (float(step) * 0.5 - 0.75) * depth;
            vec3 p = base + crystalDepth * z;
            float density = noiseCrystal(p * 3.7 + vec3(0.53, -0.16, time * 0.43));
            float falloff = exp(-2.6 * dot(p, p));
            gas += falloff * (0.22 + density * 0.78);
            sparks += falloff * smoothstep(0.55, 0.86, density);
          }
        }
        gas *= depth * 0.42;
        sparks *= depth * 0.36;
        float glow = exp(-2.05 * radiusSq) * (1.0 - smoothstep(1.4, 2.35, radiusSq));
        float hot = exp(-8.9 * radiusSq) * 0.42 + sparks * 0.31;
        vec3 plasma = mix(color, vec3(1.0, 0.90, 0.73), min(0.82, hot + sparks * 0.42));
        vec3 light = plasma * (0.68 + gas * 0.69 + hot * 0.33);
        float gain = mix(1.0, 0.64, desk) * (0.72 + activity * 0.31);
        return vec4(light, min(0.92, (glow * 0.22 + gas * 0.71 + hot * 0.56) * gain));
      }
      vec4 section() {
        vec2 center = (field - vec2(0.015, 0.004)) * vec2(3.4, 3.0);
        float r = length(center);
        vec3 p = vec3(center * vec2(4.5, 4.2), time * 0.17);
        float gas = noiseCrystal(p);
        float knots = noiseCrystal(p * vec3(2.2, 3.05, 1.8) + vec3(0.44, -0.62, gas * 1.6));
        float wisps = noiseCrystal(p * vec3(7.2, 4.4, 2.5) + vec3(knots * 0.50));
        float veins = pow(1.0 - abs(knots * 2.0 - 1.0), 7.0) * gas * wisps;
        float turbulence = 0.55 + 0.71 * (gas + 0.30 * knots) + veins * 0.68;
        float bloom = exp(-r * r * 2.9);
        float envelope = 1.0 - smoothstep(0.20, 1.24, r);
        float wick = exp(-8.0 * r * r) * (0.38 + gas * 0.40 + veins * 0.60);
        vec3 energy = vec3(0.99, 0.18, 0.014) * (0.18 + turbulence * 0.69);
        energy += vec3(1.0, 0.43, 0.058) * bloom * turbulence;
        energy += vec3(1.0, 0.77, 0.32) * wick;
        return vec4(energy, min(0.98, envelope * turbulence * 0.84 + wick * 0.32));
      }
      void main() {
        if (opening >= 0.998) {
          gl_FragColor = section();
        } else if (opening <= 0.002) {
          gl_FragColor = soul();
        } else {
          gl_FragColor = mix(soul(), section(), opening);
        }
        gl_FragColor.a *= fade;
        #include <colorspace_fragment>
      }`,
  });
}

export function deskWall(): THREE.Mesh<THREE.PlaneGeometry, THREE.ShaderMaterial> {
  const material = new THREE.ShaderMaterial({
    uniforms: { visibility: { value: 0 } },
    transparent: true,
    depthWrite: false,
    vertexShader: `
      varying vec2 point;
      void main() {
        point = position.xy;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      uniform float visibility;
      varying vec2 point;
      void main() {
        float panel = point.x * 0.37 + 0.5;
        float strip = abs(fract(panel) - 0.5);
        float foldedWall = smoothstep(0.035, 0.155, strip);
        float rail = exp(-120.0 * abs(strip - 0.157));
        float diagonal = smoothstep(-0.06, 0.0, point.x - point.y * 0.73 - 0.1);
        float uplight = exp(-strip * 11.0) * exp(-0.88 * max(0.0, point.y + 2.8));
        vec3 cold = mix(vec3(0.008, 0.012, 0.017), vec3(0.029, 0.036, 0.044), foldedWall);
        cold *= 0.62 + diagonal * 0.68;
        vec3 warm = vec3(0.92, 0.49, 0.19) * (uplight * 0.32 + rail * uplight * 0.28);
        gl_FragColor = vec4(cold + warm, visibility * 0.90);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`,
  });
  const wall = new THREE.Mesh(new THREE.PlaneGeometry(23, 7), material);
  wall.position.set(0, 1.2, -4.6);
  wall.visible = false;
  return wall;
}

export function deskPedestal() {
  const group = new THREE.Group();
  const visibility = { value: 0 };
  const surface = (geometry: THREE.BufferGeometry, height: number, finish: number, grooveRadius = 0, depth = 0.59) => {
    const material = new THREE.ShaderMaterial({
      uniforms: { visibility, finish: { value: finish }, grooveRadius: { value: grooveRadius } },
      transparent: true,
      vertexShader: `
        varying vec3 point;
        varying vec3 surface;
        void main() {
          point = position;
          surface = normal;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }`,
      fragmentShader: `
        uniform float visibility;
        uniform float finish;
        uniform float grooveRadius;
        varying vec3 point;
        varying vec3 surface;
        void main() {
          float radius = length(point.xz);
          float top = max(0.0, surface.y);
          float side = max(0.0, dot(surface, normalize(vec3(-0.3, 0.3, 1.0))));
          float brush = 0.5 + 0.5 * sin(radius * 112.0 + point.z * 3.0);
          float bevel = exp(-120.0 * abs(radius - grooveRadius));
          vec2 key = (point.xz - vec2(-0.55, -0.08)) * vec2(1.35, 3.2);
          vec2 fill = (point.xz - vec2(1.65, -0.55)) * vec2(0.68, 1.18);
          float edge = pow(side, 7.0);
          vec3 graphite = vec3(0.037, 0.043, 0.046) * finish;
          graphite *= 0.20 + top * (0.85 + brush * 0.045) + (1.0 - top) * side * 0.19;
          vec3 amber = vec3(0.42, 0.216, 0.083) * exp(-dot(key, key)) * top * finish;
          vec3 steel = vec3(0.10, 0.132, 0.148) * exp(-dot(fill, fill)) * top * finish;
          vec3 rim = (bevel * top * 0.25 + edge * (1.0 - top) * 0.14) * graphite;
          float floorFade = mix(1.0 - smoothstep(2.9, 5.8, -point.z), 1.0, step(0.1, grooveRadius));
          vec3 incision = graphite * bevel * top * 0.35;
          gl_FragColor = vec4(graphite + amber + steel + rim - incision, visibility * floorFade);
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }`,
    });
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.y = height;
    mesh.scale.z = depth;
    group.add(mesh);
  };

  surface(new THREE.PlaneGeometry(19, 15).rotateX(-Math.PI / 2), -0.17, 0.62, 0, 1);
  surface(new THREE.CylinderGeometry(2.90, 3.08, 0.27, 80), -0.026, 0.64, 2.72);
  surface(new THREE.CylinderGeometry(2.69, 2.90, 0.073, 80), 0.145, 0.91, 2.60);
  surface(new THREE.CylinderGeometry(1.88, 1.97, 0.038, 80), 0.200, 0.81, 1.83);
  group.visible = false;
  return { group, visibility };
}
