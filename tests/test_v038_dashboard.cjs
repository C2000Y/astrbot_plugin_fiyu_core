// Real Chromium, synthetic local bridge only. No real AstrBot or paid requests.
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),http=require("node:http");
const {execFileSync}=require("node:child_process");
const {chromium}=require("playwright");
const root=path.resolve(__dirname,".."),dir=path.join(root,"views/dashboard");
const raw=JSON.parse(execFileSync(process.env.FIYU_TEST_PYTHON||"python",["-c",
  "import json; from astrbot_plugin_fiyu_core.core.config import SCHEMA,defaults; from astrbot_plugin_fiyu_core.core.presets import REUSABLE, OVERRIDE_FIELDS; from astrbot_plugin_fiyu_core.core.session_config import PRESETS; print(json.dumps(dict(schema=SCHEMA,config=defaults(),modules={k:sorted(v) for k,v in REUSABLE.items()},session_modules={k:sorted(v) for k,v in OVERRIDE_FIELDS.items()},templates=[dict(id=k,name=k,kind='template',values=v) for k,v in PRESETS.items()])))"],
  {cwd:path.dirname(root),encoding:"utf8"}));
const server=http.createServer((req,res)=>{
  const name={"/":"index.html","/index.html":"index.html","/app.js":"app.js","/style.css":"style.css"}[req.url.split("?")[0]];
  if(!name){res.writeHead(404);res.end();return;}
  res.setHeader("Content-Type",name.endsWith(".js")?"application/javascript":name.endsWith(".css")?"text/css":"text/html;charset=utf-8");
  res.end(fs.readFileSync(path.join(dir,name)));
});
async function main(){
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  const browser=await chromium.launch({headless:true,executablePath:process.env.FIYU_CHROMIUM||"/usr/bin/chromium",args:["--no-sandbox","--disable-dev-shm-usage"]});
  try{
    const page=await browser.newPage({viewport:{width:1360,height:900}});
    page.setDefaultTimeout(10000);
    const errors=[];page.on("pageerror",e=>errors.push(e.message));
    await page.addInitScript(raw=>{
      const clone=x=>JSON.parse(JSON.stringify(x));
      const config=raw.config;config.access.mode="active";config.access.allowed_groups=["g1"];
      const state={config,schema:raw.schema,revision:"config1",options:{},backups:[],
        presets:{},version:"0.3.8"};
      const presets={revision:"presets1",templates:raw.templates,items:[],modules:raw.modules,session_modules:raw.session_modules};
      const session={scope:"abc001",kind:"group",location:"g1",platform:"qq_official",platform_id:"bot",umo:"bot:GroupMessage:g1",persona:"大肥鱼",group_display_name:"测试群"};
      const sessions=[session,{...session,scope:"abc002",persona:"大肥鱼-独立"}];
      const user={name:"小蓝",uid:"u1",display_name:"小蓝",identity_id:"Gtest",platform:"qq_official",revision:1,active_personas:["大肥鱼-独立"],
        membership_count:2,group_count:2,private_count:0,blocked_count:0,memberships:sessions.map(s=>({...s,uid:"u1",name:"小蓝",ref:"U1"})),
        relationships:sessions.map(s=>({persona:s.persona,familiarity:"常聊",interactions:1,recent_interactions:1})),
        profiles:[{persona:"大肥鱼",revision:1,summary:"喜欢鲸鱼",card:{facts:["鲸鱼"]},history:[]},
          {persona:"大肥鱼-独立",revision:2,summary:"喜欢刀塔",card:{facts:["刀塔"]},history:[]}]};
      const row=(day,module,provider,input_other,input_cached,output)=>({day,module,provider,provider_label:provider+" · model",
        calls:1,failures:0,input_other,input_cached,output,estimated:0,elapsed_ms:200,budget_pool:module==="reply"?"chat":"auxiliary",
        cost_cny_estimate:provider==="p1"?0.002:null});
      const usage=[row("2026-12-02","reply","p1",70,20,10),row("2026-12-02","decision","p2",30,10,10),row("2026-12-01","reply","p1",20,0,10)];
      const img="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJa0AAAAASUVORK5CYII=";
      let stickers=[{id:"S1234567890123456",scope:"abc001",persona:"大肥鱼",label:"鲸鱼笑哭",tags:["哈哈","鲸鱼"],reason:"轻松接梗",score:91,
        locked:false,suitable:true,authorized:true,available:true,thumbnail:img,size:80,created:1796140000,scored:1796140000,version:"1"}];
      window.__fixture={calls:[],state,presets};window.confirm=()=>true;
      window.AstrBotPluginView={ready:async()=>{},apiGet:async(p,q)=>{
        if(p==="overview")return {today:"2026-12-02",mode:"active",version:"0.3.8",totals:{},usage:{tokens:150},balance:{state:"正常"},
          model_usage_today:usage.slice(0,2).map(r=>({...r,route_state:"当前路由"})),media_usage_today:[],actions:{},
          attention_usage:[{scope:"abc001",remaining_seconds:0,cooldown_remaining_seconds:12}]};
        if(p==="external_data")return {today:"2026-12-02",dota:{state:"已读取快照"},actions:{},dota_samples:[],
          dota_public:{count:4,valid_count:2,parsed_lane_matches:2,purchase_matches:2,candidate_count:10,fetched_count:4,pending_count:3,excluded_count:3,mode_excluded_count:3,
            patch_id:61,checked_at:"2026-12-02 12:00",lane_players:20,purchase_players:20,total_players:40,last_requests:11}};
        if(p==="config")return clone(state);
        if(p==="config/presets")return clone(presets);
        if(p==="sessions")return {items:clone(sessions)};
        if(p==="directory")return {sessions:clone(sessions),users:[]};
        if(p==="media/status")return {items:[],jobs:[],preprocessing:{}};
        if(p==="usage")return {items:clone(usage),today:"2026-12-02",media:[],private:[],note:"账本"};
        if(p==="logs")return {days:[],items:[]};
        if(p==="relay")return {items:[]};
        if(p==="users/identities")return {items:[clone(user)]};
        if(p==="stickers")return {items:clone(stickers),total:stickers.length,status:{count:stickers.length,limit:200,bytes:80,cap_bytes:134217728,locked:stickers.filter(s=>s.locked).length,collect_enabled:false,send_enabled:false,explicit_enabled:true,max_image_kb:4096,daily_evaluations:20,evaluated_today:1},sends:[]};
        if(p==="stickers/preview")return {image:img};
        if(p==="styles")return {items:[]};
        if(p==="research")return {items:[],settings:{},runs:[]};
        throw Error("unexpected GET "+p);
      },apiPost:async(p,v)=>{
        window.__fixture.calls.push({path:p,body:clone(v)});
        if(p==="config/presets/action"){
          if(v.action==="save"){
            const values={};
            for(const mod of v.modules)values[mod]=Object.fromEntries(presets.modules[mod].map(key=>[key,v.draft[mod][key]]));
            presets.items.push({id:"P001",name:v.name,note:v.note,kind:"global",values});
          }
          return clone(presets);
        }
        if(p==="config/save"){state.config=clone(v.config);state.revision="config2";return clone(state);}
        if(p==="stickers/action"){
          if(v.action==="lock")stickers[0].locked=true;
          if(v.action==="delete")stickers=stickers.filter(x=>x.id!==v.id);
          return {ok:true};
        }
        return {ok:true};
      }};
    },raw);
    await page.goto("http://127.0.0.1:"+server.address().port);
    const exact=t=>page.getByText(t,{exact:true});
    const btn=t=>page.getByRole("button",{name:t,exact:true});
    const nav=t=>page.locator('[data-module="'+t+'"]');
    const leaf=t=>page.locator('#sectionTabs [data-tab="'+t+'"]');
    const dlg=page.locator("#dialog");
    const closeWithoutSubmit = async () => {
      assert.equal(await dlg.locator("#dialogActions").isVisible(), false);
      await dlg.locator("#dialogClose").click();
      await dlg.waitFor({state:"hidden"});
    };
    const field=key=>page.locator('#page [data-field="'+key+'"]');
    const dfield=t=>dlg.locator(".form-line").filter({has:exact(t)});
    const mobile=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"horizontal overflow in "+await page.locator("#pageTitle").textContent());
    await exact("今日模型用量 · 2026-12-02").waitFor();
    assert.equal(await exact("合格排位").count(),0);
    assert.equal(await btn("查看外部数据").count(),0);
    await nav("learning").click();await leaf("external").click();
    await exact("高分排位 · 本地抽样").waitFor();
    assert.equal(await leaf("external").getAttribute("aria-pressed"),"true");
    await nav("config").click();
    const category = page.getByLabel("配置模块分类");
    await category.waitFor();
    assert.equal(await category.inputValue(), "conversation");
    assert.equal(await page.locator(".config-subnav button").count(), 8);
    await category.selectOption("");
    assert.equal(await page.locator(".config-subnav").isVisible(), false);
    assert.equal(await page.locator(".config-subnav button").count(),0);
    await page.locator(".category-picker select").selectOption("conversation");
    assert.ok(await page.locator(".config-subnav button").count()>0);
    await field("decision.attention_cooldown_seconds").locator("input").fill("33");
    await btn("处理流程").click();
    await exact("消息处理流程").waitFor();
    assert.ok((await page.locator(".flow-layout").textContent()).includes("结束冷却 33 秒"));
    await page.locator(".flow-node").filter({hasText:"关注窗口 / 冷却 / 动态采样"}).click();
    assert.equal(await dlg.locator('[data-field="decision.attention_cooldown_seconds"] input').inputValue(),"33");
    await closeWithoutSubmit();
    await btn("列表配置").click();
    await page.locator(".category-picker select").selectOption("conversation");
    assert.equal(await field("decision.attention_cooldown_seconds").locator("input").inputValue(),"33");
    await btn("场景预设与会话覆盖").click();
    await dlg.waitFor();
    await dfield("名称").locator("input").fill("实测预设");
    await btn("将当前配置另存为预设").click();
    await dlg.getByText("预设已独立保存；运行配置未改变。",{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>window.__fixture.state.config.decision.attention_cooldown_seconds),20);
    await page.locator("#dialogCancel").click();
    await field("decision.attention_cooldown_seconds").locator("input").fill("45");
    await btn("场景预设与会话覆盖").click();
    await dfield("选择预设").locator("select").selectOption("P001");
    assert.ok((await dlg.textContent()).includes("差异 1 项"));
    await page.locator("#dialogSubmit").click();
    assert.equal(await field("decision.attention_cooldown_seconds").locator("input").inputValue(),"33");
    await page.locator("#saveConfig").click();
    await page.waitForFunction(()=>window.__fixture.state.config.decision.attention_cooldown_seconds===33);
    await nav("operations").click();
    await exact("每日用量趋势").waitFor();
    assert.equal(await page.locator(".usage-day").count(),15);
    assert.equal(await page.locator(".usage-legend span").count(),2);
    await page.locator(".usage-day").last().click();
    assert.ok((await dlg.textContent()).includes("合计 150 Token"));
    await closeWithoutSubmit();
    await page.locator(".panel").filter({has:exact("每日用量趋势")}).locator("select").first().selectOption("module");
    await page.waitForFunction(()=>document.querySelector(".usage-legend")?.textContent.includes("读空气"));
    await nav("people").click();
    await btn("认知卡").click();
    assert.equal(await dfield("概述").locator("textarea").inputValue(),"喜欢刀塔");
    await dlg.getByRole("button",{name:"大肥鱼",exact:true}).click();
    assert.equal(await dfield("概述").locator("textarea").inputValue(),"喜欢鲸鱼");
    await dlg.getByRole("button",{name:/大肥鱼-独立/}).click();
    await page.locator("#dialogSubmit").click();
    await page.waitForFunction(()=>window.__fixture.calls.some(c=>c.path==="users/identity/profile"&&c.body.persona==="大肥鱼-独立"));
    await nav("stickers").click();
    await exact("鲸鱼笑哭").waitFor();
    await page.locator(".sticker-thumb").click();
    await dlg.locator("img.sticker-full").waitFor();
    await closeWithoutSubmit();
    await btn("锁定").click();
    await btn("解锁").waitFor();
    await page.setViewportSize({width:390,height:844});
    await mobile();
    await nav("operations").click();await exact("每日用量趋势").waitFor();await mobile();
    await nav("learning").click();await leaf("external").click();await exact("高分排位 · 本地抽样").waitFor();await mobile();
    await nav("config").click();await btn("处理流程").click();await exact("消息处理流程").waitFor();await mobile();
    await btn("列表配置").click();await page.locator(".category-picker select").selectOption("access");
    await btn("查看最近转达记录").click();await exact("最近转达记录（不展示私聊正文）").waitFor();await mobile();
    assert.deepEqual(errors,[]);
    console.log("v0.3.8 Chromium: overview, external data, static flow, drafts/presets, daily stacks, persona tabs, stickers, relay and mobile widths passed.");
  }finally{await browser.close();server.close();}
}
main().catch(e=>{console.error(e);server.close();process.exitCode=1;});
