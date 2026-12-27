const $=s=>document.querySelector(s), E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let state={projects:[],id:null,tab:'chat',agents:[],tasks:[],team:null,chats:[],chatDraft:'',chatMode:'workflow',chatBusy:false,status:null,update:null,updateStatus:{state:'idle'},updateError:'',updateBusy:false,runnerCheck:null,runnerBusy:false}, modalAction=null, busy=false;
const fmt=n=>n? (n/1024**3).toFixed(1)+' ГиБ':'—';
const localStatus=()=>state.status?.ollama||{online:false,models:[]};
async function api(path,data){const r=await fetch(path,data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});const j=await r.json();if(!r.ok)throw Error(j.error||r.statusText);return j}
function toast(msg){const t=$('#toast');t.textContent=msg;t.style.display='block';setTimeout(()=>t.style.display='none',4500)}
function current(){return state.projects.find(p=>p.id===state.id)}
function compat(size,ctx=16384){if(!size)return ['unknown','Неизвестно',0];const h=state.status?.hardware||{}, estimate=size+Math.max(1.5*1024**3,size*.12)+Math.max(0,ctx-4096)*.00012*1024**3;const gpu=Math.max(0,...(h.gpus||[]).map(x=>x.free)); const ram=h.ram_available||0;if(gpu&&estimate<=gpu)return ['good','Вероятно GPU',estimate];if(!gpu&&!ram)return ['','Нет данных',estimate];if(estimate<=gpu+Math.max(0,ram-4*1024**3))return ['warn','Возможен offload',estimate];return ['bad','Мало памяти',estimate]}
function tag(v,c=''){return '<span class="tag '+c+'">'+E(v)+'</span>'}
function modelInfo(name,ctx){const m=localStatus().models.find(x=>x.name===name);return compat(m?.size,ctx)}
function side(){ $('#projects').innerHTML=state.projects.map(p=>'<button class="nav '+(p.id===state.id&&state.tab!=='system'?'active':'')+'" data-project="'+p.id+'"><b class="nav-symbol">▧</b><span>'+E(p.name)+'</span></button>').join('')||'<div class="hint">Пока нет проектов</div>';$('#settings').classList.toggle('active',state.tab==='system');$('#connection').className='tag '+(localStatus().online?'good':'warn');$('#connection').textContent=localStatus().online?'● Ollama подключена':'○ Ollama недоступна'}
async function refresh(){
  state.status=await api('/api/status');state.projects=await api('/api/projects');
  if(!state.id&&state.projects.length)state.id=state.projects[0].id;
  const pid=state.id;
  if(pid){
    const base='/api/projects/'+pid;
    const values=await Promise.all([api(base+'/agents'),api(base+'/tasks'),api(base+'/team'),api(base+'/chat')]);
    if(state.id!==pid)return;
    [state.agents,state.tasks,state.team,state.chats]=values;
  }
  render();
}
function render(){side();const p=current();$('#crumb').textContent=state.tab==='system'?'Workspace / Система':p?'Workspace / '+p.name:'Workspace';if(state.tab==='system'){renderSystem();return}if(!p){$('#content').innerHTML='<div class="topline"><div><h1>Ваши проекты</h1><p class="muted">Создайте отдельное рабочее пространство для каждой команды.</p></div></div><div class="empty"><h2>Начните с первого проекта</h2><p>Игры, продукты и личные ассистенты — каждый со своими агентами.</p><button class="primary" data-act="project">+ Создать проект</button></div>';return}
let body='<div class="topline"><div><h1>'+E(p.name)+'</h1><p class="muted">'+E(p.description||'Локальное рабочее пространство')+'</p></div><button class="primary" data-act="agent">+ Создать агента</button></div><div class="tabs">'+[['chat','Чат команды'],['agents','Агенты'],['tasks','Задачи'],['repo','Репозиторий']].map(([id,label])=>'<button class="tab '+(state.tab===id?'active':'')+'" data-tab="'+id+'">'+label+'</button>').join('')+'</div>';
if(state.tab==='chat'){body+=renderChat()}
if(state.tab==='agents'){body+='<div class="row"><h2>Команда <span class="muted">· '+state.agents.length+'</span></h2>'+tag('Очередь: 1 активный запрос')+'</div><p class="hint">Агенты одного проекта используют общую локальную GPU. Делегирование выполняется последовательно.</p>';if(state.agents.length){const checks=state.agents.map(a=>modelInfo(a.model,a.context)), max=Math.max(...checks.map(x=>x[2])), bad=checks.some(x=>x[0]==='bad'),warn=checks.some(x=>x[0]==='warn'),unknown=checks.some(x=>!x[2]);body+='<div class="panel row"><div><h3>Совместимость команды</h3><div class="hint">Пиковая оценка одного запроса: '+fmt(max)+'</div></div>'+tag(bad?'Мало памяти':unknown?'Не все модели загружены':warn?'Возможен offload':'Вероятно совместима',bad?'bad':unknown||warn?'warn':'good')+'</div>'};body+='<div class="section-title"></div>';if(!state.agents.length)body+='<div class="empty"><h2>Добавьте первого агента</h2><p>Выберите роль, модель и доступные инструменты.</p><button class="primary" data-act="agent">Создать агента</button></div>';else body+='<div class="grid">'+state.agents.map(a=>{let [c,t]=modelInfo(a.model,a.context);return '<article class="panel"><div class="agent-head"><div class="avatar">'+E(a.name.slice(0,2).toUpperCase())+'</div><div><h3>'+E(a.name)+'</h3><div class="muted">'+E(a.role)+'</div></div></div><div class="mono">'+E(a.model)+'</div><div class="meta">'+tag(t,c)+tag(a.context/1024+'K context')+'</div><div class="hint">Инструменты: '+E(JSON.parse(a.tools).join(', ')||'нет')+'</div><div class="agent-actions"><button class="secondary" data-edit="' +a.id+'">Настроить</button><button class="secondary" data-task="'+a.id+'">Поручение →</button></div></article>'}).join('')+'</div>'}
if(state.tab==='tasks'){body+='<div class="section-title"><h2>История поручений</h2><button class="secondary" data-act="task">+ Поручение</button></div>';if(!state.tasks.length)body+='<div class="empty">Нет запущенных поручений.</div>';else body+='<div class="task-list">'+state.tasks.map(t=>{let a=state.agents.find(a=>a.id===t.agent_id), cls=t.status==='done'?'good':t.status==='failed'||t.status==='interrupted'?'bad':'warn', label={done:'Готово',running:'Выполняется',queued:'В очереди',failed:'Ошибка',interrupted:'Прервано',waiting_approval:'Согласование',paused:'Пауза',needs_review:'Требует решения',cancelled:'Отменено'}[t.status]||t.status;return '<article class="panel"><div class="taskhead"><h3>'+E(a?.name||'Агент')+'</h3>'+tag(label,cls)+'</div><p class="tasktext muted">'+E(t.prompt)+'</p>'+(t.result?'<div class="tasktext">'+E(t.result)+'</div>':'')+'<details><summary class="hint">Журнал действий</summary><div class="logs">'+E(JSON.parse(t.logs).map(x=>new Date(x.time*1000).toLocaleTimeString()+' '+x.message).join('\n')||'Пока пусто')+'</div></details>'+executionPanel(t,id=>state.agents.find(a=>a.id===id)?.name||id)+'</article>'}).join('')+'</div>'}
if(state.tab==='repo'){body+='<article class="panel"><h2>Git-репозиторий</h2><p class="muted">Проект может работать с клоном публичного GitHub-репозитория или существующей локальной копией.</p>'+(p.repo?'<div class="repo-path">'+E(p.repo)+'</div>':'<div class="notice">Репозиторий пока не подключён.</div>')+'<div class="meta"><button class="primary" data-act="repo">Подключить GitHub</button><button class="secondary" data-act="local">Локальная папка</button></div><p class="hint">Без авторизации доступно клонирование публичных репозиториев. Для приватного репозитория подключите уже скачанную локальную копию. Запись разрешена только в управляемые клоны, если явно включён инструмент write.</p></article>'}
const focus=document.activeElement?.id==='chat-prompt';
const cursor=focus?[document.activeElement.selectionStart,document.activeElement.selectionEnd]:null;
const opened=new Set([...document.querySelectorAll('details[data-detail][open]')].map(x=>x.dataset.detail));
$('#content').innerHTML=body;
document.querySelectorAll('details[data-detail]').forEach(x=>{if(opened.has(x.dataset.detail))x.open=true});
if(focus&&$('#chat-prompt')){$('#chat-prompt').focus();$('#chat-prompt').setSelectionRange(...cursor)}
}
const workflowLabels={queued:'В очереди',running:'Выполняется',waiting_approval:'Ожидает согласования',paused:'На паузе',interrupted:'Прервано',done:'Готово',failed:'Ошибка',needs_review:'Требует решения',cancelled:'Отменено',pending:'Ожидает',working:'Исполнение',reviewing:'Проверка',pass:'QA PASS',fail:'QA FAIL'};
function executionPanel(t, person){const runs=t.executions||[];if(!runs.length)return '';return '<details data-detail="'+t.id+'-executions"><summary>Исполнение кода · '+runs.length+'</summary>'+runs.map(r=>'<div class="workflow-step"><div class="row"><strong>#'+E(r.id)+' · '+E(person(r.agent_id))+' · '+E(r.tool)+'</strong>'+tag(r.status,['passed','completed'].includes(r.status)?'good':'bad')+'</div><div class="hint">'+E(r.duration)+' сек · exit '+E(r.exit_code??'—')+' · тестов '+E(r.test_count)+'</div><pre class="tasktext logs">'+E(r.output)+'</pre></div>').join('')+'</details>'}
function workflowTag(status){return tag(workflowLabels[status]||status,['done','pass'].includes(status)?'good':['failed','needs_review','fail','interrupted'].includes(status)?'bad':'warn')}
function roleName(id){return state.agents.find(a=>a.id===id)?.name||'—'}
function renderChat(){
  if(!state.team)return '<div class="empty"><h2>Настройте команду проекта</h2><p>Выберите руководителя, независимого QA и добавьте исполнителей.</p><button class="primary" data-act="team">Настроить команду</button></div>';
  const c=state.team, able=state.agents.length>=3&&c.reviewer_id;
  if(!able&&state.chatMode==='workflow')state.chatMode='discussion';
  let html='<article class="panel team-head"><div class="row"><div><h3>Руководитель: '+E(roleName(c.leader_id))+'</h3><div class="hint">QA: '+E(roleName(c.reviewer_id))+' · '+E(c.max_rounds)+' попытки · '+E(c.max_calls)+' вызовов · '+E(c.max_minutes)+' мин</div></div><button class="secondary" data-act="team">Настроить</button></div></article>';
  html+='<div class="chat-thread">'+(state.chats.length?state.chats.map(chatMessage).join(''):'<div class="empty"><h2>Начните работу с командой</h2><p>Обсудите идею с руководителем или запустите поручение с планом и проверкой QA.</p></div>')+'</div>';
  html+='<form id="chat-form" class="panel chat-composer"><label for="chat-mode">Режим</label><select id="chat-mode" name="mode"><option value="discussion" '+(state.chatMode==='discussion'?'selected':'')+'>Обсудить с руководителем</option><option value="workflow" '+(state.chatMode==='workflow'?'selected':'')+(able?'':' disabled')+'>Поручение команде</option></select><label for="chat-prompt">Сообщение</label><textarea id="chat-prompt" maxlength="12000" name="prompt" placeholder="Например: разработайте механику инвентаря и проверьте её критерии" required>'+E(state.chatDraft)+'</textarea><div class="row chat-actions"><span class="hint">'+(state.chatMode==='workflow'&&c.approval?'План потребует согласования перед выполнением.':state.chatMode==='workflow'?'План запускается после формирования.':'Ответит руководитель, без исполнения задач.')+'</span><button class="primary" type="submit" '+(state.chatBusy||(!able&&state.chatMode==='workflow')?'disabled':'')+'>'+(state.chatBusy?'Отправка…':'Отправить')+'</button></div></form>';
  return html;
}
function chatMessage(t){
  const w=t.workflow||{}, steps=w.steps||[], participants=w.participants||{}, metrics=w.metrics||{};
  const person=id=>participants[String(id)]?.name||roleName(id);
  const control=(name,label,cls='secondary')=>'<button class="'+cls+'" data-chat-action="'+name+'" data-chat-id="'+t.id+'">'+E(label)+'</button>';
  let buttons='';
  if(t.status==='waiting_approval')buttons+=control('approve','Согласовать план','primary');
  if(['paused','interrupted'].includes(t.status))buttons+=control('resume','Продолжить','primary');
  if(t.mode==='workflow'&&['needs_review','failed','paused','interrupted'].includes(t.status))
    buttons+=control('extend','Продолжить с новыми лимитами','primary');
  if(['queued','running'].includes(t.status)&&!t.control)buttons+=control('pause','Пауза после этапа');
  if(['queued','running','paused','waiting_approval','interrupted'].includes(t.status)&&t.control!=='cancel')buttons+=control('cancel','Отменить');
  let s='<article class="chat-message"><div class="chat-user panel"><div class="row"><strong>Вы</strong><span class="hint">'+E(new Date(t.created*1000).toLocaleString())+'</span></div><div class="tasktext">'+E(t.prompt)+'</div></div><div class="panel chat-response"><div class="row"><h3>'+E(person(t.agent_id))+' · '+(t.mode==='workflow'?'Поручение':'Обсуждение')+'</h3>'+workflowTag(t.status)+'</div>';
  if(t.mode==='workflow'&&t.status==='running'&&w.phase==='plan')s+='<p class="hint">Руководитель формирует план…</p>';
  if(t.control&&t.status==='running')s+='<p class="hint">Запрошена '+(t.control==='pause'?'пауза':'отмена')+' — после текущего этапа.</p>';
  if(steps.length){
    const progress=steps.filter(x=>x.status==='pass').length;
    s+='<div class="section-title"><h3>План и результаты</h3>'+tag(progress+' / '+steps.length+' QA PASS')+'</div><div class="workflow-steps">';
    for(const [i,step] of steps.entries()){
      s+='<div class="workflow-step"><div class="row"><h3>'+E(step.title)+'</h3>'+workflowTag(step.status)+'</div><div class="hint">'+E(person(step.agent_id))+(step.depends_on.length?' · зависит от '+E(step.depends_on.join(', ')):'')+'</div><p class="tasktext">'+E(step.task)+'</p><div class="hint">Критерии: '+E(step.criteria)+'</div>';
      for(const [a,attempt] of step.attempts.entries()){
        s+='<details data-detail="'+t.id+'-'+i+'-'+a+'"><summary>Попытка '+(a+1)+(attempt.review?' · QA '+E(attempt.review.verdict):'')+'</summary>';
        if(attempt.work)s+='<div class="tasktext work-result">'+E(attempt.work)+'</div>';
        if(attempt.review_parts?.length)s+='<div class="hint">Проверка частей: '+E(attempt.review_parts.length)+' / '+E(attempt.review_total||attempt.review_parts.length)+'</div>'+attempt.review_parts.map(part=>'<div class="qa-result '+(part.verdict==='PASS'?'qa-good':'qa-bad')+'"><strong>Часть '+E(part.index)+' · '+E(part.verdict)+'</strong><div class="tasktext">'+E(part.feedback)+'</div></div>').join('');
        if(attempt.review_history?.length)s+='<div class="hint">Предыдущая проверка сохранена в истории.</div>';
        if(attempt.review)s+='<div class="qa-result '+(attempt.review.verdict==='PASS'?'qa-good':'qa-bad')+'"><strong>QA '+E(attempt.review.verdict)+'</strong><div class="tasktext">'+E(attempt.review.feedback)+'</div></div>';
        s+='</details>';
      }
      s+='</div>';
    }
    s+='</div>';
  }
  if(t.status==='needs_review'){
    const failed=steps.find(x=>x.status==='fail');
    const latest=failed?.attempts?.[failed.attempts.length-1]?.review;
    s+='<div class="notice"><strong>Лимит попыток достигнут'+(failed?': '+E(failed.title):'')+'</strong><p>Результат не принят QA. Продолжите это поручение — утверждённые этапы не повторятся.</p>'+
      (latest?.feedback?'<div class="tasktext">'+E(latest.feedback.slice(0,800))+(latest.feedback.length>800?'…':'')+'</div>':'')+'</div>';
  }
  if(t.status==='failed'&&w.error)s+='<p class="error">'+E(w.error)+'</p>';
  if(t.result){if(t.mode==='discussion')s+='<div class="tasktext">'+E(t.result)+'</div>';else s+='<details data-detail="'+t.id+'-report"><summary>Итоговый отчёт</summary><div class="tasktext">'+E(t.result)+'</div></details>';}
  if(Object.keys(metrics).length)s+='<details data-detail="'+t.id+'-metrics"><summary>Метрики · '+E(w.calls||0)+' / '+E(w.config?.max_calls||'—')+' вызовов · '+E(Math.round(w.active_seconds||0))+' / '+E((w.config?.max_minutes||0)*60)+' сек</summary><div class="metrics-list">'+Object.entries(metrics).map(([id,m])=>'<div class="row"><strong>'+E(person(id))+'</strong><span class="hint">'+E(m.calls)+' выз. · '+E(m.input_tokens)+' вход / '+E(m.tokens)+' выход · '+E(Math.round(m.seconds))+' сек</span></div>').join('')+'</div></details>';
  s+=executionPanel(t,person);
  if(buttons)s+='<div class="meta">'+buttons+'</div>';
  return s+'</div></article>';
}
function teamModal(){
  if(!state.agents.length){toast('Сначала создайте агентов');state.tab='agents';render();return}
  const cfg=state.team||{};
  const lead=cfg.leader_id||state.agents.find(a=>/producer|lead|руковод/i.test(a.name+' '+a.role))?.id||state.agents[0].id;
  const qa=cfg.reviewer_id||state.agents.find(a=>/qa|test|тест/i.test(a.name+' '+a.role)&&a.id!==lead)?.id||0;
  const options=id=>state.agents.map(a=>'<option value="'+a.id+'" '+(a.id===id?'selected':'')+'>'+E(a.name)+' — '+E(a.role)+'</option>').join('');
  const limits=(name,label,values,current,unit)=>'<label>'+label+'</label><select name="'+name+'">'+[...new Set([...values,current])].sort((a,b)=>a-b).map(x=>'<option value="'+x+'" '+(x===current?'selected':'')+'>'+x+' '+unit+'</option>').join('')+'</select>';
  openModal('Команда проекта','<label>Руководитель</label><select name="leader_id">'+options(lead)+'</select><label>Независимый QA</label><select name="reviewer_id"><option value="0">Не назначен (только обсуждение)</option>'+options(qa)+'</select>'+limits('max_rounds','Максимум попыток на этап',[1,2,3,5,8,12],cfg.max_rounds||2,'')+limits('max_calls','Лимит вызовов модели',[12,24,36,48,72,96,120],cfg.max_calls||24,'')+limits('max_minutes','Лимит активного времени',[5,10,20,40,60,90,120,180],cfg.max_minutes||20,'мин')+'<label class="check"><input type="checkbox" name="approval" '+(cfg.approval===0?'':'checked')+'> Согласовывать план перед исполнением</label><label class="check"><input type="checkbox" name="require_tests" '+(cfg.require_tests?'checked':'')+'> Требовать реальные Python-тесты для каждого этапа</label><p class="hint">Все остальные агенты — возможные исполнители. При обязательных тестах каждый этап должен пройти реальные Python-тесты QA.</p>', async d=>{await api('/api/projects/'+state.id+'/team',{...d,approval:d.approval==='on',require_tests:d.require_tests==='on'});state.tab='chat';if(!Number(d.reviewer_id))state.chatMode='discussion'});
}
function extendModal(id){
  const task=state.chats.find(x=>x.id===id);if(!task?.workflow)return;
  const cfg=task.workflow.config;
  const options=(name,label,values,remaining,preferred)=>{
    const allowed=[...new Set(values.map(x=>Math.max(0,Math.min(x,remaining))))].sort((a,b)=>a-b);
    const chosen=Math.min(preferred,Math.max(0,remaining));
    return '<label>'+E(label)+'</label><select name="'+name+'">'+allowed.map(x=>'<option value="'+x+'" '+(x===chosen?'selected':'')+'>'+x+'</option>').join('')+'</select>';
  };
  openModal('Продолжить поручение','<p class="hint">План, принятые этапы и предыдущие ответы сохранятся. Дополнительные лимиты применяются только к этому поручению.</p>'+options('rounds','Дополнительные попытки на этап',[0,1,2,3,5],12-cfg.max_rounds,2)+options('calls','Дополнительные вызовы модели',[0,12,24,48],120-cfg.max_calls,24)+options('minutes','Дополнительное активное время, мин',[0,10,20,40,60],180-cfg.max_minutes,20)+area('Что уточнить исполнителю (необязательно)','note','Например: ограничь ответ рабочим кодом'),async d=>{await api('/api/projects/'+state.id+'/chat/'+id+'/extend',d)},'Продолжить');
}
async function chatControl(id,action){
  if(action==='extend'){extendModal(id);return}
  if(action==='cancel'&&!window.confirm('Отменить поручение? Завершённые результаты сохранятся.'))return;
  try{await api('/api/projects/'+state.id+'/chat/'+id+'/'+action,{});await refresh()}catch(e){toast(e.message)}
}
async function pollChat(){
  if(state.tab!=='chat'||!state.id||$('#modal').open||state.chatBusy||!state.chats.some(t=>['queued','running'].includes(t.status)))return;
  const pid=state.id;
  try{
    const data=await api('/api/projects/'+pid+'/chat');
    if(state.id===pid&&state.tab==='chat'&&JSON.stringify(data)!==JSON.stringify(state.chats)){state.chats=data;render()}
  }catch{}
}
document.addEventListener('input',e=>{if(e.target.id==='chat-prompt')state.chatDraft=e.target.value});
document.addEventListener('change',e=>{if(e.target.id==='chat-mode'){state.chatMode=e.target.value;render()}});
document.addEventListener('submit',async e=>{
  if(e.target.id!=='chat-form')return;
  e.preventDefault();if(state.chatBusy||!state.chatDraft.trim())return;
  const pid=state.id;state.chatBusy=true;render();
  try{
    await api('/api/projects/'+pid+'/chat',{mode:state.chatMode,prompt:state.chatDraft});
    if(state.id===pid){state.chatDraft='';await refresh()}
  }catch(err){toast(err.message)}finally{state.chatBusy=false;render()}
});
function renderSystem(){let h=state.status?.hardware||{},m=localStatus(), gpu=h.gpus?.[0];$('#content').innerHTML='<div class="topline"><div><h1>Система и модели</h1><p class="muted">Локальные ресурсы и совместимость моделей.</p></div><button class="primary" data-act="pull">+ Загрузить модель</button></div><div class="grid"><article class="panel"><div class="muted">Видеокарта</div><h3>'+E(gpu?.name||'NVIDIA GPU не обнаружена')+'</h3><div class="numbers">'+fmt(gpu?.free)+'</div><div class="hint">Свободно из '+fmt(gpu?.total)+'</div></article><article class="panel"><div class="muted">Оперативная память</div><div class="numbers">'+fmt(h.ram_available)+'</div><div class="hint">Доступно из '+fmt(h.ram_total)+'</div></article><article class="panel"><div class="muted">Процессор</div><h3>'+E(h.cpu||'—')+'</h3><div class="hint">Диск: '+fmt(h.disk_free)+' свободно</div></article></div><div class="section-title"><h2>Локальные модели</h2>'+tag(m.online?'Ollama online':'Ollama offline',m.online?'good':'warn')+'</div>'+(!m.online?'<div class="notice">Запустите локальный сервис Ollama (127.0.0.1:'+E(state.status?.ollama_port||11434)+'). Интерфейс работает и без него, но задачи выполнить нельзя.</div>':'')+'<article class="panel tablewrap"><table><thead><tr><th>Модель</th><th>Веса</th><th>Оценка при 16K</th><th>Совместимость</th></tr></thead><tbody>'+m.models.map(x=>{let [c,t,v]=compat(x.size);return '<tr><td>'+E(x.name)+'</td><td>'+fmt(x.size)+'</td><td>'+fmt(v)+'</td><td>'+tag(t,c)+'</td></tr>'}).join('')+(!m.models.length?'<tr><td colspan="4" class="muted">Нет доступных локальных моделей.</td></tr>':'')+'</tbody></table></article><p class="hint">Оценка приблизительная: размер весов + резерв под контекст и служебную память. Реальная загрузка зависит от архитектуры, квантизации и Ollama. Совместимость команды рассчитана для последовательного исполнения, а не суммы всех моделей.</p><div class="section-title"><h2>Запущенные модели</h2></div><article class="panel"><pre class="tasktext">'+E(m.running?.map(x=>x.name+' · VRAM '+fmt(x.size_vram)+' / '+fmt(x.size)).join('\n')||'Нет загруженных моделей')+'</pre></article><div class="section-title"><h2>Исполнитель кода</h2>'+tag(state.status?.runner?.installed?'Bubblewrap установлен':'Недоступен',state.status?.runner?.installed?'good':'warn')+'</div><article class="panel"><p class="hint">'+E(state.status?.runner?.installed?'Python / unittest · изоляция сети и файлов · до 30 секунд. Работоспособность проверяется при запуске.':'Для включения выполните ./install.sh --no-model в папке RootWasp.')+'</p><button class="secondary" data-act="check-runner" '+(state.runnerBusy?'disabled':'')+'>'+(state.runnerBusy?'Проверяем…':'Проверить песочницу')+'</button>'+(state.runnerCheck?'<div class="tasktext">'+tag(state.runnerCheck.status,state.runnerCheck.status==='passed'?'good':'bad')+' '+E(state.runnerCheck.test_count)+' тест(ов)<pre class="logs">'+E(state.runnerCheck.output)+'</pre></div>':'')+'</article>'+updatePanel()}
async function checkRunner(){if(state.runnerBusy)return;state.runnerBusy=true;render();try{state.runnerCheck=await api('/api/runner/check',{})}catch(e){toast(e.message)}finally{state.runnerBusy=false;render()}}
const updatePending=()=>['pending','installing'].includes(state.updateStatus.state);
const shortRev=s=>s?String(s).slice(0,8):'—';
function updatePanel(){
  const u=state.update, status=state.updateStatus, pending=updatePending(), busyNow=state.updateBusy||pending;
  const message=pending?'Устанавливаем обновление. Сервис может временно быть недоступен.':status.state==='done'?'Последнее обновление установлено: '+shortRev(status.current):status.state==='failed'?'Ошибка обновления: '+(status.error||'Неизвестная ошибка'):'';
  return '<div class="section-title"><h2>Обновления RootWasp</h2></div><article class="panel update-panel"><div class="row"><div><h3>Версия приложения</h3><div class="hint">Официальный репозиторий · ветка main</div></div><button class="secondary" data-act="check-update" '+(busyNow?'disabled':'')+'>'+(state.updateBusy?'Проверка…':'Check updates')+'</button></div>'+
    (u?'<div class="meta">'+tag('Установлено: '+shortRev(u.current))+tag('Последняя: '+shortRev(u.latest))+tag(u.available?'Доступно обновление':'Актуальная версия',u.available?'warn':'good')+'</div><p class="hint">'+E(u.subject||'')+'</p>':'')+
    (message?'<p class="'+(status.state==='failed'?'error':'hint')+'" role="status">'+E(message)+'</p>':'')+
    (state.updateError?'<p class="error" role="alert">'+E(state.updateError)+'</p>':'')+
    (u?.available&&!pending?'<button class="primary" data-act="apply-update" '+(busyNow?'disabled':'')+'>Установить обновление</button>':'')+
    '</article>';
}
async function checkUpdates(){
  if(state.updateBusy||updatePending()){state.tab='system';render();return}
  state.tab='system';state.updateBusy=true;state.updateError='';state.update=null;render();
  try{state.update=await api('/api/update/check',{});state.updateStatus=await api('/api/update/status')}
  catch(e){state.updateError=e.message}
  finally{state.updateBusy=false;render()}
}
async function applyUpdate(){
  if(state.updateBusy||updatePending()||!state.update?.available)return;
  if(!window.confirm('Установить обновление '+shortRev(state.update.latest)+'? Локальный сервис будет перезапущен. Проекты и модели сохранятся.'))return;
  state.updateBusy=true;state.updateError='';render();
  try{state.updateStatus=await api('/api/update/apply',{target:state.update.latest});state.update=null}
  catch(e){state.updateError=e.message}
  finally{state.updateBusy=false;render()}
}
async function pollUpdate(){
  const wasPending=updatePending();
  try{
    const status=await api('/api/update/status');
    if(JSON.stringify(status)!==JSON.stringify(state.updateStatus)){
      state.updateStatus=status;
      if(wasPending&&status.state==='done'){location.reload();return}
      if(state.tab==='system')render();
    }
  }catch(e){if(!wasPending)return;/* a brief service restart is expected */}
}
function openModal(title,fields,action,submit='Сохранить'){modalAction=action;$('#modal-title').textContent=title;$('#modal-fields').innerHTML=fields;$('#modal-error').textContent='';$('#modal-submit').textContent=submit;$('#modal-submit').disabled=false;$('#modal').showModal()}
function field(label,name,placeholder='',value=''){return '<label>'+E(label)+'</label><input name="'+name+'" value="'+E(value)+'" placeholder="'+E(placeholder)+'" required>'}
function area(label,name,placeholder=''){return '<label>'+E(label)+'</label><textarea name="'+name+'" placeholder="'+E(placeholder)+'"></textarea>'}
function projectModal(){openModal('Новый проект',field('Название','name','RPG Project')+area('Описание','description','Цели и контекст проекта'),async d=>{let r=await api('/api/projects',d);state.id=r.id;state.tab='agents';state.chatDraft='';state.team=null;state.chats=[]})}
function agentModal(id){if(!current())return;const a=state.agents.find(x=>x.id===id);let models=localStatus().models.map(m=>m.name);if(a&&!models.includes(a.model))models.push(a.model);const saved=a?JSON.parse(a.tools):[];openModal(a?'Настройка агента':'Новый агент',field('Имя','name','Game Developer',a?.name||'')+field('Роль','role','Разработчик Godot',a?.role||'')+(models.length?'<label>Локальная модель</label><select name="model">'+models.map(m=>'<option '+(a?.model===m?'selected':'')+'>'+E(m)+'</option>').join('')+'</select>':field('Тег локальной модели','model','qwen3.5:9b-q4_K_M',a?.model||''))+'<label>Контекст</label><select name="context">'+[4096,8192,16384,32768,65536].map(n=>'<option value="'+n+'" '+(n===(a?.context||16384)?'selected':'')+'>'+n/1024+'K</option>').join('')+'</select><div id="compat" class="hint"></div><label>Инструкции</label><textarea name="prompt" placeholder="Что агент должен делать?">'+E(a?.prompt||'')+'</textarea><label>Инструменты</label>'+[['list','Список файлов проекта'],['read','Чтение файлов проекта'],['write','Запись в управляемый клон'],['execute','Запуск Python и тестов в песочнице'],['delegate','Делегировать другим агентам проекта']].map(([id,l])=>'<label class="check"><input type="checkbox" name="tool" value="'+id+'" '+(saved.includes(id)?'checked':'')+'>'+l+'</label>').join(''),async d=>api('/api/projects/'+state.id+'/agents'+(a?'/'+a.id:''),d));const form=$('#modal-form'), update=()=>{let [c,t,v]=modelInfo(form.elements.model.value,Number(form.elements.context.value));$('#compat').innerHTML=tag(t,c)+' '+(v?'Оценка '+fmt(v):'Сначала загрузите модель')};form.elements.model.addEventListener('change',update);form.elements.context.addEventListener('change',update);update()}
function taskModal(id){if(!state.agents.length){toast('Сначала создайте агента');return}openModal('Новое поручение','<label>Агент</label><select name="agent_id">'+state.agents.map(a=>'<option value="'+a.id+'" '+(a.id===id?'selected':'')+'>'+E(a.name)+'</option>').join('')+'</select>'+area('Задача','prompt','Опишите цель и критерии готовности.'),async d=>{await api('/api/projects/'+state.id+'/tasks',d);state.tab='tasks'},'Запустить')}
function repoModal(local){openModal(local?'Подключить локальный Git':'Подключить GitHub',local?field('Путь к локальной копии','path','/home/user/projects/game'):'<p class="hint">Публичный HTTPS-репозиторий. Приватный можно подключить из локальной копии.</p>'+field('URL репозитория','url','https://github.com/owner/repo'),async d=>api('/api/projects/'+state.id+'/repo',{...d,mode:local?'local':'github'}),'Подключить')}
function pullModal(){openModal('Загрузить локальную модель',field('Тег Ollama','model','qwen3.5:9b-q4_K_M')+'<p class="hint">Загрузка требует интернет-доступа. После загрузки инференс локальный. Операция может занять несколько минут.</p>', d=>api('/api/pull',d),'Загрузить')}
$('#modal-form').addEventListener('submit',async e=>{e.preventDefault();if(busy)return;busy=true;$('#modal-submit').disabled=true;$('#modal-error').textContent='';const f=new FormData(e.target), d=Object.fromEntries(f);d.tools=f.getAll('tool');try{await modalAction(d);$('#modal').close();await refresh()}catch(e){$('#modal-error').textContent=e.message}finally{busy=false;$('#modal-submit').disabled=false}});
$('#close-modal').onclick=$('#cancel-modal').onclick=()=>{if(!busy)$('#modal').close()};$('#modal').addEventListener('cancel',e=>{if(busy)e.preventDefault()});
$('#check-updates').onclick=checkUpdates;$('#new-project').onclick=projectModal;$('#settings').onclick=()=>{state.tab='system';render()};$('#refresh').onclick=()=>refresh().catch(e=>toast(e.message));
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.project){state.id=Number(b.dataset.project);state.tab='chat';state.chatDraft='';state.chatMode='workflow';state.team=null;state.chats=[];state.agents=[];state.tasks=[];render();await refresh().catch(e=>toast(e.message))}if(b.dataset.tab){state.tab=b.dataset.tab;render()}if(b.dataset.chatAction){await chatControl(Number(b.dataset.chatId),b.dataset.chatAction);return}if(b.dataset.task)taskModal(Number(b.dataset.task));if(b.dataset.edit)agentModal(Number(b.dataset.edit));if(b.dataset.act)({project:projectModal,agent:agentModal,team:teamModal,task:()=>taskModal(),repo:()=>repoModal(false),local:()=>repoModal(true),pull:pullModal,'check-runner':checkRunner,'check-update':checkUpdates,'apply-update':applyUpdate}[b.dataset.act]||(()=>{}))()});
refresh().catch(e=>toast(e.message));pollUpdate();setInterval(pollChat,2000);setInterval(()=>{if(updatePending())pollUpdate()},2000);setInterval(()=>{if(state.tab==='tasks'&&state.id&&!$('#modal').open)api('/api/projects/'+state.id+'/tasks').then(t=>{if(JSON.stringify(t)!==JSON.stringify(state.tasks)){state.tasks=t;render()}}).catch(()=>{})},2500);
