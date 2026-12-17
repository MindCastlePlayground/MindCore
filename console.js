'use strict';
const $ = id => document.getElementById(id)
const esc = v => String(v ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const time = s => new Date(s*1000).toLocaleString('zh-CN',{hour12:false})
const fixed = n => n.toFixed(2)
const modes = {none:'原文',before:'迁出前压缩',after:'接收后压缩'}
const statuses = {queued:'排队',running:'执行中',awaiting_permission:'等待授权',failed:'失败',completed:'完成',cancelled:'已取消'}
const relation = {'shared-storage':'同格式','cross-storage':'跨存储','separate-homes':'独立存储','manual-file':'手动文件',clone:'克隆',unverified:'待核实'}
const tf=$('transfer').elements, qf=$('pool').elements, rf=$('return').elements
const empty = s => '<p class="empty">'+esc(s)+'</p>'
const chip = (s,c='') => '<span class="chip '+c+'">'+esc(s)+'</span>'
const tbl=(h,rows)=>'<table><thead><tr>'+h.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>').join('')+'</tbody></table>'
let state, active='move',busy=false
function notify(text,error=false) {
  $('alert').className='route-info'+(error?' notice':'')
  $('alert').textContent=text
  $('alert').hidden=!text
}
async function api(action,body) {
  let r
  try {
    r=await fetch('/'+action,{method:body?'POST':'GET',headers:{'X-MindSkiff':'__NONCE__','Content-Type':'application/json'},body:body?JSON.stringify(body):undefined})
  } catch {
    throw Error('无法连接中控台。请检查终端中的服务是否仍在运行，再刷新页面。')
  }
  const json=await r.json()
  if(!r.ok)throw Error(json.message||'中控台连接已更新，请重新加载页面')
  return json
}
function showView() {
  const empty=state&&!Object.keys(state.clients).length
  $('noClients').hidden=!(empty&&['move','matrix','quota'].includes(active))
  document.querySelectorAll('section').forEach(s=>s.hidden=!state||s.id!==active)
  $('transfer').hidden=$('pool').hidden=!!empty
  if(empty)$('matrix').hidden=true
}
function tab(id) {
  active=id
  showView()
  document.querySelectorAll('nav button').forEach(b=>{
    b.setAttribute('aria-current',b.dataset.tab===id?'page':'false')
    if(b.dataset.tab===id)$('heading').textContent=b.textContent
  })
  if(state)notify('')
}
function estimate(overhead=0) {
  const w=+tf['context-window'].value, reserve=+tf['reserve-tokens'].value
  const room=w-reserve-overhead, compress=tf.compact.value!=='none'
  const windowField=tf['compact-window'], reservedField=tf['compact-reserve-tokens']
  windowField.placeholder=String(w)
  reservedField.placeholder=String(reserve)
  const modelWindow=windowField.value===''?w:+windowField.value
  const reserved=reservedField.value===''?reserve:+reservedField.value
  const output=+tf['compact-output'].value, input=modelWindow-reserved-output
  function capacity(id,n,total){
    $(id).style.width=(total>0?Math.max(0,Math.min(1,n/total))*100:0)+'%'
    return Math.max(0,n).toLocaleString()
  }
  $('capacity').parentElement.hidden=w<=0
  $('budget').textContent='历史可用 '+capacity('capacity',room,w)+' token。\n按 UTF-8 字节和记录开销保守估算。'+(overhead?'\n已预留材料格式与首问。':'')
  $('summaryBudget').textContent='每次摘要输入可用 '+capacity('summaryCapacity',input,modelWindow)+' token，含提示词。超长历史分块处理。'
  let error=''
  if($('budgetPanel').querySelector('input:invalid'))error='请检查窗口、预留、输出和条数，使用范围内的整数。'
  else if(room<=0)error=overhead?'窗口不足以容纳续聊预留、材料格式与首问。':'接收方窗口必须大于续聊预留。'
  else if(compress&&room<256)error='接收方至少要留出 256 token 的历史空间。'
  else if(compress&&input<864)error='每次摘要输入至少需要 864 token。请核对摘要窗口、系统预留和输出上限。'
  $('budgetError').hidden=!error
  $('budgetError').textContent=error
  return !error
}
function preview() {
  const a=tf.source.value,b=tf.target.value,m=tf.compact.value
  const route=state.routes.find(r=>r.source===a&&r.target===b)
  const context=route?.manual_context
  const allowed=route&&(route.relation!=='unverified'||!!context)
  const fileOnly=!!route?.source_file_condition
  const takeout=a==='gemini-app'
  const manual=route?.relation==='manual-file'
  tf.delivery.disabled=!manual&&!context
  tf.delivery.value=context?'manual-context':'manual-chat-file'
  $('start').textContent=context?'生成交接材料　→':manual?'生成交接文件　→':'迁移会话　→'
  $('addressMode').textContent=takeout?'从 Takeout 筛选':fileOnly?'按导出文件':a==='aider'?'按历史文件':'按会话 ID'
  $('sessionLabel').textContent=takeout?'Gemini 聊天 ID':fileOnly?'项目内的导出文件':a==='grok-app'?'Grok App 侧栏会话 ID':a==='grok-ide'?'Grok Build IDE 会话 ID':a==='grok-agents'?'Agents Window 会话 ID':'原会话 ID'
  tf.session.placeholder=takeout?'填写聊天链接中最后一段 ID':fileOnly?'例如 exports/chat.json':a==='grok-app'?'填写桌面会话 ID，和 CLI 的 ID 不同':a==='grok-ide'?'填写原项目的 composer ID':a==='grok-agents'?'填写 Agent Host 会话 ID':'粘贴原生会话 ID 或 Aider 文件标识'
  $('ability').className='route-info'+(allowed?'':' notice')
  $('ability').textContent=!allowed?'此方向尚未接入。可在能力矩阵中查看已有接口。':
    relation[route.relation]+' · '+(!route.return_mode?'只读迁出，无法自动写回原会话':route.return_mode==='append'?'可回原会话，保留原件并追加增量':'回迁增量进入原会话输入队列')
  if(a==='grok-bot'){
    $('sessionLabel').textContent='Grok Bot 侧栏 ID'
    tf.session.placeholder='填写单人聊天的侧栏 ID'
  }
  if(a==='grok-bot'&&!state.grokBotCache)
    $('ability').textContent='启动中控台时用 --grok-bot-cache 指定 sand-client-persistence 目录。'
  else if(takeout&&!state.geminiTakeout)
    $('ability').textContent='启动中控台时用 --gemini-takeout 指定本机的 MyActivity.json 文件。'
  else if(b==='void'&&!state.voidProfile)
    $('ability').textContent='写入 Void 需要独立配置。启动中控台时用 --void-home 指定该目录。'
  else if(b==='zcode'&&!state.zcodeProfile)
    $('ability').textContent='写入 ZCode 需要独立配置。启动中控台时用 --zcode-home 指定该目录。'
  else if(b==='workbuddy'&&!state.workbuddyProfile)
    $('ability').textContent='写入 WorkBuddy 需要独立配置。启动中控台时用 --workbuddy-home 指定该目录。'
  else if(b==='grok-app'&&!state.grokAppProfile)
    $('ability').textContent='写入 Grok App 需要独立配置。启动中控台时用 --grok-app-home 指定该目录。'
  else if(b==='grok-ide'&&!state.grokIdeProfile)
    $('ability').textContent='写入 Grok Build IDE 需要独立配置。启动中控台时用 --grok-ide-home 指定该目录。'
  else if(b==='grok-agents'&&!state.grokAgentsProfile)
    $('ability').textContent='请先用 --grok-agents-home 指定 Agents Window 的独立配置，再启动中控台。'
  else if(allowed){
    if(context)$('ability').textContent='仅生成本地明文文件。检查内容后，在新聊天中附上 context.txt 并发送首问。'+
      (context.return_mode?'可用 Gemini Takeout 回迁新增问答。':'只交接背景，无法自动回迁。')
    if(manual)$('ability').textContent='生成 chat.json，可在完整问答前保留一条摘要。请在已启用 VS Code Chat 的工作台手动导入。'+
      (route.return_mode?'回迁时请将续聊另存为项目内的 JSON。':'本次无法写回来源。')
    if(a==='grok-bot')$('ability').textContent+=' 仅迁出缓存中的文字，早期消息可能缺失。'
    const offline=[state.voidProfile&&[a,b].includes('void')&&'Void',
      state.grokAppProfile&&[a,b].includes('grok-app')&&'Grok App',
      state.grokIdeProfile&&[a,b].includes('grok-ide')&&'Grok Build IDE',
      state.grokAgentsProfile&&[a,b].includes('grok-agents')&&'Agents Window',
      state.workbuddyProfile&&[a,b].includes('workbuddy')&&'WorkBuddy',
      state.zcodeProfile&&[a,b].includes('zcode')&&'ZCode'].filter(Boolean)
    if(offline.length)$('ability').textContent+=(manual||context?'':'。')+'请先关闭使用独立配置的 '+offline.join(' 和 ')+' 窗口。'
    if(b==='workbuddy')$('ability').textContent+='随包运行时可按 ID 续聊，桌面列表显示待验证。'
    if(b==='grok-app')$('ability').textContent+='新项目须在应用里确认信任后才能执行任务。'
    if(a==='grok-app'&&state.grokAppProfile)$('ability').textContent+='仅与 CLI 历史一致的配对会话支持写回。'
    if((a==='grok-ide'&&state.grokIdeProfile)||(a==='grok-agents'&&state.grokAgentsProfile))$('ability').textContent+='回原 ID 需保留完整原生状态，只追加成对问答。'
    if(['grok-ide','grok-agents'].includes(b))$('ability').textContent+='可在完整问答前放一条摘要。摘要用于模型上下文，窗口显示待验证。'
    if(b==='grok-ide')$('ability').textContent+='请先在该配置中登记当前项目。'
    if(b==='zcode')$('ability').textContent+='指定模型后使用 high 推理级别，留空可稍后在客户端选模型。'
    if(takeout)$('ability').textContent+=(offline.length||manual||context?'':'。')+'只保存指定聊天的活动。导出记录可能遗漏或截短回复。'
    else if(fileOnly&&!manual)$('ability').textContent+= (offline.length||context?'':'。')+'仅支持 VS Code Chat 格式，TRAE Agent 和 SOLO 的历史尚未验证。'
  }
  const open=b.startsWith('opencode')
  $('modelLabel').hidden=!open&&!b.startsWith('codex')&&b!=='zcode'
  tf.model.required=open
  tf.model.disabled=$('modelLabel').hidden
  tf.model.placeholder=open?'填写 provider/model':b==='zcode'?'可选，填写 provider/model':'可留空，使用默认服务'
  const channel=tf['compact-provider']
  const acpOption=channel.querySelector('[value="agy-acp"]')
  const acpAvailable=!!(context||route)?.['compact_'+m]?.includes('agy-acp')
  const acp=channel.value==='agy-acp'
  acpOption.hidden=acpOption.disabled=!acpAvailable&&!acp
  const go=channel.value==='opencode-go'
  const hideBilling=m==='none'
  $('billing').hidden=hideBilling
  $('compactSettings').hidden=$('compactSettings').disabled=hideBilling
  tf['compact-provider'].disabled=tf['compact-model'].disabled=hideBilling
  const payer=m==='before'?a:b
  tf['compact-model'].required=m!=='none'&&(go||payer==='zcode'||payer==='workbuddy')
  tf['compact-model'].placeholder=go?'填写 Go 模型 ID':payer==='zcode'?'配置中的 provider/model':payer==='workbuddy'?'独立配置中的模型 ID':'沿用原生默认'
  const missing=m!=='none'&&allowed&&(!(context||route)['compact_'+m].includes(tf['compact-provider'].value)
    ||(!go&&payer==='zcode'&&!state.zcodeProfile)||(!go&&payer==='workbuddy'&&!state.workbuddyProfile))
  $('budgetHint').textContent=m==='none'?'不调用摘要模型。超过下方窗口预算时停止写入。':
    missing&&acpAvailable?'请明确选择 agy ACP 或 OpenCode Go。':
    missing&&acp?'当前压缩端无法使用 agy ACP，请重新选择推理渠道。':
    manual&&missing?'此端暂无原生压缩接口，请选择 OpenCode Go。':
    (m==='before'?'先在来源端生成摘要。':context?'先在本机暂存，再分块压缩成材料。':'接收后先暂存，再分块摘要。完整历史不会塞进新会话。')+
    (missing&&['grok-ide','grok-agents'].includes(payer)?(payer==='grok-ide'?'Grok Build IDE':'Agents Window')+' 暂无原生压缩接口，请选择 OpenCode Go。':
     missing?'此端暂无原生压缩接口，请另选推理渠道。':go?'正文将发给 OpenCode Go，消耗 Go 额度。':
     acp?'通过 agy ACP 压缩，使用本机 agy 登录账号的额度。':'使用 '+payer+' 的原生账号计费。')
  $('start').disabled=!estimate(manual&&m!=='none'?state.chatSummaryOverhead:context?.overhead)||!allowed||missing||busy
}
function renderMatrix() {
  const rows=state.routes.filter(r=>r.source===$('fromAgent').value)
  const verified=rows.filter(r=>r.desktop_replay)
  const delegated=rows.filter(r=>r.dispatch_desktop_replay)
  const replay=$('desktopReplay')
  const notes=[]
  if(verified.length)notes.push('<strong>桌面实测</strong> · '+verified.map(r=>
    esc(r.target)+' '+esc(r.desktop_replay.tested_version)+(r.relation==='unverified'?'（本机待配置）':'')).join('、')+
    '<br>完整历史和仅摘要两种模式均在独立配置下通过续聊、重启和回迁。')
  if(rows.some(r=>r.host_replay))notes.push('<strong>Codex Desktop</strong> · 完整历史和仅摘要均通过桌面应用的线程接口续聊并回迁，尚未验证窗口重启。')
  if(rows.some(r=>r.host_return_replay))notes.push('<strong>经 Aider 回迁</strong> · 迁出前压缩后，原线程和新分支均能答出新增内容。新增内容进入模型上下文，未逐条显示为聊天消息。')
  if(rows.some(r=>r.host_copy_replay))notes.push('<strong>经 DSH 回迁</strong> · Codex Desktop 的公开历史副本可在宿主逐条读取问答，已验证续聊。')
  if(rows.some(r=>r.host_live))notes.push('<strong>同一项目的 Codex 线程</strong> · 获授权后可由桌面应用投递至空闲线程。MindSkiff 负责收件。')
  if(delegated.length)notes.push('<strong>委派后可见</strong> · '+delegated.map(r=>
    esc(r.target)+' '+esc(r.dispatch_desktop_replay.tested_version)).join('、')+
    '<br>这些接收端可在同一条会话中查看后台新建和续接的两轮对话。仅验证了接收端，发起方仍需接入插件或 MCP。')
  replay.hidden=!notes.length
  replay.innerHTML=notes.join('<br>')
  $('routes').innerHTML=tbl(['接收方','流转','回原会话','新建','续接','原位投递','后台通道'],rows.map(r=>[
    r.target,r.manual_context?'手动附加文本':(r.source_file_condition&&!['unverified','manual-file'].includes(r.relation)?(r.source==='gemini-app'?'Takeout 及聊天 ID':'仅导出文件'):relation[r.relation])+
      (r.relation==='unverified'?'':['grok-ide','grok-agents'].includes(r.target)?' · 可带开头摘要':''),
    r.manual_context?.return_mode?(r.manual_context.return_mode==='append'?'Takeout 追加':'Takeout 排队'):
    ['grok-ide','grok-agents'].includes(r.source)&&r.return_mode?'仅追加完整问答':r.return_mode==='append'?'追加':r.return_mode?'排队':'—',r.new?'支持':'—',
    r.native_resume_by_id?'按 ID':r.resume?'按文件':'—',r.host_live?'绑定或桌面投递':r.live?'需绑定':'—',
    r.resume_model_condition==='opencode-go-only'?'Aider · 仅 Go':
    r.target==='zcode'?'ZCode · 独立配置与指定模型':r.target==='workbuddy'?'WorkBuddy · 随包运行时与独立配置':r.transport]))
}
function renderJobs() {
  const tasks=state.jobs, filter=$('filter').value.trim().toLowerCase()
  const ids=new Set(tasks.map(j=>j.job_id))
  const children=new Map(),groups=new Map()
  function put(map,k,v){if(!map.has(k))map.set(k,[]);map.get(k).push(v)}
  for(const j of tasks){
    if(ids.has(j.parent))put(children,j.parent,j)
    else put(groups,j.root||j.caller||'未指定主控',j)
  }
  function node(j) {
    const below=(children.get(j.job_id)||[]).map(node).join('')
    const s=statuses[j.status]||j.status
    if(!below&&![...Object.values(j),s,time(j.created)].join(' ').toLowerCase().includes(filter))return ''
    const info=[j.wake?'回调':j.mode,j.transport==='codex-app'?'Codex 桌面投递':j.transport,j.model,j.ack?'已收取':'',time(j.created)].filter(Boolean).map(esc).join(' · ')
    return '<details open><summary>'+esc(j.agent)+chip(s,j.status==='failed'?'warn':j.status==='completed'?'ok':'')+'</summary><p class="note">'+info+'</p><p class="note mono">'+esc(j.cwd)+'<br>任务 '+esc(j.job_id)+'<br>会话 '+esc(j.session_id)+'</p>'+below+'</details>'
  }
  $('tree').innerHTML=[...groups].map(([k,v])=>{
    const sub=v.map(node).join('')
    return sub?'<details open><summary><strong>'+esc(k)+'</strong></summary>'+sub+'</details>':''
  }).join('')||empty(filter?'没有匹配的任务':'尚未收到委派。通过 CLI 或 MCP 派发后在这里查看进度。')
  $('jobCount').textContent=tasks.length+' 项任务'
}
function renderQuota(){
  const known=new Set(state.pools.flatMap(p=>p.agents))
  $('unknown').textContent='用量未知 · '+(Object.keys(state.clients).filter(a=>!known.has(a)).join('、')||'无')
  $('pools').innerHTML=state.pools.map((p,i)=>'<div class="record"><div class="row"><h3>'+esc(p.name)+'</h3><button class="subtle" data-edit="'+i+'">修正读数</button></div><p class="note">'+p.agents.map(esc).join(' · ')+'</p><div class="bar"><i style="width:'+p.actual+'%"></i><b style="left:'+p.expected+'%"></b></div><div class="row"><strong>实际已用 '+fixed(p.actual)+'%</strong><small>预期 '+fixed(p.expected)+'%</small>'+chip((p.difference>0?'+':'')+fixed(p.difference)+' 个百分点',p.difference>0?'warn':'ok')+'</div><p class="note">'+(p.expired?'已过期或周期未开始，请更新读数':'剩余 '+fixed(p.total-p.used)+' · 建议每天可用 '+fixed(p.daily)+(p.exhausted&&p.exhausted<p.reset?' · 预计 '+time(p.exhausted)+' 耗尽':''))+'</p><p class="note">重置 '+time(p.reset)+'<br>手动填报 '+time(p.updated)+'</p></div>').join('')||empty('尚未登记额度。共享同一套餐的入口只需填报一次。')
}
function summaryInfo(s) {
  if(!s)return ''
  const provider=s.provider==='opencode-go'?'OpenCode Go':s.provider==='agy-acp'?'Antigravity · agy ACP':s.agent
  const title=[provider,s.model].filter(Boolean).map(esc).join(' · ')
  const lines=[]
  if(s.requests!=null){
    const cost=s.tokens==null?'用量未知':(s.unknown?'已知 ':'')+s.tokens.toLocaleString()+' token'
    lines.push('摘要调用 '+s.requests+' 次 · 复用 '+s.reused+' 次 · '+cost)
  }
  if(s.projectedBudget!=null&&s.targetHistoryBudget!=null)
    lines.push('迁入历史估算 '+s.projectedBudget.toLocaleString()+' / '+s.targetHistoryBudget.toLocaleString()+' token')
  if(s.retainedRows!=null)lines.push('保留原文 '+s.retainedRows+' 条'+(s.requiredTextCount?' · 已核对 '+s.requiredTextCount+' 项':''))
  return '<div class="usage"><strong>'+title+'</strong><br>'+lines.map(esc).join('<br>')+'</div>'
}
function render() {
  const names=Object.keys(state.clients)
  $('project').textContent=state.project.split(/[\\/]/).pop()||state.project
  $('project').title=state.project
  showView()
  if(!$('source').options.length){
    const opts=names.map(n=>'<option>'+esc(n)+'</option>').join('')
    for(const id of ['source','target','fromAgent'])$(id).innerHTML=opts
    if(names.includes('codex'))tf.source.value='codex'
    tf.target.value=names.find(n=>n==='dsh'&&n!==tf.source.value)||
      names.find(n=>n!==tf.source.value)||tf.source.value
    $('choices').innerHTML=names.map(n=>'<label><input type="checkbox" name="agents" value="'+esc(n)+'">'+esc(n)+'</label>').join('')
  }
  $('totals').innerHTML=['cli','desktop'].map(k=>'<div><div class="metric">'+names.filter(n=>state.clients[n].kind===k).length+'</div><small>'+(k==='cli'?'命令行':'桌面入口')+'</small></div>').join('')
  $('recordCount').textContent=state.records.length+' 次'
  $('history').innerHTML=state.records.map((r,i)=>{
    const label=r.returnMethod==='codex-visible-copy'?'公开历史副本':r.destination?(r.destination==='new'?'已回新会话':'已回原会话'):r.contextFile?'交接材料':r.chatFile?'手动导入':modes[r.mode]
    const details=r.contextFile?'<p class="note">首问 · '+esc(r.openingPrompt)+'</p>':''
    const resume=r.via.length?'<button class="primary" data-resume="'+i+'">续聊</button>':''
    const action=r.destination?'':r.canReturn?'<button class="subtle" data-return="'+i+'">回迁</button>':
      r.needsTakeout?chip('待指定 Takeout'):chip('只读迁出')
    return '<div class="record"><div class="row"><strong>'+esc(r.destination?r.target:r.source+' → '+r.target)+'</strong>'+chip(label)+'</div>'+
      '<p class="note mono">'+esc(r.contextFile||r.chatFile||r.id)+'</p>'+details+summaryInfo(r.summary)+
      (r.needsTakeout?'<p class="note">回迁时请用 --gemini-takeout 指定 MyActivity.json 并重启中控台。</p>':'')+
      '<div class="row"><small>'+time(r.when)+'</small><div class="actions">'+action+resume+'</div></div></div>'
  }).join('')||'<div class="empty history-empty"><svg width="48" height="40" viewBox="0 0 48 40" fill="none" aria-hidden="true"><rect x="6" y="4" width="29" height="22" rx="5" fill="#d8ddff" stroke="#aaaef2" transform="rotate(-9 20 15)"/><rect x="13" y="11" width="31" height="23" rx="5" fill="white" stroke="#7372d3" stroke-width="1.5"/><path d="M20 20h17m-17 6h10" stroke="#7372d3" stroke-width="2" stroke-linecap="round"/><circle cx="40" cy="12" r="4" fill="#ff6a24"/></svg><strong>暂无流转记录</strong>迁移完成后，在这里查看新会话 ID、续聊或回迁。</div>'
  const events=state.ops.map(r=>[r.created,r.kind==='transfer'?'迁出':'回迁',r.source,r.target,r.outcome,r.receipt||r.project])
  for(const j of state.jobs)events.push([j.created,j.wake?'回调':j.caller?.startsWith('console-')?'续聊':'委派',j.caller,j.agent,statuses[j.status],j.job_id])
  $('events').innerHTML=events.length?tbl(['发起时间','操作','来源','接收方','状态','记录'],events.sort((a,b)=>b[0]-a[0]).map(r=>[time(r[0]),...r.slice(1)])):empty('还没有委派或中控台操作记录')
  renderJobs();renderQuota()
  if(names.length){renderMatrix();preview()}
}
async function refresh(){
  $('refresh').disabled=true
  $('loading').hidden=!!state
  $('refresh').setAttribute('aria-busy','true')
  try{state=await api('state');render();return true}
  catch(e){
    if(!state)$('project').textContent='读取失败'
    notify(e.message,true)
    return false
  } finally{
    $('loading').hidden=true
    $('refresh').disabled=false
    $('refresh').removeAttribute('aria-busy')
  }
}
async function submit(event){
  event.preventDefault()
  if(busy)return
  const form=event.currentTarget, fd=new FormData(form), data=Object.fromEntries(fd)
  const op=form.id==='pool'?'quota':form.id
  if(op==='quota'){data.reset=new Date(data.reset).getTime()/1000;data.agents=fd.getAll('agents')}
  if(op==='return'){
    data.projection=data.destination==='new'&&!rf.projection.disabled&&rf.projection.checked
    data.visibleTurns=!rf.visibleTurns.disabled&&rf.visibleTurns.checked
    if(data.destination!=='new')delete data['branch-model']
    $('back').close()
  }
  busy=true;preview();notify(op==='quota'?'正在保存…':'正在核对会话与回执，请保留页面…')
  try{
    const result=await api(op,data)
    const updated=await refresh()
    notify(result.message+(result.receipt?' · '+result.receipt:'')+(updated?'':'。记录刷新失败，请手动刷新。'),!updated)
  }catch(e){await refresh();notify(e.message,true)}
  finally{busy=false;preview()}
}
document.querySelectorAll('form').forEach(f=>f.onsubmit=submit)
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.tab))
$('transfer').onchange=e=>{
  if(e.target===tf.source) tf.session.value=''
  if(e.target===tf['compact-provider'])tf['compact-model'].value=''
  if(e.target===tf.source||e.target===tf.target) notify('')
  preview()
}
$('budgetPanel').oninput=preview
$('budgetPanel').addEventListener('invalid',()=>$('budgetPanel').open=true,true)
$('refresh').onclick=()=>{notify('');refresh()}
$('fromAgent').onchange=renderMatrix
$('filter').oninput=renderJobs
$('swap').onclick=()=>{const a=tf.source.value;tf.source.value=tf.target.value;tf.target.value=a;tf.session.value='';notify('');preview()}
$('history').onclick=e=>{
  if(e.target.dataset.resume!==undefined)return openChat(state.records[+e.target.dataset.resume])
  if(e.target.dataset.return===undefined)return
  const r=state.records[+e.target.dataset.return]
  $('return').reset();rf.namedItem('name').value=r.name
  rf.sha256.value=r.sha256
  $('backInfo').textContent=r.target+' → '+r.source+' · '+(r.contextFile||r.chatFile||r.id)
  rf['chat-export'].parentElement.hidden=rf['chat-export'].disabled=!r.chatFile
  rf['takeout-chat'].parentElement.hidden=rf['takeout-chat'].disabled=!r.contextFile
  const route=state.routes.find(row=>row.source===r.source&&row.target===r.target)
  const capabilities=r.contextFile?route?.manual_context:route
  const native=capabilities?.new_branch==='native'
  const codex=!!capabilities?.codex_visible_copy
  const copy=rf.destination.querySelector('[value="codex-visible-copy"]')
  copy.hidden=copy.disabled=!codex
  rf.destination.options[1].textContent=codex?'新会话 · 原生分支':'新会话'
  const open=r.source.startsWith('opencode'), model=rf['branch-model']
  $('nativeBranch').hidden=!native||codex
  rf.projection.parentElement.hidden=native
  rf.projection.parentElement.lastChild.textContent=['grok-ide','grok-agents'].includes(r.source)?
    '新会话可保留开头摘要和完整公开问答，私有记录与附件留在原会话':'允许只带正文和压缩段的新分支'
  model.parentElement.hidden=!open&&r.source!=='zcode'
  model.placeholder=open?'填写 provider/model':'可选，填写 provider/model'
  rf.destination.onchange=()=>{
    const existing=rf.destination.value!=='new'
    const info=$('codexReturnInfo')
    const independent=rf.destination.value==='codex-visible-copy'
    rf.visibleTurns.parentElement.hidden=rf.visibleTurns.disabled=!capabilities?.codex_visible_turns||independent
    if(rf.visibleTurns.disabled)rf.visibleTurns.checked=false
    info.hidden=!codex
    info.textContent=!codex?'':independent?
      '在独立会话中逐条查看迁出时的正文、压缩段和接手后的新增问答。签名、密文和工具状态留在原件。':
      (existing?'追加到原会话。':'从迁出位置创建原生分支，保留原会话。')+
      (rf.visibleTurns.checked?'请先关闭目标线程。仅支持完整问答，新增内容不能包含压缩事件。':'模型能使用新增问答，聊天记录不会逐条显示。')
    $('branch').hidden=existing||codex
    rf.projection.disabled=existing||native
    rf.projection.required=!rf.projection.disabled
    model.disabled=existing||model.parentElement.hidden
    model.required=!existing&&open
  }
  rf.visibleTurns.onchange=rf.destination.onchange
  rf.destination.onchange()
  $('back').showModal()
}
$('dismiss').onclick=()=>$('back').close()
const chat=$('chat'), cf=$('resume').elements
let currentChat
function openChat(r){
  const ref={name:r.name,sha256:r.sha256}
  currentChat=ref
  $('resume').reset()
  $('chatInfo').textContent=r.target+' · '+state.project
  $('chatID').textContent=r.id
  cf.agent.replaceChildren(...r.via.map(a=>new Option(a,a)))
  cf.model.parentElement.hidden=r.target==='grok-app'
  cf.model.value=r.model||''
  cf.model.placeholder=r.goBound||r.target==='aider'?'opencode-go/模型 ID':'沿用会话设置'
  cf.model.required=r.goBound||['aider','opencode','opencode-desktop','workbuddy','zcode'].includes(r.target)
  cf.agent.disabled=cf.model.disabled=$('sendChat').disabled=true
  cf.prompt.readOnly=false
  $('chatStatus').textContent='正在读取上次任务…'
  $('chatReply').hidden=true
  $('chatReply').textContent=''
  chat.showModal()
  cf.prompt.focus()
  readChat(ref)
}
async function readChat(ref){
  if(currentChat!==ref)return
  try{
    const job=await api('result',ref)
    if(currentChat!==ref)return
    ref.job_id=job.job_id
    const waiting=['running','queued','awaiting_permission'].includes(job.status)
    if(job.job_id){
      cf.agent.value=job.agent
      cf.model.value=job.model||''
    }
    cf.agent.disabled=cf.model.disabled=waiting||job.status==='completed'
    $('sendChat').disabled=waiting
    const status=job.worker_stale?'后台长时间未响应':statuses[job.status]
    $('chatStatus').textContent=job.job_id?(job.message||status)+' · '+job.job_id:'消息将发到上面的会话，关闭窗口后任务仍会继续。'
    $('chatReply').hidden=!job.reply
    $('chatReply').textContent=job.reply||''
    if(waiting)setTimeout(()=>readChat(ref),2000)
  }catch(e){if(currentChat===ref)$('chatStatus').textContent=e.message}
}
$('closeChat').onclick=()=>chat.close()
chat.onclose=()=>{currentChat=null;refresh()}
$('resume').onsubmit=async e=>{
  e.preventDefault()
  const ref=currentChat
  if(!ref||$('sendChat').disabled)return
  $('sendChat').disabled=cf.prompt.readOnly=true
  const locked=cf.agent.disabled
  cf.model.disabled=cf.agent.disabled=true
  $('chatStatus').textContent='正在核对会话历史…'
  try{
    await api('resume',{...ref,agent:cf.agent.value,model:cf.model.value,prompt:cf.prompt.value})
    if(currentChat!==ref)return
    cf.prompt.value=''
    await readChat(ref)
  }catch(e){
    if(currentChat!==ref)return
    $('chatStatus').textContent=e.message
    cf.model.disabled=cf.agent.disabled=locked
    $('sendChat').disabled=false
  }finally{if(currentChat===ref)cf.prompt.readOnly=false}
}
$('pools').onclick=e=>{
  if(e.target.dataset.edit===undefined)return
  const p=state.pools[+e.target.dataset.edit]
  for(const k of ['name','total','used','days'])qf.namedItem(k).value=p[k]
  const d=new Date(p.reset*1000)
  qf.reset.value=new Date(+d-d.getTimezoneOffset()*60000).toISOString().slice(0,16)
  $('choices').querySelectorAll('input').forEach(i=>i.checked=p.agents.includes(i.value))
  qf.used.focus()
}
$('pattern').innerHTML=Array.from({length:31},(_,i)=>{
  const color=i<11?'#736ffe':i<20?'#b9fae5':'#ff7940'
  return '<path stroke="'+color+'" d="M '+(44+i*6)+' -6 C '+(165+i*5)+' 80 '+(40+i*3)+' 100 '+(10+i*5)+' 200"/>'
}).join('')
tab('move');refresh()
