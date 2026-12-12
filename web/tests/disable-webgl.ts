// Use the workbench fallback when a test does not need the 3D scene.
export function disableWebGL(): void {
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind: string, ...args: unknown[]) {
    return kind.startsWith('webgl') ? null : Reflect.apply(getContext, this, [kind, ...args]);
  } as typeof getContext;
}
