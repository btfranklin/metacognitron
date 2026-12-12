import { test as base, expect } from '@playwright/test';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';
import { disableWebGL } from './disable-webgl';

const projectRoot = fileURLToPath(new URL('../..', import.meta.url));
const python = execFileSync('pdm', ['info', '--python'], { cwd: projectRoot, encoding: 'utf8' }).trim();

const test = base.extend<{ server: string; emptyWorkbench: boolean; reader: boolean }>({
  emptyWorkbench: [false, { option: true }],
  reader: [false, { option: true }],
  server: async ({ request, emptyWorkbench, reader }, use) => {
    const args = ['-u', 'web/tests/server.py'];
    if (reader) args.push('--reader');
    if (emptyWorkbench) args.push('--empty');
    const child = spawn(python, args, {
      cwd: projectRoot,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let output = '';
    child.stdout.on('data', (chunk) => { output += chunk; });
    child.stderr.on('data', (chunk) => { output += chunk; });
    try {
      await expect.poll(() => {
        if (child.exitCode !== null) throw new Error(output);
        return output.match(/BROWSER_TEST_URL=(http:\/\/127\.0\.0\.1:\d+)/)?.[1];
      }).toBeTruthy();
      const url = output.match(/BROWSER_TEST_URL=(http:\/\/127\.0\.0\.1:\d+)/)![1];
      await expect.poll(async () => {
        try { return (await request.get(`${url}/api/state`)).status(); }
        catch { return 0; }
      }).toBe(200);
      await use(url);
    } finally {
      if (child.exitCode === null) {
        const exited = once(child, 'exit');
        child.kill('SIGTERM');
        await exited;
      }
    }
  },
});

test.describe('task links', () => {
  test.use({ emptyWorkbench: true, reader: true });

  test('a typed task starts with one coordinator and reuses it on reload', async ({ page, server, request }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(server);
    await page.getByLabel('Project task').fill('Inspect the rules');
    await page.getByRole('button', { name: 'Review task' }).click();
    const dialog = page.getByRole('dialog', { name: 'New task' });
    await expect(dialog.getByLabel('Task', { exact: true })).toHaveValue('Inspect the rules');
    await dialog.getByRole('button', { name: 'Start task' }).click();
    await expect(page.locator('#progress')).toHaveText('Checked the rule.');
    await page.goto(`${server}/?task=Inspect%20again`);
    const followUp = page.getByRole('dialog', { name: 'Assign task · Task lead' });
    await expect(followUp).toBeVisible();
    await expect(followUp.getByLabel('Lead agent name')).toHaveCount(0);
    await followUp.getByRole('button', { name: 'Start task' }).click();
    await expect(followUp).toBeHidden();
    const state = await (await request.get(`${server}/api/state`)).json();
    expect(state.agents).toHaveLength(1);
    expect(state.agents[0]).toMatchObject({ name: 'Task lead', task: 'Inspect again' });
  });

  test('a task link waits for Start task and creates only the named lead', async ({ page, server, request }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 375, height: 720 });
    const task = 'Build a full working simulation of the Antikythera mechanism';
    await page.goto(`${server}/?task=${encodeURIComponent(task)}&keep=1#orbit`);
    const dialog = page.getByRole('dialog', { name: 'New task' });
    const field = dialog.getByLabel('Task', { exact: true });
    const start = dialog.getByRole('button', { name: 'Start task' });
    await expect(field).toHaveValue(task);
    const lead = dialog.getByLabel('Lead agent name');
    await expect(lead).toHaveValue('Task lead');
    await lead.fill('Physics lead');
    await expect(start).toBeInViewport({ ratio: 1 });
    const before = await (await request.get(`${server}/api/state`)).json();
    expect(before.agents).toHaveLength(0);
    expect(before.missions).toHaveLength(0);
    expect(before.expenses.calls).toBe(0);
    await field.fill('Check the collision rule');
    await start.click();
    await expect(page.locator('#progress')).toHaveText('Checked the rule.');
    await expect(page).toHaveURL(`${server}/?keep=1#orbit`);
    const after = await (await request.get(`${server}/api/state`)).json();
    expect(after.agents).toHaveLength(1);
    expect(after.agents[0]).toMatchObject({ name: 'Physics lead', role: 'Coordinator' });
    expect(after.agents[0].task).toBe('Check the collision rule');
    expect(after.missions).toHaveLength(1);
    await page.reload();
    await expect(page.locator('#progress')).toHaveText('Checked the rule.');
    await expect(page.getByRole('dialog')).toBeHidden();
    await expect(page.getByRole('region', { name: 'Start workbench' })).toBeHidden();
  });
});

test.describe('empty workbench', () => {
  test.use({ emptyWorkbench: true });

  test('the blank launch form keeps a typed draft when the first agent joins', async ({ page, server }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(server);
    const launch = page.getByRole('region', { name: 'Start workbench' });
    const inspector = page.getByRole('complementary', { name: 'Agent details and activity' });
    await expect(launch.getByRole('button', { name: 'Review task' })).toBeDisabled();
    await expect(inspector).toBeHidden();
    const project = launch.getByLabel('Project task');
    await expect(project).toHaveValue('');
    await project.fill('Inspect the workspace');
    await launch.getByRole('button', { name: 'Choose workspace' }).click();
    await expect(page.getByRole('dialog', { name: 'Workspace settings' })).toBeVisible();
    await page.keyboard.press('Escape');
    await launch.getByRole('button', { name: 'New agent' }).click();
    const dialog = page.getByRole('dialog', { name: 'Create agent' });
    await dialog.getByLabel('Name', { exact: true }).fill('Iris');
    await dialog.getByLabel('Role', { exact: true }).fill('Researcher');
    await dialog.getByRole('button', { name: 'Create agent', exact: true }).click();
    await expect(launch.getByRole('button', { name: 'New agent' })).toBeHidden();
    await expect(project).toHaveValue('Inspect the workspace');
    await expect(launch.getByRole('button', { name: 'Review task' })).toBeDisabled();
    await page.getByRole('button', { name: 'Team', exact: true }).click();
    await expect(page.getByRole('option', { name: /Iris/ })).toHaveAttribute('aria-selected', 'true');
    await expect(inspector.getByRole('heading', { name: 'Iris', exact: true })).toBeVisible();
  });
});

test('artifact pages use server cursors and preserve astral characters once', async ({ page, server }) => {
  const offsets: number[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/artifacts/')) offsets.push(Number(new URL(request.url()).searchParams.get('offset')));
  });
  await page.goto(server);
  await page.locator('.technical > summary').click();
  await page.getByRole('button', { name: 'Load context' }).click();
  const context = page.locator('#context-fold');
  await expect(context).toHaveAttribute('open', '');
  await expect(context.getByRole('button', { name: 'Refresh', exact: true })).toBeFocused();
  await page.getByText('Artifacts · 1', { exact: true }).click();
  await page.locator('[data-artifact]').click();
  const dialog = page.getByRole('dialog', { name: 'Saved artifact' });
  const output = dialog.locator('.artifact-output');
  const more = dialog.getByRole('button', { name: 'Load more', exact: true });
  await expect(output).toHaveText('A'.repeat(12000));
  await more.click();
  await expect(output).toHaveText('A'.repeat(12000) + '🛰'.repeat(12000));
  await more.click();
  await expect(output).toHaveText('A'.repeat(12000) + '🛰'.repeat(12000) + 'C'.repeat(12000));
  await more.click();
  await expect(output).toHaveText('A'.repeat(12000) + '🛰'.repeat(12000) + 'C'.repeat(12000) + 'End 🌙');
  await expect(more).toBeHidden();
  expect(offsets).toEqual([0, 12000, 24000, 36000]);
  await dialog.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(dialog).toHaveCount(0);
});

test('a dropped response is retained across reload and permits a distinct request', async ({ page, server, request }) => {
  await page.addInitScript(disableWebGL);
  let submitted = 0;
  await page.route('**/api/agents', async (route) => {
    submitted++;
    const response = await route.fetch();
    expect(response.status()).toBe(201);
    if (submitted === 1) await route.abort('connectionfailed');
    else await route.fulfill({ response });
  });
  async function create(name: string): Promise<void> {
    await page.getByRole('button', { name: 'Team', exact: true }).click();
    await page.locator('#team-menu').getByRole('button', { name: 'New agent' }).click();
    await page.getByLabel('Name', { exact: true }).fill(name);
    await page.getByLabel('Role', { exact: true }).fill('Reviewer');
    await page.getByRole('dialog').getByRole('button', { name: 'Create agent', exact: true }).click();
  }
  await page.goto(server);
  await create('Cora');
  await expect(page.locator('#form-error')).toContainText('before confirmation');
  expect((await (await request.get(`${server}/api/state`)).json()).agents.map((agent: { name: string }) => agent.name)).toContain('Cora');
  await page.reload();
  await create('Cora');
  await expect(page.locator('#form-error')).toContainText('This exact action');
  expect(submitted).toBe(1);
  await page.getByRole('button', { name: 'Close dialog' }).click();
  await create('Sage');
  await expect(page.getByRole('dialog')).not.toBeVisible();
  expect(submitted).toBe(2);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Action outcomes' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('POST /api/agents\n{"name":"Cora","role":"Reviewer"}');
  await dialog.getByText('Current server state', { exact: true }).click();
  await expect(dialog.locator('details')).toContainText('Cora');
  await expect(dialog.locator('[data-resolve]')).toHaveCount(1);
  await dialog.getByRole('button', { name: 'Record inspected outcome' }).click();
  await page.getByLabel('Confirmed result').selectOption('completed');
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Save outcome' }).click();
  await page.reload();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Action outcomes' }).click();
  await expect(page.getByRole('dialog')).toContainText('completed');
  await expect(page.locator('[data-resolve]')).toHaveCount(0);
  expect(submitted).toBe(2);
  const records = await page.evaluate(() => JSON.parse(localStorage.getItem('metacognitron.unknown-actions')!));
  expect(records).toMatchObject([{ path: '/api/agents', body: '{"name":"Cora","role":"Reviewer"}', status: 'completed' }]);
});

test('an open disclosure stays open through a real state event', async ({ page, server, request }) => {
  await page.goto(server);
  await expect(page.locator('#connection-text')).toHaveText('Live');
  await page.locator('.technical > summary').click();
  await page.getByText('Task', { exact: true }).click();
  const fold = page.locator('.technical details').filter({ has: page.locator('summary', { hasText: /^Task$/ }) });
  await expect(fold).toHaveAttribute('open', '');
  await request.post(`${server}/api/agents`, { data: { name: 'Sage', role: 'Researcher' } });
  await expect(page.locator('#agent-count')).toHaveText('2');
  await expect(fold).toHaveAttribute('open', '');
  await expect(fold).toContainText('Inspect saved evidence');
});

test('reduced motion stops rotation and preserves the explicit rotation control', async ({ page, server }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto(server);
  const rotation = page.getByRole('button', { name: 'Automatic rotation' });
  await expect(rotation).toBeEnabled();
  await expect(rotation).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#scene')).not.toHaveAttribute('data-unavailable', 'true');
  await rotation.click();
  await expect(rotation).toHaveAttribute('aria-pressed', 'true');
  await expect(rotation).toBeFocused();
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(rotation).toHaveAttribute('aria-pressed', 'true');
  await rotation.click();
  await expect(rotation).toHaveAttribute('aria-pressed', 'false');
});

for (const saved of ['["create-agent"]', '{"interrupted":']) {
  test(`incomplete saved records remain visible until inspection: ${saved}`, async ({ page, server }) => {
    await page.addInitScript(disableWebGL);
    await page.goto(server);
    await page.evaluate((raw) => localStorage.setItem('metacognitron.unknown-actions', raw), saved);
    await page.reload();
    await page.getByRole('button', { name: 'Settings', exact: true }).click();
    await page.getByRole('button', { name: 'Action outcomes' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText(saved);
    await page.getByLabel('Confirmed outcomes').fill('The current agent roster confirms that Atlas was created.');
    await page.getByRole('checkbox').check();
    await page.getByRole('button', { name: 'Save inspected outcomes' }).click();
    await page.reload();
    await page.getByRole('button', { name: 'Settings', exact: true }).click();
    await page.getByRole('button', { name: 'Action outcomes' }).click();
    await dialog.getByText(/^Inspected saved records/).click();
    await expect(dialog).toContainText(saved);
    await expect(dialog).toContainText('Atlas was created');
    await page.getByRole('button', { name: 'Close dialog' }).click();
    await page.getByRole('button', { name: 'Team', exact: true }).click();
    await page.locator('#team-menu').getByRole('button', { name: 'New agent' }).click();
    await page.getByLabel('Name', { exact: true }).fill('Sage');
    await page.getByLabel('Role', { exact: true }).fill('Researcher');
    await dialog.getByRole('button', { name: 'Create agent', exact: true }).click();
    await expect(dialog).not.toBeVisible();
    await expect(page.locator('#agent-count')).toHaveText('2');
  });
}

test('the task form sends the chosen model, hosted search, and lower run limits', async ({ page, server }) => {
  await page.route('**/api/events', route => route.abort());
  await page.route('**/api/state', async route => {
    const response = await route.fetch();
    const state = await response.json();
    await route.fulfill({
      response,
      json: {
        ...state,
        provider_ready: true,
        task_options: {
          default_model: 'google/gemini-4-hydrogen',
          models: [
            { id: 'google/gemini-4-hydrogen', route: 'google', web_search: false },
            { id: 'openai/gpt-6.2-sol', route: 'openai', web_search: true },
            { id: 'anthropic/claude-opus-5.5', route: 'openrouter', web_search: false },
          ],
          max_calls: 80,
          max_cost_usd: '2.00',
        },
      },
    });
  });
  await page.route('**/api/agents/*/task', route => route.fulfill({ json: {} }));
  await page.goto(server);
  const assign = page.getByRole('button', { name: 'Assign task', exact: true });
  await assign.click();
  const form = page.getByRole('dialog', { name: 'Assign task · Atlas' });
  const task = form.getByLabel('Task', { exact: true });
  await expect(task).toBeFocused();
  const scene = page.locator('.scene-panel');
  await expect.poll(async () => {
    const area = await scene.boundingBox();
    const panel = await form.boundingBox();
    return !!area && !!panel && area.x + area.width <= panel.x + 1;
  }).toBe(true);
  await page.keyboard.press('Escape');
  await expect(form).toBeHidden();
  await expect(assign).toBeFocused();
  await assign.click();
  const search = form.getByLabel('Hosted web search');
  const model = form.getByLabel('Model', { exact: true });
  await task.fill('Find and cite a source.');
  await expect(search).toBeDisabled();
  await expect(model).toHaveAccessibleDescription('Via Google');
  await model.selectOption('openai/gpt-6.2-sol');
  await expect(model).toHaveAccessibleDescription('Via OpenAI');
  await search.check();
  await model.selectOption('anthropic/claude-opus-5.5');
  await expect(model).toHaveAccessibleDescription('Via OpenRouter');
  await expect(search).not.toBeChecked();
  await expect(search).toBeDisabled();
  await model.selectOption('openai/gpt-6.2-sol');
  await search.check();
  await expect(task).toHaveValue('Find and cite a source.');
  await page.setViewportSize({ width: 390, height: 740 });
  await form.getByText('Run limits', { exact: true }).click();
  await form.getByLabel('Model calls').fill('6');
  await form.getByLabel('Budget in USD').fill('0.75');
  const request = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/task'));
  await form.getByRole('button', { name: 'Start task', exact: true }).click();
  expect((await request).postDataJSON()).toEqual({
    text: 'Find and cite a source.', model: 'openai/gpt-6.2-sol',
    web_search: true, max_calls: 6, max_cost_usd: '0.75',
  });
  await expect(form).toBeHidden();
});

test.describe('offline mission', () => {
  test.use({ reader: true });

  test('a task link uses an existing agent and treats the URL as plain text', async ({ page, server, request }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const text = 'Check C++ & π #1\n</textarea><button>Injected</button> 100%';
    const params = new URLSearchParams({ task: text, web_search: 'true', start: 'true' });
    await page.goto(`${server}/?${params}`);
    const form = page.getByRole('dialog', { name: 'Assign task · Vega' });
    const field = form.getByLabel('Task', { exact: true });
    await expect(field).toHaveValue(text);
    await expect(form.getByRole('button', { name: 'Injected' })).toHaveCount(0);
    await field.fill('Check the collision rule');
    await page.keyboard.press('Escape');
    const project = page.getByLabel('Project task');
    await expect(project).toHaveValue('Check the collision rule');
    await page.getByRole('button', { name: 'Review task' }).click();
    await expect(field).toHaveValue('Check the collision rule');
    const sent = page.waitForRequest(req => req.method() === 'POST' && req.url().endsWith('/task'));
    await form.getByRole('button', { name: 'Start task' }).click();
    expect((await sent).postDataJSON()).toMatchObject({ text: 'Check the collision rule', web_search: false });
    await expect(page.locator('#progress')).toHaveText('Checked the rule.');
    expect((await (await request.get(`${server}/api/state`)).json()).agents).toHaveLength(1);
    await page.getByRole('button', { name: 'Assign task', exact: true }).click();
    await expect(field).toHaveValue('');
  });

  test('a live run links a context change to a real file and the following request', async ({ page, server, request }) => {
    await page.emulateMedia({ reducedMotion:'reduce' });
    await page.goto(server);
    await expect(page.locator('#connection-text')).toHaveText('Live');
    const { agents } = await (await request.get(`${server}/api/state`)).json();
    const started = await request.post(`${server}/api/agents/${agents[0].id}/task`, {
      data: { text:'Check the collision rule' },
    });
    expect(started.ok()).toBeTruthy();
    await expect(page.locator('#progress')).toHaveText('Checked the rule.');
    await expect(page.locator('#journal')).toContainText('rules.txt');
    await page.locator('.context-change').click();
    const detail = page.getByRole('dialog');
    await expect(detail).toContainText('Touching a wall ends the game.');
    await expect(detail.getByRole('button',{name:/Included in request/})).toBeVisible();
    await detail.getByRole('button',{name:/Source/}).click();
    await expect(detail).toContainText('1: Touching a wall ends the game.');
    await page.keyboard.press('Escape');
    await page.reload();
    await page.locator('.context-change').click();
    await detail.getByRole('button',{name:/Included in request/}).click();
    await expect(detail).toContainText('Touching a wall ends the game.');
  });
});
