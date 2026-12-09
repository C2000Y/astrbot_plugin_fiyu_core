// Check the preview generator/bridge, separate from the production DOM suite.
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const {execFileSync}=require("node:child_process");
const plugin=path.resolve(__dirname,"..");
const html=execFileSync(process.env.FIYU_TEST_PYTHON||"python",["-c", "from astrbot_plugin_fiyu_core.tests.build_webui_preview import build; print(build())"],{cwd:path.dirname(plugin),encoding:"utf8",maxBuffer:2*1024*1024});
const app=fs.readFileSync(path.join(plugin,"views/dashboard/app.js"),"utf8");
assert.ok(html.includes(app),"preview must use the same app.js");
assert.ok(html.includes("connect-src 'none'"));
assert.ok(!/<script[^>]+src=|<link[^>]+href=/.test(html),"no live assets");
const script=html.match(/<script>\s*(window\.__FIYU_PREVIEW_FIXTURE__[\s\S]*?)<\/script>/)[1];
const window={},storage=new Map(),document={title:"",createElement:()=>({style:{}}),body:{prepend(){}}};
const ctx=vm.createContext({window,document,localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)}});
vm.runInContext(script,ctx);
(async()=>{
  const bridge=window.AstrBotPluginView;
  const c=await bridge.apiGet("config");assert.equal(c.version,"0.3.12");
  c.config.decision.attention_cooldown_seconds=44;
  const saved=await bridge.apiPost("config/save",{revision:c.revision,config:c.config});
  assert.equal(saved.config.decision.attention_cooldown_seconds,44);
  await bridge.apiPost("ui/preferences",{key:"config_view",value:"flow"});
  assert.equal((await bridge.apiGet("config")).ui_preferences.config_view,"flow");
  assert.ok((await bridge.apiGet("users/identities")).items.length>0);
  const web=await bridge.apiGet("external_data");
  assert.equal(web.web.providers.length,6);
  assert.equal(web.web.providers[0].id,"tinyfish");
  await assert.rejects(bridge.apiPost("web/action",{provider:"tinyfish",action:"set_key",key:"synthetic"}),/离线预览不会接收密钥/);
  await assert.rejects(bridge.apiPost("relay/send",{}),/离线预览不会执行/);
  console.log("Standalone preview embeds production assets and uses isolated mock data only.");
})().catch(e=>{console.error(e);process.exitCode=1;});
