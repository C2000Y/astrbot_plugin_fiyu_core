// Pure DOM/data-flow regression with the real schema and dashboard functions.
// No browser, remote provider, credentials, or network dependency.
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
const {execFileSync}=require("node:child_process");
const plugin=path.resolve(__dirname,"..");
const raw=JSON.parse(execFileSync(process.env.FIYU_TEST_PYTHON||"python",["-c",
  "import json; from astrbot_plugin_fiyu_core.core.config import SCHEMA,defaults,PLATFORM_CHOICES; print(json.dumps([SCHEMA,defaults(),PLATFORM_CHOICES]))"],
  {cwd:path.dirname(plugin),encoding:"utf8"}));
const copy=x=>JSON.parse(JSON.stringify(x));
const all=(root,predicate)=>[...(predicate(root)?[root]:[]),...root.children.flatMap(n=>all(n,predicate))];
const one=(root,predicate)=>all(root,predicate)[0];
class N {
  constructor(tag,text=""){this.tag=tag;this.text=text;this.children=[];this.events={};this.style={};}
  get value(){return this._value??(this.tag==="textarea"?this.textContent:"");}
  set value(v){this._value=v;}
  get textContent(){return this.text+this.children.map(n=>n.textContent).join("");}
  set textContent(v){this.text=String(v);this.children=[];}
  get dataset(){return Object.fromEntries(Object.entries(this).filter(([k])=>k.startsWith("data-")).map(([k,v])=>[k.slice(5),v]));}
  get classList(){
    const set=()=>new Set((this.className||"").split(/\s+/).filter(Boolean));
    const toggle=(name,on)=>{const s=set();if(on)s.add(name);else s.delete(name);this.className=[...s].join(" ");};
    return {toggle,add:n=>toggle(n,true),remove:n=>toggle(n,false),contains:n=>set().has(n)};
  }
  append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}}
  prepend(...nodes){for(const n of nodes)n.parent=this;this.children.unshift(...nodes);}
  replaceChildren(...nodes){this.text="";this.children=[];this.append(...nodes);}
  remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
  setAttribute(k,v){this[k]=v;if(k==="class")this.className=v;}
  getAttribute(k){return this[k]??null;}
  removeAttribute(k){delete this[k];}
  addEventListener(name,fn){this.events[name]=fn;}
  removeEventListener(name,fn){if(this.events[name]===fn)delete this.events[name];}
  getBoundingClientRect(){return this.rect||{top:100,bottom:120};}
  setCustomValidity(msg){this.validationMessage=msg;}
  checkValidity(){return !this.validationMessage;}
  reportValidity(){return this.checkValidity();}
  querySelectorAll(selector){
    if(selector.includes(","))return selector.split(",").flatMap(s=>this.querySelectorAll(s));
    const match=selector.match(/^([a-z]+)?\[([^=\]]+)(?:="([^"]+)")?\]$/);
    return all(this,n=>n!==this&&(match?(!match[1]||n.tag===match[1])&&n[match[2]]!==undefined&&(match[3]===undefined||n[match[2]]===match[3]):
      selector.startsWith(".")?n.classList.contains(selector.slice(1)):selector.startsWith("#")?n.id===selector.slice(1):n.tag===selector));
  }
  querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
  scrollIntoView(){this.scrolled=true;}
  showModal(){this.open=true;}
  close(){this.open=false;this.fire("close");}
  fire(k,v,extra={}){
    if(k==="change"&&this.type==="checkbox")this.checked=v;
    else if(v!==undefined)this.value=v;
    return (this.events[k]||this["on"+k])?.({target:this,preventDefault(){},...extra});
  }
}
const ids=["nav","sectionTabs","notice","page","pageTitle","pageDesc","modeText","modeDot","brandVersion","footerVersion",
  "dialog","dialogForm","dialogTitle","dialogTop","dialogBody","dialogActions","dialogSubmit","dialogCancel","dialogClose"];
const anchors=new Map(ids.map(id=>[id,Object.assign(new N("div"),{id})]));
const $=id=>anchors.get(id)||null;
const doc={
  body:new N("body"),
  documentElement:{clientWidth:1200,clientHeight:800},
  getElementById(id){return $(id)||one($("page"),n=>n.id===id)||one($("dialogTop"),n=>n.id===id)||one($("dialogBody"),n=>n.id===id)||null;},
  createElement:tag=>new N(tag),createElementNS:(_,tag)=>new N(tag),createTextNode:text=>new N("#text",String(text)),
};
const storage=new Map(),calls=[],reads=[];
const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v)};
const prefs={};
const config=copy(raw[1]);config.access.mode="active";
const session={scope:"scope",kind:"group",location:"g1",platform:"qq_official",platform_id:"bot",persona:"fish",umo:"bot:GroupMessage:g1"};
const person={identity_id:"Gfixture",name:"小蓝",display_name:"",uid:"u1",platform:"qq_official",revision:1,
  active_personas:["fish"],active_personas_known:true,membership_count:1,group_count:1,private_count:0,blocked_count:0,
  memberships:[{...session,ref:"Ufixture",uid:"u1",name:"小蓝"}],
  relationships:[{persona:"old-fish",familiarity:"一般",interactions:6,recent_interactions:0},
    {persona:"fish",familiarity:"常聊",interactions:12,recent_interactions:3}],
  profiles:[{persona:"old-fish",revision:1,summary:"旧人格认知",card:{}},{persona:"fish",revision:2,summary:"当前人格认知",card:{}}],
  bound_accounts:[{platform:"weixin_oc",uid:"w1",identity_id:"Gother",revision:1,share_private:false}]};
let busy=false,checks=0,failStatus=false,holdPoll=false;
let status="running",revision="r1";
let actionResult={};
const configDto=()=>({schema:raw[0],config:copy(config),platform_choices:raw[2],revision,backups:[],
  options:{chat_provider:[{id:"fixture",label:"测试 Provider"}]},ui_preferences:{...prefs},instance_id:"instance-fixture",version:"0.3.9"});
const bridge={
  async apiGet(p,q={}){
    reads.push([p,copy(q)]);
    if(p==="config")return configDto();
    if(p==="directory")return {sessions:[session],users:[]};
    if(p==="media/status")return {items:[],jobs:[]};
    if(p==="sessions")return {items:[session]};
    if(p==="users/identities")return {items:[copy(person)],ui_preferences:{...prefs},instance_id:"instance-fixture"};
    if(p==="memories")return {items:[]};
    if(p==="external_data"||p==="web/status"){
      const web={enabled:true,providers:[{id:"tinyfish",label:"TinyFish",enabled:true,configured:true,
        credential_source:"local",has_local_key:true,windows:{minute:{used:1,limit:30},hour:{used:10,limit:500}},
        quota:{source:"local_free_windows",remaining_percent:96.7},fetch:{windows:{day:{used:2,limit:1000}},
          quota:{source:"local_free_windows",remaining_percent:99.8}}}]};
      return p==="external_data"?{dota:{state:"已关闭"},actions:{},web}:web;
    }
    if(p==="overview")return {version:"0.3.9",mode:"active",today:"2026-12-03",totals:{},usage:{tokens:500},
      chat_history:{days:7,assets:1,bytes:3,cap_mb:512,records:[{scope:"scope",kind:"group",records:18,oldest:1796140000}]},
      billing_accounts:[{id:"one",name:"测试余额",enabled:true,state:status==="done"?"正常":"未检查",
        unit:"CNY",kind:"balance",amount:status==="done"?12.27:undefined}],
      actions:busy?{balance_check:{id:"action-one",state:status,result:actionResult}}:{}};
    if(p==="action/status"){
      assert.equal(q.id,"action-one");assert.equal(q.name,"balance_check");
      checks++;
      if(failStatus)throw Error("测试连接断开");
      assert.ok(checks<6,"poll must stop");
      if(checks>=2){status="done";actionResult={state:"检查完成"};}
      return {id:q.id,state:status,result:actionResult};
    }
    throw Error("Unexpected GET "+p);
  },
  async apiPost(p,b){
    calls.push([p,copy(b)]);
    if(p==="ui/preferences"){prefs[b.key]=b.value;return {ok:true};}
    if(p==="config/validate")return {config:copy(b.config)};
    if(p==="config/save"){Object.assign(config,copy(b.config));revision="r2";return configDto();}
    if(p==="web/provider/save"){
      assert.equal(b.revision,revision);
      Object.assign(config.web.providers[b.provider],copy(b.changes));
      revision="rp";return {ok:true,provider:copy(config.web.providers[b.provider]),revision,backups:[]};
    }
    if(p==="action"){busy=true;status="running";checks=0;return {ok:true,accepted:true,action:{id:"action-one",state:"running"}};}
    return {ok:true};
  }
};
const delayed=[];
const frameQueue=new Map(),windowEvents={};let frameSerial=0;
const flushFrames=()=>{for(const [id,fn] of [...frameQueue]){frameQueue.delete(id);fn();}};
const mockWindow={AstrBotPluginView:bridge,localStorage,scrollY:50,scrollTo(){},
  addEventListener(name,fn){windowEvents[name]=fn;},removeEventListener(name,fn){if(windowEvents[name]===fn)delete windowEvents[name];},
  requestAnimationFrame(fn){frameQueue.set(++frameSerial,fn);return frameSerial;},cancelAnimationFrame(id){frameQueue.delete(id);}};
const context=vm.createContext({document:doc,Node:N,window:mockWindow,
  console,confirm:()=>true,setTimeout:(fn,ms)=>{
    if(holdPoll&&ms===2000){delayed.push(fn);return 1;}
    return Promise.resolve().then(fn);
  }});
const src=fs.readFileSync(path.join(plugin,"views/dashboard/app.js"),"utf8");
vm.runInContext(src.slice(0,src.indexOf('$("nav").addEventListener("click"'))+`
globalThis.ui={state,pageChange,renderConfig,currentConfig,drawConfig,parseStrictJson,closeDialog,saveConfig,
  runAction,watchAction,renderOverview,configSearchIndex};
`,context);
const {ui}=context,p=$("page"),top=$("dialogTop"),body=$("dialogBody");
const button=(root,title)=>one(root,n=>n.tag==="button"&&n.textContent===title);
const field=(root,key)=>one(root,n=>n["data-field"]===key);
const input=(root,key,type="number")=>one(field(root,key),n=>n.tag==="input"&&n.type===type);
const search=(root,placeholder)=>one(root,n=>n.tag==="input"&&n.placeholder===placeholder);
const submit=()=> $("dialogForm").fire("submit");
async function main(){
  await ui.pageChange("config");
  assert.equal(ui.state.editMode,"form");
  assert.ok(!one(p,n=>n.classList.contains("flow-canvas")));
  assert.equal(ui.state.configCategory,"conversation");
  assert.equal(one(p,n=>n.className==="config-subnav").hidden,false);
  const picker=one(p,n=>n["aria-label"]==="配置模块分类");picker.fire("change","access");
  const listBlocks=all(p,n=>n.classList.contains("config-subblock"));
  const listHeads=listBlocks.map(b=>one(b,n=>n.classList.contains("config-subblock-head")));
  const listNav=one(p,n=>n.className==="config-subnav");
  one(p,n=>n.className==="config-controls").rect={top:0,bottom:100};
  listHeads.forEach((h,i)=>h.rect={top:50+i*80,bottom:70+i*80});
  windowEvents.scroll();flushFrames();
  assert.equal(one(listNav,n=>n.classList.contains("active"))["data-jump-subblock"],listBlocks[0]["data-subblock"]);
  listHeads[1].rect.top=100;windowEvents.scroll();flushFrames();
  assert.equal(one(listNav,n=>n.classList.contains("active"))["data-jump-subblock"],listBlocks[1]["data-subblock"]);
  picker.fire("change","");assert.ok(!windowEvents.scroll,"all modules removes scroll listener");
  const global=()=>search(p,"搜索模块、分区、功能…");
  global().fire("input","budget.module_call_limits");
  const limits=field(p,"budget.module_call_limits");
  assert.ok(limits&&!one(limits,n=>n.tag==="textarea"));
  const limit=one(limits,n=>n.tag==="input"&&n["aria-label"]==="读空气每日调用上限");
  assert.ok(limit);limit.fire("input","1.5");assert.throws(()=>ui.currentConfig(),/budget.module_call_limits/);
  global().fire("input","GMT");
  input(p,"logs.timezone_offset","text").fire("input","+14:30");assert.throws(()=>ui.currentConfig(),/logs.timezone_offset/);
  input(p,"logs.timezone_offset","text").fire("input","+8");
  global().fire("input","budget.module_call_limits");
  one(field(p,"budget.module_call_limits"),n=>n["aria-label"]==="读空气每日调用上限").fire("input","23");
  assert.equal(ui.currentConfig().budget.module_call_limits.decision,23);
  global().fire("input","access.allowed_platforms");
  const platform=field(p,"access.allowed_platforms"),checksPlatform=all(platform,n=>n.type==="checkbox");
  assert.equal(checksPlatform.length,4);
  assert.ok(!checksPlatform[3].checked);
  checksPlatform[3].fire("change",true);
  assert.ok(ui.currentConfig().access.allowed_platforms.includes("weixin_oc"));
  global().fire("input","decision.attention_cooldown_seconds");
  input(p,"decision.attention_cooldown_seconds").fire("input","33");
  await button(p,"处理流程").fire("click");
  await ui.state.uiWrite;
  assert.equal(prefs.config_view,"flow");
  assert.ok(p.textContent.includes("结束冷却 33 秒"));
  assert.equal(all(p,n=>n.classList.contains("field")).length,0);
  const background=one(p,n=>n.className==="flow-background-content");
  assert.equal(background.hidden,true);assert.equal(background.children.length,0);
  button(p,"独立后台分支").fire("click");
  assert.ok(!background.hidden&&background.children.length>5);
  button(p,"独立后台分支").fire("click");
  assert.ok(background.hidden&&!background.children.length);
  const flow=one(p,n=>n.classList.contains("flow-scroll"));flow.scrollLeft=141;
  await one(p,n=>n.classList.contains("flow-node")&&n.textContent.includes("关注窗口 / 冷却 / 动态采样")).fire("click");
  assert.equal($("dialog").open,true);
  assert.equal($("dialogActions").hidden,true,"no local save callback, hide whole footer");
  assert.equal(ui.state.editMode,"flow");
  assert.ok(!top.hidden&&one(top,n=>n.className==="config-subnav"));
  assert.equal(input(body,"decision.attention_cooldown_seconds").value,33);
  assert.ok(!field(body,"memory.enabled")&&!field(body,"budget.module_call_limits"));
  // Scroll relation is measured at each subheading, not its first field or
  // the visual bottom of the dialog. No new form or API request is needed.
  const blocks=all(body,n=>n.classList.contains("config-subblock"));
  const headers=blocks.map(b=>one(b,n=>n.classList.contains("config-subblock-head")));
  const nav=one(top,n=>n.className==="config-subnav");
  body.rect={top:150,bottom:600};body.clientHeight=450;body.scrollHeight=2000;body.scrollTop=150;
  headers.forEach((x,i)=>x.rect={top:100+i*80,bottom:120+i*80});
  body.events.scroll();flushFrames();
  assert.equal(one(nav,n=>n.classList.contains("active"))["data-jump-subblock"],blocks[0]["data-subblock"]);
  headers[1].rect.top=150;body.events.scroll();flushFrames();
  assert.equal(one(nav,n=>n.classList.contains("active"))["data-jump-subblock"],blocks[1]["data-subblock"]);
  headers[1].rect.top=175;body.events.scroll();flushFrames();
  assert.equal(one(nav,n=>n.classList.contains("active"))["data-jump-subblock"],blocks[0]["data-subblock"]);
  body.scrollTop=1550;body.events.scroll();flushFrames();
  assert.equal(one(nav,n=>n.classList.contains("active"))["data-jump-subblock"],blocks.at(-1)["data-subblock"]);
  body.scrollTop=0;
  const scoped=search(top,"搜索当前模块…");
  scoped.fire("input","logs.timezone_offset");
  assert.ok(body.textContent.includes("当前模块没有匹配项"));
  scoped.fire("input","attention_cooldown_seconds");
  input(body,"decision.attention_cooldown_seconds").fire("input","44");
  ui.closeDialog();
  assert.ok(!body.events.scroll,"modal scroll listener detached");
  assert.ok(p.textContent.includes("结束冷却 44 秒"));
  assert.equal(one(p,n=>n.classList.contains("flow-scroll")).scrollLeft,141);
  global().fire("input","模型");
  const suggestions=one(p,n=>n.className==="config-suggestions");
  assert.ok(suggestions.children.length>0&&suggestions.children.length<=6);
  global().fire("input","budget.module_call_limits");
  await one(suggestions,n=>n.tag==="button").fire("click");
  assert.ok(field(body,"budget.module_call_limits")&&!field(body,"decision.attention_cooldown_seconds"));
  ui.closeDialog();
  assert.throws(()=>ui.parseStrictJson('{"budget":{"a":1,"a":2}}'),/重复键/);
  assert.throws(()=>ui.parseStrictJson('{"a":1,"\\u0061":2}'),/重复键/);
  await button(p,"JSON 编辑").fire("click");
  assert.equal($("dialogActions").hidden,false,"edit form restores footer");
  const editor=doc.getElementById("jsonEditor");
  assert.ok(editor&&ui.state.editMode==="flow");
  const next=JSON.parse(editor.value);next.decision.attention_cooldown_seconds=45;
  editor.value='{"a":1,"a":2}';await submit();
  assert.ok($("dialog").open&&$("notice").textContent.includes("重复键"));
  assert.equal(ui.state.draft.decision.attention_cooldown_seconds,44);
  editor.value=JSON.stringify(next);await submit();
  assert.ok(!$("dialog").open&&p.textContent.includes("结束冷却 45 秒"));
  await ui.saveConfig();
  assert.equal(config.decision.attention_cooldown_seconds,45);
  ui.state.uiLoaded.clear();ui.state.config=null;ui.state.editMode="form";
  reads.length=0;
  await ui.pageChange("config",true);
  assert.equal(ui.state.editMode,"flow");
  assert.ok(!reads.some(([key])=>["media/status","directory"].includes(key)),"flow alone must not load full form options");
  await ui.pageChange("users");
  assert.ok(p.textContent.includes("fish")&&!p.textContent.includes("old-fish"));
  button(p,"人物卡片").fire("click");await ui.state.uiWrite;
  assert.equal(prefs.users_view,"cards");
  const tile=one(p,n=>n.className==="person-tile");
  assert.ok(tile.textContent.includes("小蓝")&&tile.textContent.includes("2 个账号")&&tile.textContent.includes("近7天 3 次"));
  assert.ok(!one(tile,n=>n.tag==="img"));
  tile.fire("click");
  assert.equal($("dialogActions").hidden,true);
  assert.equal($("dialogTitle").textContent,"人物档案 · 小蓝");
  assert.ok(body.textContent.includes("跨平台账号"));
  button(body,"认知卡").fire("click");
  assert.equal($("dialogActions").hidden,false);
  const tabs=all(top,n=>n.tag==="button");
  assert.equal(tabs[0].textContent.includes("fish"),true);
  assert.ok(!tabs[0].textContent.includes("old-fish"));
  assert.ok(one(body,n=>n.tag==="textarea"&&n.value==="当前人格认知"));
  const old=tabs.find(n=>n.textContent.includes("old-fish"));old.fire("click");
  assert.ok(one(body,n=>n.tag==="textarea"&&n.value==="旧人格认知"));
  ui.closeDialog();
  await ui.pageChange("memory");
  assert.equal(one(p,n=>n.className==="memory-filter-row").children.length,3);
  await ui.pageChange("overview");
  assert.ok(p.textContent.includes("记录条目")&&p.textContent.includes("最早记录条目"));
  assert.ok(!button(p,"查看外部数据"));
  const balance=button(p,"检查余额");
  await balance.fire("click");
  assert.equal(checks,2);
  assert.ok(p.textContent.includes("12.27")&&button(p,"检查余额")&&!button(p,"检查余额").disabled);
  assert.ok($("notice").textContent.includes("任务已结束"));
  // Failed status transport restores an action button; leaving a route stops polling.
  failStatus=true;
  await button(p,"检查余额").fire("click");
  assert.ok(!button(p,"检查余额").disabled&&$("notice").textContent.includes("无法确认任务状态"));
  failStatus=false;holdPoll=true;
  const pending=button(p,"检查余额").fire("click");
  for(let i=0;i<12&&!delayed.length;i++)await Promise.resolve();
  assert.ok(delayed.length);
  const started=calls.filter(([k])=>k==="action").length;
  await button(p,"检查余额（进行中…）").fire("click");
  assert.equal(calls.filter(([k])=>k==="action").length,started);
  await ui.pageChange("users");delayed.splice(0).forEach(fn=>fn());await pending;
  assert.equal(checks,0);
  const css=fs.readFileSync(path.join(plugin,"views/dashboard/style.css"),"utf8");
  assert.match(css,/#dialogBody\s*\{[^}]*overflow:auto/);
  assert.match(css,/#dialogTop\s*\{[^}]*flex:0 0 auto/);
  assert.match(css,/\.memory-filter-row\s*\{[^}]*2fr\)[^}]*1fr\)[^}]*1fr\)/);
  // v0.3.11: the same real schema and draft back both web editors.
  await ui.pageChange("config");
  ui.state.editMode="form";ui.state.configCategory="knowledge";ui.state.configSearch="";ui.state.activeSubblock="";ui.drawConfig();
  const routes=field(p,"web.routes"), general=one(routes,n=>n.className==="web-route"&&n.textContent.includes("通用搜索"));
  assert.ok(general&&field(p,"web.providers"));
  const ack=one(field(p,"web.ack_texts"),n=>n.tag==="textarea");
  assert.ok(ack);
  ack.fire("input","我看看\n稍等一下");
  assert.deepEqual(copy(ui.currentConfig().web.ack_texts),["我看看","稍等一下"]);
  const tier=one(field(p,"web.query_limits"),n=>n["aria-label"]==="快速 · 总请求数");
  assert.ok(tier);
  tier.fire("input","13");
  assert.throws(()=>ui.currentConfig(),/web.query_limits.quick.requests/);
  tier.fire("input","4");
  assert.equal(ui.currentConfig().web.query_limits.quick.requests,4);
  assert.equal(ui.currentConfig().web.query_limits.standard.requests,raw[1].web.query_limits.standard.requests);
  assert.deepEqual(copy(ui.currentConfig().web.routes),raw[1].web.routes);
  const firstRoute=one(general,n=>n.className==="web-route-item");
  assert.ok(firstRoute.textContent.includes("TinyFish"));
  button(firstRoute,"↓").fire("click");
  assert.equal(ui.state.draft.web.routes.search[0],"tavily");
  assert.equal(ui.currentConfig().web.routes.search[1],"tinyfish");
  assert.ok(!one(doc.body,n=>n.tag==="dialog"));
  button(field(p,"web.providers"),"配置 Exa").fire("click");
  let provider=one(doc.body,n=>n.tag==="dialog");
  assert.ok(provider.open&&provider.textContent.includes("Exa · 3/6"));
  const typePicker=one(provider,n=>n.tag==="select"&&n.textContent.includes("deep-lite"));
  typePicker.fire("change","lite");
  await button(provider,"保存当前供应商").fire("click");
  assert.equal(config.web.providers.exa.search_type,"lite");
  assert.equal(config.web.routes.search[0],"tinyfish");
  assert.equal(ui.state.draft.web.routes.search[0],"tavily");
  button(provider,"下一个 ›").fire("click");
  assert.ok(provider.textContent.includes("Firecrawl · 4/6")&&!provider.textContent.includes("Exa 搜索类型"));
  button(provider,"返回总览").fire("click");
  assert.ok(!one(doc.body,n=>n.tag==="dialog"));
  ui.state.editMode="flow";ui.drawConfig();
  await one(p,n=>n.classList.contains("flow-node")&&n.textContent.includes("知识查询")).fire("click");
  assert.ok(field(body,"web.routes"));
  assert.ok(one(field(body,"web.ack_texts"),n=>n.tag==="textarea"));
  assert.ok(one(field(body,"web.query_limits"),n=>n["aria-label"]==="快速 · 总请求数"));
  const modalRoute=one(field(body,"web.routes"),n=>n.className==="web-route-item");
  assert.ok(modalRoute.textContent.includes("Tavily"));
  ui.closeDialog();
  ui.state.dirty=false;
  await ui.pageChange("external");
  assert.ok(p.textContent.includes("TinyFish")&&p.textContent.includes("本地免费窗口估算"));
  assert.ok(p.textContent.includes("独立密钥")&&p.textContent.includes("读取"));
  console.log("v0.3.9 dashboard: structured validation, lazy flow and modal draft, prefs, scoped suggestions, JSON, active persona, cards, archive stats and async task terminal states passed.");
  console.log("v0.3.11 dashboard: web route ordering, form/flow draft and quota/source view passed.");
  console.log("v0.3.12 dashboard: one provider form at a time, local save and unrelated draft preservation passed.");
}
main().catch(e=>{console.error(e);process.exitCode=1;});
