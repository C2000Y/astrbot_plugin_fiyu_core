// Focused identity UI data-flow test. Tiny DOM fixture; no browser, network or dependencies.
// Covers actual view functions, event handlers and request payloads, not visual layout.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class NodeFixture {
  constructor(tag, text = "") {
    this.tag = tag;
    this.children = [];
    this.text = text;
    this.events = {};
    this.value = "";
  }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  set textContent(v) { this.text = String(v); this.children = []; }
  get dataset() {
    return Object.fromEntries(Object.entries(this).filter(([k])=>k.startsWith("data-")).map(([k,v])=>[k.slice(5),v]));
  }
  get classList() {
    return {toggle:(name,on)=>{
      const classes=new Set((this.className||"").split(/\s+/).filter(Boolean));
      if(on)classes.add(name);else classes.delete(name);
      this.className=[...classes].join(" ");
    }};
  }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.text = ""; this.children = children; }
  addEventListener(k, fn) { this.events[k] = fn; }
  setAttribute(k, v) { this[k] = v; }
  removeAttribute(k) { delete this[k]; }
  querySelectorAll(selector) {
    if(selector==="button[data-module]")return this.children.filter(n=>n.tag==="button"&&n["data-module"]);
    throw Error("unsupported fixture selector "+selector);
  }
  querySelector(selector) {
    const m=selector.match(/^\[data-field="([^"]+)"\]$/);
    return findNode(this,n=>m?n["data-field"]===m[1]:n.tag===selector);
  }
  setCustomValidity(v) { this.validationMessage = v; }
  fire(k, v) {
    if (k === "change" && this.type === "checkbox") this.checked = v;
    else if (v !== undefined) this.value = v;
    return this.events[k]?.({target: this, preventDefault() {}});
  }
}
const ids = new Map();
const document = {
  getElementById(id) { if (!ids.has(id)) ids.set(id, new NodeFixture("div")); return ids.get(id); },
  createElement(tag) { return new NodeFixture(tag); },
  createTextNode(text) { return new NodeFixture("#text", String(text)); },
};
const copy = x => JSON.parse(JSON.stringify(x));
const scope = "scope-1";
const primaryUMO = "test-bot:GroupMessage:group-1";
const secondUMO = "test-bot:GroupMessage:group-2";
const sessions = [{scope, kind: "group", location: "group-1", persona: "fish", umo:primaryUMO, platform_id:"test-bot",
  group_name:"小鲸群",group_display_name:"小鲸群"}, {scope: "scope-2", kind: "group", location: "group-2", persona: "fish",
  umo:secondUMO,platform_id:"test-bot",group_name:"",group_display_name:"刀塔群",relay_aliases:["刀塔群"]},
  {scope:"old-fish-scope",kind:"group",location:"group-1",persona:"old-fish",umo:primaryUMO,platform_id:"test-bot",
    group_name:"小鲸群",group_display_name:"小鲸群"},
  {scope:"scope-private",kind:"private",location:"test-a",persona:"fish"}];
const budgets = {
  chat:{used:140,limit:1000,reserved:0,remaining:860,disabled:false,exhausted:false,background_paused:false},
  auxiliary:{used:900,limit:1000,reserved:0,remaining:100,disabled:false,exhausted:false,background_paused:true},
};
let groupRevision = "group-r1";
const groupRows = () => [primaryUMO,secondUMO].map(umo=>{
  const scopes=sessions.filter(s=>s.umo===umo);
  const s=scopes[0];
  return {...s,platform:"qq_official",observed:true,name_source:s.custom_name?"custom":s.group_name?"platform":"relay",
    active_memories:1,members:2,messages:8,received_today:6,replied_today:2,replies:4,last_seen:1780000000,
    access_state:"active",access_sources:["umo"],media:[{kind:"image",label:"绘图与编辑",enabled:true,authorized:true}],
    scopes:scopes.map(s=>({...s,members:2,messages:4,active_memories:1,memories:2,last_seen:1780000000,overrides:{}}))};
});
const people = [
  {scope, uid: "test-a", ref: "Uaaa", name: "小蓝", display_name: "", historical_aliases: ["旧蓝"], custom_aliases: [], role: "member", affinity: 50, blocked: 0, note: "", deny_keywords: [], deny_reply: "不回答"},
  {scope, uid: "test-b", ref: "Ubbb", name: "小白", display_name: "", historical_aliases: ["旧白"], custom_aliases: [], role: "member", affinity: 50, blocked: 0, note: "", deny_keywords: [], deny_reply: "不回答"},
  {scope: "scope-2", uid: "test-a", ref: "Uother", name: "小蓝", display_name: "", historical_aliases: [], custom_aliases: []},
  {scope: "scope-private", uid:"test-a",ref:"Uprivate",name:"私聊蓝",display_name:"",note:"私聊限定备注",historical_aliases:[],custom_aliases:[]},
];
let extraProfiles=[];
const profiles=()=>["test-a","test-b"].map(uid=>{
  const members=people.filter(p=>p.uid===uid).map(p=>({...p,...sessions.find(s=>s.scope===p.scope)}));
  return {identity_id:"G-"+uid,uid,name:members[0].name,display_name:"",revision:1,platform:"qq_official",platform_id:"test-bot",
    custom_aliases:[],historical_aliases:members.flatMap(m=>m.historical_aliases),membership_count:members.length,
    private_budget:{used:140,override:null,limit:20000,enabled:true,config_revision:"budget-r1"},profiles:[],
    group_count:members.filter(m=>m.kind==="group").length,private_count:members.filter(m=>m.kind==="private").length,
    blocked_count:0,memberships:members,relationships:[{persona:"fish",revision:1,role:"member",affinity:50,
      familiarity_override:"auto",familiarity:"初识",interactions:0,recent_interactions:0,membership_count:members.length}]};
}).concat(extraProfiles);
const memory = {id: 1, scope, subject: "Uaaa", subject_name: "小蓝", kind: "core", title: "生日", topic_key: "birthday", full_text: "生日7月22日", visible_text: "生日7月22日", gist: "生日7月", trace: "生日", importance: 95, confidence: 0.96, updated: 1780000000, state: "active", clarity: "vivid", pinned: 0, participant_refs: ["Uaaa"], participants: [people[0]], evidence: []};
const calls = [];
let presetItems=[];
let stickerFixture={id:"S0123456789abcdef",scope,persona:"fish",label:"蓝鲸笑哭",tags:["笑"],reason:"接梗",score:91,
  locked:false,suitable:true,authorized:true,available:true,thumbnail:"data:image/png;base64,AA==",created:1780000000,scored:1780000000,size:50,version:"1"};
const bridge = {
  async apiGet(p, q) {
    if (p === "overview" || p === "external_data") return {
      version: "0.3.5", mode: "active", today: "2026-11-23", budgets:copy(budgets), totals: {}, usage: {}, actions: {},
      dota: {state: "部分同步成功", sources: {
        public: {state: "同步成功", date: "2026-11-23", weighted_win_rate_pct: 50.00001},
        weekly: {state: "同步失败，保留旧数据", date: "2026-11-22", reason: "选取率总和异常",
          failure_kind: "invalid_structure", last_attempt: "2026-11-23T09:00:00+08:00",
          next_attempt: "2026-11-23T13:00:00+08:00", next_manual_attempt: "2026-11-23T09:01:00+08:00"},
        matchups: {state: "今日已同步，部分配对缺失", date: "2026-11-23",
          expected_pairs: 56007, valid_pairs: 56006, coverage_pct: 99.9982, last_complete_date: "2026-11-22"},
      }},
      dota_samples: [{source:"opendota_pro",state:"有已验证样本"}],
      dota_knowledge: {state:"同步装备资料",patch:"7.42",hero:{published:true,done:127,total:127,
          latest_published:"7.42",versions:1},item:{published:false,done:160,total:525,metadata_only:3,
          latest_published:"7.41f",versions:1}},
    };
    if(p==="config/presets")return {revision:"presets-r1",items:copy(presetItems),templates:[
      {id:"questions",name:"问答为主",kind:"template",values:{decision:{ordinary_check_probability:0,dynamic_enabled:false}}}],
      modules:{decision:["ordinary_check_probability","dynamic_enabled","attention_cooldown_seconds"],reply:["vision_strategy"]},
      session_modules:{decision:["ordinary_check_probability","dynamic_enabled","attention_cooldown_seconds"],reply:["vision_strategy"]}};
    if(p==="stickers")return {items:stickerFixture?[copy(stickerFixture)]:[],total:stickerFixture?1:0,
      status:{count:stickerFixture?1:0,limit:200,bytes:50,cap_bytes:134217728,locked:stickerFixture?.locked?1:0,
        daily_evaluations:20,evaluated_today:1,max_image_kb:4096},sends:[]};
    if(p==="stickers/preview")return {image:"data:image/png;base64,AA=="};
    if (p === "sessions") return {items: copy(sessions)};
    if (p === "groups") {
      const rows=groupRows().filter(s=>!q?.q||(s.umo+" "+s.group_display_name).includes(q.q));
      return {items:copy(rows.slice(q?.offset||0,(q?.offset||0)+(q?.limit||60))),total:rows.length,revision:groupRevision};
    }
    if (p === "groups/members") {
      assert.equal(q.umo,primaryUMO);
      const members=[{uid:"test-a",name:"小蓝",scope,memberships:2,blocked_memberships:0,personas:["fish","old-fish"],last_seen:1780000000},
        {uid:"test-b",name:"小白",scope,memberships:1,blocked_memberships:0,personas:["fish"],last_seen:1780000000}].filter(p=>!q.q||p.name.includes(q.q));
      return {items:members,total:members.length};
    }
    if (p === "directory") return {sessions:copy(sessions),users:people.slice(0,2).map(p=>({id:p.uid,name:p.name,identity_id:"G-"+p.uid,platform_id:"test-bot"}))};
    if (p === "usage") return {budgets:copy(budgets),items:[
      {day:"2026-11-23",module:"reply_deep",budget_pool:"chat",provider:"same",calls:1,failures:0,input_other:100,input_cached:20,output:20,estimated:0,elapsed_ms:200},
      {day:"2026-11-23",module:"decision",budget_pool:"auxiliary",provider:"same",calls:1,failures:0,input_other:800,input_cached:0,output:100,estimated:0,elapsed_ms:200},
    ]};
    if (p === "users/identities") return {items: copy(profiles().filter(u=>!q?.scope||u.memberships.some(m=>m.scope===q.scope)))};
    if (p === "users") return {items: copy(people.filter(u => (!q?.scope || u.scope === q.scope) && (!q?.q || [u.uid, u.name, ...u.historical_aliases].some(n => n.includes(q.q)))))};
    if (p === "memories") return {items: [copy(memory)]};
    if (p === "personas/merge_options") return {personas: [
      {id: "old", sessions: [{scope: "old-scope", platform: "qq_official", platform_id: "bot", kind: "group", location: "group-1"}]},
      {id: "new", sessions: [{scope: "new-scope", platform: "qq_official", platform_id: "bot", kind: "group", location: "group-1"}]},
    ]};
    if (p === "research") return {
      settings:{enabled:true,daily_topics:1,daily_tokens:10000},
      tokens:280, overview:{today_runs:1,notes:1},
      items:[{id:5,persona:"fish",state:"active",source:"dota_news",topic:"测试版本",
        created:1780000000,expires:1782600000,stale:false,
        facts:[{text:"官方测试事实",refs:["s1"]}],opinion:{text:"我的测试观点",refs:["s1"]},
        sources:[{id:"s1",title:"测试公告",date:"2026-05-28",url:"https://store.steampowered.com/news/app/570/view/123"}]}],
      runs:[{started:1780000000,persona:"fish",topic:"测试版本",state:"completed",tokens:280}],
      source_status:[
        {key:"steam_rss",label:"Steam 官方 RSS",last_source:"cs2_news",state:"ok",elapsed_ms:234,checked_at:1780000000},
        {key:"steam_api",label:"Steam 新闻 API",last_source:"cs2_news",state:"failed",cooling:true,
         retry_after:1780003600,checked_at:1780000000,reason:"TimeoutError（请求超时）",elapsed_ms:30000},
        {key:"local_pro_sample",label:"本地职业比赛样本",last_source:"dota_pro_cache",state:"ok",
         reason:"近 30 天 2 局有效职业样本",checked_at:1780000000},
        {key:"cs2_esports",label:"CS2 结构化赛事",state:"unavailable",
         reason:"暂无已验证的授权赛事接口。赛事动态可查 Steam 官方公告。"},
      ],
    };
    if (p === "relay") return {items:[{id:6,scope,alias:"刀塔群",status:"pending",created:1780000000}]};
    if(p==="logs")return {days:["2026-11-23"],items:[{time:"测试",level:"INFO",module:"RESEARCH",code:"source_ok"}]};
    throw Error("unexpected GET " + p);
  },
  async apiPost(p, value) {
    calls.push([p, copy(value)]);
    if(p==="config/presets/action"){
      if(value.action==="save")presetItems.push({id:"custom-preset",name:value.name,note:value.note,kind:"global",
        values:{decision:{attention_cooldown_seconds:value.draft.decision.attention_cooldown_seconds}}});
      return bridge.apiGet("config/presets");
    }
    if(p==="stickers/action"){
      if(value.action==="lock")stickerFixture.locked=true;
      if(value.action==="delete")stickerFixture=null;
      return {ok:true};
    }
    if(p==="users/identity/profile"&&value.action==="generate")return {summary:"喜欢蓝鲸",sources:[{id:1,revision:2,title:"测试事实"}]};
    if(p==="media/dependencies/install")return {status:"ready",source:"managed",ffmpeg:true,ffprobe:true,install_supported:true,message:"已安装"};
    if (p === "groups/save") {
      assert.equal(value.revision,groupRevision);
      for(const s of sessions.filter(s=>s.umo===value.umo)){
        s.custom_name=value.name;
        s.group_display_name=value.name||s.group_name||s.relay_aliases?.[0]||"";
      }
      groupRevision="group-r2";
      return {ok:true,revision:groupRevision};
    }
    if (p === "config/save") return {config: copy(value.config), revision: "saved-r2", backups: []};
    if(p==="users/legacy_preview")return {revision:"preview-r1",rows:[
      {id:1,changes:{full_text:{before:"老大生日",after:"小蓝生日"}}},
      {id:2,changes:{full_text:{before:"老大喜欢游戏",after:"小蓝喜欢游戏"}}}
    ]};
    if(p==="users/legacy_apply")return {ok:true,changed:value.selected.length};
    if(p==="personas/merge_preview")return {
      revision: "digest-1", sessions: [{scope: "old-scope", platform: "qq_official", platform_id: "bot", kind: "group", location: "group-1"}],
      items: [
        {id: "people:A", kind: "people", status: "copy", scope: "old-scope", title: "人物"},
        {id: "memories:1", kind: "memories", status: "conflict", scope: "old-scope", title: "事实",
          source: {title: "事实", full_text: "旧事实", gist: "旧摘要", trace: "旧印象"},
          target: {title: "事实", full_text: "新事实", gist: "新摘要", trace: "新印象"}},
      ], skipped: {memory_permission: 1},
    };
    if(p==="personas/merge_apply")return {ok:true, backup:"merge-fixture", counts:{people:1, memories:1}, conflicts_resolved:1};
    return {ok:true};
  },
};
const context = vm.createContext({document, Node: NodeFixture, window: {AstrBotPluginView: bridge}, console, confirm: () => true});
const source = fs.readFileSync(path.join(__dirname, "../views/dashboard/app.js"), "utf8");
const beforeBoot = source.indexOf('$("nav").addEventListener("click"');
assert.ok(beforeBoot > 0);
vm.runInContext(source.slice(0, beforeBoot) + `
showDialog = (title, fields, submit, button, options={}) => { $("dialog").open = true; globalThis.dialog = {title, fields:[...(options.pinned||[]),...fields.filter(node=>node!==null&&node!==undefined)], submit, options}; };
globalThis.ui = {state, renderOverview, renderExternal, renderUsers, renderMemory, editUser, editGlobalUser, editMemory, scopeName, directoryOptions,
  drawConfig, currentConfig, saveConfig, renderResearch, renderRelay, editLegacyTitles, pageChange, openModule, modules};
`, context);

function field(title) {
  const f = context.dialog.fields.find(n => n.children[0]?.textContent === title);
  assert.ok(f, "Missing field: " + title);
  return f.children[1];
}
function findNode(node, condition) {
  if(condition(node))return node;
  for(const child of node.children) {
    const found=findNode(child,condition);
    if(found)return found;
  }
  return undefined;
}
function allNodes(node,condition) {
  return [...(condition(node)?[node]:[]),...node.children.flatMap(child=>allNodes(child,condition))];
}
async function main() {
  const {ui} = context;
  await ui.renderOverview(0);
  assert.equal(ids.get("brandVersion").textContent,"CHAT ENGINE · 0.3.5");
  assert.equal(ids.get("footerVersion").textContent,"Fiyu Core v0.3.5");
  const overviewText = ids.get("page").textContent;
  assert.ok(overviewText.includes("今日模型用量")&&!overviewText.includes("OpenDota · 公开/段位胜率"));
  assert.ok(overviewText.includes("主聊天")&&overviewText.includes("辅助任务")&&overviewText.includes("后台已暂停"));
  await ui.renderExternal(0);
  const overview=ids.get("page").textContent;
  assert.ok(overview.includes("OpenDota · 公开/段位胜率"));
  assert.ok(overview.includes("加权 50.00%"));
  assert.ok(overview.includes("Valve · 分组周统计"));
  assert.ok(overview.includes("2026-11-22（非今日）"));
  assert.ok(overview.includes("选取率总和异常"));
  assert.ok(overview.includes("最近尝试 2026-11-23 09:00:00+08:00"));
  assert.ok(overview.includes("自动重试最早 2026-11-23 13:00:00+08:00"));
  assert.ok(overview.includes("再次手动同步最早 2026-11-23 09:01:00+08:00"));
  assert.ok(overview.includes("Valve · 对抗/同队"));
  assert.ok(overview.includes("今日已同步，部分配对缺失"));
  assert.ok(overview.includes("99.9982%"));
  assert.ok(overview.includes("最近完整快照 2026-11-22"));
  assert.ok(overview.includes("OpenDota 职业样本"));
  assert.ok(overview.includes("同步 Dota 统计"));
  assert.ok(overview.includes("Dota 版本资料"));
  assert.ok(overview.includes("127 / 127"));
  assert.ok(overview.includes("160 / 525"));
  assert.ok(overview.includes("仅目录 3"));
  assert.ok(overview.includes("可用版本 7.41f"));
  assert.ok(overview.includes("同步 Dota 版本资料"));
  ui.state.sessions = sessions;
  await ui.renderUsers(0);
  assert.ok(ids.get("page").textContent.includes("旧蓝"));
  const cards=allNodes(ids.get("page"),n=>n.className==="identity-card");
  assert.equal(cards.length,2);
  const alice=cards.find(n=>n["data-user"]==="G-test-a");
  assert.ok(alice.textContent.includes("3 个会话")&&alice.textContent.includes("2 群 · 1 私聊"));
  const members=findNode(alice,n=>n.className==="identity-memberships");
  assert.equal(members.hidden,true);
  const toggle=findNode(alice,n=>n.tag==="button"&&n.textContent==="展开会话");
  toggle.fire("click");
  assert.equal(members.hidden,false);
  assert.equal(toggle["aria-expanded"],"true");
  assert.equal(members.children.length,4);
  assert.ok(members.textContent.includes("跨平台账号")&&!members.textContent.includes("认知概述"));
  assert.ok(findNode(alice,n=>n.tag==="button"&&n.textContent==="认知卡"));
  assert.ok(members.textContent.includes("小鲸群")&&members.textContent.includes("刀塔群"));
  findNode(alice,n=>n.tag==="button"&&n.textContent==="编辑档案").fire("click");
  field("通用称呼").fire("input","小鲸");
  field("通用别名（每行一个）").fire("input","鲸鱼");
  const affinity=allNodes({children:context.dialog.fields},n=>n.children?.[0]?.textContent==="好感度（0-100）")[0];
  affinity.children[1].fire("input","75");
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0],"users/identity/save");
  assert.equal(calls.at(-1)[1].identity_id,"G-test-a");
  assert.equal(calls.at(-1)[1].display_name,"小鲸");
  assert.equal(calls.at(-1)[1].relationships[0].affinity,75);
  assert.ok(!("scope" in calls.at(-1)[1])&&!JSON.stringify(calls.at(-1)[1]).includes("私聊限定备注"));
  // The expanded state is retained after a global edit reload.
  const after=allNodes(ids.get("page"),n=>n.className==="identity-card").find(n=>n["data-user"]==="G-test-a");
  assert.equal(findNode(after,n=>n.className==="identity-memberships").hidden,false);
  const local=allNodes(after,n=>n.className==="identity-membership").find(n=>n.textContent.includes("Uprivate"));
  findNode(local,n=>n.tag==="button"&&n.textContent==="会话设置").fire("click");
  field("备注 / 称呼规则").fire("input","仅私聊备注");
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0],"users/save");
  assert.equal(calls.at(-1)[1].scope,"scope-private");
  assert.ok(!("affinity" in calls.at(-1)[1])&&! ("role" in calls.at(-1)[1]));
  ui.state.filters.users.scope="scope-2";
  await ui.renderUsers(0);
  assert.equal(allNodes(ids.get("page"),n=>n.className==="identity-card").length,1);
  assert.ok(ids.get("page").textContent.includes("3 个会话"));
  ui.state.filters.users.scope="";
  ui.editUser(people[0]);
  field("自定义别名（每行一个）").fire("input", "蓝蓝\n小鲸");
  await context.dialog.submit();
  assert.deepEqual(calls.at(-1)[1].custom_aliases, ["蓝蓝", "小鲸"]);
  await ui.renderMemory(0);
  assert.ok(ids.get("page").textContent.includes("小蓝"));
  await ui.editMemory(memory);
  const box = field("其他关联人物（可多选）");
  const bob = box.children.find(n => n.textContent.includes("test-b"));
  assert.ok(bob);
  bob.children[0].fire("change", true);
  const lookup = field("查找人物");
  lookup.children[0].fire("input", "旧蓝");
  await lookup.children[1].fire("click");
  // The selected identity survives search filtering even when not in the result list.
  assert.ok(box.children.some(n => n.textContent.includes("test-b") && n.children[0].checked));
  await context.dialog.submit();
  assert.deepEqual(calls.at(-1)[1].participant_refs, ["Ubbb"]);
  assert.equal(calls.at(-1)[1].subject, "Uaaa");
  await ui.editMemory(null);
  const sessionSelect = field("会话（作用域）");
  const other = field("其他关联人物（可多选）");
  other.children[0].children[0].fire("change", true);
  await sessionSelect.fire("change", "scope-2");
  assert.ok(other.children.some(n => n.textContent.includes("test-a") && !n.children[0].checked));
  await context.dialog.submit();
  assert.deepEqual(calls.at(-1)[1].participant_refs, []);
  assert.equal(calls.at(-1)[1].scope, "scope-2");
  // Legacy replacement requires explicit selected records; original evidence is not submitted.
  ui.editLegacyTitles(people[0]);
  const preview=context.dialog.fields.find(n=>n.tag==="button"&&n.textContent==="预览替换");
  await preview.fire("click");
  assert.equal(calls.at(-1)[0],"users/legacy_preview");
  const chosen=findNode(context.dialog.fields.at(-1),n=>n.tag==="label"&&n.textContent==="修改记忆 #1");
  assert.ok(chosen);
  chosen.children[0].fire("change",true);
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0],"users/legacy_apply");
  assert.deepEqual(calls.at(-1)[1].selected,[1]);
  assert.equal(calls.at(-1)[1].revision,"preview-r1");
  // Merge must use a confirmed preview, preserve target conflicts by default,
  // and submit only the chosen scope, records and edited fields.
  await ui.renderMemory(ui.state.epoch);
  await findNode(ids.get("page"), n => n.tag === "button" && n.textContent === "人格数据管理").fire("click");
  assert.equal(context.dialog.title, "人格数据管理");
  await assert.rejects(context.dialog.submit(), /先预览/);
  field("来源人格").fire("change", "old");
  field("目标人格").fire("change", "new");
  field("来源会话").fire("change", "old-scope");
  const mergePreview = context.dialog.fields.find(n => n.tag === "button" && n.textContent === "只读预览");
  await mergePreview.fire("click");
  assert.equal(calls.at(-1)[0], "personas/merge_preview");
  const previewRows = context.dialog.fields.at(-1);
  assert.ok(previewRows.textContent.includes("新事实"));
  const conflict = findNode(previewRows, n => n.tag === "select" && n.value === "target");
  assert.ok(conflict);
  conflict.fire("change", "manual");
  const note = findNode(previewRows, n => n.tag === "textarea" && n.textContent === "新事实");
  note.fire("input", "合并后完整事实");
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0], "personas/merge_apply");
  assert.equal(calls.at(-1)[1].confirm, true);
  assert.equal(calls.at(-1)[1].revision, "digest-1");
  assert.equal(calls.at(-1)[1].scope, "old-scope");
  assert.equal(calls.at(-1)[1].actions.find(a => a.id === "memories:1").values.full_text, "合并后完整事实");
  assert.ok(ids.get("notice").textContent.includes("merge-fixture"));
  // Category filtering and the original keyword filter intersect without changing JSON.
  ui.state.config={schema:[
    {key:"memory",label:"分层记忆",fields:[
      {key:"enabled",label:"启用记忆",description:"启用记忆系统",type:"boolean",default:true},
      {key:"ordinary_days",label:"琐事保留",description:"短期记忆保留天数",type:"integer",default:3}]},
    {key:"habits",label:"习惯印象",fields:[
      {key:"enabled",label:"记录习惯",description:"归纳多日重复行为",type:"boolean",default:true}]},
    {key:"models",label:"模型分工",fields:[
      {key:"memory_provider",label:"记忆模型",description:"记忆提取",type:"string",default:"mock"}]},
    {key:"social",label:"独立人格与表达",fields:[
      {key:"style_prompt",label:"表达风格规范",description:"文风规则",type:"string",widget:"textarea",default:"自然"},
      {key:"negative_examples",label:"自定义风格反例",description:"反例编辑",type:"array",widget:"json",default:[]}]},
    {key:"dota",label:"Dota 2 数据工具",fields:[
      {key:"knowledge_auto_sync",label:"自动构建版本化英雄与装备资料",description:"版本资料",type:"boolean",default:true},
      {key:"skill_aliases",label:"自定义技能别名",description:"技能别名",type:"object",widget:"json",default:{}}]}
  ],backups:[]};
  ui.state.draft={memory:{enabled:true,ordinary_days:7},habits:{enabled:true},models:{memory_provider:"mock"},
    social:{style_prompt:"自然",negative_examples:[]},dota:{knowledge_auto_sync:true,skill_aliases:{}}};
  const draft=copy(ui.state.draft);
  ui.state.configCategory="";
  ui.drawConfig();
  let p=ids.get("page");
  const picker=findNode(p,n=>n.tag==="select"&&n.textContent.includes("全部模块"));
  const search=findNode(p,n=>n.tag==="input"&&n.placeholder==="搜索模块、分区、功能…");
  assert.ok(picker&&search);
  search.fire("input","记忆");
  assert.ok(p.textContent.includes("memory.enabled")&&p.textContent.includes("models.memory_provider"));
  picker.fire("change","memory");
  assert.ok(p.textContent.includes("memory.enabled")&&!p.textContent.includes("models.memory_provider"));
  assert.ok(!p.textContent.includes("habits.enabled"));
  search.fire("input","");
  assert.ok(p.textContent.includes("habits.enabled")&&p.textContent.includes("memory.enabled"));
  search.fire("input","琐事");
  assert.ok(p.textContent.includes("memory.ordinary_days")&&!p.textContent.includes("memory.enabled"));
  picker.fire("change","system");
  assert.ok(p.textContent.includes("没有匹配的配置字段"));
  picker.fire("change","");
  search.fire("input","");
  assert.ok(p.textContent.includes("memory.enabled")&&p.textContent.includes("models.memory_provider"));
  assert.deepEqual(copy(ui.currentConfig()),draft);
  picker.fire("change","persona");
  search.fire("input","反例");
  assert.ok(p.textContent.includes("social.negative_examples")&&!p.textContent.includes("dota.skill_aliases"));
  const rule=[{scene:"casual",user:"困",avoid:"守着",prefer:"晚安"}];
  findNode(p,n=>n.tag==="button"&&n.textContent==="新增条目").fire("click");
  const neg=findNode(p,n=>n.className==="structured-row");
  const edit=(root,title,value)=>findNode(root,n=>n.className==="form-line"&&n.children[0].textContent===title).children[1].fire("input",value);
  edit(neg,"用户","困");edit(neg,"反例","守着");edit(neg,"推荐表达","晚安");
  assert.deepEqual(copy(ui.currentConfig().social.negative_examples),rule);
  search.fire("input","");
  picker.fire("change","knowledge");
  search.fire("input","技能别名");
  assert.ok(p.textContent.includes("dota.skill_aliases")&&!p.textContent.includes("dota.knowledge_auto_sync"));
  const aliases={antimage_mana_break:["烧蓝"]};
  findNode(p,n=>n.tag==="button"&&n.textContent==="新增条目").fire("click");
  const aliasRow=findNode(p,n=>n.className==="structured-row");
  edit(aliasRow,"技能代码","antimage_mana_break");edit(aliasRow,"别名","烧蓝");
  assert.deepEqual(copy(ui.currentConfig().dota.skill_aliases),aliases);
  assert.deepEqual(copy(ui.currentConfig().memory),draft.memory);
  // The new pages separate facts and opinions, use a whitelisted citation link,
  // and show an audit state without forwarding private text into the UI.
  await ui.renderResearch(0);
  p=ids.get("page");
  assert.ok(p.textContent.includes("官方测试事实")&&p.textContent.includes("角色观点（非事实）"));
  assert.ok(findNode(p,n=>n.tag==="a"&&n.href==="https://store.steampowered.com/news/app/570/view/123"));
  assert.ok(p.textContent.includes("Steam 官方 RSS")&&p.textContent.includes("TimeoutError（请求超时）"));
  assert.ok(p.textContent.includes("本地职业比赛样本")&&p.textContent.includes("2 局有效职业样本"));
  assert.ok(p.textContent.includes("CS2 结构化赛事")&&p.textContent.includes("未接入"));
  await findNode(p,n=>n.tag==="button"&&n.textContent==="检测数据源").fire("click");
  assert.equal(calls.at(-1)[0],"action");
  assert.equal(calls.at(-1)[1].name,"research_probe");
  await ui.renderRelay(0);
  assert.ok(p.textContent.includes("刀塔群")&&p.textContent.includes("待确认"));
  assert.ok(p.textContent.includes("不展示私聊正文"));
  // Exercise real grouped routing, including an old leaf link, a return to
  // a remembered leaf, and the fixed-height independent sidebar scroll rule.
  const html=fs.readFileSync(path.join(__dirname,"../views/dashboard/index.html"),"utf8");
  const css=fs.readFileSync(path.join(__dirname,"../views/dashboard/style.css"),"utf8");
  const groupIds=[...html.matchAll(/data-module="([^"]+)"/g)].map(x=>x[1]);
  assert.equal(groupIds.length,6);
  assert.deepEqual(groupIds,Object.keys(ui.modules));
  const sidebarRule=css.match(/\.sidebar\s*\{([^}]+)\}/)[1];
  assert.match(sidebarRule,/height\s*:\s*100vh/);
  assert.match(sidebarRule,/overflow-y\s*:\s*auto/);
  assert.match(sidebarRule,/align-self\s*:\s*start/);
  assert.match(css,/#nav\s*\{[^}]*flex\s*:\s*0 0 auto/);
  const nav=document.getElementById("nav");
  const buttons=groupIds.map(k=>{const n=new NodeFixture("button");n["data-module"]=k;return n;});
  nav.replaceChildren(...buttons);
  await ui.pageChange("logs");
  assert.equal(ui.state.tab,"logs");
  assert.equal(buttons.find(n=>n["data-module"]==="operations")["aria-current"],"page");
  const tabs=ids.get("sectionTabs");
  assert.equal(tabs.hidden,false);
  assert.deepEqual(tabs.children.map(x=>x["data-tab"]),["usage","logs"]);
  assert.equal(tabs.children[1]["aria-pressed"],"true");
  await ui.openModule("overview");
  assert.equal(tabs.hidden,true);
  await ui.openModule("operations");
  assert.equal(ui.state.tab,"logs");
  assert.ok(ids.get("page").textContent.includes("独立日志"));
  await ui.pageChange("memory");
  assert.equal(buttons.find(n=>n["data-module"]==="people")["aria-current"],"page");
  assert.deepEqual(tabs.children.map(x=>x["data-tab"]),["users","groups","memory"]);
  assert.equal(tabs.children[2]["aria-pressed"],"true");
  // Render the exact published backend schema, edit a setting while filtered,
  // save the whole document, and follow both shortcuts from their real pages.
  const plugin=path.resolve(__dirname,"..");
  const real=JSON.parse(require("node:child_process").execFileSync(
    process.env.FIYU_TEST_PYTHON || "python", ["-c",
      "import json; from astrbot_plugin_fiyu_core.core.config import SCHEMA,defaults; print(json.dumps([SCHEMA, defaults()]))"],
    {cwd:path.dirname(plugin), encoding:"utf8"}));
  ui.state.config={schema:real[0],config:real[1],revision:"all-r1",backups:[]};
  ui.state.draft=copy(real[1]);
  ui.state.dirty=false;
  ui.state.configCategory="";
  ui.state.configSearch="";
  await ui.pageChange("config");
  p=ids.get("page");
  const groups=allNodes(p,n=>n.className==="panel config-group");
  const paths=allNodes(p,n=>n.className==="key").map(n=>n.textContent);
  assert.equal(groups.length,7);
  assert.equal(findNode(p,n=>n.className==="config-subnav").hidden,true);
  assert.equal(findNode(p,n=>n.className==="config-subnav").children.length,0);
  assert.deepEqual(paths.sort(),real[0].flatMap(g=>g.fields.filter(f=>!f.legacy).flatMap(f=>
    f.children?.length ? f.children.filter(c=>!c.backend || c.backend===f.default.backend)
      .map(c=>g.key+"."+f.key+"."+c.key) : [g.key+"."+f.key])).sort());
  assert.ok(paths.includes("budget.chat_daily_tokens")&&paths.includes("budget.aux_daily_tokens"));
  assert.ok(!paths.includes("budget.daily_tokens")&&!paths.includes("models.casual_provider")&&!paths.includes("models.deep_provider"));
  const categories=findNode(p,n=>n["aria-label"]==="配置模块分类");
  assert.equal(categories.children.length,8);
  categories.fire("change","conversation");
  assert.deepEqual(allNodes(p,n=>n.className==="config-section").map(n=>n.id),
    ["config-section-decision","config-section-reply","config-section-interrupt","config-section-sessions"]);
  const filter=findNode(p,n=>n.tag==="input"&&n.placeholder==="搜索模块、分区、功能…");
  filter.fire("input","reply.split_chars");
  assert.equal(allNodes(p,n=>n.className==="key").length,1);
  findNode(p,n=>n.type==="number").fire("input","420");
  await ui.saveConfig();
  const [route, saved]=calls.at(-1);
  assert.equal(route,"config/save");
  assert.equal(saved.revision,"all-r1");
  const edited=copy(real[1]); edited.reply.split_chars=420;
  assert.deepEqual(saved.config,edited);

  // The real backend schema describes child fields, their bounds, and the
  // same directory controls for global permissions, media and relay.
  const umo = "fixture-adapter:GroupMessage:group-1";
  ui.state.directory = {sessions:[{kind:"group",location:"group-1",umo,
    platform_id:"fixture-adapter",group_name:"蓝色鲸鱼群"}],
    users:[{id:"test-a",name:"小蓝",platform_id:"fixture-adapter"}]};
  ui.state.options.image_provider=[{id:"Qwen/wan2.7-image",label:"Qwen/wan2.7-image"}];
  ui.state.mediaStatus={items:[{kind:"image",status:"ready",source:"astrbot",origin:"https://maas.qianwenaiapi.com"}]};
  ui.state.configCategory=""; ui.state.configSearch="media.image";
  ui.drawConfig(); p=ids.get("page");
  assert.ok(findNode(p,n=>n.className==="config-subheading"&&n.textContent.includes("绘图与编辑")));
  const groupField=findNode(p,n=>n["data-field"]==="media.image.allowed_groups");
  const groupSearch=findNode(groupField,n=>n.type==="search");
  const groupSelect=findNode(groupField,n=>n.tag==="select");
  groupSearch.fire("input","蓝色鲸鱼");
  assert.ok(groupSelect.textContent.includes("蓝色鲸鱼群 · group-1"));
  groupSelect.fire("change",umo);
  assert.deepEqual(copy(ui.state.draft.media.image.allowed_groups),[umo]);
  const manual=findNode(groupField,n=>n.tag==="textarea");
  manual.value="custom-group";
  findNode(groupField,n=>n.tag==="button"&&n.textContent==="添加").fire("click");
  assert.deepEqual(copy(ui.state.draft.media.image.allowed_groups),[umo,"custom-group"]);
  assert.ok(findNode(groupField,n=>n.className==="selection-chip"&&n.textContent.includes("custom-group")));
  const timeoutField=findNode(p,n=>n["data-field"]==="media.image.timeout_seconds");
  const timeout=findNode(timeoutField,n=>n.type==="number");
  assert.equal(timeout.max,300);
  assert.ok(timeoutField.textContent.includes("范围 5 ～ 300"));
  const help=findNode(timeoutField,n=>n.className==="help-trigger");
  assert.equal(help.textContent,"?");
  assert.ok(allNodes(p,n=>n.className==="help-trigger").every(n=>!n.title),
    "help buttons must not display a competing native title tooltip");
  const helpBubble=findNode(timeoutField,n=>n.role==="tooltip"&&n.textContent.includes("超时后不自动重复"));
  assert.ok(helpBubble);
  assert.equal(help["aria-describedby"],helpBubble.id);
  assert.equal(help["aria-label"],"查看配置说明");
  help.fire("mouseenter");
  help.fire("focus");
  help.fire("click");
  assert.equal(help["aria-expanded"],"true");
  help.events.keydown({key:"Escape"});
  assert.equal(help["aria-expanded"],"false");
  timeout.fire("input","300");
  assert.equal(ui.currentConfig().media.image.timeout_seconds,300);
  timeout.fire("input","301");
  assert.throws(()=>ui.currentConfig(),/media\.image\.timeout_seconds/);
  timeout.fire("input","300");
  const provider=findNode(p,n=>n["data-field"]==="media.image.provider");
  findNode(provider,n=>n.tag==="select").fire("change","Qwen/wan2.7-image");
  assert.equal(ui.currentConfig().media.image.provider,"Qwen/wan2.7-image");
  // Searching text hidden behind the help icon still finds the field.
  findNode(p,n=>n.placeholder==="搜索模块、分区、功能…").fire("input","超时后不自动重复");
  assert.ok(findNode(p,n=>n["data-field"]==="media.image.timeout_seconds"));

  // The two backend slots are independent. A legacy native ASR selection
  // resolves to the native half of the switch without silently losing it.
  ui.state.options.tts_provider=[{id:"host-voice",label:"Host TTS"}];
  ui.state.options.stt_host_provider=[{id:"host-asr",label:"Host ASR"}];
  ui.state.options.stt_native_provider=[{id:"Qwen/fun-asr-flash-2026-06-15",label:"Native ASR"}];
  ui.state.options.media_credential_provider=[{id:"Qwen/chat",label:"Qwen · 官方地址"}];
  ui.state.configSearch="media.tts"; ui.drawConfig();
  p=ids.get("page");
  const mediaField = path => findNode(p,n=>n["data-field"]===path);
  const switchBackend = (kind,name) => findNode(mediaField("media."+kind+".backend"),
    n=>n.tag==="button"&&n.textContent===name).fire("click");
  findNode(mediaField("media.tts.provider"),n=>n.tag==="select").fire("change","host-voice");
  assert.ok(!mediaField("media.tts.native_voice"));
  switchBackend("tts","插件原生");
  assert.ok(!mediaField("media.tts.provider"));
  findNode(mediaField("media.tts.native_provider"),n=>n.tag==="select").fire("change","Qwen/chat");
  findNode(mediaField("media.tts.native_model"),n=>n.tag==="select").fire("change","cosyvoice-v3.5-plus");
  findNode(mediaField("media.tts.native_voice"),n=>n.tag==="input").fire("input","designed-voice-id");
  switchBackend("tts","AstrBot");
  assert.equal(findNode(mediaField("media.tts.provider"),n=>n.tag==="select").value,"host-voice");
  assert.ok(!mediaField("media.tts.native_voice"));
  switchBackend("tts","插件原生");
  assert.equal(findNode(mediaField("media.tts.native_voice"),n=>n.tag==="input").value,"designed-voice-id");
  assert.equal(ui.currentConfig().media.tts.native_model,"cosyvoice-v3.5-plus");
  assert.equal(ui.currentConfig().media.tts.provider,"host-voice");
  assert.equal(findNode(mediaField("media.tts.backend"),n=>n.textContent==="插件原生"&&n.tag==="button")["aria-pressed"],"true");

  ui.state.draft.media.stt.backend="auto";
  ui.state.draft.media.stt.provider="Qwen/fun-asr-flash-2026-06-15";
  ui.state.mediaStatus.items.push({kind:"stt",backend:"native",selection:"Qwen/fun-asr-flash-2026-06-15",status:"ready"});
  ui.state.configSearch="media.stt"; ui.drawConfig(); p=ids.get("page");
  assert.equal(findNode(mediaField("media.stt.native_provider"),n=>n.tag==="select").value,"Qwen/fun-asr-flash-2026-06-15");
  assert.ok(!mediaField("media.stt.provider"));
  switchBackend("stt","AstrBot");
  assert.equal(findNode(mediaField("media.stt.provider"),n=>n.tag==="select").value,"");
  findNode(mediaField("media.stt.provider"),n=>n.tag==="select").fire("change","host-asr");
  switchBackend("stt","插件原生");
  assert.equal(ui.currentConfig().media.stt.backend,"native");
  assert.equal(ui.currentConfig().media.stt.provider,"host-asr");
  assert.equal(ui.currentConfig().media.stt.native_provider,"Qwen/fun-asr-flash-2026-06-15");

  ui.state.configSearch="media.omni"; ui.drawConfig(); p=ids.get("page");
  const videoMax=findNode(mediaField("media.omni.video_max_mb"),n=>n.type==="number");
  assert.equal(videoMax.value,150);
  assert.equal(videoMax.max,300);
  videoMax.fire("input","150");
  findNode(mediaField("media.omni.video_resolution"),n=>n.tag==="select").fire("change","720");
  assert.equal(ui.currentConfig().media.omni.video_max_mb,150);
  assert.equal(ui.currentConfig().media.omni.video_resolution,720);
  // Searching a hidden field exposes the switch, not the inactive field.
  ui.state.draft.media.tts.backend="astrbot";
  ui.state.configSearch="media.tts.native_voice"; ui.drawConfig(); p=ids.get("page");
  assert.ok(mediaField("media.tts.backend"));
  assert.ok(!mediaField("media.tts.native_voice"));
  switchBackend("tts","插件原生");
  assert.ok(mediaField("media.tts.native_voice"));

  findNode(p,n=>n.placeholder==="搜索模块、分区、功能…").fire("input","access.private_users");
  const usersField=findNode(p,n=>n["data-field"]==="access.private_users");
  assert.ok(findNode(usersField,n=>n.tag==="select").textContent.includes("小蓝 · test-a"));
  findNode(usersField,n=>n.tag==="select").fire("change","test-a");
  assert.deepEqual(copy(ui.currentConfig().access.private_users),["test-a"]);
  // Restore only the synthetic draft for the independent preset test below.
  ui.state.draft=copy(edited); ui.state.dirty=false; ui.state.configSearch="";
  ui.state.config.presets = {questions: {decision: {ordinary_check_probability: 0, dynamic_enabled: false}}};
  ui.drawConfig();
  const presetsButton = findNode(ids.get("page"), n => n.tag==="button" && n.textContent==="场景预设与会话覆盖");
  await presetsButton.fire("click");
  const scenarioScope = field("保存 / 应用范围");
  const selectedScope = ui.state.sessions[0].scope;
  scenarioScope.fire("change", selectedScope);
  field("选择预设").fire("change", "questions");
  assert.ok(context.dialog.fields.some(x=>x.textContent.includes("当前草稿生效值")));
  await context.dialog.submit();
  assert.equal(ui.state.draft.sessions.overrides[selectedScope].decision.ordinary_check_probability, 0);
  assert.equal(ui.state.draft.decision.ordinary_check_probability, edited.decision.ordinary_check_probability);
  assert.deepEqual(copy(ui.state.draft.access), edited.access);
  await ui.saveConfig();
  assert.equal(calls.at(-1)[1].config.sessions.overrides[selectedScope].decision.dynamic_enabled, false);

  for(const [tab,caption,category,section] of [
    ["research","前往配置","memory","research"],["relay","前往转达配置","access","relay"]]) {
    await ui.pageChange(tab);
    await findNode(ids.get("page"),n=>n.tag==="button"&&n.textContent===caption).fire("click");
    assert.equal(ui.state.configCategory,category);
    assert.equal(ui.state.configSearch,"");
    assert.ok(findNode(ids.get("page"),n=>n.id==="config-section-"+section));
  }
  // Group directory: one stable UMO across personas, display names propagated
  // back into all session selectors, and a single revision-checked name edit.
  await ui.pageChange("groups");
  p=ids.get("page");
  const groupCards=allNodes(p,n=>n.className==="group-card");
  assert.equal(groupCards.length,2);
  const primary=groupCards.find(n=>n["data-group-umo"]===primaryUMO);
  assert.ok(primary.textContent.includes("小鲸群")&&primary.textContent.includes("old-fish")&&primary.textContent.includes("已授权"));
  assert.ok(groupCards[1].textContent.includes("刀塔群"));
  await findNode(primary,n=>n.tag==="button"&&n.textContent==="查看群成员").fire("click");
  assert.ok(context.dialog.title.includes("小鲸群"));
  const memberSearch=findNode({children:context.dialog.fields},n=>n.placeholder==="搜索群友名称 / ID");
  memberSearch.fire("input","小蓝");
  await findNode({children:context.dialog.fields},n=>n.tag==="button"&&n.textContent==="查询").fire("click");
  // Both old and new personas appear in the data for one member.
  const memberBody=context.dialog.fields.at(-1);
  assert.ok(memberBody.textContent.includes("小蓝")&&memberBody.textContent.includes("old-fish"));
  findNode(primary,n=>n.tag==="button"&&n.textContent==="修改名称").fire("click");
  field("自定义显示名称").fire("input","鲸鱼新名字");
  await context.dialog.submit();
  assert.deepEqual(calls.at(-1),["groups/save",{umo:primaryUMO,name:"鲸鱼新名字",revision:"group-r1"}]);
  assert.equal(allNodes(p,n=>n.className==="group-card").length,2);
  assert.ok(ui.scopeName(scope).includes("鲸鱼新名字")&&ui.scopeName("old-fish-scope").includes("鲸鱼新名字"));
  assert.ok(ui.directoryOptions("groups").some(v=>v.value===primaryUMO&&v.label.includes("鲸鱼新名字")));
  await ui.pageChange("users");
  assert.ok(ids.get("page").textContent.includes("鲸鱼新名字"));
  await ui.pageChange("usage");
  p=ids.get("page");
  assert.ok(p.textContent.includes("今日独立 Token 预算")&&p.textContent.includes("后台已暂停"));
  const poolSelect=findNode(p,n=>n.tag==="select"&&n.textContent.includes("全部预算池"));
  assert.ok(p.textContent.includes("深度回答（历史）")&&p.textContent.includes("读空气"));
  await poolSelect.fire("change","auxiliary");
  // The handler changes page asynchronously; a fresh render verifies filtering.
  await ui.pageChange("usage");
  assert.ok(!p.textContent.includes("深度回答（历史）")&&p.textContent.includes("读空气"));
  extraProfiles=[{identity_id:"G-wx-fixture",uid:"wx-user",name:"微信用户",display_name:"",revision:3,
    platform:"weixin_oc",platform_id:"wx-bot",memberships:[],relationships:[],group_count:0,private_count:1}];
  await ui.pageChange("users");
  p=ids.get("page");
  const canonical=findNode(p,n=>n["data-user"]==="G-test-a");
  await findNode(canonical,n=>n.tag==="button"&&n.textContent==="关联已有账号").fire("click");
  field("关联账号").fire("change","G-wx-fixture");
  field("共同称呼").fire("input","蓝鲸");
  const checkLink=findNode({children:context.dialog.fields},n=>n.tag==="label"&&n.textContent.startsWith("已确认两个账号"));
  const shareLink=findNode({children:context.dialog.fields},n=>n.tag==="label"&&n.textContent.startsWith("共享两个已授权私聊"));
  checkLink.children[0].fire("change",true);
  shareLink.children[0].fire("change",true);
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0],"users/identity/link");
  assert.equal(calls.at(-1)[1].source,"G-wx-fixture");
  assert.equal(calls.at(-1)[1].target,"G-test-a");
  assert.equal(calls.at(-1)[1].share_private,true);
  assert.equal(calls.at(-1)[1].source_revision,3);
  let current=findNode(p,n=>n["data-user"]==="G-test-a");
  findNode(current,n=>n.tag==="button"&&n.textContent==="调整额度").fire("click");
  field("每日 Token 上限").fire("input","5000");
  await context.dialog.submit();
  assert.deepEqual(calls.at(-1),["users/identity/private_limit",{identity_id:"G-test-a",revision:"budget-r1",daily_tokens:5000}]);
  current=findNode(p,n=>n["data-user"]==="G-test-a");
  findNode(current,n=>n.tag==="button"&&n.textContent==="认知卡").fire("click");
  await findNode({children:context.dialog.fields},n=>n.tag==="button"&&n.textContent==="按现有记忆生成").fire("click");
  assert.equal(field("概述").value,"喜欢蓝鲸");
  assert.equal(calls.at(-1)[1].confirm,true);
  await context.dialog.submit();
  assert.equal(calls.at(-1)[0],"users/identity/profile");
  assert.equal(calls.at(-1)[1].action,"save");
  assert.equal(calls.at(-1)[1].sources[0].revision,2);
  ui.state.dirty=false;
  ui.state.config={schema:real[0],config:real[1],revision:"all-r1",backups:[]};
  ui.state.draft=copy(real[1]);
  ui.state.configCategory="";
  ui.state.configSearch="media.ffmpeg_directory";
  ui.state.mediaStatus.preprocessing={status:"idle",source:"system",ffmpeg:false,ffprobe:false,install_supported:true};
  ui.drawConfig();
  await findNode(p,n=>n.tag==="button"&&n.textContent==="一键安装").fire("click");
  assert.deepEqual(calls.at(-1),["media/dependencies/install",{confirm:true}]);
  assert.ok(p.textContent.includes("插件安装版")&&p.textContent.includes("FFprobe 可用"));
  // v0.3.8: static flow preserves a draft; presets capture that draft independently.
  ui.state.dirty=false;
  ui.state.configCategory="conversation";ui.state.configSearch="";
  await ui.pageChange("config");
  p=ids.get("page");
  const cooldown=()=>findNode(findNode(p,n=>n["data-field"]==="decision.attention_cooldown_seconds"),n=>n.type==="number");
  cooldown().fire("input","33");
  await findNode(p,n=>n.tag==="button"&&n.textContent==="处理流程").fire("click");
  assert.ok(p.textContent.includes("结束冷却 33 秒"));
  await findNode(p,n=>n.className?.includes("flow-node")&&n.textContent.includes("关注窗口 / 冷却 / 动态采样")).fire("click");
  assert.equal(String(findNode(findNode({children:context.dialog.fields},n=>n["data-field"]==="decision.attention_cooldown_seconds"),n=>n.type==="number").value),"33");
  assert.equal(ui.state.editMode,"flow");
  ids.get("dialog").open=false;
  context.dialog.options.onClose?.();
  await findNode(p,n=>n.tag==="button"&&n.textContent==="列表配置").fire("click");
  await ui.state.uiWrite;
  assert.equal(String(cooldown().value),"33");
  await findNode(p,n=>n.tag==="button"&&n.textContent==="场景预设与会话覆盖").fire("click");
  field("名称").fire("input","测试自建预设");
  await findNode({children:context.dialog.fields},n=>n.tag==="button"&&n.textContent==="将当前配置另存为预设").fire("click");
  assert.equal(calls.at(-1)[0],"config/presets/action");
  assert.equal(calls.at(-1)[1].draft.decision.attention_cooldown_seconds,33);
  assert.notEqual(ui.state.config.config.decision.attention_cooldown_seconds,33);
  cooldown().fire("input","45");
  await findNode(p,n=>n.tag==="button"&&n.textContent==="场景预设与会话覆盖").fire("click");
  field("选择预设").fire("change","custom-preset");
  await context.dialog.submit();
  assert.equal(ui.state.draft.decision.attention_cooldown_seconds,33);
  await ui.saveConfig();
  ui.state.filters.usage={days:15,pool:""};
  await ui.pageChange("usage");
  assert.equal(allNodes(p,n=>String(n.className).split(" ").includes("usage-day")).length,15);
  const lastDay=allNodes(p,n=>String(n.className).split(" ").includes("usage-day")).at(-1);
  lastDay.fire("click");
  assert.ok(context.dialog.fields.some(n=>n.textContent.includes("1,040")));
  // Same identity, two persona-separated cards and stable write target.
  extraProfiles.push({identity_id:"G-two",name:"双人格测试",uid:"two",revision:1,platform:"qq_official",
    memberships:[],relationships:[{persona:"fish"},{persona:"old-fish"}],profiles:[
      {persona:"fish",revision:1,summary:"第一张卡",card:{}},{persona:"old-fish",revision:2,summary:"第二张卡",card:{}}]});
  await ui.pageChange("users");
  const two=findNode(p,n=>n["data-user"]==="G-two");
  findNode(two,n=>n.tag==="button"&&n.textContent==="认知卡").fire("click");
  assert.equal(field("概述").textContent,"第一张卡");
  findNode({children:context.dialog.fields},n=>n.tag==="button"&&n.textContent==="old-fish").fire("click");
  assert.equal(field("概述").textContent,"第二张卡");
  await context.dialog.submit();
  assert.equal(calls.at(-1)[1].persona,"old-fish");
  // Sticker page exposes admin-only preview/actions without changing collection settings.
  await ui.pageChange("stickers");
  assert.ok(p.textContent.includes("蓝鲸笑哭"));
  await findNode(p,n=>n.tag==="button"&&n.textContent==="锁定").fire("click");
  assert.ok(p.textContent.includes("解锁"));
  findNode(p,n=>n.tag==="button"&&n.textContent==="删除").fire("click");
  await context.dialog.submit();
  assert.ok(calls.at(-1)[1].blocked);
  assert.ok(p.textContent.includes("还没有符合条件的收藏"));
  console.log("Dashboard: existing flows plus cross-platform link, personal quota, profile preview/save and dependency installation controls passed.");
}
main().catch(e => { console.error(e); process.exitCode = 1; });
