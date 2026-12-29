import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';

const require = createRequire(new URL('../frontend/package.json', import.meta.url));
const { chromium } = require('playwright');
const baseURL = process.env.MODEL_UI_URL || 'http://127.0.0.1:3123';
const user = { uid: 'A', name: '模型测试', role: '管理员', permissions: [], default_module: '模型配置' };
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH });
try {
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 920 } });
    await context.addCookies([{ name: 'auth_token', value: 'ui-test-only', url: baseURL }]);
    await context.addInitScript(user => {
      sessionStorage.setItem('door_token', 'ui-test-only');
      sessionStorage.setItem('door_user', JSON.stringify(user));
    }, user);
    const config = { baseUrl: 'https://api.deepseek.com', hasApiKey: true, model: 'deepseek-v4-pro' };
    const configs = ['甲', '乙'].map((name, i) => ({
      name, id: String(i + 1), enabled: true, model: 'image-' + i, hasApiKey: true,
      baseUrl: 'https://example.invalid', apiType: 'openai_images_edits', updatedAt: String(i),
    }));
    const patches = [];
    let probes = 0;
    const checked = [];
    await context.route('**/api/**', async route => {
      const request = route.request();
      const url = new URL(request.url()).pathname;
      let json = {};
      if (url.endsWith('/auth/verify')) json = user;
      if (url.endsWith('/render/model-configs')) json = { configs };
      if (url.endsWith('/ai-config/test/weixin')) {
        const scenario = Number(new URL(request.url()).searchParams.get('scenario'));
        if (scenario) {
          checked.push(scenario);
          json = { label: '模拟' + scenario, passed: scenario !== 5, message: '' };
        } else {
          probes++;
          json = { message: '模拟对话：通过' };
        }
      }
      if (url.endsWith('/ai-config')) {
        if (request.method() === 'POST') {
          const patch = request.postDataJSON();
          patches.push(patch);
          Object.assign(config, patch, { updatedAt: String(patches.length) });
          if (patch.weixinUseChatKey) config.hasWeixinKey = true;
          delete config.weixinKey;
        }
        json = { config };
      }
      await route.fulfill({ json, headers: { 'Access-Control-Allow-Origin': '*' } });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(6500);
    page.on('dialog', d => d.accept());
    await page.goto(baseURL + '/models');
    const panel = page.locator('section').filter({ has: page.getByRole('heading', { name: '微信助手' }) });
    const dialog = page.getByRole('dialog');
    const edit = panel.getByRole('button', { name: '编辑' });
    const save = dialog.getByRole('button', { name: '保存配置' });
    await panel.getByText('deepseek-v4-pro', { exact: true }).waitFor();
    await edit.click();
    await dialog.getByLabel('对话服务').selectOption('custom');
    await dialog.getByLabel('模型名').fill('demo-text');
    await dialog.getByRole('checkbox').check();
    await dialog.getByLabel('思考模式').selectOption('enabled');
    await page.screenshot({ path: path.join(tmpdir(), 'erp-model-dialog-' + width + '.png') });
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
    await save.click();
    await panel.getByText('demo-text', { exact: true }).waitFor();
    assert.equal(patches[0].weixinUseChatKey, true);
    assert.equal(patches[0].weixinThinking, 'enabled');
    await panel.getByRole('button', { name: '测试' }).click();
    await panel.getByText('模拟对话：通过').waitFor();
    assert.equal(probes, 1);
    await panel.getByRole('button', { name: '场景自测' }).click();
    await panel.getByText('首轮决策通过 8 / 9，未通过或需查询：模拟5').waitFor();
    assert.deepEqual(checked, [1,2,3,4,5,6,7,8,9]);
    await panel.getByLabel('微信效果图').selectOption('1');
    await edit.click();
    await dialog.getByLabel('对话服务').selectOption('inherit');
    await save.click();
    await panel.getByText('deepseek-v4-pro', { exact: true }).waitFor();
    assert.deepEqual(patches[1], { weixinRenderId: '1' });
    assert.equal(patches[2].weixinMode, 'inherit');
    assert.equal(config.model, 'deepseek-v4-pro');
    await page.reload();
    await panel.getByText(/跟随 ERP 对话/).waitFor();
    assert.equal(await panel.getByLabel('微信效果图').inputValue(), '1');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: path.join(tmpdir(), 'erp-model-page-' + width + '.png') });
    await context.close();
    console.log('Model routing, probe and persistence passed at ' + width);
  }
} finally {
  await browser.close();
}
