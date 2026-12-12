export type PaneBox = { left: number; top: number; width: number; height: number };

const clearance = 10;
const approach = 84;

export function resolvePaneTop(
  pane: PaneBox, occupied: (PaneBox | undefined)[], minTop: number, maxTop: number, previousTop?: number,
): number | undefined {
  const { left, top, width, height } = pane;
  const blocked = occupied.flatMap((box) => {
    if (!box) return [];
    const gap = Math.max(box.left - (left + width), left - (box.left + box.width));
    const above = box.top - height - clearance;
    const below = box.top + box.height + clearance;
    if (gap <= clearance) return [{ above, below, adjacent: true }];
    if (gap >= clearance + approach) return [];

    // Start moving before the pane reaches the obstacle's edge.
    const progress = 1 - (gap - clearance) / approach;
    const weight = progress * progress * (3 - 2 * progress);
    return [{ above: top + (above - top) * weight, below: top + (below - top) * weight, adjacent: false }];
  });

  const choose = (obstacles: typeof blocked) => {
    const candidates = [top, ...obstacles.flatMap(({ above, below }) => [above, below])]
      .filter((candidate) => candidate >= minTop && candidate <= maxTop && obstacles.every(({ above, below }) =>
        candidate <= above || candidate >= below))
      .sort((first, second) => Math.abs(first - top) - Math.abs(second - top));
    if (previousTop === undefined) return candidates[0];

    // Keep a usable route until the pane clears the obstacle.
    const currentRoute = candidates.find((candidate) => obstacles.every(({ above, below }) => {
      const middle = (above + below) / 2;
      return (previousTop < middle) === (candidate < middle);
    }));
    return currentRoute ?? candidates[0];
  };
  return choose(blocked) ?? choose(blocked.filter(({ adjacent }) => adjacent));
}
