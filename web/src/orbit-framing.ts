import type { Vector3 } from 'three';

export const orbitAimY = -0.06;
export const orbitRise = 0.185;
const cosine = 1 / Math.hypot(1, orbitRise);
const sine = orbitRise * cosine;

/** Get the camera's Z distance that fits a sphere between the four viewport planes. */
export function orbitSphereDistance(
  center: Vector3, radius: number, horizontalSlope: number, upperSlope: number, lowerSlope: number,
): number {
  const y = center.y - orbitAimY;
  const towardCamera = y * sine + center.z * cosine;
  const up = y * cosine - center.z * sine;
  // Add the sphere's radius along each plane normal before solving for depth.
  const sideDepth = Math.abs(center.x) / horizontalSlope + radius * Math.hypot(1, 1 / horizontalSlope);
  const topDepth = up / upperSlope + radius * Math.hypot(1, 1 / upperSlope);
  const bottomDepth = -up / lowerSlope + radius * Math.hypot(1, 1 / lowerSlope);
  return (towardCamera + Math.max(sideDepth, topDepth, bottomDepth)) * cosine;
}
