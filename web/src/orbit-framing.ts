import { Vector3 } from 'three';

export const orbitAimY = -0.06;
export const orbitRise = 0.185;
const cosine = 1 / Math.hypot(1, orbitRise);
const sine = orbitRise * cosine;

/** Get the camera's Z distance that fits a sphere between the four viewport planes. */
export function orbitSphereDistance(
  center: Vector3, radius: number, horizontalSlope: number, upperSlope: number, lowerSlope: number,
  aimY = orbitAimY,
): number {
  const y = center.y - aimY;
  const towardCamera = y * sine + center.z * cosine;
  const up = y * cosine - center.z * sine;
  // Add the sphere's radius along each plane normal before solving for depth.
  const sideDepth = Math.abs(center.x) / horizontalSlope + radius * Math.hypot(1, 1 / horizontalSlope);
  const topDepth = up / upperSlope + radius * Math.hypot(1, 1 / upperSlope);
  const bottomDepth = -up / lowerSlope + radius * Math.hypot(1, 1 / lowerSlope);
  return (towardCamera + Math.max(sideDepth, topDepth, bottomDepth)) * cosine;
}

export const firstAgentPosition = new Vector3(2.03, 0.04, 0.26);

export function agentPositions(count: number): Vector3[] {
  if (!count) return [];
  if (count === 1) return [firstAgentPosition.clone()];
  if (count === 2) return [new Vector3(2.38, 0, 0.4), new Vector3(-2.38, 0.42, -0.4)];
  if (count === 3) return [
    new Vector3(2.78, 0.03, 0.63),
    new Vector3(-3.09, 0.60, -0.15),
    new Vector3(1.40, 1.84, -2.20),
  ];
  const positions: Vector3[] = [];
  for (let i = 0; i < count; i += 1) {
    const angle = 0.03 + i * Math.PI * 2 / count;
    positions.push(new Vector3(
      Math.cos(angle) * 2.65,
      0.12 + Math.sin(angle * 2) * 0.70 - Math.sin(angle) * 0.55,
      Math.sin(angle) * 1.9,
    ));
  }
  return positions;
}
