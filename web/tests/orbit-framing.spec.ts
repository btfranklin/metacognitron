import { expect, test } from '@playwright/test';
import { MathUtils, PerspectiveCamera, Vector3 } from 'three';
import { orbitAimY, orbitRise, orbitSphereDistance } from '../src/orbit-framing';

test('the orbit fits the crystals within the viewport through a full rotation', () => {
  const original = [
    { point: new Vector3(2.66, 0.21, 0.55), radius: 1.36 },
    { point: new Vector3(-3.20, 0.79, -0.15), radius: 0.91 },
    { point: new Vector3(0.14, 1.70, -1.36), radius: 1.36 },
  ];
  const yAxis = new Vector3(0, 1, 0);
  const xAxis = new Vector3(1, 0, 0);
  const point = new Vector3();
  const verticalSlope = Math.tan(MathUtils.degToRad(43) / 2);
  let left = 1;
  let right = -1;
  let bottom = 1;
  let top = -1;

  for (const aspect of [0.76, 1.2, 1.48, 1.72]) {
    const camera = new PerspectiveCamera(43, aspect);
    for (let heading = 0; heading < 2 * Math.PI; heading += Math.PI / 8) {
      const bounds = original.map(({ point, radius }) => ({
        center: point.clone().applyAxisAngle(yAxis, heading).applyAxisAngle(xAxis, 0.30), radius,
      }));
      const distance = Math.max(...bounds.map(({ center, radius }) => orbitSphereDistance(
        center, radius, 0.94 * verticalSlope * aspect, 0.86 * verticalSlope, 0.96 * verticalSlope,
      )));
      camera.position.set(0, orbitAimY + orbitRise * distance, distance);
      camera.lookAt(0, orbitAimY, 0);
      camera.updateMatrixWorld();

      for (const { center, radius } of bounds) {
        for (let latitude = 0; latitude <= 12; latitude++) {
          const polar = latitude * Math.PI / 12;
          for (let longitude = 0; longitude < 24; longitude++) {
            point.setFromSphericalCoords(radius, polar, longitude * Math.PI / 12).add(center).project(camera);
            left = Math.min(left, point.x);
            right = Math.max(right, point.x);
            bottom = Math.min(bottom, point.y);
            top = Math.max(top, point.y);
          }
        }
      }
    }
  }
  expect(left).toBeGreaterThanOrEqual(-0.941);
  expect(right).toBeLessThanOrEqual(0.941);
  expect(bottom).toBeGreaterThanOrEqual(-0.961);
  expect(top).toBeLessThanOrEqual(0.861);
  expect(right - left).toBeGreaterThan(1.8);
});
