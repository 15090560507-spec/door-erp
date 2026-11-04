const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');
const base = process.env.RENDER_TEST_URL || 'http://127.0.0.1:3164';
(async () => {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1100 } });
  const user = { uid: 'A', name: '销售小A', role: '录入员', permissions: [] };
  const errors = [];
  try {
    await context.addCookies([{ name: 'auth_token', value: 'workshop-test', url: base }]);
    await context.addInitScript(user => {
      sessionStorage.setItem('door_token', 'workshop-test');
      sessionStorage.setItem('door_user', JSON.stringify(user));
      sessionStorage.setItem('door_module', '图纸绘制');
    }, user);
    await context.route('**/api/**', async route => {
      const p = new URL(route.request().url()).pathname;
      const headers = { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' };
      if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers });
      const body = p === '/api/auth/verify' ? user : p === '/api/tasks' ? { tasks: [], total: 0 }
        : p === '/api/tasks/overview' ? { total: 0, customers: [], door_types: [], status_counts: {} } : {};
      return route.fulfill({ headers, contentType: 'application/json', body: JSON.stringify(body) });
    });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`${base}/dashboard`, { timeout: 120000 });
    await page.getByRole('button', { name: /新建任务/ }).click();
    const form = page.locator('.door-form');
    await form.waitFor();
    const field = (label, index = 0) => form.locator('label').filter({ hasText: new RegExp(`^\\s*\\*?${label}\\s*$`) }).nth(index).locator('..').locator('input,select').first();
    await form.getByLabel('外开', { exact: true }).check();
    await field('开启机构').fill('可拆卸合页');
    assert.equal(await field('左右压框').inputValue(), '10');
    assert.equal(await field('上压框').inputValue(), '10');
    await field('左右压框').fill('20');
    await field('颜色').fill('自定义铜色');
    assert.equal(await field('左右压框').inputValue(), '20');
    await form.getByText(/外门套左右压框、上压框建议为10mm/).waitFor();
    await field('框套是否分体').selectOption('框套分体');
    await field('安装方式').selectOption('膨胀螺丝安装');
    await field('玻璃规格').fill('6mm钢化');
    const notes = form.getByLabel('自动生产批注');
    assert.match(await notes.textContent(), /框套分体.*膨胀螺丝安装.*玻璃规格=6mm钢化/);
    const manual = form.locator('textarea[placeholder="补充图纸外的额外加工要求..."]');
    await manual.fill('手写内容保留');
    await field('安装方式').selectOption('');
    assert.doesNotMatch(await notes.textContent(), /膨胀螺丝安装/);
    assert.equal(await manual.inputValue(), '手写内容保留');
    await form.getByLabel('内开', { exact: true }).check();
    await form.getByLabel('内包套', { exact: true }).check();
    assert.equal(await field('左右压框', 1).inputValue(), '10');
    assert.equal(await field('上压框', 1).inputValue(), '10');
    await field('上压框', 1).fill('30');
    await field('玻璃规格').fill('');
    assert.equal(await field('上压框', 1).inputValue(), '30');
    assert.doesNotMatch(await notes.textContent(), /玻璃规格/);
    if (process.env.WORKSHOP_BROWSER_ARTIFACTS) {
      fs.mkdirSync(process.env.WORKSHOP_BROWSER_ARTIFACTS, { recursive: true });
      await page.keyboard.press('Tab');
      const collapse = page.getByRole('button', { name: '收起小窗', exact: true });
      if (await collapse.isVisible()) await collapse.click();
      await notes.scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${process.env.WORKSHOP_BROWSER_ARTIFACTS}/desktop.png` });
      await page.setViewportSize({ width: 390, height: 900 });
      await page.waitForTimeout(350);
      await notes.scrollIntoViewIfNeeded();
      assert.equal(await notes.evaluate(el => el.scrollWidth > el.clientWidth + 1), false);
      await page.screenshot({ path: `${process.env.WORKSHOP_BROWSER_ARTIFACTS}/mobile.png` });
    }
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ automaticNotes: true, manualPreserved: true, outerAndInnerRecommendations: true, warningsNonblocking: true, errors }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
