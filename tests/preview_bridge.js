/* Offline-only data bridge for the standalone WebUI preview. No fetch, no credentials. */
(() => {
  const fixture=window.__FIYU_PREVIEW_FIXTURE__;
  delete window.__FIYU_PREVIEW_FIXTURE__;
  const copy=value=>JSON.parse(JSON.stringify(value));
  const defaults=copy(fixture.config);
  let config=copy(defaults), revision=1, prefs={}, action=null;
  config.access.mode="active";
  config.access.allowed_groups=["mock-group"];
  config.models.chat_provider="demo-chat";
  config.models.decision_provider="demo-decision";
  try {prefs=JSON.parse(localStorage.getItem("fiyu-preview-0311-prefs")||"{}");}catch(_){prefs={};}
  const session={scope:"mock-scope",kind:"group",location:"mock-group",platform:"qq_official",platform_id:"mock-bot",persona:"大肥鱼-独立",group_name:"测试群",umo:"mock-bot:GroupMessage:mock-group"};
  const people=["小蓝","小白","小绿"].map((name,i)=>({identity_id:"mock-person-"+i,name,display_name:"",uid:"mock-user-"+i,platform:"qq_official",revision:1,
    active_personas:["大肥鱼-独立"],active_personas_known:true,membership_count:2,group_count:2,private_count:0,blocked_count:0,
    memberships:[{...session,ref:"U-demo-"+i,uid:"mock-user-"+i,name}, {...session,scope:"mock-old-"+i,persona:"大肥鱼",ref:"U-demo-"+i,uid:"mock-user-"+i,name}],
    relationships:[{persona:"大肥鱼",familiarity:"一般",interactions:6,recent_interactions:0},{persona:"大肥鱼-独立",familiarity:"常聊",interactions:29+i,recent_interactions:16}],
    profiles:[{persona:"大肥鱼",revision:1,summary:"旧人格认知（示例）",card:{}},{persona:"大肥鱼-独立",revision:2,summary:"当前人格认知（示例）",card:{}}],bound_accounts:[]}));
  const option=[{id:"demo-chat",label:"测试主聊天 Provider"},{id:"demo-decision",label:"测试读空气 Provider"}];
  const dto=()=>({schema:fixture.schema,config:copy(config),platform_choices:fixture.platform_choices,revision:String(revision),backups:[],options:{chat_provider:option,decision_provider:option,memory_provider:option,embedding_provider:option,vision_provider:option},ui_preferences:copy(prefs),instance_id:"fiyu-offline-preview-0311",version:fixture.version});
  const empty={items:[],total:0};
  const demoThumb="data:image/svg+xml,"+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="240" height="150"><rect width="240" height="150" rx="12" fill="#334963"/><text x="120" y="80" text-anchor="middle" font-size="48" fill="#e3e7ec">◉_◉</text><text x="120" y="124" text-anchor="middle" font-size="20" fill="#e3e7ec">震惊（模拟图）</text></svg>');
  const sticker={id:"S0123456789abcdef",scope:session.scope,persona:session.persona,location:session.location,label:"震惊反应（示例）",score:85,
    reason:"可用于对意外结果、翻车或反常消息表达震惊。",tags:["震惊","质疑"],version:"2:preview",locked:false,suitable:true,authorized:true,available:true,
    thumbnail:demoThumb,size:80000,created:1796500000,scored:1796500000,rating:{purpose:"reaction",
      dimensions:{reaction:27,reuse:26,humor:16,clarity:8,preference:8},scenarios:["群友突然展示一项出人意料的操作时回应震惊","讨论发现前面的判断完全错误时表示惊讶"]}};
  const budgets={chat:{used:240000,limit:1000000,reserved:0,remaining:760000},auxiliary:{used:64000,limit:1000000,reserved:0,remaining:936000}};
  const providerNames={tinyfish:"TinyFish",tavily:"Tavily",exa:"Exa",firecrawl:"Firecrawl",baidu:"百度",bilibili:"B 站基础 API"};
  const windows=(p,prefix="")=>Object.fromEntries(["minute","hour","day"].map((w,i)=>[w,{
    used:[1,12,28][i],limit:p[prefix+w+"_limit"]||null}]));
  const web=()=>({enabled:config.tools.web_enabled,routes:config.web.routes,profile:"default",providers:
    Object.entries(config.web.providers).map(([id,p])=>({
      id,label:providerNames[id],enabled:p.enabled,configured:id!=="baidu",
      connection:!p.enabled?"disabled":id==="baidu"?"untested":"connected",requests_24h:28,average_ms:800,
      credential_source:id==="bilibili"?"public":id==="tinyfish"?"local":id==="baidu"?"missing":"astrbot",
      has_local_key:id==="tinyfish",auto_quota:["tavily","firecrawl"].includes(id)&&p.quota_mode==="auto",
      skip_reason:!p.enabled?"disabled":id==="baidu"?"missing_key":"",
      windows:windows(p),quota:id==="tinyfish"?{source:"local_free_windows",remaining_percent:96.7}:
        ["tavily","firecrawl"].includes(id)?{source:"provider_snapshot",remaining_percent:73.2,remaining:732,total:1000,unit:"credits",last_success:1796500000}:
        {source:"unknown",remaining_percent:null},
      ...(id==="tinyfish"?{fetch:{windows:windows(p,"read_"),quota:{source:"local_free_windows",remaining_percent:97.2}}}:{}),
      last_request:id==="baidu"?null:{status:"success",elapsed_ms:id==="tinyfish"?3120:800,ts:1796500000},
      costs_24h:id==="firecrawl"?[{unit:"credits",total:5}]:[]
    }))});
  const overview=()=>({version:fixture.version,mode:config.access.mode,today:"2026-12-03",totals:{today:{received:128,replied:24,sent_parts:35},memories:{active:72,archived:5,expired:2},styles:{approved:4,pending:1}},usage:{tokens:304000},budgets,queue:0,workers:0,
    chat_history:{days:7,assets:15,bytes:9000000,cap_mb:512,records:[{scope:session.scope,kind:"group",records:81,oldest:1796220000}]},
    billing_accounts:[{id:"mock",name:"示例服务商",enabled:true,state:action?.state==="done"?"正常":"未检查",unit:"CNY",kind:"balance",...(action?.state==="done"?{amount:12.27}:{})}],
    actions:action?{balance_check:action}:{}});
  const apiGet=async(path,q={})=>{
    if(path==="config")return dto();
    if(path==="config/defaults")return {config:copy(defaults)};
    if(path==="directory")return {sessions:[session],users:people.map(p=>({name:p.name,uid:p.uid,scope:session.scope,ref:p.memberships[0].ref}))};
    if(path==="sessions")return {items:[session]};
    if(path==="media/status")return {items:[],jobs:[]};
    if(path==="users/identities")return {items:copy(people.filter(p=>!q.q||p.name.includes(q.q))),ui_preferences:copy(prefs),instance_id:"fiyu-offline-preview-0311"};
    if(path==="overview")return overview();
    if(path==="external_data")return {today:"2026-12-06",dota:{state:"已关闭"},actions:{},web:web()};
    if(path==="web/status")return web();
    if(path==="action/status"&&action&&q.id===action.id){action={...action,state:"done",result:{state:"模拟查询完成"}};return copy(action);}
    if(path==="config/presets")return {items:[],modules:fixture.modules,session_modules:fixture.session_modules,templates:fixture.templates,revision:"preview"};
    if(path==="stickers")return {items:[copy(sticker)],total:1,sends:[],status:{count:1,limit:200,bytes:80000,cap_bytes:100000000,daily_evaluations:20,evaluated_today:1,queue:0}};
    if(path==="stickers/preview")return {image:demoThumb};
    if(["groups","groups/members","users","memories","memories/versions","styles","research","relay","logs"].includes(path))return copy(empty);
    if(path==="usage")return {today:"2026-12-03",budgets,items:[
      {day:"2026-12-03",provider:"demo-chat",module:"reply",budget_pool:"chat",calls:24,input_other:120000,input_cached:105000,output:15000,estimated:0},
      {day:"2026-12-03",provider:"demo-decision",module:"decision",budget_pool:"auxiliary",calls:32,input_other:40000,input_cached:22000,output:2000,estimated:0}]};
    throw Error("离线预览未实现此接口："+path);
  };
  const apiPost=async(path,body)=>{
    if(path==="ui/preferences"){
      prefs[body.key]=body.value;try{localStorage.setItem("fiyu-preview-0311-prefs",JSON.stringify(prefs));}catch(_){}
      return {ok:true};
    }
    if(path==="config/validate")return {config:copy(body.config)};
    if(path==="config/save"){
      if(body.revision!==String(revision))throw Error("模拟配置版本冲突");
      config=copy(body.config);revision++;return dto();
    }
    if(path==="web/provider/save"){
      if(body.revision!==String(revision))throw Error("模拟配置版本冲突");
      const provider=config.web.providers[body.provider];
      if(!provider)throw Error("未知供应商");
      Object.assign(provider,body.changes);revision++;
      return {ok:true,provider:copy(provider),revision:String(revision),backups:[]};
    }
    if(path==="action"&&body.name==="balance_check"){
      action={id:"preview-balance",name:"balance_check",state:"running"};return {ok:true,accepted:true,action:copy(action)};
    }
    if(path==="web/action"&&body.action==="refresh")
      return {ok:true,result:{status:"complete",results:[{provider:body.provider,status:"ok"}]},web:web()};
    if(path==="web/action"&&body.action==="probe")
      return {ok:true,result:{status:"success"},web:web()};
    if(path==="web/action")throw Error("离线预览不会接收密钥或发起真实联网请求。");
    throw Error("离线预览不会执行此操作："+path);
  };
  window.AstrBotPluginView={ready:async()=>{},apiGet,apiPost};
  // The production app is deliberately unmodified. Preview identity is visible
  // even when its own version and connection indicators change.
  document.title="Fiyu Core · 离线测试预览";
  const tag=document.createElement("div");tag.textContent="离线测试 · 模拟数据 · 不连接 AstrBot 或模型";
  tag.style.cssText="font:12px system-ui;padding:7px 14px;color:#a8c9e6;background:#172a40;border-bottom:1px solid #48637b;text-align:center";
  document.body.prepend(tag);
})();
