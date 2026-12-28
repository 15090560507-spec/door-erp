const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const base = process.env.RENDER_TEST_URL || 'http://127.0.0.1:3198';
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64');
const image = name => ({name, mimeType:'image/png', buffer:png});

async function check(browser, mobile) {
  const context = await browser.newContext({
    viewport: mobile ? {width:390,height:844} : {width:1600,height:940},
    isMobile:mobile, hasTouch:mobile,
  });
  const user = {uid:'tester', role:'录入员', name:'测试账号', permissions:[]};
  await context.addCookies([{name:'auth_token', value:'mock-only', url:base}]);
  await context.addInitScript(u => {
    sessionStorage.setItem('door_token','mock-only');
    sessionStorage.setItem('door_user',JSON.stringify(u));
  },user);
  const saved = [], errors = [];
  let failOnce = true;
  await context.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    const headers = {'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'*'};
    const json = (body,status=200) => route.fulfill({headers,status,contentType:'application/json',body:JSON.stringify(body)});
    if (req.method()==='OPTIONS') return route.fulfill({headers,status:204});
    if (path.endsWith('/auth/verify')) return json(user);
    if (path.endsWith('/render/assets/saved-0') && req.method()==='PUT') {
      Object.assign(saved[0],req.postDataJSON());
      return json({asset:saved[0]});
    }
    if (path.endsWith('/render/assets') && req.method()==='POST') {
      const part = key => req.postDataBuffer().toString().split('name="'+key+'"\r\n\r\n')[1].split('\r\n')[0];
      if (failOnce && part('name')==='第二张') {
        failOnce=false;
        return json({detail:'测试上传失败'},400);
      }
      const asset = {id:'saved-'+saved.length, name:part('name'), category:part('category'),
        url:'data:image/png;base64,'+png.toString('base64')};
      saved.push(asset);
      return json({asset});
    }
    if (req.method()!=='GET') errors.push(req.method()+' '+path);
    return json({assets:[], tasks:[], history:[], configs:[], answers:[], total:0});
  });
  const page = await context.newPage();
  const shot = async label => {
    if (process.env.RENDER_TEST_ARTIFACTS) await page.screenshot({
      path:path.join(process.env.RENDER_TEST_ARTIFACTS,label+(mobile?'-phone':'-desktop')+'.png')
    });
  };
  page.on('pageerror',error=>errors.push(error.message));
  page.setDefaultTimeout(10000);
  await page.goto(base+'/render',{timeout:60000});
  const button = name => page.getByRole('button',{name,exact:true});
  const field = name => page.getByLabel(name,{exact:true});
  const fileInput = field('上传图片');
  const dialog = page.getByRole('dialog',{name:'保存到素材库'});
  const plus = button('添加素材');
  async function drop(target, names) {
    const dataTransfer = await page.evaluateHandle(({names,src})=>{
      const transfer = new DataTransfer();
      const bytes = Uint8Array.from(atob(src),c=>c.charCodeAt(0));
      for (const name of names) transfer.items.add(new File([bytes],name,{type:name.endsWith('.png')?'image/png':'text/plain'}));
      return transfer;
    },{names,src:png.toString('base64')});
    await target.dispatchEvent('dragover',{dataTransfer});
    await target.dispatchEvent('drop',{dataTransfer});
    await dataTransfer.dispose();
  }

  await button('素材库').click();
  await button('纹理').click();
  if (mobile) {
    await field('上传素材文件').setInputFiles(image('金属.png'));
    assert.equal(await field('素材分类').inputValue(),'纹理');
    await button('取消').click();
    await button('收起素材库').click();
  } else {
    await drop(plus,['无效.txt']);
    await page.locator('.rc-library [role=alert]').waitFor();
    await drop(plus,['第一张.png','第二张.png','多选.png']);
    await shot('upload-review');
    await button('移除待上传图片 3').click();
    assert.equal(await field('素材分类 1').inputValue(),'纹理');
    await field('素材名称 1').fill('拉丝金属');
    await button('保存 2 张').click();
    await dialog.locator('.rc-error').waitFor();
    assert.equal(await field('素材名称').inputValue(),'第二张');
    await button('保存').click();
    await dialog.waitFor({state:'hidden'});
    assert.deepEqual(saved.map(a=>[a.name,a.category]),[['拉丝金属','纹理'],['第二张','纹理']]);
    assert.equal(await page.locator('.rc-pictures figure').count(),0);
    await button('编辑素材：拉丝金属').click();
    await field('素材名称').fill('拉丝铜');
    await button('保存').click();
    await button('编辑素材：拉丝铜').waitFor();
    await button('全部').click();
  }
  const line = image('主线稿.png');
  line.buffer = process.env.RENDER_TEST_LINE ? fs.readFileSync(process.env.RENDER_TEST_LINE) : Buffer.from(await page.evaluate(()=>{
    const canvas=document.createElement('canvas');
    canvas.width=420; canvas.height=720;
    canvas.getContext('2d').strokeRect(20,20,380,680);
    return canvas.toDataURL().split(',')[1];
  }),'base64');
  await fileInput.setInputFiles(line);
  await page.getByAltText(line.name).evaluate(img=>img.decode());
  await shot('remove-line');
  await fileInput.setInputFiles(image('盘龙.png'));
  assert.equal(await field('盘龙.png参考用途').inputValue(),'disc');
  await field('渲染要求').fill('保留中缝');
  if (!mobile) {
    await button('盘龙.png框选位置').click();
    const art = page.getByAltText('定位线稿');
    await art.evaluate(img=>img.decode());
    const box = await art.boundingBox();
    await page.mouse.move(box.x+10,box.y+10);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await page.mouse.up();
    await button('应用范围').click();
  }
  if (mobile) await button('移除线稿').tap();
  else await button('移除线稿').click();
  assert.equal(await field('渲染要求').inputValue(),'保留中缝');
  assert.equal(await page.locator('.rc-pictures figure').count(),1);
  assert.equal(await page.locator('.rc-pictures figure>span').innerText(),'图1');
  await fileInput.setInputFiles(line);
  assert.equal(await button('盘龙.png框选位置').getAttribute('aria-pressed'),'false');
  if (!mobile) {
    await button('圆盘造型').click();
    await page.getByAltText('盘龙.png').dragTo(plus);
    assert.equal(await field('素材分类').inputValue(),'圆盘造型');
    await button('保存').click();
    await dialog.waitFor({state:'hidden'});
    assert.equal(saved.at(-1).name,'盘龙');
    assert.equal(await page.locator('.rc-pictures figure').count(),2);
    await drop(page.locator('.rc-turns'),['门框.png']);
    assert.equal(await field('门框.png参考用途').inputValue(),'frame');
    assert.equal(saved.length,3);
  } else {
    await button('移除盘龙.png').tap();
    await button('移除线稿').tap();
    await page.locator('.rc-sources').waitFor();
    assert.equal(await field('渲染要求').inputValue(),'保留中缝');
  }
  assert.deepEqual(errors,[]);
  await context.close();
  console.log(mobile?'Mobile':'Desktop','render files passed');
}

(async()=>{
  const browser = await chromium.launch({headless:true,channel:'chrome'});
  try { for (const mobile of [false,true]) await check(browser,mobile); }
  finally { await browser.close(); }
})().catch(error=>{ console.error(error); process.exitCode=1; });
