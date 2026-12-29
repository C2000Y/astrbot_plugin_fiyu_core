// Focused v0.3.6 UI-01, UI-02, and PERSON-01 dashboard tests (zero dependencies).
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
    this.style = {};
  }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  set textContent(v) { this.text = String(v); this.children = []; }
  get dataset() {
    return Object.fromEntries(Object.entries(this).filter(([k]) => k.startsWith("data-")).map(([k, v]) => [k.slice(5), v]));
  }
  get classList() {
    return {
      toggle: (name, on) => {
        const classes = new Set((this.className || "").split(/\s+/).filter(Boolean));
        if (on) classes.add(name); else classes.delete(name);
        this.className = [...classes].join(" ");
      },
    };
  }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.text = ""; this.children = children; }
  addEventListener(k, fn) { this.events[k] = fn; }
  setAttribute(k, v) { this[k] = v; }
  removeAttribute(k) { delete this[k]; }
  querySelectorAll(selector) {
    if (selector === "button[data-module]") return this.children.filter(n => n.tag === "button" && n["data-module"]);
    return [];
  }
  setCustomValidity(v) { this.validationMessage = v; }
  fire(k, v) {
    if (k === "change" && this.type === "checkbox") this.checked = v;
    else if (v !== undefined) this.value = v;
    return this.events[k]?.({ target: this, preventDefault() {} });
  }
}

const ids = new Map();
const document = {
  documentElement: { clientWidth: 1024, clientHeight: 768 },
  getElementById(id) { if (!ids.has(id)) ids.set(id, new NodeFixture("div")); return ids.get(id); },
  createElement(tag) { return new NodeFixture(tag); },
  createTextNode(text) { return new NodeFixture("#text", String(text)); },
};
const copy = x => JSON.parse(JSON.stringify(x));
const calls = [];
let failOverview = false;
let resolveProbe = null;

const bridge = {
  async apiGet(p) {
    if (p === "overview" || p === "external_data") {
      if (failOverview) throw new Error("模拟网络超时");
      return {
        version: "0.3.6", mode: "active", today: "2026-11-27",
        budgets: { chat: { used: 10, limit: 1000, reserved: 0, remaining: 990 }, auxiliary: { used: 20, limit: 500, reserved: 0, remaining: 480 } },
        totals: { today: { received: 5, replied: 2, sent_parts: 2 }, memories: { active: 3, archived: 0, expired: 0 }, styles: { approved: 1, pending: 0 } },
        usage: { tokens: 30 }, actions: {},
        dota: { state: "同步成功", date: "2026-11-27", sources: {} },
        dota_knowledge: { state: "已发布", patch: "7.42" },
        dota_samples: [],
        decision_usage:{attention:{calls:2,input_other:30,input_cached:20,output:8,replies:1}},
        chat_history:{days:7,assets:2,bytes:1024,cap_mb:512,memory_pending:[{scope:"sc1",kind:"private",pending:3,oldest:1795500000}]},
        opendota_quota:{windows:{hour:{used:11,limit:60,background:11,foreground:0}},server:{remaining_hour:[49,Date.now()/1000+60]}},
        dota_public:{count:10,parsed_lane_matches:2,purchase_matches:1,checked_at:"测试时间",last_error:""},
      };
    }
    if (p === "sessions") return { items: [] };
    if (p === "directory") return { sessions: [], users: [] };
    if (p === "media/status") return {
      items: [{ kind: "image", status: "ready", backend: "native", provider: "Qwen/wan2.7-image" }],
      jobs: [],
      preprocessing: { source: "manual", ffmpeg: true, ffprobe: false, status: "idle", message: "", install_supported: true },
    };
    if (p === "users/identities") return {
      items: [{
        identity_id: "G000000000000000000000001", uid: "u1", name: "小蓝", display_name: "", revision: 2,
        platform: "qq_official", platform_id: "bot1", custom_aliases: [], historical_aliases: [],
        membership_count: 1, group_count: 1, private_count: 0, blocked_count: 0,
        memberships: [{ scope: "sc1", uid: "u1", ref: "Uaaa", name: "小蓝", display_name: "", interactions: 5, habit_opt_in: false, blocked: 0 }],
        relationships: [{ persona: "fish", revision: 1, role: "member", affinity: 60, familiarity_override: "auto", familiarity: "一般", interactions: 5, recent_interactions: 2, membership_count: 1 }],
        profiles: [{
          persona: "fish", revision: 3, summary: "喜欢蓝鲸", first_impression: "热心的朋友",
          card: { facts: ["喜欢蓝鲸"], interests: ["Dota"], interaction_style: "轻松", impression: "聊得来" },
          history: [{ at: 1780000000, change: "发现喜欢 Dota", source_ids: [1, 2] }],
          pending: { summary: "新待审核预览", change_note: "补充了新爱好", sources: [{ id: 1, revision: 1 }] },
          versions: [{ summary: "旧版本" }], source_ids: [{ id: 1, revision: 1 }], stale: false,
        }],
      }],
    };
    throw new Error("unexpected GET " + p);
  },
  async apiPost(p, body) {
    calls.push([p, copy(body)]);
    if (p === "media/test") {
      return await new Promise(resolve => { resolveProbe = resolve; });
    }
    return { ok: true };
  },
};

const context = vm.createContext({ atob, document, Node: NodeFixture, window: { AstrBotPluginView: bridge }, console, confirm: () => true });
const source = fs.readFileSync(path.join(__dirname, "../views/dashboard/app.js"), "utf8");
const beforeBoot = source.indexOf('$("nav").addEventListener("click"');
vm.runInContext(source.slice(0, beforeBoot) + `
showDialog = (title, fields, submit, button, options={}) => { $("dialog").open = true; globalThis.dialog = {title, fields:[...(options.pinned||[]),...fields.filter(n=>n!==null&&n!==undefined)], submit, options}; };
globalThis.ui = { notice, shareConfig, state, pageChange, drawConfig, renderUsers, renderOverview };
`, context);

function allNodes(node, cond) {
  return [...(cond(node) ? [node] : []), ...node.children.flatMap(c => allNodes(c, cond))];
}
function findNode(node, cond) {
  return allNodes(node, cond)[0];
}

async function main() {
  const { ui } = context;
  for(const [source,expected] of require("./credential_cases.json")){
    assert.deepEqual(JSON.parse(ui.shareConfig(JSON.stringify({source}))),{source:expected});
  }
  ui.notice("password='private phrase'", "error");
  assert.equal(context.document.getElementById("notice").textContent,"[凭据已隐藏]");
  assert.throws(()=>ui.shareConfig('{"x":brokenfixture}'),e=>!e.message.includes("brokenfixture"));
  const shared=ui.shareConfig(JSON.stringify({api_key:"fixture-one",persona:{
    extra_prompt:"Bearer fixture-two",persona_id:"ok"},budget:{daily_tokens:100}}));
  assert.ok(!shared.includes("fixture-"));
  assert.equal(JSON.parse(shared).persona.persona_id,"ok");
  assert.equal(JSON.parse(shared).budget.daily_tokens,100);
  const plugin = path.resolve(__dirname, "..");
  const real = JSON.parse(require("node:child_process").execFileSync(
    process.env.FIYU_TEST_PYTHON || "python", ["-c",
      "import json; from astrbot_plugin_fiyu_core.core.config import SCHEMA,defaults; print(json.dumps([SCHEMA, defaults()]))"],
    { cwd: path.dirname(plugin), encoding: "utf8" },
  ));

  // 1. UI-02: Visual mode shows sub-block quick nav & clear sub-blocks; JSON actions ONLY in JSON mode.
  ui.state.config = { schema: real[0], config: real[1], revision: "r1", backups: [], presets: { questions: { decision: { ordinary_check_probability: 0 } } } };
  ui.state.draft = copy(real[1]);
  ui.state.mediaStatus = {
    items: [{ kind: "image", status: "ready", backend: "native", provider: "Qwen/wan2.7-image" }],
    preprocessing: { source: "manual", ffmpeg: true, ffprobe: false, status: "failed", message: "过时错误", install_supported: true },
  };
  ui.state.configCategory = "persona";
  ui.state.editMode = "form";
  ui.drawConfig();
  let p = ids.get("page");
  // JSON actions must NOT appear in visual mode
  for (const forbidden of ["复制完整 JSON", "导入 JSON 文件", "导出 JSON", "加载默认草稿"]) {
    assert.ok(!findNode(p, n => n.tag === "button" && n.textContent === forbidden), "JSON button leaked into visual mode: " + forbidden);
  }
  // Sub-block quick nav and 口头禅冷却 sub-block must be present with clear description
  const subnav = findNode(p, n => n.className === "config-subnav");
  assert.ok(subnav && subnav.textContent.includes("口头禅冷却"));
  const phraseBlock = findNode(p, n => n["data-subblock"] === "social_phrase");
  assert.ok(phraseBlock && phraseBlock.textContent.includes("减少最近发言中的重复表达"));
  assert.ok(phraseBlock.textContent.includes("social.phrase_control") && phraseBlock.textContent.includes("social.phrase_cooldown_minutes"));
  // Scenarios button is an independent top entry
  assert.ok(findNode(p, n => n.tag === "button" && n.textContent === "场景预设与会话覆盖"));

  // JSON has its own dialog; the current config view remains active.
  await findNode(p,n=>n.tag==="button"&&n.textContent==="JSON 编辑").fire("click");
  p = ids.get("page");
  assert.equal(ui.state.editMode,"form");
  assert.equal(context.dialog.title,"JSON 编辑");
  for (const required of ["复制 JSON", "导入 JSON", "导出 JSON", "加载默认草稿"]) {
    assert.ok(findNode({children:context.dialog.fields}, n => n.tag === "button" && n.textContent === required), "Missing JSON button: " + required);
  }
  const editor = findNode({children:context.dialog.fields}, n=>n.id==="jsonEditor");
  editor.value=JSON.stringify({persona:{extra_prompt:"oldFixture"}});
  let copied, downloaded;
  context.navigator={clipboard:{writeText:async value=>{copied=value;}}};
  vm.runInContext("exportText = value => capture(value)", Object.assign(context,{capture:value=>{downloaded=value;}}));
  const originalPost=bridge.apiPost;
  bridge.apiPost=async (p,body)=>{
    assert.equal(p,"config/share");
    assert.equal(body.config.persona.extra_prompt,"oldFixture");
    return {ok:true,config:{persona:{extra_prompt:"[凭据已隐藏]"}}};
  };
  const shareButton = name=>findNode({children:context.dialog.fields},n=>n.tag==="button"&&n.textContent===name);
  await shareButton("复制 JSON").fire("click");
  await shareButton("导出 JSON").fire("click");
  assert.equal(JSON.parse(copied).persona.extra_prompt,"[凭据已隐藏]");
  assert.equal(downloaded,copied);
  copied=downloaded=null;
  bridge.apiPost=async ()=>{throw new Error("offline");};
  await shareButton("复制 JSON").fire("click");
  await shareButton("导出 JSON").fire("click");
  assert.equal(copied,null);
  assert.equal(downloaded,null);
  assert.ok(editor.value.includes("oldFixture"));
  bridge.apiPost=originalPost;
  ids.get("dialog").open=false;

  // 2. UI-01: Async probe state transitions (yellow未检测 -> blue检测中 -> green连接成功), duplicate click guard, independent FFmpeg/FFprobe badges.
  ui.state.editMode = "form";
  ui.state.configCategory = "system";
  ui.state.configSearch = "";
  ui.drawConfig();
  p = ids.get("page");
  assert.ok(findNode(p, n => n["data-status"] === "success" && n.textContent === "FFmpeg 可用"));
  assert.ok(findNode(p, n => n["data-status"] === "failed" && n.textContent === "FFprobe 缺失"));
  const probeBtn = findNode(p, n => n.tag === "button" && n.textContent === "检测连接");
  const probePending = probeBtn.fire("click");
  assert.equal(probeBtn.disabled, true);
  assert.ok(findNode(p, n => n["data-status"] === "running" && n.textContent.includes("检测中")));
  resolveProbe({ probe: "reachable", http_status: 200 });
  await probePending;
  assert.equal(probeBtn.disabled, false);
  assert.ok(findNode(p, n => n["data-status"] === "success" && n.textContent === "连接成功"));

  // Single active tooltip: opening tooltip B dismisses tooltip A
  const tips = allNodes(p, n => n.className === "help-trigger");
  assert.ok(tips.length >= 2);
  tips[0].fire("click");
  assert.equal(tips[0]["aria-expanded"], "true");
  tips[1].fire("click");
  assert.equal(tips[1]["aria-expanded"], "true");
  assert.equal(tips[0]["aria-expanded"], "false");

  // Refresh error preserves previous valid overview data and displays stale banner
  await ui.pageChange("overview");
  assert.ok(ids.get("page").textContent.includes("今日收到消息"));
  assert.ok(ids.get("page").textContent.includes("今日读空气消耗"));
  assert.ok(ids.get("page").textContent.includes("全群续聊关注"));
  assert.ok(ids.get("page").textContent.includes("聊天档案与记忆进度"));
  assert.ok(ids.get("page").textContent.includes("今日模型用量"));
  assert.ok(!ids.get("page").textContent.includes("11 / 60"));
  failOverview = true;
  await ui.pageChange("overview");
  assert.ok(ids.get("page").textContent.includes("今日收到消息"));
  assert.ok(ids.get("page").textContent.includes("本次刷新失败") && ids.get("page").textContent.includes("已保留上次成功数据"));
  failOverview = false;
  await ui.pageChange("external");
  assert.ok(ids.get("page").textContent.includes("11 / 60"));
  assert.ok(ids.get("page").textContent.includes("高分排位 · 本地抽样"));

  // 3. PERSON-01: OC cognition card UI shows first impression, pending preview approve/reject, history, rollback
  await ui.pageChange("users");
  p = ids.get("page");
  assert.ok(!p.textContent.includes("有待审核预览"));
  findNode(p, n => n.tag === "button" && n.textContent === "认知卡").fire("click");
  const dlgText = context.dialog.fields.map(n => n.textContent).join("\n");
  assert.ok(dlgText.includes("初印象") && dlgText.includes("客观事实") && dlgText.includes("肥鱼主观印象"));
  assert.ok(dlgText.includes("发现喜欢 Dota") && dlgText.includes("新待审核预览"));
  await findNode({ children: context.dialog.fields }, n => n.tag === "button" && n.textContent === "审核通过并生效").fire("click");
  assert.equal(calls.at(-1)[0], "users/identity/profile");
  assert.equal(calls.at(-1)[1].action, "approve_pending");

  console.log("Dashboard v0.3.6 (UI-01, UI-02, PERSON-01) tests passed.");
}

main().catch(e => { console.error(e); process.exitCode = 1; });
