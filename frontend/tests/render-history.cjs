const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('playwright');

const base = process.env.RENDER_TEST_URL || 'http://127.0.0.1:3198';
const image = process.env.RENDER_TEST_LINE ? fs.readFileSync(process.env.RENDER_TEST_LINE) :
  Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
const user = {uid:'C',role:'录入员',name:'测试账号',permissions:[]};
const date = '2026-05-20T01:00:00Z';

async function check(browser, mobile) {
  const context = await browser.newContext({viewport:mobile?{width:375,height:812}:{width:1520,height:900},
    isMobile:mobile,hasTouch:mobile});
  await context.addCookies([{name:'auth_token', value:'mock-only', url:base}]);
  await context.addInitScript(u=>{
    sessionStorage.setItem('door_token','mock-only');
    sessionStorage.setItem('door_user',JSON.stringify(u));
  },user);
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const errors = [], batches = [], files = [];
  const history = ['双开铜门','侧门','样板一','样板二','旧记录','慢请求'].map((title,i)=>({
    title,id:'id'+i,status:[2,3].includes(i)?'failed':'completed',updatedAt:date,count:1,
    src:[2,3].includes(i)?'':'/api/render/files/results/'+String(i).padStart(32,'0')+'.png',
  }));
  for(let i=1;i<=70;i++) history.push({id:'more'+i,title:'历史图纸'+i,status:'',updatedAt:date,count:1,src:''});
  let releaseDelete, releaseOpen, fail=true;
  const delayed = new Promise(resolve=>{releaseDelete=resolve;});
  const slowOpen = new Promise(resolve=>{releaseOpen=resolve;});
  page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/api/**',async route=>{
    const req=route.request(), url=new URL(req.url()).pathname;
    const headers={'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'*'};
    const json=(body,status=200)=>route.fulfill({headers,status,contentType:'application/json',body:JSON.stringify(body)});
    if (req.method()==='OPTIONS') return route.fulfill({headers,status:204});
    if (url.endsWith('/auth/verify')) return json(user);
    if (url.endsWith('/conversations')) return json({history});
    if (url.includes('/render/files/')) {
      files.push(url);
      return route.fulfill({headers,contentType:'image/png',body:image});
    }
    if (url.endsWith('/conversations/batch')) {
      const data=req.postDataJSON();
      batches.push(data);
      if (data.action==='delete') await delayed;
      return json({ok:true});
    }
    if (url.includes('/conversations/')) {
      if (req.method()==='DELETE' && fail) {fail=false;return json({detail:'mock error'},500);}
      if (req.method()!=='GET') return json({ok:true});
      const row=history.find(item=>url.endsWith('/'+item.id));
      if (row.id==='id5') await slowOpen;
      return json({answers:[],tasks:[{id:row.id,createdAt:date,finishedAt:date,status:'completed',prompt:row.title,
        files:[{role:'line_art',originalName:'front.png',url:'/api/render/files/line.png'}],
        images:[{id:'result',src:row.src},{id:'second',src:row.src+'?second'}],modelConfigSnapshot:{name:'效果渲染'},size:'1k'}]});
    }
    if (req.method()!=='GET') errors.push(url);
    return json({configs:[],assets:[],tasks:[]});
  });
  const btn=name=>page.getByRole('button',{name,exact:true});
  const historyPanel=page.locator('.rc-history');
  const open=title=>historyPanel.locator('.rc-recent').filter({hasText:title}).click();
  const shot=async id=>{
    if(process.env.RENDER_TEST_ARTIFACTS) await page.screenshot({
      path:path.join(process.env.RENDER_TEST_ARTIFACTS,id+(mobile?'-mobile':'-desktop')+'.png')});
  };
  await page.goto(base+'/render',{timeout:45000});
  if (mobile) await btn('历史对话').click();
  else {
    await btn('收起历史').click();
    await page.reload();
    await btn('新建对话').waitFor();
    assert.equal(await historyPanel.isVisible(),false);
    await btn('历史对话').click();
  }
  await historyPanel.getByText('双开铜门').waitFor();
  assert.ok(!files.some(url=>url.includes('/results/')));
  assert.ok(await historyPanel.locator('.rc-thread').count()<history.length);
  await historyPanel.locator('.rc-thread-list').evaluate(el=>el.scrollTop=el.scrollHeight);
  await historyPanel.getByText('历史图纸70').waitFor();
  await btn('多选对话').click();
  await page.getByLabel('搜索对话').fill('历史图纸');
  await page.getByLabel('全选').check();
  await historyPanel.getByText('已选 70 条').waitFor();
  await page.getByLabel('搜索对话').fill('');
  await btn('退出多选').click();
  await open('双开铜门');
  await btn('展开本轮图片').waitFor();
  assert.equal(await page.locator('.rc-compose .rc-pictures').count(),0);
  await shot('render-clean');
  await btn('选择第 1 轮版本 2').click();
  await btn('展开本轮图片').click();
  assert.equal(await page.locator('.rc-compose .rc-pictures figure').count(),2);
  await btn('从线稿重做').click();
  assert.equal(await page.locator('.rc-compose .rc-pictures figure').count(),1);
  await btn('使用效果图').click();
  await page.locator('.rc-compose .rc-pictures').getByText('版本 2').waitFor();
  await btn('收起本轮图片').click();
  if (mobile) await btn('历史对话').click();
  await btn('多选对话').click();
  await page.getByLabel('仅失败').check();
  await page.getByLabel('全选').check();
  await shot('render-bulk');
  await btn('批量置顶').click();
  await historyPanel.getByText('已置顶').waitFor();
  await btn('多选对话').click();
  await page.getByLabel('搜索对话').fill('样板');
  await page.getByLabel('全选').check();
  await btn('批量取消置顶').click();
  await btn('多选对话').click();
  await page.getByLabel('全选').check();
  await btn('批量删除').click();
  await page.getByRole('dialog',{name:'删除 2 条对话？'}).waitFor();
  await btn('确认删除').click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await btn('新建对话').click();
  const input=page.getByLabel('渲染要求');
  await input.fill('新的门板');
  releaseDelete();
  if (mobile) await btn('历史对话').click();
  await btn('多选对话').waitFor();
  await page.getByLabel('搜索对话').fill('');
  assert.deepEqual(batches.map(data=>data.action),['pin','unpin','delete']);
  for(const b of batches) assert.deepEqual(b.ids.sort(),['id2','id3']);
  assert.equal(await historyPanel.locator('.rc-recent').filter({hasText:'样板'}).count(),0);
  await historyPanel.getByText('旧记录').waitFor();
  assert.equal(await input.inputValue(),'新的门板');
  await btn('对话选项：旧记录').click();
  await btn('删除').click();
  await btn('确认删除').click();
  await btn('重试').click();
  await historyPanel.getByText('旧记录').waitFor({state:'hidden'});
  await open('慢请求');
  await btn('新建对话').click();
  releaseOpen();
  await input.fill('另一单');
  await page.waitForTimeout(150);
  assert.equal(await input.inputValue(),'另一单');
  assert.equal(await page.locator('.rc-turns article').count(),0);
  assert.deepEqual(errors,[]);
  await context.close();
  console.log(mobile?'Mobile':'Desktop','render history passed');
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:'chrome'});
  try {for(const mobile of [false,true]) await check(browser,mobile);}
  finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
