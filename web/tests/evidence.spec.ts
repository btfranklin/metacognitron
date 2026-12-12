import { expect, test, type Page } from '@playwright/test';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Raycaster, type ShaderMaterial, Texture, Vector3 } from 'three';
import { displayModel, modelColor, shapeForAgent } from '../src/agent-appearance';
import { observatoryFloor } from '../src/optics';
import { resolvePaneTop } from '../src/orbit-readout-placement';
import type { SharedEntry, SwarmEvent } from '../src/types';
import { reportsWebReturn } from '../src/web-gateway';
import { SharedShelves } from '../src/shared-shelves';
import { disableWebGL } from './disable-webgl';

const dist = join(dirname(fileURLToPath(import.meta.url)), '../dist');
const state = {
  workspace: '/fixture', model: 'fixture', limits: { agent_budget_usd: '1' },
  agents: [{ id: 'agent', run_id: 'run', name: 'Atlas', role: 'Builder', status: 'reading',
    context_limit: 1000, context_tokens: 50, cost_usd: '0', calls: 1, messages: [] }],
  shared: [] as SharedEntry[], expenses: {}, summary_expense_revision: 0, events: [] as SwarmEvent[],
};

async function openWorkbench(page: Page, withoutWebGL = false, snapshot = state, beforeSnapshot?: () => Promise<void>): Promise<void> {
  if (withoutWebGL) await page.addInitScript(disableWebGL);
  await page.addInitScript(() => {
    class EvidenceEvents extends EventTarget {
      static OPEN = 1;
      readyState = 1;
      constructor() { super(); Object.assign(window, { fixtureStream: this }); }
      close() { /* The fixture has no network connection. */ }
    }
    Object.assign(window, { EventSource: EvidenceEvents });
  });
  await page.route('https://workbench.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/state') {
      await beforeSnapshot?.();
      return route.fulfill({ json: snapshot });
    }
    if (path.startsWith('/api/')) return route.fallback();
    return route.fulfill({ path: join(dist, path === '/' ? 'index.html' : path) });
  });
  await page.goto('https://workbench.test/');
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

test('the role determines the shape independently of name, selection and model', () => {
  const reviewer = shapeForAgent({ role: 'Reviewer', name: 'Review' });
  expect(shapeForAgent({ role: 'Worker', name: 'Simulation reviewer' })).toBe(reviewer);
  expect(shapeForAgent({ role: 'Reviewer', name: 'Builder' })).toBe(reviewer);
  expect(shapeForAgent({ role: 'Coordinator', name: 'Review' })).not.toBe(reviewer);
  expect(shapeForAgent({ role: 'Worker', name: 'One' })).toBe(shapeForAgent({ role: 'Worker', name: 'Two' }));
});

test('the palette follows the model family across routes and dated releases', () => {
  const sol = modelColor('openai/gpt-6.2-sol');
  expect(sol).toBe(modelColor('gpt-6.2-sol'));
  expect(sol).toBe(modelColor('openrouter/openai/gpt-6.2-sol-20261211'));
  expect(sol).not.toBe(modelColor('openai/gpt-6.3-astra'));
  expect(sol).not.toBe(modelColor('google/gemini-4-neon'));
  const routed = { model: 'openrouter/auto-code', last_reply_model: 'google/gemini-4-neon' };
  expect(displayModel(routed)).toBe(routed.last_reply_model);
  expect(displayModel({ ...routed, model: 'openai/gpt-6.2-sol' })).toBe('openai/gpt-6.2-sol');
});

test('each note has its own click target even on a large board', () => {
  const shelves = new SharedShelves(new Texture());
  const visible = () => shelves.group.children.filter((shelf) => shelf.visible).length;
  const notes = Array.from({ length: 9 }, (_, index) => ({ key: `note-${index}`, text: 'A finding', owner: 'user', revision: 1 }));
  const point = new Vector3();
  expect(visible()).toBe(0);
  shelves.updateNotes(notes.slice(0, 3));
  expect(visible()).toBe(3);
  expect(shelves.currentWrite(0)).toBeUndefined();
  shelves.updateNotes(notes);
  expect(visible()).toBe(9);
  const ray = new Raycaster();
  shelves.group.updateMatrixWorld();
  for (const note of notes) {
    expect(shelves.projectKey(note.key, point)).toBe(true);
    ray.set(point.clone().setZ(2), new Vector3(0, 0, -1));
    expect(shelves.pick(ray)).toBe(note.key);
  }
  shelves.publish(notes[8], 1, 12);
  expect(shelves.projectKey(notes[8].key, point)).toBe(true);
  expect(shelves.currentWrite(2)?.note).toEqual(notes[8]);
  expect(shelves.render(2, 1, false)).toBeGreaterThan(0);
  expect(shelves.render(2, 1, true)).toBe(0.60);
  expect(shelves.render(6, 1, false)).toBe(0);
  expect(shelves.currentWrite(6)).toBeUndefined();
  expect(visible()).toBe(9);
  shelves.updateNotes(notes.slice(0, 2));
  expect(shelves.projectKey(notes[8].key, point)).toBe(false);
  expect(visible()).toBe(2);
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
  const label = page.locator('.orbit-label[data-agent=agent]');
  await expect(label).toBeVisible();
  const rect = (await canvas.boundingBox())!;
  const start = { x: rect.x + rect.width * 0.5, y: rect.y + rect.height * 0.75 };
  const position = async () => {
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    const bounds = (await column.boundingBox())!;
    const { x, y } = (await label.boundingBox())!;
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
  expect(Math.abs(original.columnX - start.x)).toBeLessThan(0.5);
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

test('the column button opens the latest confirmed write and ignores stale revisions', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const earlier = { key: 'scope', text: 'Keep the protected request.', owner: 'user', revision: 1 };
  const note = { key: 'result', text: 'The parser accepted the retained example.', owner: 'agent', revision: 2, run_id: 'run' };
  const errors: string[] = [];
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  const lead = { ...state.agents[0], model: 'openai/gpt-6.2-sol', role: 'Coordinator' };
  await openWorkbench(page, false, { ...state, agents: [lead], shared: [earlier] });
  await expect(page.locator('.agent-role')).toHaveText('Coordinator · gpt-6.2-sol');
  const column = page.getByRole('button', { name: 'Inspect shared context' });
  await expect(column).toContainText('Shared notes · 1');
  const canvas = page.locator('#scene');
  const box = (await canvas.boundingBox())!;
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  await page.mouse.move(x, y);
  await expect(canvas).toHaveCSS('cursor', 'pointer');
  await page.mouse.down();
  await page.mouse.move(x + 12, y, { steps: 6 });
  await page.mouse.up();
  await expect(page.getByRole('button', { name: 'Back to agent' })).toBeHidden();
  await emit(page, 15, 'shared.write', { entry: note, run_id: 'run' });
  await expect(column).toContainText('Shared notes · 2');
  await expect(page.locator('#journal')).toContainText('Shared a note · result');
  await emit(page, 16, 'shared.write', { entry: { ...note, revision: 1, text: 'Older text' }, run_id: 'run' });
  await emit(page, 17, 'tool.completed', { tool: 'publish_context', result: JSON.stringify(note), run_id: 'run' });
  await expect(column).toHaveAttribute('data-shared-key', 'result');
  const article = page.getByRole('article').filter({ hasText: note.text });
  await column.press('Enter');
  await expect(article).toBeFocused();
  expect(errors).toEqual([]);
});

test('a click on a physical note opens that note and follows its revision', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const earlier = { key: 'scope', text: 'Keep the protected request.', owner: 'user', revision: 1 };
  const note = { key: 'result', text: 'Test result', owner: 'agent', revision: 2, run_id: 'run' };
  await openWorkbench(page, false, { ...state, shared: [note, earlier] });
  const canvas = page.locator('#scene');
  await expect(page.locator('.column-readout')).toBeVisible();
  const box = (await canvas.boundingBox())!;
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  // Pick the dim, unrelated note first. The upper note belongs to this mission.
  await page.mouse.click(x, y + box.height * 0.105);
  const active = page.locator('.shared-item[aria-current=true]');
  await expect(active).toContainText(earlier.text);
  await expect(active).toBeFocused();
  await page.mouse.click(x, y - box.height * 0.095);
  await expect(active).toHaveCount(0);
  await expect(page.locator('.shared-item')).toHaveCount(2);
  await page.mouse.click(x, y);
  await expect(active).toContainText(note.text);
  await emit(page, 18, 'shared.write', { entry: { ...note, revision: 3, text: 'Updated result' }, run_id: 'run' });
  await expect(active).toContainText('Updated result');
  await expect(active).toContainText('rev 3');
});

test('the orbit shows live transfers between the recorded runs and opens the full message', async ({ page }) => {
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
  const record = page.getByRole('dialog');
  await expect(record.getByText(message, { exact: true })).toBeVisible();
  await expect(record).not.toContainText('Recorded worker result.');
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
  const panel = page.locator('#inspector');
  await panel.locator('.technical > summary').click();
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
  await expect(panel.getByText('Editing files')).toBeVisible();
  await expect(panel.getByRole('meter', { name: 'Context tokens' })).toHaveAttribute('value', '120');
  await expect(pause).toBeFocused();
  await update('paused', 120, 'Paused');
  await expect(panel.getByRole('button', { name: 'Resume Atlas' })).toBeFocused();
  await update('completed', 120, 'Completed');
  await expect(panel.getByRole('button', { name: 'Message', exact: true })).toBeFocused();
  const team = page.getByRole('button', { name: 'Team', exact: true });
  await team.press('Enter');
  await page.locator('#team-menu [data-view=shared]').press('Enter');
  await panel.getByRole('button', { name: 'Back to agent' }).press('Enter');
  await expect(panel).toBeVisible();
});

test('evidence stays pinned through live edits and excludes other runs', async ({ page }) => {
  await openWorkbench(page);
  const edit = (id: number, run: string, after: string) => emit(page, id, 'context.edited', {
    run_id: run, revision: id, before: 'previous observation', after,
  });
  const focus = page.getByRole('button', { name: 'Cross-section', exact: true });
  await edit(10, 'run', 'First retained line');
  await page.getByRole('button', { name: 'Evidence', exact: true }).click();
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
  await expect(page.getByRole('button', { name: 'Evidence', exact: true })).toBeFocused();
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
  await page.getByRole('button', { name: 'Back to agent' }).click();
  await emit(page, 13, 'tool.completed', {
    run_id: 'run', tool: 'read_file', path: 'snake.ts',
    result: '1: if (wrap) x = (x + width) % width;',
  });
  await emit(page, 14, 'context.edited', {
    run_id: 'run', before: '', after: 'Wrap at the east edge after signal 3.', source_event_id: 13,
  });
  await expect(page.locator('#journal')).toContainText('snake.ts');
  await expect(page.locator('.orbit-label')).toContainText('Atlas');
  await expect(page.locator('#journal')).not.toContainText('read_file');
  const desktop = page.viewportSize()!;
  await emit(page, 15, 'web.search', {
    run_id: 'run', request_id: 'lookup', action: 'citations',
    citations: [{ url: 'https://www.iana.org/help/example-domains', title: 'Example Domains' }],
  });
  const web = page.getByRole('navigation', { name: 'Web sources at the perimeter' });
  await expect(web).toBeHidden();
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
  await expect(citation).toBeHidden();
  await page.getByRole('button', { name: 'Inspect evidence' }).click();
  const desk = page.getByRole('region', { name: 'Evidence desk' });
  await expect(desk.getByText('Retained from tool result')).toBeVisible();
  const recordWire = page.locator('.evidence-line-record');
  await expect(recordWire).toBeVisible();
  await expect(recordWire.locator('path')).toHaveAttribute('d', /^M\S+ H/);
  const modes = page.getByRole('navigation', { name: 'Workbench views' });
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
  await page.getByRole('button', { name: 'Evidence', exact: true }).click();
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
  await expect(page.getByRole('button', { name: 'Evidence', exact: true })).toBeFocused();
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

test('Orbit isolates missions and History can open a source for an earlier run', async ({ page }) => {
  const time = new Date(0).toISOString();
  const atlas = { ...state.agents[0], root_run_id: 'run', task: 'Inspect parser' };
  const sage = { ...atlas, id: 'sage', name: 'Sage', run_id: 'other', root_run_id: 'other', status: 'blocked', task: 'Inspect docs' };
  const makeMission = (a: typeof atlas) => ({
    id: a.run_id, task: a.task, updated_at: time, status: a.status === 'blocked' ? 'blocked' : 'active', agents: [a],
  });
  const missions = [makeMission(atlas), makeMission(sage)];
  const archive = makeMission({ ...atlas, run_id: 'archive', root_run_id: 'archive', task: 'Previous task' });
  const event = (id:number, root:string, kind:string, data:SwarmEvent['payload']):SwarmEvent => ({
    id, agent_id: root === 'other' ? 'sage' : 'agent', time, text: '', kind,
    payload: { root_run_id: root, run_id: root, ...data },
  });
  const read = event(1,'archive','tool.completed',{ tool:'read_file',path:'earlier.py' });
  const edit = event(2,'archive','context.edited',{ change:'added', added:'Original evidence',source_event_id:1 });
  const events = [
    event(3,'run','context.edited',{change:'added',added:'Current parser'}),
    event(4,'other','shared.write',{entry:{key:'Documentation'}}),
    event(5,'run','model.request',{model:'technical'}),
  ];
  const requests:string[] = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    requests.push(route.request().method()+' '+path);
    if (path.endsWith('/summary')) return route.fulfill({json:{enabled:false}});
    if (path.endsWith('/missions')) return route.fulfill({json:{missions:[...missions,archive]}});
    if (path.endsWith('/history')) return route.fulfill({json:{
      events: path.includes('/archive/') ? [edit,read] : events.filter(e=>e.payload.run_id==='other'), next_before:null,
    }});
    if (path.endsWith('/evidence/2')) return route.fulfill({json:{event:edit,source:read,before:'First',after:'Original evidence'}});
    if (path.endsWith('/evidence/1')) return route.fulfill({json:{event:read,text:'Exact archived file content'}});
    return route.abort();
  });
  const snapshot = {...state, agents:[atlas,sage], missions, events};
  await openWorkbench(page,true,snapshot);
  await expect(page.locator('#mission-title')).toContainText('Inspect parser');
  await expect(page.locator('#alerts')).toContainText('Needs attention');
  await expect(page.locator('#inspector')).toContainText('Current parser');
  await expect(page.locator('#journal')).not.toContainText('Documentation');
  await expect(page.locator('#journal-rows button')).toHaveCount(1);
  await page.locator('#mission-title').click();
  await page.locator('#mission-list').getByText('Inspect docs').click();
  await expect(page.locator('#journal')).toContainText('Documentation');
  await expect(page.locator('#inspector')).not.toContainText('Current parser');
  await page.locator('#history-toggle').click();
  await page.locator('#history-mission').selectOption('archive');
  await page.locator('#history-filter').selectOption('Context');
  await page.locator('#history-list button').click();
  const detail = page.getByRole('dialog');
  await expect(detail).toContainText('Original evidence');
  await detail.getByRole('button',{name:/Source/}).click();
  await expect(detail).toContainText('Exact archived file content');
  await page.keyboard.press('Escape');
  await page.getByRole('button',{name:'Orbit',exact:true}).click();
  await expect(page.locator('#mission-title')).toContainText('Inspect docs');
  expect(requests.every(r=>r.startsWith('GET '))).toBeTruthy();
});

test('opt-in summaries show their evidence and give way to new live activity', async ({ page }) => {
  const atlas = { ...state.agents[0], root_run_id: 'run', task:'Inspect parser' };
  const task = { id:1, agent_id:'agent', kind:'agent.task', time:new Date(0).toISOString(),
    text:'',payload:{run_id:'run',root_run_id:'run',task:atlas.task} };
  const snapshot = {...state, agents:[atlas], events:[task], task_options:{models:[{id:'lab/fixed',route:'lab'}]},
    missions:[{id:'run',task:atlas.task,agents:[atlas],status:'active'}]};
  let calls = 0;
  let settings = {enabled:false};
  await page.route('**/api/missions/run/summary', route=>{
    const method = route.request().method();
    if (method === 'PUT') settings = route.request().postDataJSON();
    if (method === 'POST') calls++;
    return route.fulfill({json:{...settings,summary: calls ? {
      text:'Atlas started the review.',event_ids:[1],event_id:1,agent_updates:[],
    }:null}});
  });
  await page.route('**/api/missions/run/evidence/1',route=>route.fulfill({json:{event:task}}));
  await openWorkbench(page,true,snapshot);
  await page.getByRole('button',{name:'Settings'}).click();
  await page.getByText('Mission summaries').click();
  expect(calls).toBe(0);
  await page.getByRole('checkbox').check();
  await page.locator('#summary-cap').fill('0.05');
  await page.getByText('Save settings').click();
  await expect(page.locator('#progress')).toContainText('Atlas started the review.');
  expect(settings).toEqual({enabled:true,model:'lab/fixed',max_cost_usd:'0.05'});
  await page.getByRole('button',{name:'Summary source 1'}).click();
  await expect(page.getByRole('dialog')).toContainText(atlas.task);
  await page.keyboard.press('Escape');
  await emit(page,2,'context.edited',{run_id:'run',root_run_id:'run',change:'added',added:'A new fact'});
  await expect(page.locator('#progress')).not.toContainText('AI summary');
  await expect(page.locator('#inspector')).toContainText('A new fact');
  expect(calls).toBe(1);
});

test('sidebar actions keep their size on refresh and when the panel reopens', async ({ page }) => {
  await page.addInitScript(() => {
    const observer = new MutationObserver(() => {
      const button = document.querySelector<HTMLButtonElement>('.brief-actions button');
      if (!button) return;
      document.body.dataset.firstHeight = String(button.offsetHeight);
      observer.disconnect();
    });
    observer.observe(document, { childList: true, subtree: true });
  });
  const agent = { ...state.agents[0], status: 'completed' };
  await openWorkbench(page, true, { ...state, agents: [agent] });
  await page.reload();
  const actions = page.locator('.brief-actions button');
  await expect(actions).toHaveCount(3);
  const heights = await actions.evaluateAll(buttons => buttons.map(b => b.offsetHeight));
  expect(heights.every(h => h >= 40 && h <= 56)).toBe(true);
  await expect(page.locator('body')).toHaveAttribute('data-first-height', String(heights[0]));

  await page.getByRole('button', { name: 'Close agent details' }).click();
  await page.locator('.workbench').evaluate(el => el.getAnimations().forEach(a => a.finish()));
  const opening = await page.locator('[data-action=toggle-inspector]').evaluate(button => {
    button.click();
    return [...document.querySelectorAll<HTMLButtonElement>('.brief-actions button')].map(b => b.offsetHeight);
  });
  expect(opening).toEqual(heights);
});

test('a late page-load response cannot erase a newer live event', async ({page}) => {
  const newest = { ...state, events: [{
    id:47, agent_id:'agent', kind:'context.edited', time:new Date().toISOString(), text:'',
    payload:{run_id:'run',change:'added',added:'Latest rule'},
  }] };
  await openWorkbench(page, true, state, async () => {
    await page.waitForFunction(() => 'fixtureStream' in window);
    await page.evaluate(data=>{
      (window as unknown as {fixtureStream:EventTarget}).fixtureStream.dispatchEvent(
        new MessageEvent('state',{data:JSON.stringify(data)}),
      );
    },newest);
  });
  await emit(page,48,'model.request',{run_id:'run',model:'fixture'});
  await expect(page.locator('#inspector')).toContainText('Latest rule');
});

async function emitState(page: Page, snapshot: typeof state): Promise<void> {
  await page.evaluate(data => {
    (window as unknown as { fixtureStream: EventTarget }).fixtureStream.dispatchEvent(
      new MessageEvent('state', { data: JSON.stringify(data) }),
    );
  }, snapshot);
}

test('a message dialog keeps its original run and reports a conflict after reuse', async ({ page }) => {
  const snapshot = { ...state, agents: [{ ...state.agents[0] }] };
  await openWorkbench(page, true, snapshot);
  await page.route('**/api/agents/*/message', route => route.fulfill({
    status: 409, json: { detail: 'The agent run changed. Open this action again.' },
  }));
  await page.getByRole('button', { name: 'Message', exact: true }).click();
  const form = page.getByRole('dialog', { name: 'Message · Atlas' });
  const message = form.getByLabel('Message', { exact: true });
  await message.fill('Correct the first task.');
  snapshot.agents[0] = { ...snapshot.agents[0], run_id: 'new-run' };
  await emitState(page, snapshot);

  const sent = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/message'));
  const refreshed = page.waitForRequest(req => req.url().endsWith('/api/state'));
  await form.getByRole('button', { name: 'Send message' }).click();
  expect((await sent).postDataJSON()).toEqual({ text: 'Correct the first task.', expected_run_id: 'run' });
  await refreshed;
  await expect(form).toContainText('The agent run changed.');
  await expect(message).toHaveValue('Correct the first task.');
  expect(await page.evaluate(() => localStorage.getItem('metacognitron.unknown-actions'))).toBe('[]');
});

test('a control sends the rendered run and refreshes the view on a conflict', async ({ page }) => {
  const snapshot = { ...state, agents: [{ ...state.agents[0] }] };
  await openWorkbench(page, true, snapshot);
  await page.route('**/api/agents/*/control', route => route.fulfill({
    status: 409, json: { detail: 'The agent run changed. Open this action again.' },
  }));
  const pause = page.getByRole('button', { name: 'Pause Atlas' });
  await expect(pause).toBeVisible();
  snapshot.agents[0] = { ...snapshot.agents[0], run_id: 'new-run', status: 'paused' };

  const sent = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/control'));
  await pause.click();
  expect((await sent).postDataJSON()).toEqual({ action: 'pause', expected_run_id: 'run' });
  await expect(page.getByRole('button', { name: 'Resume Atlas' })).toBeVisible();
  await expect(page.locator('#error-banner')).toContainText('The agent run changed.');
});

test('editing keeps the exact note key and creation trims a new key', async ({ page }) => {
  const original = { key: ' findings ', text: 'Original note', owner: 'user', revision: 3 };
  const snapshot = { ...state, shared: [original] };
  await openWorkbench(page, true, snapshot);
  await page.route('**/api/shared', async route => {
    const body = route.request().postDataJSON();
    const saved = { ...body, owner: 'user', revision: body.revision + 1 };
    snapshot.shared = [...snapshot.shared.filter(entry => entry.key !== body.key), saved];
    await route.fulfill({ json: saved });
  });
  await page.getByRole('button', { name: 'Team', exact: true }).click();
  await page.getByRole('button', { name: 'Shared context' }).click();
  await page.getByRole('button', { name: 'Edit' }).click();

  const form = page.getByRole('dialog');
  const key = form.getByLabel('Key', { exact: true });
  await expect(key).toHaveValue(' findings ');
  await expect(key).not.toBeEditable();
  await form.getByLabel('Shared note', { exact: true }).fill('Edited note');
  const edited = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/shared'));
  await form.getByRole('button', { name: 'Save changes' }).click();
  expect((await edited).postDataJSON()).toEqual({ key: ' findings ', text: 'Edited note', revision: 3 });
  await expect(form).toBeHidden();
  await expect(page.locator('.shared-item[aria-current=true]')).toContainText('Edited note');

  await page.getByRole('button', { name: 'Add note' }).click();
  await key.fill(' new-note ');
  await form.getByLabel('Shared note', { exact: true }).fill('New note');
  const added = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/shared'));
  await form.getByRole('button', { name: 'Add note' }).click();
  expect((await added).postDataJSON()).toEqual({ key: 'new-note', text: 'New note', revision: 0 });
});

test('open expenses replace totals and records together and discard an older response', async ({ page }) => {
  const summary = (total_usd: string, calls: number, unpriced_calls = 0) => ({
    total_usd, calls, unpriced_calls, input_tokens: 7, cached_input_tokens: 3, output_tokens: 2,
  });
  const initial = {
    summary: summary('0.02', 1),
    records: [{ agent_name: 'First call', cost_usd: '0.02' }],
    summary_expenses: { summary: summary('0.01', 1), records: [{ model: 'First summary', cost_usd: '0.01' }] },
    combined_usd: '0.03',
  };
  const later = {
    summary: summary('0.12', 2),
    records: [...initial.records, { agent_name: 'New call', cost_usd: '0.10' }],
    summary_expenses: {
      summary: summary('0.01', 2, 1),
      records: [...initial.summary_expenses.records, { model: 'New summary', cost_usd: null }],
    },
    combined_usd: null,
  };
  const snapshot = { ...state, limits: { ...state.limits, swarm_budget_usd: '1' }, expenses: initial.summary };
  await openWorkbench(page, true, snapshot);
  let shown = initial as typeof initial | typeof later;
  let delay: Promise<void> | undefined;
  const captured = Promise.withResolvers<void>();
  const requests: URL[] = [];
  await page.route(/\/api\/expenses(?:\?|$)/, async route => {
    requests.push(new URL(route.request().url()));
    const atRequest = shown;
    const blocked = delay;
    if (blocked) captured.resolve();
    await blocked;
    await route.fulfill({ json: atRequest });
  });
  await page.route('**/api/summary-expenses', route => route.fulfill({
    json: { ...initial.summary_expenses, combined_usd: initial.combined_usd },
  }));
  await page.getByRole('button', { name: 'Settings' }).click();
  await page.getByRole('button', { name: 'Expenses' }).click();
  const panel = page.locator('#inspector');
  await expect(panel.locator('.cost-total')).toHaveText('$0.030000');
  await panel.getByText('Calls · 1', { exact: true }).click();
  await expect(panel.getByText('First call')).toBeVisible();
  await emitState(page, { ...snapshot, workspace: '/unrelated-change' });
  await expect(page.locator('#footer-workspace')).toHaveText('/unrelated-change');
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  expect(requests).toHaveLength(1);

  const old = Promise.withResolvers<void>();
  delay = old.promise;
  const oldRequest = page.waitForRequest(req => new URL(req.url()).pathname === '/api/expenses');
  await panel.getByRole('button', { name: 'Refresh' }).click();
  const pending = await oldRequest;
  await captured.promise;
  delay = undefined;
  shown = later;
  snapshot.expenses = later.summary;
  await emitState(page, snapshot);
  await expect(panel.locator('.cost-total')).toHaveText('Unknown total');
  await expect(panel.getByText('New call')).toBeVisible();
  await expect(panel.getByText('Calls · 2', { exact: true })).toBeVisible();
  await panel.getByText('Summary charges', { exact: true }).click();
  await expect(panel.getByText('New summary', { exact: true }).first()).toBeVisible();
  await expect(panel.getByText('Unknown price')).toBeVisible();

  old.resolve();
  await (await pending.response())?.finished();
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(panel.locator('.cost-total')).toHaveText('Unknown total');
  await expect(panel.getByText('New call')).toBeVisible();

  shown = {
    ...later,
    summary_expenses: {
      summary: summary('0.05', 3, 1),
      records: [...later.summary_expenses.records, { model: 'Summary-only update', cost_usd: '0.04' }],
    },
  };
  await emitState(page, { ...snapshot, summary_expense_revision: 1 });
  await expect(panel.getByText('Summary-only update', { exact: true }).first()).toBeVisible();
  await expect(panel.locator('.cost-total')).toHaveText('Unknown total');

  shown = {
    ...shown,
    summary_expenses: {
      summary: summary('0.08', 4, 1),
      records: [...shown.summary_expenses.records, { model: 'Charged before reconnect', cost_usd: '0.03' }],
    },
  };
  await page.evaluate(() => {
    (window as unknown as { fixtureStream: EventTarget }).fixtureStream.dispatchEvent(new Event('open'));
  });
  await expect(panel.getByText('Charged before reconnect', { exact: true }).first()).toBeVisible();
  expect(requests.map(url => url.search)).toEqual(Array(5).fill('?limit=12'));
});
