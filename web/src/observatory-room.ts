import * as THREE from 'three';

const roomVertex = `
  varying vec3 surface;
  varying vec3 worldNormal;
  void main() {
    surface = (modelMatrix * vec4(position, 1.0)).xyz;
    worldNormal = normalize(mat3(modelMatrix) * normal);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

/** The room holds the stage while the team rotates within it. */
export function observatoryRoom(floorHeight: number) {
  const visibility = { value: 1 };
  const uFloor = { value: floorHeight };
  const group = new THREE.Group();
  const wallMaterial = new THREE.ShaderMaterial({
    name: 'Observatory wall',
    uniforms: { visibility, uFloor },
    side: THREE.BackSide,
    transparent: true,
    depthWrite: false,
    vertexShader: roomVertex,
    fragmentShader: `
      uniform float visibility;
      uniform float uFloor;
      varying vec3 surface;

      float strip(float d, float width) {
        return 1.0 - smoothstep(width, width + max(fwidth(d), 0.001), abs(d));
      }

      void main() {
        float angle = atan(surface.x, -surface.z);
        float height = surface.y - uFloor;
        float bay = (angle + 0.067) * 5.6;
        float skew = clamp((height - 1.0) * 0.063, 0.0, 0.41);
        float rib = abs(fract(bay - skew) - 0.5);
        float bayIndex = floor(bay - skew);
        float rail = strip(height - 1.12, 0.009) + strip(height - 5.9, 0.012);
        float sill = strip(height - 0.69, 0.019) + strip(height - 0.45, 0.021);
        float frame = smoothstep(0.31, 0.37, rib) - smoothstep(0.432, 0.455, rib);
        float edge = strip(rib - 0.367, 0.006) + 0.55 * strip(rib - 0.44, 0.004);
        float side = smoothstep(0.19, 1.06, abs(angle));
        float canopy = 0.32 + 0.68 * smoothstep(3.1, 8.2, height);
        float steel = 0.004 + canopy * 0.004 + frame * 0.014 + edge * 0.010;
        vec3 color = vec3(0.65, 0.77, 1.0) * steel * (0.48 + 0.52 * side);

        // Sink the middle bays into shadow. Keep the metal visible in silhouette.
        float window = (1.0 - smoothstep(0.305, 0.34, rib))
                     * smoothstep(1.12, 1.32, height) * (1.0 - smoothstep(5.62, 5.90, height));
        float lens = exp(-pow((height - 2.1) * 0.62, 2.0)) + 0.55 * exp(-pow((height - 5.25) * 1.25, 2.0));
        vec3 tint = mix(vec3(0.11, 0.40, 0.91), vec3(0.53, 0.24, 0.87), step(0.5, mod(bayIndex, 2.0)));
        color = color * (1.0 - window * 0.64) + window * tint * lens * (0.002 + side * 0.019);
        color += vec3(0.34, 0.49, 0.68) * rail * (0.016 + 0.013 * side);

        float segment = 1.0 - smoothstep(0.25, 0.34, rib);
        float accent = strip(height - 0.77, 0.012) * segment;
        float halo = exp(-abs(height - 0.77) * 7.5) * (1.0 - smoothstep(0.23, 0.49, rib));
        vec3 light = mix(vec3(0.09, 0.54, 0.79), vec3(0.84, 0.43, 0.20), step(0.5, mod(bayIndex, 3.0)));
        color += light * (accent * 0.31 + halo * 0.023) * (0.20 + 0.80 * side);
        color += vec3(0.38, 0.46, 0.60) * sill * 0.028;
        gl_FragColor = vec4(color, visibility);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  });
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(13, 13, 9.8, 72, 1, true,
    Math.PI * 0.26, Math.PI * 1.48), wallMaterial);
  wall.position.y = floorHeight + 4.9;
  wall.renderOrder = -4;
  group.add(wall);

  const canopyDepth = -3.4;
  const canopyMaterial = new THREE.ShaderMaterial({
    name: 'Observatory canopy',
    uniforms: { visibility },
    side: THREE.DoubleSide,
    transparent: true,
    depthWrite: false,
    vertexShader: roomVertex,
    fragmentShader: `
      uniform float visibility;
      varying vec3 surface;
      varying vec3 worldNormal;

      void main() {
        vec2 disc = surface.xz - vec2(0.0, ${canopyDepth});
        float radius = length(disc);
        float angle = atan(disc.x, disc.y);
        vec3 n = normalize(worldNormal);
        vec3 v = normalize(cameraPosition - surface);
        float grazing = pow(1.0 - abs(dot(n, v)), 1.65);
        float section = fract(angle * 3.8197);
        float gap = smoothstep(0.16, 0.21, section) * (1.0 - smoothstep(0.79, 0.84, section));
        float brushing = 0.5 + 0.5 * sin(radius * 340.0 + 2.2 * sin(angle * 36.0));
        float facet = 0.25 + 0.75 * abs(n.y);
        vec3 steel = vec3(0.078, 0.106, 0.15) * (0.12 + (0.34 + 0.21 * facet) * grazing);
        steel *= 0.77 + 0.045 * brushing + 0.24 * gap;
        float cool = exp(-abs(radius - 4.87) * 68.0);
        float warm = exp(-abs(radius - 6.28) * 78.0);
        float reflected = exp(-abs(radius - 4.87) * 4.8) * 0.031;
        steel += vec3(0.24, 0.62, 1.0) * (cool * 0.32 + reflected) * gap;
        steel += vec3(1.0, 0.44, 0.15) * warm * gap * 0.18;
        gl_FragColor = vec4(steel, visibility);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  });
  const profile = [
    [4.25, 0.30], [4.46, 0.04], [4.62, -0.16], [4.78, -0.16], [4.87, -0.06],
    [5.03, -0.06], [5.19, 0.04], [5.77, 0.04], [5.95, 0.14], [6.20, 0.14],
    [6.28, 0.07], [6.45, 0.07], [6.62, 0.20], [7.36, 0.20], [7.56, 0.46], [7.7, 0.48],
  ].map(([radius, height]) => new THREE.Vector2(radius, height));
  const canopy = new THREE.Mesh(new THREE.LatheGeometry(profile, 96), canopyMaterial);
  canopy.position.set(0, 4.02, canopyDepth);
  canopy.renderOrder = -3;
  group.add(canopy);
  return { group, visibility };
}
