// Optional real-browser smoke on an authorized development machine.
// Requires Node Playwright and an available Chromium; no server, no network.
const assert=require("node:assert/strict"),path=require("node:path"),os=require("node:os"),fs=require("node:fs");
const {pathToFileURL}=require("node:url"),{execFileSync}=require("node:child_process"),{chromium}=require("playwright");
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"fiyu-preview-"));
const plugin=path.resolve(__dirname,".."),file=path.join(tmp,"preview.html");
async function main(){
  let browser;
  try {
    execFileSync(process.env.FIYU_TEST_PYTHON||"python",[path.join(__dirname,"build_webui_preview.py"),file]);
    browser=await chromium.launch({headless:true,...(process.env.FIYU_CHROMIUM?{executablePath:process.env.FIYU_CHROMIUM}:{})});
    const page=await browser.newPage({viewport:{width:1360,height:900}});
    page.setDefaultTimeout(7000);
    const errors=[];page.on("pageerror",e=>errors.push(e.message));
    await page.goto(pathToFileURL(file).href);
    await page.locator("#nav [data-module=config]").click();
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
    assert.deepEqual(errors,[]);
    console.log("Real browser preview: desktop/narrow viewport, module scroll, read-only and edit footer, person details passed.");
  }finally{
    if(browser)await browser.close();
    // Only our newly created temporary file, not the user's workspace.
    if(fs.existsSync(file))fs.unlinkSync(file);
    fs.rmdirSync(tmp);
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
