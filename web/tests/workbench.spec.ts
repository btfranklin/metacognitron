import { test as base, expect } from '@playwright/test';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';

const projectRoot = fileURLToPath(new URL('../..', import.meta.url));
const python = execFileSync('pdm', ['info', '--python'], { cwd: projectRoot, encoding: 'utf8' }).trim();

const test = base.extend<{ server: string }>({
  server: async ({ request }, use) => {
    const child = spawn(python, ['-u', 'web/tests/server.py'], {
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

test('artifact pages use server cursors and preserve astral characters once', async ({ page, server }) => {
  const offsets: number[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/artifacts/')) offsets.push(Number(new URL(request.url()).searchParams.get('offset')));
  });
  await page.goto(server);
  await page.getByRole('button', { name: 'Load context' }).click();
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
  let submitted = 0;
  await page.route('**/api/agents', async (route) => {
    submitted++;
    const response = await route.fetch();
    expect(response.status()).toBe(201);
    if (submitted === 1) await route.abort('connectionfailed');
    else await route.fulfill({ response });
  });
  async function create(name: string): Promise<void> {
    await page.getByRole('button', { name: 'Create agent', exact: true }).click();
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
  await page.getByText('Task', { exact: true }).click();
  const fold = page.locator('details').filter({ has: page.locator('summary', { hasText: /^Task$/ }) });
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
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(rotation).toHaveAttribute('aria-pressed', 'true');
  await rotation.click();
  await expect(rotation).toHaveAttribute('aria-pressed', 'false');
});

for (const saved of ['["create-agent"]', '{"interrupted":']) {
  test(`incomplete saved records remain visible until inspection: ${saved}`, async ({ page, server }) => {
    await page.goto(server);
    await page.evaluate((raw) => localStorage.setItem('metacognitron.unknown-actions', raw), saved);
    await page.reload();
    await page.getByRole('button', { name: 'Action outcomes' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText(saved);
    await page.getByLabel('Confirmed outcomes').fill('The current agent roster confirms that Atlas was created.');
    await page.getByRole('checkbox').check();
    await page.getByRole('button', { name: 'Save inspected outcomes' }).click();
    await page.reload();
    await page.getByRole('button', { name: 'Action outcomes' }).click();
    await dialog.getByText(/^Inspected saved records/).click();
    await expect(dialog).toContainText(saved);
    await expect(dialog).toContainText('Atlas was created');
    await page.getByRole('button', { name: 'Close dialog' }).click();
    await page.getByRole('button', { name: 'Create agent', exact: true }).click();
    await page.getByLabel('Name', { exact: true }).fill('Sage');
    await page.getByLabel('Role', { exact: true }).fill('Researcher');
    await dialog.getByRole('button', { name: 'Create agent', exact: true }).click();
    await expect(dialog).not.toBeVisible();
    await expect(page.locator('#agent-count')).toHaveText('2');
  });
}
