import { expect, test, type Page } from '@playwright/test';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { type ShaderMaterial, Texture, Vector3 } from 'three';
import { observatoryFloor } from '../src/optics';
import { resolvePaneTop } from '../src/orbit-readout-placement';
import type { SharedEntry, SwarmEvent } from '../src/types';
import { reportsWebReturn } from '../src/web-gateway';
import { SharedShelves } from '../src/shared-shelves';

const dist = join(dirname(fileURLToPath(import.meta.url)), '../dist');
const state = {
  workspace: '/fixture', model: 'fixture', limits: { agent_budget_usd: '1' },
  agents: [{ id: 'agent', run_id: 'run', name: 'Atlas', role: 'Builder', status: 'reading',
    context_limit: 1000, context_tokens: 50, cost_usd: '0', calls: 1, messages: [] }],
  shared: [] as SharedEntry[], expenses: {}, events: [] as SwarmEvent[],
};

async function openWorkbench(page: Page, withoutWebGL = false, snapshot = state): Promise<void> {
  await page.addInitScript((disableWebGL: boolean) => {
    class EvidenceEvents extends EventTarget {
      static OPEN = 1;
      readyState = 1;
      constructor() { super(); Object.assign(window, { fixtureStream: this }); }
      close() { /* The fixture has no network connection. */ }
    }
    Object.assign(window, { EventSource: EvidenceEvents });
    if (disableWebGL) {
      const getContext = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (kind: string, ...args: unknown[]) {
        return kind.startsWith('webgl') ? null : Reflect.apply(getContext, this, [kind, ...args]);
      } as typeof getContext;
    }
  }, withoutWebGL);
  await page.route('http://workbench.test/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/state') return route.fulfill({ json: snapshot });
    return route.fulfill({ path: join(dist, path === '/' ? 'index.html' : path) });
  });
  await page.goto('http://workbench.test/');
  await expect(page.getByRole('button', { name: 'Evidence', exact: true })).toBeEnabled();
}

async function emit(page: Page, id: number, kind: string, payload: SwarmEvent['payload'], agentId = 'agent'): Promise<void> {
  const event: SwarmEvent = {
    id, agent_id: agentId, time: new Date(0).toISOString(), kind, text: '', payload,
  };
  await page.evaluate(data => {
    (window as unknown as { fixtureStream: EventTarget }).fixtureStream.dispatchEvent(
      new MessageEvent('activity', { data: JSON.stringify(data) }),
    );
  }, event);
}

test('saved notes fill the shelves and a publication outside capacity gets a shelf', () => {
  const shelves = new SharedShelves(new Texture());
  const visible = () => shelves.group.children.filter((shelf) => shelf.visible).length;
  const notes = Array.from({ length: 9 }, (_, index) => ({ key: `note-${index}`, text: 'A finding', owner: 'user', revision: 1 }));
  const point = new Vector3();
  expect(visible()).toBe(0);
  shelves.updateNotes(notes.slice(0, 3));
  expect(visible()).toBe(3);
  expect(shelves.currentWrite(0)).toBeUndefined();
  shelves.updateNotes(notes);
  expect(visible()).toBe(7);
  expect(shelves.projectKey(notes[8].key, point)).toBe(false);
  shelves.publish(notes[8], 1, 12);
  expect(shelves.projectKey(notes[8].key, point)).toBe(true);
  expect(shelves.currentWrite(2)?.note).toEqual(notes[8]);
  expect(shelves.render(2, 1, false)).toBeGreaterThan(0);
  expect(shelves.render(2, 1, true)).toBe(0.60);
  expect(shelves.render(6, 1, false)).toBe(0);
  expect(shelves.currentWrite(6)).toBeUndefined();
  expect(visible()).toBe(7);
});

test('the reflector uses the context footing and confirmed write energy', () => {
  const floor = observatoryFloor();
  try {
    const { uniforms } = floor.surface.material as ShaderMaterial;
    const footing = new Vector3(-1.84, -1.59, 0.16);
    floor.setColumnLight(footing, 0);
    expect(uniforms.columnOrigin.value.toArray()).toEqual([-1.84, -0.16]);
    footing.set(-0.16, -1.59, -1.84);
    floor.setColumnLight(footing, 0.60);
    expect(uniforms.columnOrigin.value.x).toBeCloseTo(-0.16);
    expect(uniforms.columnOrigin.value.y).toBeCloseTo(1.84);
    expect(uniforms.writeEnergy.value).toBe(0.60);
    expect(footing.toArray()).toEqual([-0.16, -1.59, -1.84]);
  } finally {
    floor.surface.geometry.dispose();
    floor.surface.dispose();
  }
});

test('an approaching evidence pane moves before it crosses the column and returns smoothly', () => {
  const column = { left: 234, top: 200, width: 116, height: 42 };
  const pane = { left: 0, top: 160, width: 140, height: 80 };
  let previousTop: number | undefined;
  const steps = [0, 42, 84, 105, 84, 42, 0];
  const positions = steps.map((left) => {
    previousTop = resolvePaneTop({ ...pane, left }, [column], 58, 680, previousTop);
    return previousTop;
  });
  expect(positions).toEqual([160, 135, 110, 110, 110, 135, 160]);
});

test('a pane holds its route when the preferred position wavers near the column', () => {
  const column = { left: 198, top: 200, width: 116, height: 42 };
  const pane = { left: 65, top: 180, width: 140, height: 80 };
  const above = resolvePaneTop(pane, [column], 58, 680);
  expect(above).toBe(110);
  expect(resolvePaneTop({ ...pane, top: 182 }, [column], 58, 680, above)).toBe(110);
  expect(resolvePaneTop({ ...pane, top: 280 }, [column], 58, 680, above)).toBe(110);
  expect(resolvePaneTop({ ...pane, left: 6, top: 280 }, [column], 58, 680, above)).toBe(195);
  expect(resolvePaneTop({ ...pane, left: -40, top: 182 }, [column], 58, 680, above)).toBe(182);
});

test('a nearby pane stays visible if it has horizontal clearance and no room to move vertically', () => {
  const column = { left: 151, top: 60, width: 116, height: 65 };
  const pane = { left: 0, top: 70, width: 140, height: 100 };
  expect(resolvePaneTop(pane, [column], 58, 100)).toBe(70);
});

test('the turntable rotates agents horizontally around the fixed context column', async ({ page }) => {
  await page.setViewportSize({ width: 1080, height: 720 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openWorkbench(page);
  const canvas = page.locator('#scene');
  const column = page.getByRole('button', { name: 'Inspect shared context' });
  await expect(column).toBeVisible();
  await emit(page, 17, 'tool.completed', {
    run_id: 'run', tool: 'read_file', path: 'notes.txt', result: '1: A saved finding.',
  });
  const wire = page.locator('.evidence-line-agent path').first();
  await expect(wire).toHaveAttribute('d', /^M\S+ C/);
  const rect = (await canvas.boundingBox())!;
  const start = { x: rect.x + rect.width * 0.5, y: rect.y + rect.height * 0.75 };
  const position = async () => {
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    const bounds = (await column.boundingBox())!;
    const [x, y] = (await wire.getAttribute('d'))!.split(' ')[0].slice(1).split(',').map(Number);
    return { columnX: bounds.x + bounds.width / 2, agent: { x, y } };
  };
  const drag = async (dx: number, dy: number) => {
    await page.mouse.move(start.x, start.y);
    await page.mouse.down();
    await page.mouse.move(start.x + dx, start.y + dy, { steps: 4 });
    await page.mouse.up();
    return position();
  };

  const original = await position();
  expect(original.columnX).toBeCloseTo(start.x, 1);
  expect(await drag(0, -112)).toEqual(original);
  await canvas.press('ArrowUp');
  expect(await position()).toEqual(original);
  await canvas.press('ArrowDown');
  expect(await position()).toEqual(original);
  await canvas.press('ArrowRight');
  expect((await position()).agent).not.toEqual(original.agent);
  await canvas.press('0');

  const horizontal = await drag(208, 0);
  expect(horizontal.columnX).toBeCloseTo(original.columnX, 1);
  expect(Math.hypot(horizontal.agent.x - original.agent.x, horizontal.agent.y - original.agent.y)).toBeGreaterThan(5);
  await canvas.press('0');
  const diagonal = await drag(208, -112);
  expect(diagonal.columnX).toBeCloseTo(original.columnX, 1);
  expect(diagonal.agent.x).toBeCloseTo(horizontal.agent.x, 1);
  expect(diagonal.agent.y).toBeCloseTo(horizontal.agent.y, 1);
});

test('selecting a live shared excerpt opens the saved note', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const earlier = { key: 'scope', text: 'Keep the protected request.', owner: 'user', revision: 1 };
  const note = { key: 'result', text: 'The parser accepted the retained example.', owner: 'agent', revision: 2, run_id: 'run' };
  await openWorkbench(page, false, { ...state, shared: [earlier] });
  const column = page.getByRole('button', { name: 'Inspect shared context' });
  await expect(column.getByText('1 note', { exact: true })).toBeVisible();
  await emit(page, 15, 'shared.write', { entry: note, run_id: 'run' });
  await expect(column.getByText('result · rev 2')).toBeVisible();
  await expect(column.getByText(note.text)).toBeVisible();
  await emit(page, 16, 'shared.write', { entry: { ...note, revision: 1, text: 'Older text' }, run_id: 'run' });
  await expect(column.getByText(note.text)).toBeVisible();
  await emit(page, 17, 'tool.completed', { tool: 'publish_context', result: JSON.stringify(note), run_id: 'run' });
  const tool = page.locator('.evidence-beacon:not(.evidence-retained)').filter({ hasText: note.text });
  await expect(tool).toBeHidden();
  await column.click();
  await expect(page.getByRole('tab', { name: 'Shared', exact: true })).toHaveAttribute('aria-selected', 'true');
  const article = page.getByRole('article').filter({ hasText: note.text });
  await expect(article).toBeFocused();
});

test('the orbit shows live transfers between the recorded runs and keeps their full text in Events', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const peer = { ...state.agents[0], id: 'peer', name: 'Sage', role: 'Reviewer', run_id: 'peer-run' };
  const assignment = { target: peer.id, task: 'Compare the parser output with the saved example.', run_id: 'run', target_run_id: 'peer-run' };
  const historical: SwarmEvent = { id: 9, kind: 'team.assigned', agent_id: 'agent', time: new Date(0).toISOString(), text: '', payload: assignment };
  await openWorkbench(page, false, { ...state, agents: [...state.agents, peer], events: [historical] });
  const transfer = page.getByRole('complementary', { name: 'Agent transfer' });
  await expect(transfer).toBeHidden();
  await emit(page, 10, 'team.assigned', { ...assignment, target_run_id: 'stale-run' });
  await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(transfer).toBeHidden();
  await emit(page, 11, 'team.assigned', assignment);
  await expect(transfer.getByText('Atlas → Sage')).toBeVisible();
  await expect(transfer.getByText(assignment.task)).toBeVisible();
  await emit(page, 12, 'tool.completed', {
    run_id: 'run', tool: 'assign_task', result: JSON.stringify({ agent_id: peer.id, run_id: 'peer-run', status: 'thinking' }),
  });
  await expect(page.locator('.evidence-beacon:not(.evidence-retained)')).toBeHidden();
  const message = 'The saved example and the parser output give the same result. '.repeat(5).trim();
  await emit(page, 13, 'agent.observation', { sender: peer.id, sender_run_id: peer.run_id, run_id: 'run', text: message });
  await expect(transfer.getByText('Sage → Atlas')).toBeVisible();
  await expect(transfer.getByText(message.slice(0, 250))).toBeVisible();
  const inspect = transfer.getByRole('button', { name: 'Inspect message from Sage to Atlas', exact: true });
  await inspect.focus();
  await emit(page, 14, 'agent.observation', {
    sender: peer.id, sender_run_id: peer.run_id, run_id: 'run', text: 'Recorded worker result.', result_excerpt: 'Worker finished',
  });
  await expect(inspect).toBeFocused();
  await page.keyboard.press('Enter');
  const panel = page.getByRole('tabpanel', { name: 'Events', exact: true });
  const record = panel.locator('[data-fold-key="event-13"]');
  await expect(record.locator('summary')).toBeFocused();
  await expect(record.getByText(message, { exact: true })).toBeVisible();
  await expect(panel.locator('[data-fold-key="event-14"]')).not.toHaveAttribute('open', '');
});

test('only a completed web action or returned citations can trigger a pulse', () => {
  const observe = (kind: string, payload: SwarmEvent['payload']) => reportsWebReturn({
    id: 1, agent_id: 'agent', time: new Date(0).toISOString(), kind, text: '', payload,
  });
  const source = { url: 'https://www.iana.org/help/example-domains' };
  expect(observe('model.request', { web_search: true })).toBe(false);
  expect(observe('context.edited', { source_match: 'url' })).toBe(false);
  expect(observe('web.search', { action: 'search', status: 'in_progress' })).toBe(false);
  expect(observe('web.search', { action: 'search', status: 'failed', sources: [source] })).toBe(false);
  expect(observe('web.search', { action: 'open_page', status: 'completed' })).toBe(true);
  expect(observe('web.search', { action: 'citations' })).toBe(false);
  expect(observe('web.search', { action: 'citations', citations: [source] })).toBe(true);
});

test('the inspector updates the selected run while preserving keyboard control', async ({ page }) => {
  await openWorkbench(page, true);
  const panel = page.getByRole('tabpanel', { name: 'Agent', exact: true });
  const pause = panel.getByRole('button', { name: 'Pause Atlas' });
  await pause.focus();
  const update = async (status: string, context_tokens: number, activity: string) => {
    const snapshot = { ...state, agents: [{ ...state.agents[0], status, activity, context_tokens }] };
    await page.evaluate((data) => {
      (window as unknown as { fixtureStream: EventTarget }).fixtureStream.dispatchEvent(
        new MessageEvent('state', { data: JSON.stringify(data) }),
      );
    }, snapshot);
  };
  await update('writing', 120, 'Using write_file');
  await expect(panel.getByText('Using write_file')).toBeVisible();
  await expect(panel.getByRole('meter', { name: 'Context tokens' })).toHaveAttribute('value', '120');
  await expect(pause).toBeFocused();
  await update('paused', 120, 'Paused');
  await expect(panel.getByRole('button', { name: 'Resume Atlas' })).toBeFocused();
  await update('completed', 120, 'Completed');
  await expect(panel.getByRole('button', { name: 'Message', exact: true })).toBeFocused();
  const agent = page.getByRole('tab', { name: 'Agent', exact: true });
  await agent.focus();
  await page.keyboard.press('ArrowRight');
  const shared = page.getByRole('tab', { name: 'Shared', exact: true });
  await expect(shared).toBeFocused();
  await expect(shared).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('Home');
  await expect(agent).toBeFocused();
  await expect(panel).toBeVisible();
});

test('evidence stays pinned through live edits and excludes other runs', async ({ page }) => {
  await openWorkbench(page);
  const edit = (id: number, run: string, after: string) => emit(page, id, 'context.edited', {
    run_id: run, revision: id, before: 'previous observation', after,
  });
  const focus = page.getByRole('button', { name: 'Cross-section', exact: true });
  await edit(10, 'run', 'First retained line');
  await focus.click();
  const section = page.getByRole('region', { name: 'Context cross-section' });
  await expect(section.getByText('First retained line', { exact: true })).toBeVisible();
  await section.getByRole('button', { name: 'Pin evidence' }).click();
  await edit(11, 'run', 'Latest retained line');
  await edit(12, 'other-run', 'Unrelated observation');
  await expect(section).toContainText('First retained line');
  await section.getByRole('button', { name: 'Pin evidence' }).click();
  await expect(section).toContainText('Latest retained line');
  await expect(section).not.toContainText('Unrelated observation');
  await page.keyboard.press('Escape');
  await expect(section).toBeHidden();
  await expect(focus).toBeFocused();
});

test('web citations and retained text stay accessible without WebGL', async ({ page }) => {
  await openWorkbench(page, true);
  await emit(page, 8, 'web.search', {
    run_id: 'run', action: 'search',
    citations: [
      { url: 'https://www.iana.org/help/example-domains', title: 'Example Domains' },
      { url: 'javascript:alert(1)', title: 'Invalid source' },
    ],
    sources: [
      { url: 'https://www.iana.org/help/example-domains' },
      { url: 'https://iana.org/help/example-domains' },
      { url: 'https://www.iana.org/domains', title: 'Domain Names' },
    ],
  });
  await emit(page, 9, 'tool.completed', {
    run_id: 'run', tool: 'read_file', path: 'other.txt', result: '1: An independent result.',
  });
  await emit(page, 10, 'context.edited', {
    run_id: 'run', before: 'Read the instructions', after: 'Example domains are reserved.',
  });
  await page.getByRole('button', { name: 'Evidence', exact: true }).click();
  await expect(page.locator('.evidence-chain')).toHaveCount(0);
  await emit(page, 11, 'context.edited', {
    run_id: 'run', before: 'Read the instructions', after: 'Example domains are reserved.',
    source_event_id: 8,
  });
  const desk = page.getByRole('region', { name: 'Evidence desk' });
  const source = desk.getByRole('link', { name: 'Example Domains www.iana.org' });
  await expect(source).toHaveAttribute('href', 'https://www.iana.org/help/example-domains');
  await expect(source).toHaveAttribute('rel', 'noopener noreferrer');
  const sources = desk.getByRole('navigation', { name: 'Recorded web sources' });
  await expect(sources.getByRole('link')).toHaveCount(2);
  await expect(sources.getByRole('link', { name: 'Domain Names www.iana.org' })).toBeVisible();
  await sources.getByText('More sources (1)', { exact: true }).click();
  await expect(sources.getByRole('link')).toHaveCount(3);
  await expect(sources.getByRole('link', { name: '/help/example-domains iana.org', exact: true }))
    .toHaveAttribute('href', 'https://iana.org/help/example-domains');
  const path = desk.locator('.evidence-chain');
  await expect(path.getByText('Retained from web search')).toBeVisible();
  await expect(path.getByText('Example domains are reserved.')).toBeVisible();
  await expect(path.getByText('other.txt')).toHaveCount(0);
  await expect(desk.getByText('other.txt')).toBeVisible();
  await path.getByText('Before edit', { exact: true }).click();
  await expect(path.getByText('Read the instructions')).toBeVisible();
  await page.getByRole('button', { name: 'Cross-section', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Context cross-section' })).toContainText('Example domains are reserved.');
});

test('orbital readouts open the shared context and the recorded evidence', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openWorkbench(page);
  const column = page.getByRole('button', { name: 'Inspect shared context' });
  await expect(column).toBeVisible();
  await column.click();
  await expect(page.getByRole('tab', { name: 'Shared', exact: true })).toHaveAttribute('aria-selected', 'true');

  await page.getByRole('button', { name: 'Agent details' }).click();
  await emit(page, 13, 'tool.completed', {
    run_id: 'run', tool: 'read_file', path: 'snake.ts',
    result: '1: if (wrap) x = (x + width) % width;',
  });
  await emit(page, 14, 'context.edited', {
    run_id: 'run', before: '', after: 'Wrap at the east edge after signal 3.', source_event_id: 13,
  });
  const source = page.getByRole('button', { name: /snake\.ts.*if \(wrap\)/s });
  const retained = page.getByRole('button', { name: 'Retained Wrap at the east edge after signal 3.' });
  await expect(source).toBeVisible();
  await expect(retained).toBeVisible();
  await expect.poll(() => source.evaluate((pane) => new DOMMatrix(getComputedStyle(pane).transform).is2D)).toBe(false);
  const desktop = page.viewportSize()!;
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(source).toBeVisible();
  await expect(column).toBeVisible();
  await expect.poll(() => source.evaluate((pane) => new DOMMatrix(getComputedStyle(pane).transform).is2D)).toBe(true);
  await expect.poll(async () => {
    const stage = await page.locator('#scene').boundingBox();
    const sharedBox = await column.boundingBox();
    const toolBox = await source.boundingBox();
    if (!stage || !sharedBox || !toolBox) return false;
    return sharedBox.y >= stage.y + stage.height && toolBox.y >= stage.y + stage.height
      && sharedBox.x + sharedBox.width <= toolBox.x;
  }).toBe(true);
  await page.setViewportSize(desktop);
  await emit(page, 15, 'web.search', {
    run_id: 'run', request_id: 'lookup', action: 'citations',
    citations: [{ url: 'https://www.iana.org/help/example-domains', title: 'Example Domains' }],
  });
  const web = page.getByRole('navigation', { name: 'Web sources at the perimeter' });
  await expect(web.getByRole('link', { name: 'Example Domains www.iana.org' })).toBeVisible();
  const gateway = page.locator('.evidence-line-web path');
  const coreLine = page.locator('.evidence-line-agent path').first();
  await expect(gateway).toHaveAttribute('d', /^M\S+ /);
  const fixedPoint = (await gateway.getAttribute('d'))?.split(' ')[0];
  const previousCore = await coreLine.getAttribute('d');
  const [x, y] = previousCore!.split(' ')[0].slice(1).split(',').map(Number);
  const stage = (await page.locator('#scene').boundingBox())!;
  await page.mouse.move(stage.x + x, stage.y + y);
  const identity = page.locator('.orbit-agent-id');
  await expect(identity).toHaveText('Atlas');
  await expect(identity).toBeVisible();
  await page.mouse.down();
  await expect(identity).toBeHidden();
  await page.mouse.up();
  await page.locator('.topbar-title').hover();
  await expect(identity).toBeHidden();
  await page.locator('#scene').focus();
  for (let i = 0; i < 4; i += 1) await page.keyboard.press('ArrowLeft');
  await expect(coreLine).not.toHaveAttribute('d', previousCore!);
  expect((await gateway.getAttribute('d'))?.split(' ')[0]).toBe(fixedPoint);
  await page.setViewportSize({ width: 390, height: 844 });
  const webToggle = page.locator('summary.orbit-web-toggle');
  await expect(webToggle).toBeVisible();
  await expect(web).toBeHidden();
  await webToggle.click();
  const citation = web.getByRole('link', { name: 'Example Domains www.iana.org' });
  await expect(citation).toHaveAttribute('href', 'https://www.iana.org/help/example-domains');
  await citation.focus();
  await page.keyboard.press('Escape');
  await expect(citation).toBeHidden();
  await expect(webToggle).toBeFocused();
  await page.setViewportSize(desktop);
  await expect(citation).toBeVisible();
  await retained.click();
  const desk = page.getByRole('region', { name: 'Evidence desk' });
  await expect(desk.getByText('Retained from tool result')).toBeVisible();
  const recordWire = page.locator('.evidence-line-record');
  await expect(recordWire).toBeVisible();
  await expect(recordWire.locator('path')).toHaveAttribute('d', /^M\S+ H/);
  const modes = page.getByRole('group', { name: 'Workbench views' });
  const orbit = modes.getByRole('button', { name: 'Orbit', exact: true });
  await expect(modes.getByRole('button', { name: 'Evidence', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await orbit.click();
  await expect(orbit).toHaveAttribute('aria-pressed', 'true');
  await expect(orbit).toBeFocused();
  await expect(recordWire).toBeHidden();
});

test('a projected layer opens its full record at the desk with keyboard focus', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openWorkbench(page);
  const retained = 'The task needs the retained constraint.';
  await emit(page, 20, 'context.edited', {
    run_id: 'run', before: '', after: retained, revision: 2,
  });
  await emit(page, 21, 'model.request', {
    run_id: 'run', excerpt: retained, model: 'fixture', revision: 2, source_event_id: 20,
  });
  const section = page.getByRole('button', { name: 'Cross-section', exact: true });
  await section.click();
  const open = page.getByRole('button', { name: 'Inspect model request', exact: true });
  await expect(page.getByText('Uses the context edit above')).toBeVisible();
  await expect(open).toBeVisible();
  await open.focus();
  await emit(page, 22, 'model.request', {
    run_id: 'run', excerpt: retained, model: 'fixture', revision: 2, source_event_id: 20,
  });
  await expect(open).toBeFocused();
  await page.keyboard.press('Enter');
  const desk = page.getByRole('region', { name: 'Evidence desk' });
  const request = desk.locator('.evidence-plate[data-layer=request]');
  await expect(request).toBeFocused();
  await expect(request.getByText(retained, { exact: true })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(section).toBeFocused();
});

test('the evidence desk shows a status change without a new evidence record', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openWorkbench(page);
  await page.getByRole('button', { name: 'Evidence', exact: true }).click();
  const status = page.locator('.desk-agent .desk-readout-detail');
  await expect(status).toBeVisible();
  await expect(status).toHaveText('reading');
  for (const next of ['paused', 'completed']) {
    const snapshot = { ...state, agents: [{ ...state.agents[0], status: next }] };
    await page.evaluate(data => {
      (window as unknown as { fixtureStream: EventTarget }).fixtureStream.dispatchEvent(
        new MessageEvent('state', { data: JSON.stringify(data) }),
      );
    }, snapshot);
    await expect(status).toHaveText(next);
  }
});
