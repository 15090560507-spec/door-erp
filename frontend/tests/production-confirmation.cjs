const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require("playwright");
const base = process.env.RENDER_TEST_URL || "http://127.0.0.1:3164";
const artifacts = process.env.PRODUCTION_BROWSER_ARTIFACTS || "F:/codex/production-confirmation-browser";
const skin = () => ({ material:"", thickness:"", surface:"直丝" });
const draft = () => ({
  trim:skin(), frame:skin(), skeleton_type:"", skeleton_thickness:"",
  front:{...skin(),composition:"大板"}, back:{...skin(),composition:"大板"},
  front_handle:{...skin(),style:"长拉手",projection:""}, back_handle:{...skin(),style:"背包拉手",projection:""},
  hinge_type:"可拆卸合页", hinge_surface:"直丝", lock_core_height:1050, reinforcement:"", notes:""
});
(async () => {
  fs.mkdirSync(artifacts, {recursive:true});
  const browser = await chromium.launch({headless:true,channel:"chrome"});
  const errors = [];
  let task = {id:"production-test", date:"2026-11-16",status:"待绘制", customer:"生产确认测试", project:"样门",
    door_type:"对开门",size:"1600 x 2400", history:[], ref_images:[], ref_text:"",
    params:{dhdw:"生产确认测试", gdmc:"样门", sl:"1 樘", product_name:"纯铜门", material:"0.8mm", ys:"铜色",
      mshd:80,sel_kx:"右开",sel_nk:"外开",zmks:"H型",fmks:"H型",zmls:"长拉手",fmls:"背包拉手",
      st_val:"连体锁",sel_hys:"标配合页",fingerprint_lock:"无",has_outer:true,has_inner:true,
      trim_style_outer:"工字形",trim_style_inner:"工字形",trim_front_in:150,trim_back_in:110,
      overlap_front_lr:20,overlap_front_top:20,overlap_back_lr:20,overlap_back_top:20,
      lock_core_height:1050,frame_assembly:"",installation_method:"",dw:1600,dh:2400,door_type:"对开门"}};
  let doc = {version:0,data:draft(),updated_at:null,updated_by:null};
  let conflict = false, saves=0, productionRequests=0;
  const setup = async uid => {
    const context = await browser.newContext({viewport:{width:1800,height:1100}});
    const user = {uid,name:uid==="A"?"销售小A":"普通录入",role:"录入员",permissions:[]};
    await context.addCookies([{name:"auth_token",value:"test",url:base}]);
    await context.addInitScript(user => {
      sessionStorage.setItem("door_token","test");sessionStorage.setItem("door_user",JSON.stringify(user));
      sessionStorage.setItem("door_module","图纸绘制");
    },user);
    await context.route("**/api/**",async route => {
      const req=route.request(), path=new URL(req.url()).pathname;
      const headers={"access-control-allow-origin":"*","access-control-allow-headers":"*","access-control-allow-methods":"*"};
      const respond=(body,status=200)=>route.fulfill({status,headers,contentType:"application/json",body:JSON.stringify(body)});
      if(req.method()==="OPTIONS")return route.fulfill({status:204,headers});
      if(path==="/api/auth/verify")return respond(user);
      if(path==="/api/tasks/overview")return respond({total:1,customers:[],door_types:[],status_counts:{}});
      if(path==="/api/tasks")return respond({tasks:[task],total:1});
      if(path==="/api/tasks/production-test"){
        if(req.method()==="PUT"){ task={...task,...req.postDataJSON()}; saves++; }
        return respond(task);
      }
      if(path.startsWith("/api/production-confirmations/")){
        productionRequests++;
        if(uid!=="A")return respond({detail:"仅账号A可访问生产确认单"},403);
        if(req.method()==="PUT"){
          if(conflict){conflict=false;return respond({detail:"生产确认单已在其他页面更新，请重新载入"},409);}
          const body=req.postDataJSON();assert.equal(body.version,doc.version);
          doc={...doc,version:doc.version+1,data:body.data,updated_at:new Date().toISOString(),updated_by:"A"};
        }
        return respond({task,document:doc});
      }
      if(path==="/api/render/tasks")return respond({tasks:[]});
      return respond({});
    });
    return context;
  };
  try{
    const context=await setup("A"), page=await context.newPage();
    page.on("pageerror",e=>errors.push(e.message));
    await page.goto(base+"/dashboard?taskId=production-test",{timeout:120000});
    const form=page.locator(".door-form");await form.waitFor();
    const field=(label,index=0)=>form.locator("label").filter({hasText:new RegExp("^\\s*\\*?"+label+"\\s*$")}).nth(index).locator("..").locator("input,select").first();
    assert.equal(await field("框套是否分体").inputValue(),"");
    const panel=page.locator('[data-preview-mode="floating"]');
    await panel.waitFor();
    for(const width of [1800,1200,1900]){
      await page.setViewportSize({width,height:1100});await page.waitForTimeout(250);
      const box=await panel.boundingBox();
      assert.ok(Math.abs(width-box.x-box.width-16)<2,JSON.stringify(box));
    }
    assert.equal(await panel.getAttribute("data-minimized"), "true");
    await page.screenshot({path:artifacts+"/compact.png"});
    await panel.getByRole("button",{name:"展开小窗"}).click();
    await page.waitForTimeout(120);
    await page.screenshot({path:artifacts+"/floating-default.png"});
    for(const corner of ["nw","ne","sw","se"]){
      const before=await panel.boundingBox();
      const handle=panel.locator('[data-preview-resize="'+corner+'"]');
      assert.equal(await handle.evaluate(el=>getComputedStyle(el).cursor),corner==="nw"||corner==="se"?"nwse-resize":"nesw-resize");
      const box=await handle.boundingBox(), x=box.x+box.width/2,y=box.y+box.height/2;
      await page.mouse.move(x,y);await page.mouse.down();
      await page.mouse.move(x+(corner.includes("w")?40:-40),y+(corner.includes("n")?30:-30),{steps:8});
      await page.mouse.up();await page.waitForTimeout(100);
      const after=await panel.boundingBox();
      assert.ok(Math.abs(after.width-(before.width-40))<3,corner+JSON.stringify({before,after}));
      assert.ok(after.x>=0 && after.x+after.width<=1900);
    }
    await panel.getByRole("button",{name:"收起小窗",exact:true}).click();
    await field("开启机构").fill("可拆卸合页"); await page.keyboard.press("Tab");
    assert.equal(await field("左右压框").inputValue(),"10");
    assert.equal(await field("左右压框",1).inputValue(),"20");
    await form.getByLabel("外开",{exact:true}).uncheck();
    await form.getByLabel("内开",{exact:true}).check();
    assert.equal(await field("左右压框").inputValue(),"20");
    assert.equal(await field("上压框").inputValue(),"20");
    assert.equal(await field("左右压框",1).inputValue(),"10");
    await field("颜色").fill("自定义铜色");await page.keyboard.press("Tab");
    page.once("dialog",dialog=>dialog.dismiss());
    await page.getByRole("button",{name:"生产确认单",exact:true}).click();
    assert.ok(page.url().includes("/dashboard"));assert.equal(saves,0);
    page.once("dialog",dialog=>dialog.accept());
    await page.getByRole("button",{name:"生产确认单",exact:true}).click();
    await page.getByRole("heading",{name:"生产确认单",exact:true}).waitFor();
    await page.getByLabel("正面拉手款式",{exact:true}).waitFor();
    assert.equal(saves,1);
    assert.equal(await page.getByLabel("正面拉手款式",{exact:true}).inputValue(),"长拉手");
    assert.equal(await page.getByLabel("正面门扇板材厚度(mm)",{exact:true}).inputValue(),"");
    await page.getByLabel("正面门扇板材构成",{exact:true}).fill("三板拼接");
    await page.getByLabel("门框外皮材质",{exact:true}).fill("304不锈钢");
    await page.getByLabel("门套外皮板材厚度(mm)",{exact:true}).fill("1.2");
    await page.getByLabel("加强板位置与要求",{exact:true}).fill("锁位、合页位加加强板");
    await page.getByLabel("锁芯离地高度(mm)",{exact:true}).fill("1150");
    await page.getByRole("button",{name:"保存确认单",exact:true}).first().click();
    await page.getByText("生产确认单已保存",{exact:true}).waitFor();
    assert.equal(doc.data.front.composition,"三板拼接");assert.equal(doc.data.lock_core_height,1150);
    await page.getByLabel("补充生产备注",{exact:true}).fill("第二次修改");
    page.once("dialog",d=>d.dismiss());
    await page.getByRole("button",{name:"返回图纸表单",exact:true}).click();
    assert.ok(page.url().includes("/production-confirmation"));
    conflict=true;
    await page.getByRole("button",{name:"保存确认单",exact:true}).first().click();
    await page.getByRole("alert").filter({hasText:"其他页面更新"}).waitFor();
    await page.screenshot({path:artifacts+"/conflict-debug.png",fullPage:true});
    assert.equal(await page.getByLabel("补充生产备注",{exact:true}).inputValue(),"第二次修改");
    await page.getByRole("button",{name:"保存确认单",exact:true}).first().click();
    await page.getByText("生产确认单已保存",{exact:true}).waitFor();
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:artifacts+"/production-desktop.png",fullPage:true});
    await page.getByRole("button",{name:"返回图纸表单",exact:true}).click();
    await form.waitFor();
    assert.equal(await field("颜色").inputValue(),"自定义铜色");
    assert.equal(await field("锁芯离地高度\\(mm\\)").inputValue(),"1050");
    await page.getByRole("button",{name:"生产确认单",exact:true}).click();
    await page.getByLabel("正面门扇板材构成",{exact:true}).waitFor();
    assert.equal(await page.getByLabel("正面门扇板材构成",{exact:true}).inputValue(),"三板拼接");
    await page.setViewportSize({width:390,height:900});await page.waitForTimeout(250);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
    await page.screenshot({path:artifacts+"/production-mobile.png",fullPage:true});
    await context.close();
    const b=await setup("B"), other=await b.newPage(), count=productionRequests;
    await other.goto(base+"/production-confirmation?taskId=production-test");
    await other.getByRole("alert").filter({hasText:"仅账号A"}).waitFor();
    assert.equal(productionRequests,count);
    await other.goto(base+"/dashboard?taskId=production-test");
    await other.locator(".door-form").waitFor();
    assert.equal(await other.getByRole("button",{name:"生产确认单",exact:true}).count(),0);
    const color = other.locator(".door-form label").filter({hasText:"颜色"}).first().locator("..").locator("input").first();
    await color.fill("");
    await other.keyboard.press("Control+s");
    await other.getByRole("button",{name:"去填写",exact:true}).click();
    await other.waitForFunction(() => document.activeElement?.parentElement?.textContent?.includes("颜色"));
    await color.fill("草稿铜色");
    await other.getByText("本机草稿已保存",{exact:true}).waitFor();
    await other.close();
    const recover = await b.newPage();
    recover.once("dialog", async dialog => { assert.match(dialog.message(), /本机草稿/); await dialog.accept(); });
    await recover.goto(base+"/dashboard?taskId=production-test");
    await recover.locator('input[value="草稿铜色"]').waitFor();
    await recover.keyboard.press("Control+s");
    await recover.getByText(/上次保存/).waitFor();
    assert.equal(task.params.ys,"草稿铜色");
    await b.close();
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({passed:true,defaultAssemblyBlank:true,oppositeTrim20:true,fourCornerResize:true,rightAnchored:true,saveReturnAndReload:true,conflictRetainsInput:true,onlyA:true,errors}));
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
