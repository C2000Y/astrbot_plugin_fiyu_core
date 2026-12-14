// Optional real-browser smoke on an authorized development machine.
// Requires Node Playwright and Chromium. Only a loopback test server is used.
const assert=require("node:assert/strict"),path=require("node:path"),os=require("node:os"),fs=require("node:fs");
const http=require("node:http"),{execFileSync}=require("node:child_process"),{chromium}=require("playwright");
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"fiyu-preview-"));
const plugin=path.resolve(__dirname,".."),file=path.join(tmp,"preview.html");
// Exercise the actual list view, including the keyboard path on a narrow viewport.
async function checkConfigSearch(page) {
  const category = page.getByLabel("配置模块分类");
  const search = page.getByLabel("全局配置搜索");
  const field = key => page.locator(`#page [data-field="${key}"]`);
  const keys = () => page.locator("#page .field .key").allTextContents();
  const focused = async key => {
    assert.equal(await category.inputValue(), "system");
    assert.equal(await search.inputValue(), "");
    assert.equal(await page.locator("#page .config-focus").getAttribute("data-field"), key);
    const rect = await field(key).boundingBox();
    const top = await page.locator(".config-controls").evaluate(el =>
      Math.max(0, el.getBoundingClientRect().bottom));
    assert.ok(rect.y >= top - 1 && rect.y + rect.height <= page.viewportSize().height, key);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  };

  assert.deepEqual(await page.evaluate(async () =>
    (await window.AstrBotPluginView.apiGet("config")).ui_preferences), {});
  assert.equal(await category.inputValue(), "conversation");
  const full = await keys();
  assert.ok(full.includes("decision.attention_cooldown_seconds"));
  assert.ok(full.every(k => /^(decision|reply|interrupt|sessions)\./.test(k)));
  await page.locator('[data-jump-subblock="decision_dynamic"]').click();
  await page.waitForFunction(() => {
    const y = document.querySelector("#config-subblock-decision_dynamic .config-subblock-head").getBoundingClientRect().top;
    return Math.abs(y - document.querySelector(".config-controls").getBoundingClientRect().bottom) <= 1;
  });
  assert.equal(await page.locator(".config-subnav [aria-current=true]").getAttribute("data-jump-subblock"),
    "decision_dynamic");
  await search.fill("ui27无匹配项xyz987654");
  assert.deepEqual(await keys(), []);
  assert.equal(await page.locator(".config-fields-mount .empty").innerText(), "没有匹配的配置字段");
  assert.equal(await page.getByRole("listbox").innerText(), "没有匹配项");
  await search.fill("");
  assert.deepEqual(await keys(), full);
  assert.equal(await category.inputValue(), "conversation");

  await search.fill("记忆提取模型 Provider ID");
  assert.equal(await field("models.memory_provider").count(), 0);
  await page.getByRole("option", {name:/记忆提取模型 Provider ID/}).click();
  await focused("models.memory_provider");
  await category.selectOption("conversation");
  await search.fill("media.tts.native_voice");
  await search.press("Enter");
  // The native-only voice field must not cause a backend switch or an unrelated image jump.
  assert.equal(await field("media.tts.native_voice").count(), 0);
  assert.equal(await field("media.tts.backend").getByRole("button", {name:"AstrBot"}).getAttribute("aria-pressed"), "true");
  await focused("media.tts.backend");

  await category.selectOption("conversation");
  await search.fill("语音合成");
  await search.press("Enter");
  const heading = page.locator("#page .config-focus .config-subheading h4");
  assert.equal(await heading.innerText(), "语音合成");
  const desktop = page.viewportSize();
  await page.setViewportSize({width:390, height:844});
  await category.selectOption("conversation");
  await search.fill("models.memory_provider");
  await search.press("ArrowDown");
  await search.press("Enter");
  await focused("models.memory_provider");
  assert.equal(await page.locator("#dirtyStatus").textContent(), "当前已保存");
  await page.setViewportSize(desktop);
}

async function main(){
  let browser, server;
  try {
    execFileSync(process.env.FIYU_TEST_PYTHON||"python",[path.join(__dirname,"build_webui_preview.py"),file]);
    const html=fs.readFileSync(file);
    server=http.createServer((_request,response)=>{
      response.setHeader("Content-Type","text/html; charset=utf-8");
      response.end(html);
    });
    await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
    browser=await chromium.launch({headless:true,...(process.env.FIYU_CHROMIUM?{executablePath:process.env.FIYU_CHROMIUM}:{})});
    const page=await browser.newPage({viewport:{width:1360,height:900}});
    page.setDefaultTimeout(7000);
    const errors=[];page.on("pageerror",e=>errors.push(e.message));
    await page.goto("http://127.0.0.1:"+server.address().port);
    await page.locator("#nav [data-module=config]").click();
    await page.getByLabel("配置模块分类").waitFor();
    await checkConfigSearch(page);
    await page.getByLabel("配置模块分类").selectOption("knowledge");
    await page.locator(".web-provider-dialog").waitFor({state:"detached"});
    await page.getByRole("button",{name:"配置 TinyFish",exact:true}).click();
    const supplier=page.locator(".web-provider-dialog[open]");
    await supplier.waitFor();
    assert.equal(await supplier.locator("h2").textContent(),"TinyFish · 1/6");
    await supplier.getByRole("button",{name:"下一个 ›"}).click();
    assert.equal(await supplier.locator("h2").textContent(),"Tavily · 2/6");
    await supplier.getByRole("button",{name:"下一个 ›"}).click();
    assert.equal(await supplier.locator("h2").textContent(),"Exa · 3/6");
    const searchType=supplier.locator(".form-line").filter({hasText:"Exa 搜索类型"}).locator("select");
    await searchType.selectOption("lite");
    await supplier.getByRole("button",{name:"保存当前供应商"}).click();
    await supplier.getByText("当前供应商已保存").waitFor();
    const saved=await page.evaluate(async()=>await window.AstrBotPluginView.apiGet("config"));
    assert.equal(saved.config.web.providers.exa.search_type,"lite");
    assert.equal(saved.config.web.providers.tavily.quota_mode,"auto");
    page.once("dialog",d=>d.accept());
    await supplier.getByRole("button",{name:"测试连接"}).click();
    await supplier.getByText("取得有效结果",{exact:true}).waitFor();
    await supplier.getByText("连接正常").waitFor();
    await supplier.getByRole("button",{name:"返回总览"}).click();
    await page.locator(".web-provider-dialog").waitFor({state:"detached"});
    await page.getByRole("button",{name:"处理流程",exact:true}).click();
    await page.getByRole("button",{name:/关注窗口.*冷却.*动态采样/}).click();
    await page.locator("#dialog[open]").waitFor();
    assert.equal(await page.locator("#dialogActions").isVisible(),false);
    const heads=page.locator("#dialogBody .config-subblock-head");
    assert.ok(await heads.count()>2);
    await heads.nth(2).evaluate(el=>{
      const root=document.getElementById("dialogBody");
      root.scrollTop+=el.getBoundingClientRect().top-root.getBoundingClientRect().top;
    });
    const target=await heads.nth(2).evaluate(el=>el.closest(".config-subblock").dataset.subblock);
    await page.waitForFunction(id=>document.querySelector("#dialogTop .config-subnav-btn.active")?.dataset.jumpSubblock===id,target);
    await page.locator("#dialogClose").click();
    await page.getByRole("button",{name:"JSON 编辑",exact:true}).click();
    await page.locator("#dialog[open]").waitFor();
    assert.ok(await page.locator("#dialogActions").isVisible());
    await page.locator("#dialogClose").click();
    await page.locator("#nav [data-module=people]").click();
    await page.getByRole("button",{name:"人物卡片",exact:true}).click();
    await page.locator(".person-tile").first().click();
    await page.locator("#dialog[open]").waitFor();
    assert.equal(await page.locator("#dialogActions").isVisible(),false);
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.locator("#dialogClose").isVisible());
    await page.locator("#dialogClose").click();
    // The preview advertises a configured local key. It must never populate the editor.
    await page.locator("#nav [data-module=learning]").click();
    await page.locator("#sectionTabs [data-tab=external]").click();
    const keyButton = page.getByRole("button", {name:"独立密钥", exact:true}).first();
    await keyButton.click();
    const secret = page.locator('#dialog input[type="password"]');
    assert.equal(await secret.inputValue(), "");
    assert.equal(await secret.getAttribute("autocomplete"), "new-password");
    await secret.fill("ui27-synthetic-marker");
    await page.locator("#dialogClose").click();
    assert.equal(await secret.inputValue(), "");
    await keyButton.click();
    assert.equal(await secret.inputValue(), "");
    await page.locator("#dialogClose").click();
    assert.ok(!JSON.stringify(await page.evaluate(() => window.AstrBotPluginView.apiGet("config")))
      .includes("ui27-synthetic-marker"));
    await page.evaluate(()=>{
      const bridge=window.AstrBotPluginView, original=bridge.apiGet;
      bridge.apiGet=(route,query)=>{
        if(route!=="logs")return original(route,query);
        window.__logTurn=query.turn_id;
        const base={time:"2026-12-09T12:30:00+08:00",level:"INFO",module:"WEB",code:"model_evidence"};
        const items=[{...base,turn_id:123,evidence:{page:{body:"公开摘录"}}},{...base,turn_id:124,code:"cache_hit"}];
        return Promise.resolve({days:["2026-12-09"],items:items.filter(entry=>!query.turn_id||String(entry.turn_id)===query.turn_id)});
      };
    });
    await page.locator("#nav [data-module=operations]").click();
    await page.locator("#sectionTabs [data-tab=logs]").click();
    await page.getByRole("button",{name:"123",exact:true}).click();
    await page.waitForFunction(()=>window.__logTurn==="123");
    assert.equal(await page.getByRole("spinbutton",{name:"轮次编号"}).inputValue(),"123");
    assert.match(await page.locator(".logs-table").textContent(),/公开摘录/);
    assert.equal(await page.getByRole("button",{name:"124",exact:true}).count(),0);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    console.log("Real browser preview: desktop/narrow viewport, module scroll, person details, log correlation and evidence passed.");
  }finally{
    if(browser)await browser.close();
    if(server)server.close();
    // Only our newly created temporary file, not the user's workspace.
    if(fs.existsSync(file))fs.unlinkSync(file);
    fs.rmdirSync(tmp);
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
