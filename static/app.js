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
const ACTIVE=['queued','running','waiting_approval','paused','interrupted'];
const taskNumber=t=>t.project_number??t.task_id??t.id;
const taskTitle=t=>t.title||t.workflow?.steps?.[0]?.title||(t.prompt||'Поручение').trim().split('\n')[0].slice(0,100);
/* Small local Markdown renderer. Model content is untrusted: raw HTML and images are never executed/fetched. */
function mdInline(value){
  const s=String(value??'');let out='',at=0;
  const tokens=/`([^`\n]+)`|!\[([^\]]*)\]\([^\n)]*\)|\[([^\]\n]+)\]\(([^\s)]+)\)|\*\*([^*\n]+)\*\*|__([^_\n]+)__|~~([^~\n]+)~~|\*([^*\n]+)\*|_([^_\n]+)_/g;
  for(const m of s.matchAll(tokens)){
    out+=E(s.slice(at,m.index));at=m.index+m[0].length;
    if(m[1]!=null)out+='<code>'+E(m[1])+'</code>';
    else if(m[2]!=null)out+=E(m[2]||'Изображение');
    else if(m[3]!=null){const url=m[4];out+=/^https?:\/\/[^\s<>"']+$/i.test(url)?'<a href="'+E(url)+'" target="_blank" rel="noopener noreferrer">'+E(m[3])+'</a>':E(m[3])+' ('+E(url)+')'}
    else if(m[5]!=null||m[6]!=null)out+='<strong>'+E(m[5]??m[6])+'</strong>';
    else if(m[7]!=null)out+='<del>'+E(m[7])+'</del>';
    else out+='<em>'+E(m[8]??m[9])+'</em>';
  }return out+E(s.slice(at));
}
function markdown(value){
  const lines=String(value??'').replace(/\r\n?/g,'\n').split('\n');let i=0,out='';
  const cells=line=>line.trim().replace(/^\||\|$/g,'').split('|').map(x=>x.trim());
  const tableSep=line=>Boolean(line&&line.includes('|')&&cells(line).every(c=>/^:?-{3,}:?$/.test(c)));
  const listType=line=>/^\s*[-+*]\s+/.test(line)?'ul':/^\s*\d+[.)]\s+/.test(line)?'ol':'';
  const block=(line,n)=>/^\s*(?:```|~~~|#{1,6}\s|>|(?:---+|\*\*\*+)\s*$)/.test(line)||listType(line)||(line.includes('|')&&tableSep(lines[n+1]));
  while(i<lines.length){
    const l=lines[i];if(!l.trim()){i++;continue}
    const fence=l.match(/^\s*(```+|~~~+)\s*([\w+-]*)\s*$/);
    if(fence){const buf=[];i++;while(i<lines.length&&!lines[i].trim().startsWith(fence[1]))buf.push(lines[i++]);if(i<lines.length)i++;out+='<div class="md-code">'+(fence[2]?'<div class="md-language">'+E(fence[2])+'</div>':'')+'<pre><code>'+E(buf.join('\n'))+'</code></pre></div>';continue}
    const h=l.match(/^\s*(#{1,6})\s+(.+)$/);
    if(h){const n=Math.min(5,h[1].length+1);out+='<h'+n+'>'+mdInline(h[2])+'</h'+n+'>';i++;continue}
    if(/^\s*(?:---+|\*\*\*+)\s*$/.test(l)){out+='<hr>';i++;continue}
    if(l.includes('|')&&tableSep(lines[i+1])){const header=cells(l),body=[];i+=2;while(i<lines.length&&lines[i].trim()&&lines[i].includes('|'))body.push(cells(lines[i++]));out+='<div class="md-table"><table><thead><tr>'+header.map(c=>'<th>'+mdInline(c)+'</th>').join('')+'</tr></thead><tbody>'+body.map(r=>'<tr>'+header.map((_,j)=>'<td>'+mdInline(r[j]||'')+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';continue}
    const type=listType(l);
    if(type){out+='<'+type+'>';while(i<lines.length&&listType(lines[i])===type){const item=lines[i++].replace(/^\s*(?:[-+*]|\d+[.)])\s+/,'');out+='<li>'+mdInline(item)+'</li>'}out+='</'+type+'>';continue}
    if(/^\s*>/.test(l)){const buf=[];while(i<lines.length&&/^\s*>/.test(lines[i]))buf.push(lines[i++].replace(/^\s*>\s?/,''));out+='<blockquote>'+buf.map(mdInline).join('<br>')+'</blockquote>';continue}
    const buf=[l];i++;while(i<lines.length&&lines[i].trim()&&!block(lines[i],i))buf.push(lines[i++]);out+='<p>'+buf.map(mdInline).join('<br>')+'</p>';
  }
  return '<div class="markdown">'+out+'</div>';
}

const date=t=>new Date(t*1000).toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
const actions=(name,label,cls='secondary')=>'<button class="'+cls+'" data-act="'+name+'">'+E(label)+'</button>';
const profileLabels={general:'Универсальный / ассистент',python:'Python / разработка',godot:'2D-игра / Godot',design:'Визуализация и дизайн',custom:'Свой набор инструментов'};
const capabilityLabels={python:'Python и unittest',godot:'Godot 4',design:'Векторный дизайн',image_generation:'Генерация изображений'};
const fallbackAdapters=[{id:'python',capability:'python',permission:'execute',permission_label:'Python и unittest в песочнице'},{id:'godot',capability:'godot',permission:'godot',permission_label:'Godot: проверка проекта и GDScript-тесты'},{id:'inkscape',capability:'design',permission:'inkscape',permission_label:'Inkscape: проверка SVG и экспорт'},{id:'layout',capability:'design',permission:'layout',permission_label:'Редактируемые текстовые слои'},{id:'image_generation',capability:'image_generation',permission:'image_generation',permission_label:'локальная генерация: генерация изображений'}];
const adapterCatalog=()=>state.catalog?.adapters||fallbackAdapters;
const permissionCapability=t=>adapterCatalog().find(a=>a.permission===t)?.capability;
const permissionAllowed=t=>!permissionCapability(t)||hasCap(permissionCapability(t));

const caps=p=>p?.environment?.capabilities||[];
const hasCap=(cap,p=current())=>caps(p).includes(cap);
function tabsFor(p){return [['chat','Обзор'],...(hasCap('godot',p)?[['game','Игра · Godot']]:[]),['files',hasCap('design',p)?'Дизайн и файлы':'Файлы'],['tasks','Задачи'],['artifacts','Артефакты'],['journal','Журнал'],['agents','Команда'],['repo','Репозиторий'],['environment','Окружение']]}
function effectiveTools(a){return JSON.parse(a.tools).filter(permissionAllowed)}
function filesBase(){return '/api/projects/'+state.id+'/files'}

Object.assign(state,{chatRefs:[],visionHint:'',selected:null,detail:null,detailTab:'overview',archive:false,search:'',artifacts:[],journal:[],trash:[],polling:false,game:null,gameSearch:''});
function side(){
  $('#projects').innerHTML=state.projects.map(p=>'<div class="project-nav"><button class="nav '+(p.id===state.id&&state.tab!=='system'&&state.tab!=='trash'?'active':'')+'" data-project="'+p.id+'"><span class="project-icon">'+E(p.name.slice(0,1).toUpperCase())+'</span><span>'+E(p.name)+'</span></button>'+(p.id===state.id&&state.tab!=='system'&&state.tab!=='trash'?'<div class="subnav">'+tabsFor(p).map(([id,label])=>'<button class="nav '+(state.tab===id?'active':'')+'" data-tab="'+id+'"><span class="nav-glyph">'+({chat:'⌂',game:'◇',tasks:'☷',artifacts:'▤',journal:'≡',agents:'◎',repo:'⑂',files:'▱',environment:'⚙'}[id])+'</span>'+label+'</button>').join('')+'</div>':'')+'</div>').join('')||'<div class="hint">Пока нет проектов</div>';
  $('#settings').classList.toggle('active',state.tab==='system');$('#trash-nav').classList.toggle('active',state.tab==='trash');
  $('#connection').className='tag '+(localStatus().online?'good':'warn');$('#connection').textContent=localStatus().online?'● Ollama online':'○ Ollama offline';
}
async function loadProject(pid,full=false){
  const base='/api/projects/'+pid;
  const [tasks,agents,team]=await Promise.all([api(base+'/workspace'),full?api(base+'/agents'):Promise.resolve(state.agents),full?api(base+'/team'):Promise.resolve(state.team)]);
  if(state.id!==pid)return;
  const changed=JSON.stringify(tasks)!==JSON.stringify(state.tasks);
  state.tasks=tasks;state.agents=agents;state.team=team;
  if(state.selected&&!tasks.some(t=>t.id===state.selected))state.selected=null;
  const selected=state.selected;
  if(selected&&['chat','tasks'].includes(state.tab)){
    const d=await api(base+'/tasks/'+selected);
    if(state.id===pid&&state.selected===selected){state.detail=d;state.chats=[d]}
  }else{state.detail=null;state.chats=[]}
  if(state.tab==='artifacts')state.artifacts=await api(base+'/artifacts');
  if(state.tab==='journal')state.journal=await api(base+'/journal');
  if(state.tab==='environment'&&(full||state.envInfo?.adapters?.godot?.job?.status==='running'||hasCap('image_generation'))){const info=await api(base+'/environment');if(state.id===pid&&state.tab==='environment'){state.envInfo=info;if(full){const scan=current()?.repo?await api(base+'/scan').catch(()=>null):null;if(state.id===pid&&state.tab==='environment')state.scan=scan}}}
  if(['game','files'].includes(state.tab)&&(full||changed||!state.game)){const tab=state.tab,info=await api(base+'/'+tab);if(state.id===pid&&state.tab===tab)state.game=info}
}
async function refresh(){
  [state.status,state.projects,state.trash,state.catalog,state.modelCatalog]=await Promise.all([api('/api/status'),api('/api/projects'),api('/api/trash'),api('/api/environments'),api('/api/model-catalog').catch(e=>({models:[],error:e.message}))]);
  for(const [k,v] of Object.entries(state.catalog?.capabilities||{})){if(!capabilityLabels[k])capabilityLabels[k]=v.label}
  if(!state.projects.some(p=>p.id===state.id)){state.id=state.projects[0]?.id||null;state.selected=null;state.detail=null;state.chatRefs=[];state.visionHint='';state.chatDraft=''}
  if(current()&&state.tab==='game'&&!hasCap('godot'))state.tab='environment';
  if(state.id&&state.tab!=='system'&&state.tab!=='trash')await loadProject(state.id,true);
  render();
}
function render(){
  side();const p=current();
  $('#crumb').textContent=state.tab==='system'?'Система и модели':state.tab==='trash'?'Корзина':p?p.name+' / '+(tabsFor(p).find(t=>t[0]===state.tab)?.[1]||'Обзор'):'RootWasp';
  if(state.tab==='system'){renderSystem();return}
  if(state.tab==='trash'){$('#content').innerHTML='<div class="topline"><div><h1>Корзина</h1><p class="muted">Удалённые проекты, которые можно восстановить.</p></div></div>'+renderPurgeSummary()+(state.trash.length?'<div class="listbox">'+state.trash.map(p=>'<div class="list-row"><div><strong>'+E(p.name)+'</strong><div class="hint">'+E(p.description)+'</div></div><div class="meta">'+(p.repo?archiveLink(p.id):'')+'<button class="secondary" data-restore="'+p.id+'">Восстановить</button><button class="danger" data-purge="'+p.id+'">Удалить навсегда</button></div></div>').join('')+'</div>':'<div class="empty">Корзина пуста.</div>');return}
  if(!p){$('#content').innerHTML='<div class="welcome"><h1>Ваше рабочее пространство</h1><p>Создайте первый проект и соберите команду.</p>'+actions('project','+ Новый проект','primary')+'</div>';return}
  const focused=state.detail&&state.selected&&['chat','tasks'].includes(state.tab);
  let body=focused?'':'<div class="project-title"><div><div class="eyebrow">'+E(profileLabels[p.environment?.profile]||'Проект')+'</div><h1>'+E(p.name)+'</h1>'+(p.description?'<p class="muted">'+E(p.description)+'</p>':'')+'</div><div class="meta">'+actions('edit-project','Настроить проект')+actions('trash-project','В корзину')+'</div></div>';
  if(state.tab==='chat')body+=renderHome();
  if(state.tab==='game')body+=renderGame();
  if(state.tab==='files')body+=renderFiles();
  if(state.tab==='environment')body+=renderEnvironment();
  if(state.tab==='tasks')body+=renderTaskList();
  if(state.tab==='artifacts')body+='<div class="section-title"><h2>Артефакты</h2><span class="hint">'+state.artifacts.length+' файлов</span></div>'+artifactList(state.artifacts);
  if(state.tab==='journal')body+='<div class="section-title"><h2>Журнал проекта</h2><span class="hint">До 300 последних событий</span></div>'+journalList(state.journal,true);
  if(state.tab==='agents')body+=renderAgents();
  if(state.tab==='repo')body+=renderRepository(p);
  const focus=document.activeElement?.id==='chat-prompt'||document.activeElement?.id==='task-search'||document.activeElement?.id==='game-search';
  const focusId=focus?document.activeElement.id:null;
  const cursor=focus?[document.activeElement.selectionStart,document.activeElement.selectionEnd]:null;
  const opened=new Set([...document.querySelectorAll('details[data-detail][open]')].map(x=>x.dataset.detail));
  const y=window.scrollY;
  const graph=document.querySelectorAll('.flow-scroll')[0], graphLeft=graph?.scrollLeft, graphAtEnd=graph&&graph.scrollWidth-graph.clientWidth-graph.scrollLeft<30;
  $('#content').innerHTML=body;
  document.querySelectorAll('details[data-detail]').forEach(x=>{if(opened.has(x.dataset.detail))x.open=true});
  if(focusId&&document.getElementById(focusId)){const el=document.getElementById(focusId);el.focus({preventScroll:true});el.setSelectionRange(...cursor)}
  window.scrollTo(0,y);
  drawCharts();
  const newGraph=document.querySelectorAll('.flow-scroll')[0];if(newGraph)newGraph.scrollLeft=graphAtEnd||graphLeft==null?newGraph.scrollWidth:graphLeft;
}
function archiveLink(pid){return '<a class="secondary download" href="/api/projects/'+pid+'/repository/archive" download>↓ Архив репозитория</a>'}
function renderRepository(p){
  return '<article class="panel"><div class="row"><h2>Репозиторий</h2>'+tag(p.repo?(p.repo_managed?'Управляемый':'Внешний · только чтение'):'Не подключён',p.repo?'good':'')+'</div>'+(p.repo?'<h3>'+E(p.repo.split('/').filter(Boolean).at(-1))+'</h3><div class="repo-path">'+E(p.repo)+'</div><div class="meta">'+actions('repo-open','Открыть в проводнике')+(p.repo_managed?actions('repo-rename','Переименовать') :actions('files-adopt','Создать управляемую копию'))+archiveLink(p.id)+actions('scan-project','Проверить окружение')+'</div>':'<p class="muted">Подключите существующий проект или создайте рабочую папку.</p><div class="meta">'+actions('files-init','Создать рабочую папку','primary')+actions('import-project','Импорт папки')+actions('repo','GitHub')+actions('local','Подключить только чтение')+'</div>')+'</article>';
}
function renderGame(){
  const g=state.game;
  if(!g)return '<div class="empty">Загрузка проекта…</div>';
  const engine=g.engine||{},ready=engine.installed&&engine.sandbox;
  let html='<div class="section-title"><h2>Игровая разработка</h2>'+tag(ready?'Godot '+engine.version:'Godot / песочница недоступны',ready?'good':'warn')+'</div>';
  if(!ready)html+='<div class="notice">'+(!engine.installed?'Godot 4 не выбран.':'Песочница Bubblewrap недоступна.')+' '+actions('scan-project','Настроить окружение')+'</div>';
  if(!g.connected)return html+'<div class="panel"><h2>Создать игру</h2><p class="muted">Локальный проект Godot 4 с минимальной запускаемой 2D-сценой, исходниками и Git.</p><div class="meta">'+actions('game-init','+ Создать проект Godot','primary')+actions('repo','Подключить GitHub')+actions('local','Локальная папка')+'</div></div>';
  if(!g.godot)return html+'<div class="notice">В корне подключённого репозитория не найден project.godot. Подключите Godot-проект (не родительскую папку).</div><p class="repo-path">'+E(g.path)+'</p>';
  if(!g.managed)html+='<div class="notice">Подключённая локальная папка доступна только для чтения. Создайте управляемую копию, чтобы агенты могли изменять игру. Оригинал сохранится.</div>'+actions('game-adopt','Импортировать копию','primary');
  html+='<div class="panel game-actions"><div class="row"><div><h3>Запуск и сборка</h3><span class="hint">Проверки выполняются без LLM, в песочнице. PCK запускается через Godot.</span></div>'+tag(g.managed?'Управляемый проект':'Только чтение',g.managed?'good':'')+'</div><div class="meta">'+actions('game-check','▶ Проверить запуск','primary')+actions('game-build','Собрать PCK')+actions('game-source','ZIP исходников')+(!state.agents.length?actions('game-team','Создать команду разработки'):'')+'</div><div class="repo-path">'+E(g.path)+'</div></div>';
  const builds=g.builds||[];
  html+='<div class="section-title"><h2>Сборки</h2><span class="hint">'+builds.length+' файлов</span></div>'+(builds.length?'<div class="listbox">'+builds.map(b=>'<div class="list-row"><button class="task-link" data-open-task="'+b.task_id+'"><span class="file-icon">▣</span><span><strong>'+E(b.filename)+'</strong><small>'+E(date(b.created))+' · '+Math.ceil(b.size/1024)+' КБ'+(b.engine_version?' · Godot '+E(b.engine_version):'')+'</small></span></button><a class="secondary download" href="/api/projects/'+state.id+'/game/builds/'+b.id+'/download" download>↓ Скачать</a></div>').join('')+'</div><p class="hint">Для PCK используйте соответствующую версию Godot: <code>'+E(engine.path?'\"'+engine.path+'\"':'godot')+' --main-pack ~/Downloads/game.pck</code>. ZIP открывается через project.godot.</p>':'<div class="empty compact">Сборок пока нет.</div>');
  return html+renderFileList(g);
}
function renderFileList(g){
  let html='';
  const items=(g.files||[]).filter(f=>!state.gameSearch||f.path.toLowerCase().includes(state.gameSearch.toLowerCase()));
  html+='<div class="section-title"><h2>Файлы проекта</h2><div class="meta">'+(g.managed?actions('game-upload','↑ Ассет')+actions('game-new-file','+ Файл'):'')+'</div></div><div class="filterrow"><input id="game-search" placeholder="Поиск файлов" value="'+E(state.gameSearch||'')+'"><span class="hint">'+items.length+' файлов</span></div><div class="listbox game-files">'+items.map(f=>'<div class="list-row"><button class="task-link" '+(f.text?'data-game-file="'+E(f.path)+'"':'disabled')+'><span class="file-icon">'+(f.text?'▤':'◫')+'</span><span><strong>'+E(f.path)+'</strong><small>'+Math.ceil(f.size/1024)+' КБ</small></span></button>'+(f.text?'<button class="secondary" data-game-file="'+E(f.path)+'">'+(g.managed?'Открыть':'Просмотр')+'</button>':'<a class="secondary download" href="'+filesBase()+'/download?path='+E(encodeURIComponent(f.path))+'" download>↓ Скачать</a>')+'</div>').join('')+'</div>';
  html+='<div class="section-title"><h2>Версии</h2>'+(g.managed?'<div class="meta">'+actions('game-checkpoint','Контрольная точка')+actions('game-restore','Восстановить версию')+'</div>':'')+'</div><div class="panel"><h3>Изменения</h3><pre class="logs">'+E(g.changes||'Нет изменений')+'</pre><h3>Последние коммиты</h3><pre class="logs">'+E(g.commits||'Нет коммитов')+'</pre></div>';
  return html;
}
function renderFiles(){
  const g=state.game;
  if(!g)return '<div class="empty">Загрузка файлов…</div>';
  if(!g.connected)return '<div class="panel"><h2>Рабочая папка</h2><p class="muted">Создайте отдельное пространство с шаблоном выбранного окружения или подключите существующий проект.</p><div class="meta">'+actions('files-init','Создать рабочую папку','primary')+actions('repo','GitHub')+actions('import-project','Импорт папки')+actions('local','Локальная папка')+'</div></div>';
  return '<div class="panel"><div class="row"><h3>Рабочая папка</h3>'+tag(g.managed?'Управляемая':'Только чтение',g.managed?'good':'')+'</div><div class="repo-path">'+E(g.path)+'</div>'+(!g.managed?actions('files-adopt','Импортировать управляемую копию'):'')+'</div>'+renderFileList(g);
}
function renderEnvironment(){
  const p=current(), e=p.environment||{profile:'general',capabilities:[]}, adapters=state.envInfo?.adapters||{};
  let html='<div class="section-title"><h2>Окружение проекта</h2>'+actions('environment','Настроить','primary')+'</div><div class="panel"><h3>'+E(profileLabels[e.profile]||e.profile)+'</h3><p class="muted">Настройки действуют только для этого проекта. Модели общие; компоненты можно выбрать глобальные или приватные. Рабочие папки и разрешения агентов отдельные.</p><div class="meta">'+(caps(p).map(c=>tag(capabilityLabels[c],'good')).join('')||tag('Базовые инструменты'))+(e.profile==='design'?tag(e.design_mode==='direct'?'Прямой дизайн':'Редактируемая вёрстка','good'):'')+'</div></div>';
  if(state.envInfo?.integrations){html+='<div class="section-title"><h2>Адаптеры</h2></div>'+state.envInfo.integrations.filter(a=>e.profile!=='design'||['inkscape','image_generation'].includes(a.id)).map(renderAdapterCard).join('')}else{
  if(hasCap('python'))html+='<article class="panel"><div class="row"><h3>Python</h3>'+tag(adapters.python?.sandbox?'Песочница найдена':'Песочница недоступна',adapters.python?.sandbox?'good':'warn')+'</div><p class="hint">Python '+E(adapters.python?.version||'')+' · запуск кода и unittest. Проверка песочницы доступна в разделе системы.</p></article>';
  if(hasCap('godot'))html+=godotComponent(adapters.godot||{});
  }
  if(hasCap('design')&&!state.envInfo?.integrations)html+='<article class="panel"><h3>Дизайн и графические редакторы</h3><p class="hint">Inkscape подключается через отдельный адаптер. Остальные редакторы обнаруживаются в системе, но пока управляются вручную.</p>'+((adapters.design?.editors||[]).map(x=>'<div class="list-row"><strong>'+E(x.name)+'</strong>'+tag(x.path?'Найден':'Не установлен',x.path?'good':'')+'</div>').join(''))+'</article>';
  if(!state.agents.length)html+='<section class="panel stacked"><div class="row"><div><h3>Команда по шаблону</h3><span class="hint">'+E(presetDescription(e.profile))+'</span></div>'+actions('team-preset','Создать команду','primary')+'</div></section>';
  else if(e.profile==='design'&&current()?.repo_managed)html+='<section class="panel stacked"><div class="row"><div><h3>Визуальная команда</h3><span class="hint">Art Director · Image Artist · Layout Designer · Vector Designer · Visual QA</span></div>'+actions('design-team','Обновить дизайн-команду','primary')+'</div></section>';
  return html+renderScan()+ '<div class="panel"><h3>Базовые инструменты</h3><p class="muted">Разрешения задаются для каждого агента. Интернет-ресерч по умолчанию выключен.</p></div>';
}
function renderAdapterCard(a){
  const g=a.status||{},job=g.job||{};
  if(a.id==='image_generation'&&a.enabled)return '<article class="panel"><div class="row"><div><h3>Генерация изображений</h3><div class="hint">Назначьте графическую модель агенту в настройках команды. Модель запускается напрямую, без отдельного приложения.</div></div>'+actions('model-manager','Каталог моделей')+'</div><div class="meta">'+tag(g.ready?'Готово':'Загрузите модель',g.ready?'good':'warn')+'<button class="secondary" data-run-adapter="image_generation" data-adapter-tool="generate_image" '+(g.ready?'':'disabled')+'>Сгенерировать изображение</button><button class="secondary" data-disable-adapter="image_generation">Отключить от проекта</button></div></article>';


  if(!a.enabled)return '<article class="panel component-card"><div class="row"><div><h3>'+E(a.label)+'</h3><span class="hint">'+E(a.description)+'</span></div>'+tag('Не подключён')+'</div><button class="secondary" data-enable-adapter="'+E(a.id)+'">Подключить к проекту</button></article>';
  return '<article class="panel component-card"><div class="row"><h3>'+E(a.label)+'</h3>'+tag(g.installed?'Компонент найден':'Компонент не найден',g.installed?'good':'warn')+'</div><p class="hint">'+E(a.description)+'</p>'+(g.path?'<div class="repo-path">'+E(g.path)+'</div>':'')+(g.version?'<span class="hint">'+E(g.version)+'</span>':'')+'<div class="meta">'+tag(g.sandbox?'Песочница найдена':'Песочница недоступна',g.sandbox?'good':'warn')+tag('Разрешение: '+a.permission)+'</div>'+(g.setup_hint&&!g.installed?'<p class="notice">'+E(g.setup_hint)+'</p>':'')+
    (job.status==='running'?'<div class="component-progress"><div class="component-loading"></div></div><p>'+E(job.message)+'</p>':(job.status==='error'?'<p class="notice">'+E(job.message)+'</p>':'')+'<div class="meta">'+(a.setup_modes.includes('global')?'<button class="secondary" data-config-adapter="'+E(a.id)+'">Использовать глобальный</button>':'')+(a.setup_modes.includes('private')&&g.can_install!==false?'<button class="secondary" data-install-adapter="'+E(a.id)+'">Установить для проекта</button>':'')+'</div>')+
    '<div class="meta">'+(a.tools||[]).filter(t=>t.manual).map(t=>'<button class="secondary" data-run-adapter="'+E(a.id)+'" data-adapter-tool="'+E(t.name)+'" '+(!g.installed||!g.sandbox?'disabled':'')+'>'+E(t.name==='inkscape_export'?'Экспорт SVG':t.name==='inkscape_inspect'?'Проверить SVG':t.name)+'</button>').join('')+'</div><div class="meta"><button class="secondary" data-disable-adapter="'+E(a.id)+'">Отключить от проекта</button></div><details><summary>Инструменты · '+a.tools.length+'</summary>'+a.tools.map(t=>'<div class="hint"><strong>'+E(t.name)+'</strong> — '+E(t.description)+'</div>').join('')+'</details></article>';
}
async function enableAdapter(id){
  const a=adapterCatalog().find(x=>x.id===id);if(!a)return;
  const capabilities=[...new Set([...caps(current()),a.capability])];
  const profile=capabilities.includes('design')&&capabilities.includes('image_generation')&&capabilities.length===2?'design':capabilities.length===1&&['python','godot'].includes(capabilities[0])?capabilities[0]:'custom';
  await api('/api/projects/'+state.id+'/environment',{profile,capabilities});await refresh();
}
async function disableAdapter(id){
  const a=adapterCatalog().find(x=>x.id===id);if(!a||!confirm('Отключить '+a.label+' в этом проекте? Файлы и настройки установленного ПО сохранятся.'))return;
  const capabilities=caps(current()).filter(x=>x!==a.capability);
  const profile=capabilities.length===1&&['python','godot'].includes(capabilities[0])?capabilities[0]:capabilities.length?'custom':'general';
  await api('/api/projects/'+state.id+'/environment',{profile,capabilities});await refresh();
}
function configAdapter(id){
  const a=state.envInfo?.integrations?.find(x=>x.id===id);if(!a)return;
  const found=a.status?.candidates||[];
  openModal('Подключить '+a.label,'<label>Найденные бинарники</label><select name="candidate"><option value="">Указать путь вручную</option>'+found.map(x=>'<option value="'+E(x.path)+'">'+E(x.version+' · '+x.path)+'</option>').join('')+'</select><label>Или абсолютный путь</label><input name="path" placeholder="/usr/bin/'+E(a.id)+'"><p class="hint">Только доверенный установленный нативный компонент.</p>',d=>api('/api/projects/'+state.id+'/adapters/'+id,{mode:'global',path:d.path||d.candidate}),'Подключить');
}
async function installAdapter(id){if(!confirm('Скачать проверенный приватный компонент для этого проекта?'))return;await api('/api/projects/'+state.id+'/adapters/'+id,{mode:'private'});await refresh()}
const toolLabels={prompt:'Описание изображения',negative:'Негативный промпт',steps:'Шаги',cfg:'CFG',seed:'Seed (необязательно)',reference:'Референс PNG/JPEG из проекта',reference_index:'Номер референса в задаче',denoise:'Сила изменения (img2img)',replace:'Заменить собственный результат текущей задачи',source:'Исходный SVG (путь в проекте)',output:'Выходной файл (относительный путь)',format:'Формат',area:'Область',dpi:'DPI',width:'Ширина (px)',height:'Высота (px)',background:'Фон (#RRGGBB)',opacity:'Непрозрачность (0–1)',pdf_version:'Версия PDF',text_to_path:'Преобразовать текст в кривые'};
function manualAdapter(id,tool){
  const a=state.envInfo?.integrations?.find(x=>x.id===id),t=a?.tools.find(x=>x.name===tool);
  if(!t)return;
  const items=Object.entries(t.properties);
  const fields=items.map(([k,v])=>{
    const req=t.required.includes(k),label=E(toolLabels[k]||k);
    if(id==='image_generation'&&['prompt','negative'].includes(k))return '<label>'+label+'</label><textarea name="'+E(k)+'" '+(req?'required':'')+'></textarea>';
    if(v.type==='boolean')return '<label class="check"><input type="checkbox" name="'+E(k)+'">'+label+'</label>';
    if(v.enum)return '<label>'+label+'</label><select name="'+E(k)+'">'+(!req&&v.default===undefined?'<option value="">Авто / не задано</option>':'')+v.enum.map(x=>'<option '+(x===v.default?'selected':'')+' value="'+E(x)+'">'+E(x)+'</option>').join('')+'</select>';
    const numeric=['integer','number'].includes(v.type);
    return '<label>'+label+'</label><input name="'+E(k)+'" '+(numeric?'type="number" step="'+(v.type==='integer'?'1':'any')+'" min="'+(v.minimum??0)+'" max="'+(v.maximum??100000)+'"':'')+' value="'+E(v.default??'')+'" '+(req?'required':'')+' placeholder="'+E(k==='source'?'assets/design.svg':k==='output'?'deliverables/design.png':'')+'">';
  }).join('');
  const imageOptions=id==='image_generation'?catalogModels().filter(m=>m.kind==='image'&&m.ready):[];
  if(id==='image_generation'&&!imageOptions.length){toast('Загрузите графическую модель в каталоге');return}
  const modelField=id==='image_generation'?'<label>Графическая модель</label><select name="image_model">'+imageOptions.map(m=>'<option value="'+E(m.id)+'">'+E(m.name)+'</option>').join('')+'</select>':'';
  openModal(t.name==='inkscape_export'?'Экспорт SVG':t.name==='inkscape_inspect'?'Проверка SVG' :t.name==='generate_image'?'Генерация изображения':t.name,modelField+fields+(id==='image_generation'?'<p class="hint">Размеры кратны 64. Референс необязателен; для img2img укажите путь. Оригинальные файлы не перезаписываются.</p>':'<p class="hint">Растровые настройки применяются только для PNG, PDF version только для PDF. SVG должен быть самодостаточным. Существующий файл не перезаписывается.</p>'),async d=>{
    const args={};for(const [k,v] of items){if(v.type==='boolean'){if(d[k]==='on')args[k]=true}else if(d[k]!==''&&d[k]!==undefined)args[k]=['integer','number'].includes(v.type)?Number(d[k]):d[k]}
    const r=await api('/api/projects/'+state.id+'/adapters/'+id+'/run',{tool,args,image_model:d.image_model});state.selected=r.id;state.tab='tasks';state.detailTab='overview';state.archive=false;
  },'Запустить');
}
const presetNames={general:'Coordinator · Analyst · Assistant · QA',python:'Lead · Architect · Developer · QA',godot:'Producer · Game Designer · Game Developer · QA',design:'Art Director · Image Artist · Vector Designer · Visual QA (Layout Designer — опционально)',custom:'Руководитель · специалисты по выбранным адаптерам · QA'};
function presetDescription(profile){return presetNames[profile]||presetNames.custom}
function presetModelFields(models){const opts=models.map(m=>'<option>'+E(m.name)+'</option>').join('');return '<label>Локальная модель команды</label><select name="model">'+opts+'</select><label>Модель независимого QA</label><select name="qa_model">'+opts+'</select><p class="hint">Для проверки изображений выберите vision-модель. Модели отдельных агентов можно менять после создания.</p>'}
function teamPreset(){
  const models=localStatus().models;if(!models.length){toast('Сначала загрузите локальную модель в разделе «Система и модели»');return}
  openModal('Создать команду по шаблону','<p class="hint">'+E(presetDescription(current()?.environment?.profile||'general'))+'</p>'+presetModelFields(models),async d=>{const r=await api('/api/projects/'+state.id+'/team/preset',d);state.tab='agents';if(r.vision_qa===false)toast('Vision QA не подтверждён: выберите модель с поддержкой изображений')},'Создать');
}
function designTeam(){const models=localStatus().models;if(!models.length){toast('Загрузите локальную модель');return}
  const opts=models.map(m=>'<option>'+E(m.name)+'</option>').join(''),upgrade=Boolean(state.agents.length);
  openModal(upgrade?'Обновить дизайн-команду':'Визуальная команда','<p class="hint">'+(upgrade?'Существующие агенты и поручения сохранятся. Добавится Image Artist; Layout Designer добавляется при режиме редактируемой вёрстки. Текущему QA будет доступна проверка текстовых слоёв. Выбранная модель будет назначена QA.':'Art Director, Image Artist (итоговый дизайн), Vector Designer, независимый Visual QA. Layout Designer добавляется при выборе редактируемой вёрстки.')+'</p><label>Языковая модель</label><select name="model">'+opts+'</select><label>Модель QA (выберите vision-модель)</label><select name="qa_model">'+opts+'</select><p class="hint">Если QA не поддерживает изображения, визуальное поручение потребует вашего решения, а не будет ложно принято.</p>',async d=>{const r=await api('/api/projects/'+state.id+'/adapters/image_generation/team',{...d,upgrade});if(!r.vision_qa)toast('Vision QA не подтверждён: выберите vision-модель в настройках агента')},upgrade?'Обновить команду':'Создать команду');
}
function godotComponent(g){
  const job=g.job||{};
  return '<article class="panel component-card"><div class="row"><h3>Godot 4</h3>'+tag(g.installed?'Установлен '+g.version:'Не установлен',g.installed?'good':'warn')+'</div>'+(g.path?'<div class="repo-path">'+E(g.path)+'</div>':'')+'<p class="hint">'+(g.selection?.mode==='private'?'Приватный компонент проекта':g.selection?.mode==='global'?'Выбран глобальный компонент':'Автоматическое обнаружение')+'</p>'+
  (g.flatpak?'<p class="hint">Найден Flatpak Godot. Для песочницы нужен нативный бинарник или приватный движок.</p>':'')+
  (job.status==='running'?'<div class="component-progress"><div class="component-loading"></div></div><p>'+E(job.message)+'</p>':(job.status==='error'?'<p class="notice">'+E(job.message)+'</p>':'')+'<div class="meta">'+actions('godot-global','Использовать глобальный')+(g.can_install!==false?actions('godot-install','Установить для проекта','primary'):'')+actions('scan-project','Обновить проверку')+'</div>')+'</article>';
}
function renderScan(){
  const s=state.scan;
  if(!current()?.repo)return '';
  if(!s)return '<div class="panel"><h3>Анализ репозитория</h3>'+actions('scan-project','Просканировать')+'</div>';
  const equal=s.environment.capabilities.every(c=>caps(current()).includes(c));
  return '<div class="panel"><div class="row"><h3>Рекомендации по окружению</h3>'+tag(equal?'Соответствует':'Есть рекомендации',equal?'good':'warn')+'</div>'+((s.evidence||[]).map(x=>'<div class="list-row"><strong>'+E(capabilityLabels[x.component]||x.component)+'</strong><span class="hint">'+E(x.file)+'</span></div>').join('')||'<p class="hint">Известные компоненты не обнаружены.</p>')+(s.unsupported?.length?'<p class="notice">Обнаружено, но пока нет адаптера: '+E(s.unsupported.join(', '))+'</p>':'')+(s.evidence?.some(x=>x.component==='godot')&&!s.godot_at_root?'<p class="notice">project.godot находится во вложенной папке. Для проверок подключите корень Godot-проекта.</p>':'')+(!equal?actions('apply-scan','Применить рекомендованный профиль','primary'):'')+'</div>';
}
async function scanProject(){state.tab='environment';await refresh()}
async function applyScan(){if(!state.scan)return;const all=[...new Set([...caps(current()),...state.scan.environment.capabilities])];const profile=all.length===1?all[0]:all.length?'custom':'general';await api('/api/projects/'+state.id+'/environment',{profile,capabilities:all});await refresh()}
function godotGlobal(){const g=state.envInfo?.adapters?.godot||state.game?.engine||{}, found=g.candidates||[];openModal('Глобальный Godot','<label>Найденные нативные бинарники</label><select name="candidate"><option value="">Указать путь вручную</option>'+found.map(x=>'<option value="'+E(x.path)+'">'+E(x.version+' · '+x.path)+'</option>').join('')+'</select><label>Или абсолютный путь к исполняемому Godot 4</label><input name="path" placeholder="/usr/bin/godot"><p class="hint">Выбирайте только доверенный установленный бинарник, а не файл из скачанного проекта.</p>',d=>api('/api/projects/'+state.id+'/components/godot',{mode:'global',path:d.path||d.candidate}),'Использовать')}
async function godotInstall(){if(!confirm('Скачать проверенный Godot 4.5.1 в приватную папку этого проекта? Системная установка не изменится.'))return;await api('/api/projects/'+state.id+'/components/godot',{mode:'private'});state.tab='environment';await refresh()}
function editProject(){const p=current();openModal('Настройки проекта',field('Название','name','',p.name)+'<label>Описание</label><textarea name="description">'+E(p.description)+'</textarea>',d=>api('/api/projects/'+p.id+'/edit',d))}
function repoRename(){const p=current();openModal('Переименовать рабочую папку',field('Название','name','',p.repo.split('/').filter(Boolean).at(-1))+'<p class="hint">История Git и файлы сохраняются. Закройте открытый редактор перед перемещением папки.</p>',d=>api('/api/projects/'+p.id+'/repository/rename',d))}
function importProject(){openModal('Импорт существующего проекта',field('Путь на этом компьютере','path','/home/user/projects/game')+'<p class="hint">Будет создана управляемая копия исходников (до 512 МиБ), оригинал не изменится. Git-история локального импорта начинается заново. Сервис предложит окружение после сканирования.</p>',async d=>{await api('/api/projects/'+state.id+'/import',d);state.tab='environment'},'Импортировать')}
async function repoOpen(){await api('/api/projects/'+state.id+'/repository/open',{});toast('Запрошено открытие папки')}
async function fileAction(action){await api(filesBase()+'/'+action,{});state.game=null;await refresh()}
async function gameAction(action,data={}){
  const pid=state.id;
  const r=await api('/api/projects/'+pid+'/game/'+action,data);
  if(['check','build','source'].includes(action)){state.selected=r.id;state.detailTab='logs';state.tab='tasks';state.archive=false}
  state.game=null;await refresh();
}
async function gameFile(path){
  const f=await api(filesBase()+'/file',{path});
  const editable=state.game?.managed;
  openModal('Файл: '+f.path,'<textarea class="code-editor" name="content" spellcheck="false" '+(editable?'':'readonly')+'>'+E(f.content)+'</textarea>',async d=>{
    if(editable)await api(filesBase()+'/file',{path:f.path,content:d.content,sha:f.sha});
  },editable?'Сохранить':'Закрыть');
}
function newGameFile(){openModal('Новый файл',field('Путь','path',hasCap('godot')?'scripts/player.gd':hasCap('python')?'src/module.py':'docs/notes.md')+'<label>Содержимое</label><textarea class="code-editor" name="content" spellcheck="false"></textarea>',d=>api(filesBase()+'/file',d),'Создать')}
function uploadGameAsset(){openModal('Импорт ассета','<label>Файл (до 8 МиБ)</label><input type="file" name="file" accept=".png,.jpg,.jpeg,.webp,.wav,.ogg,.flac,.ttf,.otf,.svg,.blend,.kra,.xcf,.psd,.pdf" required><label>Путь в проекте (необязательно)</label><input name="path" placeholder="assets/my_asset.png"><p class="hint">Оригинал не изменяется. Существующий файл не перезаписывается.</p>',async d=>{
 const f=d.file;if(!f||!f.size||f.size>8*1024**2)throw Error('Выберите файл до 8 МиБ');
 const bytes=new Uint8Array(await f.arrayBuffer());let str='';for(let i=0;i<bytes.length;i+=32768)str+=String.fromCharCode(...bytes.subarray(i,i+32768));
 await api(filesBase()+'/upload',{path:d.path||'assets/'+f.name,content:btoa(str)});
},'Импортировать')}
function gameTeam(){const models=localStatus().models;if(!models.length){toast('Загрузите локальную модель');return}openModal('Команда разработки игры','<p class="hint">Создаст Producer, Developer и независимого QA с Godot-тестами и согласованием плана.</p><label>Модель для команды</label><select name="model">'+models.map(m=>'<option>'+E(m.name)+'</option>').join('')+'</select>',d=>api('/api/projects/'+state.id+'/game/team',d),'Создать')}
function gameRestore(){const revisions=(state.game?.commits||'').trim().split('\n').filter(Boolean);if(!revisions.length){toast('Нет контрольных точек');return}openModal('Восстановить версию','<p class="notice">Текущие изменения сначала сохранятся отдельным коммитом. Затем рабочая копия будет восстановлена к выбранной версии. Игнорируемые файлы не затрагиваются.</p><label>Версия</label><select name="revision">'+revisions.map(v=>'<option value="'+E(v.split(' ')[0])+'">'+E(v)+'</option>').join('')+'</select>',d=>api(filesBase()+'/restore',d),'Восстановить') }
function gameCheckpoint(){openModal('Контрольная точка',field('Название коммита','message','Добавлена игровая механика'),d=>api(filesBase()+'/checkpoint',d),'Сохранить')}
function renderAgents(){
  return '<div class="section-title"><h2>Команда <span class="muted">· '+state.agents.length+'</span></h2><div class="meta">'+(!state.agents.length?actions('team-preset','Создать команду по шаблону','primary'):'')+actions('team','Настроить команду')+actions('agent','+ Агент',state.agents.length?'primary':'secondary')+'</div></div>'+
  (state.team?'<div class="team-strip"><span>Руководитель <strong>'+E(roleName(state.team.leader_id))+'</strong></span><span>QA <strong>'+E(roleName(state.team.reviewer_id))+'</strong></span><span>'+E(state.team.max_calls)+' вызовов / '+E(state.team.max_minutes)+' мин</span></div>':'')+
  (state.agents.length?'<div class="grid">'+state.agents.map(a=>{let [c,t]=modelInfo(a.model,a.context);return '<article class="panel agent"><div class="agent-head"><div class="avatar">'+E(a.name.slice(0,2).toUpperCase())+'</div><div><h3>'+E(a.name)+'</h3><div class="muted">'+E(a.role)+'</div></div></div><div class="mono">'+E(a.model)+'</div>'+(a.image_model?'<div class="hint">Изображения: '+E(catalogModels().find(m=>m.id===a.image_model)?.name||a.image_model)+'</div>':'')+'<div class="meta">'+tag(t,c)+tag(a.context/1024+'K context')+'</div><div class="hint">Инструменты: '+E(effectiveTools(a).join(', ')||'нет')+'</div><div class="agent-actions"><button class="secondary" data-edit="'+a.id+'">Настроить</button><button class="secondary" data-task="'+a.id+'">Поручение</button></div></article>'}).join('')+'</div>':'<div class="empty">В проекте ещё нет агентов.</div>');
}
function renderHome(){
  if(state.detail&&state.selected)return renderTaskDetail(state.detail);
  const active=state.tasks.filter(t=>!t.archived&&ACTIVE.includes(t.status));
  let out='<div class="section-title"><h2>Рабочая область</h2><span class="hint">'+active.length+' активных · '+state.tasks.filter(t=>t.status==='done').length+' завершено</span></div>';
  const attention=state.tasks.filter(t=>!t.archived&&['failed','needs_review','interrupted','waiting_approval','paused'].includes(t.status));
  if(attention.length)out+='<div class="section-title"><h2>Требуют внимания</h2>'+tag(attention.length,'bad')+'</div>'+taskRows(attention.slice(0,5));
  out+=renderChat();
  const running=active.filter(t=>!attention.includes(t));if(running.length)out+='<div class="section-title"><h2>Активные задачи</h2></div>'+taskRows(running);
  const recent=state.tasks.filter(t=>!t.archived&&!ACTIVE.includes(t.status)&&!attention.includes(t)).slice(0,5);
  out+='<div class="section-title"><h2>Недавние задачи</h2><button class="secondary" data-tab="tasks">Все задачи</button></div>'+taskRows(recent);
  return out;
}
function taskRows(items){
  return items.length?'<div class="listbox">'+items.map(t=>'<div class="list-row task-row '+(t.id===state.selected?'selected':'')+'"><button class="task-link" data-open-task="'+t.id+'"><span class="task-dot '+E(t.status)+'"></span><span><strong>'+E(taskTitle(t))+'</strong><small>№ '+E(taskNumber(t))+' · '+E(roleName(t.agent_id))+' · '+E(date(t.created))+'</small></span></button>'+workflowTag(t.status)+(t.archived?'<button class="icon" data-unarchive="'+t.id+'" title="Восстановить из архива">↶</button>':!ACTIVE.includes(t.status)?'<button class="icon" data-archive="'+t.id+'" title="Архивировать">⊟</button>':'')+'</div>').join('')+'</div>':'<div class="empty compact">Нет задач.</div>';
}
function renderTaskList(){
  if(state.detail&&state.selected)return renderTaskDetail(state.detail);
  const items=state.tasks.filter(t=>Boolean(t.archived)===state.archive&&(!state.search||(taskTitle(t)+' '+t.prompt).toLowerCase().includes(state.search.toLowerCase())));
  return '<div class="section-title"><h2>Задачи</h2>'+actions('task','+ Поручение','primary')+'</div><div class="filterrow"><div class="segmented"><button class="'+(!state.archive?'active':'')+'" data-archive-view="0">Текущие</button><button class="'+(state.archive?'active':'')+'" data-archive-view="1">Архив</button></div><input id="task-search" placeholder="Поиск поручения" value="'+E(state.search)+'"></div>'+taskRows(items)+(state.detail?renderTaskDetail(state.detail):'');
}
function artifactList(items){
  if(!items.length)return '<div class="empty compact">Артефакты появятся после работы агентов.</div>';
  return '<div class="listbox">'+items.map(a=>'<div class="list-row"><button class="task-link" data-artifact="'+a.id+'"><span class="file-icon">▤</span><span><strong>'+E(a.name)+'</strong><small>'+E(({file:'Файл проекта',deliverable:'Результат этапа',report:'Отчёт',execution:'Вывод исполнения',source:'Исходный код',research:'Веб-источник',export:'Экспорт'})[a.kind]||a.kind)+' · #'+taskNumber(a)+' · '+E(date(a.created))+' · '+Math.ceil(a.size/1024)+' КБ</small></span></button><a class="secondary download" href="/api/projects/'+state.id+'/artifacts/'+a.id+'/download" download>↓</a></div>').join('')+'</div>';
}
function nameFor(t,id){return t?.workflow?.participants?.[String(id)]?.name||roleName(id)}
function journalList(events,project=false){
  if(!events.length)return '<div class="empty compact">Событий пока нет.</div>';
  return '<div class="journal">'+events.slice().reverse().map(e=>'<div class="journal-row"><time>'+E(new Date(e.time*1000).toLocaleTimeString('ru-RU'))+'</time><span class="event-label">'+E(e.kind==='output_retry'?'Повтор этапа':e.kind==='output_check'?'Проверка файлов':e.kind==='handoff'?'Передача':e.kind==='execution'?'Код':e.kind.startsWith('model')?'LLM':e.kind==='stop'?'Стоп':'Событие')+'</span><span>'+E(e.message)+(project?' <button class="inline-link" data-open-task="'+e.task_id+'" data-task-tab="logs">#'+taskNumber(e)+'</button>':'')+'</span></div>').join('')+'</div>';
}
function liveAgents(t){
  const active=new Set();for(const e of t.events||[]){if(e.kind==='model_start')active.add(e.agent_id);else if(['model_end','agent_done'].includes(e.kind))active.delete(e.agent_id)}
  return t.status==='running'?active:new Set();
}
function flowDiagram(t){
  const events=t.events||[], all=events.filter(e=>e.kind==='handoff'), handoffs=all.slice(-40), live=liveAgents(t);
  const recentModel=events.filter(e=>['model_start','model_end','agent_done'].includes(e.kind)).at(-1);
  const node=(id,active)=>'<div class="flow-node '+(active?'flow-active':'')+'"><span class="flow-avatar">'+E(nameFor(t,id).slice(0,2).toUpperCase())+'</span><strong>'+E(nameFor(t,id))+'</strong>'+(active?'<span class="flow-pulse"></span>':'')+'</div>';
  let previous=null, links='';
  for(const [i,e] of handoffs.entries()){
    if(previous!==e.source_id){if(previous!==null)links+='<span class="flow-break" title="Следующая передача">·</span>';links+=node(e.source_id,false)}
    const active=live.has(e.target_id)&&!handoffs.slice(i+1).some(x=>x.target_id===e.target_id);
    links+='<div class="flow-connector" title="'+E(e.message)+'"><time>'+E(new Date(e.time*1000).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',second:'2-digit'}))+'</time><div class="flow-edge '+(active?'flow-edge-live':'')+'"><span></span><i></i></div></div>'+node(e.target_id,active);
    previous=e.target_id;
  }
  return '<section class="flow-panel"><div class="row"><h3>Передачи между агентами</h3><span class="hint">'+all.length+' передач</span></div>'+(all.length>40?'<p class="hint">Последние 40 передач · полная история в журнале</p>':'')+(links?'<div class="flow-scroll" tabindex="0"><div class="flow-chain">'+links+'</div></div>':recentModel?'<div class="flow-chain">'+node(recentModel.agent_id,live.has(recentModel.agent_id))+'</div>':'<p class="hint">Передач пока нет.</p>')+'</section>';
}
function workflowTagText(status){return ({done:'Завершено',failed:'Ошибка',cancelled:'Остановлено',needs_review:'Нужны правки',waiting_approval:'Согласование',paused:'Пауза',queued:'В очереди',running:'В работе'})[status]||status}
function timeline(t){
  const events=t.events||[], handoffs=events.filter(e=>e.kind==='handoff');
  
  const ids=[...new Set(events.flatMap(e=>[e.agent_id,e.source_id,e.target_id]).filter(Boolean))];
  const starts=events.filter(e=>e.kind==='model_start'), ends=events.filter(e=>e.kind==='model_end');
  const end=t.status==='running'?Math.max(Date.now()/1000,events.at(-1)?.time||t.created):events.at(-1)?.time||t.created;
  const span=Math.max(1,end-t.created);
  let rows=ids.map(id=>{
    const segments=starts.filter(e=>e.agent_id===id).map(e=>{
      const next=starts.find(x=>x.agent_id===id&&x.id>e.id);
      const finish=ends.find(x=>x.agent_id===id&&x.id>e.id&&(!next||x.id<next.id))||next;
      const stop=finish?.time||end;
      const left=Math.max(0,100*(e.time-t.created)/span), width=Math.max(.6,100*(stop-e.time)/span);
      return '<span class="timeline-segment '+(!finish&&t.status==='running'?'live':'')+'" data-left="'+Math.min(100,left).toFixed(2)+'" data-width="'+Math.min(100-left,width).toFixed(2)+'" title="'+E(nameFor(t,id))+' · '+Math.round(stop-e.time)+' сек"></span>'
    }).join('');
    return '<div class="lane"><div class="lane-label">'+E(nameFor(t,id))+'</div><div class="lane-track">'+segments+'</div></div>';
  }).join('');
  return flowDiagram(t)+'<section class="panel stacked"><div class="row"><h3>Время работы агентов</h3><span class="hint">'+Math.round(span)+' сек</span></div>'+(rows?'<div class="timeline">'+rows+'<div class="axis"><span>0 с</span><span>'+Math.round(span/2)+' с</span><span>'+Math.round(span)+' с</span></div></div>':'<p class="hint">Для старой задачи структурированный таймлайн не записывался.</p>')+'</section><details class="panel stacked" data-detail="handoff-history"><summary>Журнал передач</summary>'+(handoffs.length?'<div class="handoff-list">'+handoffs.map(e=>'<div class="handoff"><time>'+E(new Date(e.time*1000).toLocaleTimeString('ru-RU'))+'</time><span class="person-chip">'+E(nameFor(t,e.source_id))+'</span><span class="handoff-arrow">→</span><span class="person-chip">'+E(nameFor(t,e.target_id))+'</span><small>'+E(e.message)+'</small></div>').join('')+'</div>':'<p class="hint">Передач пока не зафиксировано.</p>')+'</details>';
}
function resourcePanel(t){
  const samples=t.samples||[],last=samples.at(-1)||{};
  const tiles=[['cpu','CPU',last.cpu==null?'—':Math.round(last.cpu)+'%','#ac784c'],['gpu','GPU',last.gpu==null?'—':Math.round(last.gpu)+'%','#5e8e74'],['ram','RAM',last.ram_used==null?'—':fmt(last.ram_used)+' / '+fmt(last.ram_total),'#748fab'],['vram','VRAM',last.vram_used==null?'—':fmt(last.vram_used)+' / '+fmt(last.vram_total),'#a48db5']];
  const m=t.workflow?.metrics||{};
  return '<div class="resource-grid">'+tiles.map(([key,label,val,color])=>'<div class="panel resource-card"><span class="muted">'+label+'</span><strong>'+E(val)+'</strong><canvas class="resource-chart" data-series="'+key+'" data-color="'+color+'" aria-label="График '+label+'"></canvas></div>').join('')+'</div><p class="hint">Нагрузка всей машины, не только задачи. GPU: '+E(last.gpu_temperature==null?'—':Math.round(last.gpu_temperature)+' °C')+' · '+E(last.gpu_power==null?'—':Math.round(last.gpu_power)+' Вт')+'. Выборка каждые 2 секунды во время выполнения. '+(samples.length?E(date(last.time)):'Нет записанных измерений.')+'</p>'+(Object.keys(m).length?'<section class="panel stacked"><h3>Метрики агентов</h3>'+Object.entries(m).map(([id,x])=>'<div class="list-row"><strong>'+E(nameFor(t,id))+'</strong><span class="hint">'+x.calls+' выз. · '+x.input_tokens+' вход · '+x.tokens+' выход · '+Math.round(x.seconds)+' с</span></div>').join('')+'</section>':'');
}
function drawCharts(){
  document.querySelectorAll(".timeline-segment[data-left]").forEach(el=>{el.style.setProperty("--left",el.dataset.left+"%");el.style.setProperty("--width",el.dataset.width+"%")});
  const samples=state.detail?.samples||[];
  document.querySelectorAll('canvas[data-series]').forEach(canvas=>{
    const w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;
    const dpr=window.devicePixelRatio||1;canvas.width=w*dpr;canvas.height=h*dpr;const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
    const color=canvas.dataset.color,key=canvas.dataset.series;ctx.strokeStyle=getComputedStyle(document.documentElement).getPropertyValue('--line');ctx.lineWidth=1;
    for(let i=1;i<=3;i++){ctx.beginPath();ctx.moveTo(0,h*i/4);ctx.lineTo(w,h*i/4);ctx.stroke()}
    const times=samples.map(s=>s.time),start=times[0]||0,span=Math.max(1,(times.at(-1)||0)-start);
    const value=s=>key==='ram'?(s.ram_total&&s.ram_used!=null?100*s.ram_used/s.ram_total:null):key==='vram'?(s.vram_total&&s.vram_used!=null?100*s.vram_used/s.vram_total:null):s[key];
    ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();let drawing=false;
    for(const s of samples){const v=value(s);if(v==null){drawing=false;continue}const x=(s.time-start)/span*w,y=h-3-Math.min(100,Math.max(0,v))*(h-6)/100;if(!drawing){ctx.moveTo(x,y);drawing=true}else ctx.lineTo(x,y)}ctx.stroke();
    if(samples.length===1){const v=value(samples[0]);if(v!=null){ctx.fillStyle=color;ctx.beginPath();ctx.arc(w/2,h-3-v*(h-6)/100,3,0,Math.PI*2);ctx.fill()}}
  });
}
function taskAttention(t){
  const w=t.workflow||{}, step=(w.steps||[]).find(x=>x.status!=='pass'), review=step?.attempts?.at(-1)?.review;
  if(t.status==='waiting_approval')return ['Нужно ваше согласование','Проверьте план и нажмите «Согласовать», чтобы команда начала работу.'];
  if(t.status==='needs_review')return [(w.attention==='missing_outputs'||(!t.workflow&&t.result?.includes('Missing or unverified required output files')))?'Файлы этапа не готовы — QA заблокирован':w.attention==='user_action'?'От вас требуется действие':w.attention==='qa_response_invalid'?'QA не смог сформировать проверку — файлы сохранены':'Нужно ваше решение',review?.feedback||t.result||'QA не принял результат. Продолжите работу или уточните ТЗ.'];
  if(t.status==='failed')return [w.attention==='call_limit'?'Исчерпан лимит вызовов модели':w.attention==='time_limit'?'Исчерпано активное время':w.attention==='context_limit'||/prompt is longer than the context length/i.test(w.error||'')?'Контекст модели переполнен':'Задача остановилась с ошибкой',w.error||t.result||'Откройте журнал для подробностей.'];
  if(t.status==='interrupted')return ['Работа прервана','Продолжите с сохранённого этапа или запустите новое поручение.'];
  if(t.status==='paused')return ['На паузе','Работа продолжится после вашего подтверждения.'];
  return null;
}
function renderTaskDetail(t){
  const w=t.workflow||{}, steps=w.steps||[], cfg=w.config, team=['workflow','discussion'].includes(t.mode);
  const control=(name,label,cls='secondary')=>'<button class="'+cls+'" data-chat-action="'+name+'" data-chat-id="'+t.id+'">'+E(label)+'</button>';
  let buttons='', extra='<button class="secondary" data-rename-task="'+t.id+'">Переименовать</button>';
  if(['done','failed','needs_review','cancelled'].includes(t.status))extra+='<button class="secondary" data-follow-task="'+t.id+'">Доработать</button>';
  if(t.status==='waiting_approval')buttons+=control('approve','Согласовать','primary');
  if(team&&['paused','interrupted','needs_review','failed'].includes(t.status)){
    buttons+=control('resume','Продолжить','primary')+control('extend','Увеличить лимиты')+control('restart','Начать заново');
  }else if(team&&['cancelled','done'].includes(t.status))extra+=control('restart','Начать заново');
  if(['queued','running'].includes(t.status)&&team&&!t.control&&!t.stop_requested)buttons+=control('pause','Пауза');
  if(ACTIVE.includes(t.status)&&!t.stop_requested)buttons+='<button class="danger" data-stop-task="'+t.id+'">■ Остановить</button>';
  if(t.stop_requested&&t.status==='running')buttons+='<span class="hint">Останавливаем…</span>';
  if(!ACTIVE.includes(t.status))extra+='<button class="secondary" data-'+(t.archived?'unarchive':'archive')+'="'+t.id+'">'+(t.archived?'Восстановить':'В архив')+'</button>';
  const list=[['overview','Результат'],['timeline','Таймлайн'],['resources','Ресурсы'],['logs','Журнал'],['artifacts','Артефакты']];
  const sample=t.samples?.at(-1), pct=(a,b)=>a==null||!b?'—':Math.round(100*a/b)+'%';
  const live=t.status==='running'?'<div class="live-strip"><span class="live-dot"></span><span>CPU '+E(sample?.cpu==null?'—':Math.round(sample.cpu)+'%')+'</span><span>GPU '+E(sample?.gpu==null?'—':Math.round(sample.gpu)+'%')+'</span><span>RAM '+E(pct(sample?.ram_used,sample?.ram_total))+'</span><span>VRAM '+E(pct(sample?.vram_used,sample?.vram_total))+'</span><button class="inline-link" data-detail-tab="resources">Графики</button></div>':'';
  const attention=taskAttention(t);
  const notice=attention?'<section class="attention-box '+(t.status==='failed'?'attention-error':'')+'" role="status"><div class="attention-mark">!</div><div><strong>'+E(attention[0])+'</strong><div class="attention-copy">'+E(attention[1])+'</div><div class="task-controls">'+buttons+'</div></div></section>':'';
  const progress=cfg?'<div class="task-progress"><span>'+steps.filter(x=>x.status==='pass').length+'/'+steps.length+' этапов</span><span>'+E(w.calls||0)+' / '+E(cfg.max_calls)+' вызовов</span><span>'+Math.ceil((w.active_seconds||0)/60)+' / '+E(cfg.max_minutes)+' мин</span></div>':'';
  let content=state.detailTab==='timeline'?timeline(t):state.detailTab==='resources'?resourcePanel(t):state.detailTab==='logs'?journalList(t.events||[])+executionPanel(t,id=>nameFor(t,id)):state.detailTab==='artifacts'?outputPanel(t)+artifactList(t.artifacts||[]):chatMessage(t);
  return '<section class="task-detail task-focus"><div class="detail-heading"><div class="row"><button class="back-link" data-close-task>← К задачам</button><div class="meta">'+extra+'</div></div><div class="task-heading-meta"><span class="hint">Задача #'+taskNumber(t)+' · '+E(date(t.created))+'</span>'+workflowTag(t.status)+(t.parent?'<button class="inline-link" data-open-task="'+t.parent.id+'">← Поручение #'+E(t.parent.project_number)+'</button>':'')+'</div><h2>'+E(taskTitle(t))+'</h2>'+progress+(notice||'<div class="task-controls">'+buttons+'</div>')+live+'</div><div class="tabs detail-tabs">'+list.map(([id,label])=>'<button class="tab '+(state.detailTab===id?'active':'')+'" data-detail-tab="'+id+'">'+label+(id==='artifacts'?' · '+(t.artifacts?.length||0):'')+'</button>').join('')+'</div>'+content+'</section>';
}
const workflowLabels={queued:'В очереди',running:'Выполняется',waiting_approval:'Ожидает согласования',paused:'На паузе',interrupted:'Прервано',done:'Готово',failed:'Ошибка',needs_review:'Требует решения',cancelled:'Отменено',pending:'Ожидает',working:'Исполнение',reviewing:'Проверка',pass:'QA PASS',fail:'QA FAIL'};
function executionPanel(t, person){const runs=t.executions||[];if(!runs.length)return '';return '<details data-detail="'+t.id+'-executions"><summary>Исполнение кода · '+runs.length+'</summary>'+runs.map(r=>'<div class="workflow-step"><div class="row"><strong>#'+E(r.id)+' · '+E(person(r.agent_id))+' · '+E(r.tool)+'</strong>'+tag(r.status,['passed','completed'].includes(r.status)?'good':'bad')+'</div><div class="hint">'+E(r.duration)+' сек · exit '+E(r.exit_code??'—')+' · тестов '+E(r.test_count)+'</div><pre class="tasktext logs">'+E(r.output)+'</pre></div>').join('')+'</details>'}
function workflowTag(status){return tag(workflowLabels[status]||status,['done','pass'].includes(status)?'good':['failed','needs_review','fail','interrupted'].includes(status)?'bad':'warn')}
function roleName(id){if(id===0)return 'Адаптер';return state.agents.find(a=>a.id===id)?.name||'—'}
function refFields(chat=false){return '<label>Изображения-референсы (необязательно)</label><input type="file" '+(chat?'id="chat-refs"':'name="references"')+' accept="image/png,image/jpeg" multiple><div class="hint">До 3 PNG/JPEG, по 4 МиБ. Изображения увидит только локальная vision-модель.</div>'+(chat?'<div class="meta">'+state.chatRefs.map((f,i)=>'<span class="tag">'+E(f.name)+' <button type="button" class="inline-link" data-remove-ref="'+i+'">×</button></span>').join('')+'</div><div class="hint">'+E(state.visionHint)+'</div>':'')}
async function encodeReferences(files){
  files=Array.from(files||[]).filter(f=>f.size);
  if(files.length>3||files.some(f=>f.size>4*1024**2))throw Error('До 3 PNG/JPEG, каждый не более 4 МиБ');
  return Promise.all(files.map(async f=>{const bytes=new Uint8Array(await f.arrayBuffer());let str='';for(let i=0;i<bytes.length;i+=32768)str+=String.fromCharCode(...bytes.subarray(i,i+32768));return {name:f.name,data:btoa(str)}}));
}
function referencePanel(t){
  const refs=t.attachments||[],outputs=t.outputs||[];
  return (refs.length?'<section class="reference-panel"><h3>Референсы</h3><div class="reference-grid">'+refs.map(a=>{const url='/api/projects/'+state.id+'/tasks/'+t.id+'/attachments/'+a.id;return '<a class="reference-item" href="'+url+'" target="_blank" rel="noopener"><img src="'+url+'" alt="'+E(a.name)+'" loading="lazy"><span>'+E(a.name)+'</span><small>'+a.width+' × '+a.height+'</small></a>'}).join('')+'</div></section>':'')+
  (outputs.length?'<section class="reference-panel"><h3>Экспортированные файлы</h3>'+outputs.map(f=>'<div class="list-row"><span><strong>'+E(f.path)+'</strong><small> '+E(f.format?.toUpperCase())+(f.width?' · '+f.width+' × '+f.height:'')+'</small></span><a class="secondary download" href="'+filesBase()+'/download?path='+E(encodeURIComponent(f.path))+'" download>↓ Скачать</a></div>').join('')+'</section>':'');
}
function outputPanel(t){
  const files=t.deliverables||((t.outputs||[]).map(f=>({...f,name:f.path,kind:'export',available:true,verified:true})));
  const expected=t.workflow?.expected_outputs||[];
  const required=t.output_mode==='files'||t.workflow?.requires_files||expected.length;
  if(!files.length&&!required&&t.status!=='done')return '';
  const size=n=>!n?'—':n<1024?n+' Б':n<1024**2?(n/1024).toFixed(1)+' КБ':(n/1024**2).toFixed(1)+' МиБ';
  const url=f=>f.artifact_id?'/api/projects/'+state.id+'/artifacts/'+f.artifact_id+'/download':f.build_id?'/api/projects/'+state.id+'/game/builds/'+f.build_id+'/download':filesBase()+'/download?path='+encodeURIComponent(f.path);
  return '<section class="task-outputs"><div class="row"><h3>Итоговые файлы</h3>'+(files.some(f=>f.available)?'<button class="secondary" data-open-results="'+t.id+'">Открыть папку</button>':'')+'</div>'+
    (expected.length?'<div class="hint">Ожидаются: '+E(expected.join(', '))+'</div>':'')+
    (files.length?'<div class="output-list">'+files.map(f=>'<div class="output-row">'+(f.kind==='export'&&f.verified&&(/\.(png|jpe?g)$/i.test(f.path||'')||(f.adapter==='layout'&&/\.svg$/i.test(f.path||'')))?'<a class="output-thumb" target="_blank" rel="noopener" href="/api/projects/'+state.id+'/tasks/'+t.id+'/image-preview?path='+E(encodeURIComponent(f.path))+'"><img loading="lazy" alt="'+E(f.name)+'" src="/api/projects/'+state.id+'/tasks/'+t.id+'/image-preview?path='+E(encodeURIComponent(f.path))+'"></a>':'<span class="output-icon">'+E((f.name.split('.').at(-1)||'FILE').toUpperCase().slice(0,5))+'</span>')+'<div class="output-info"><strong>'+E(f.name)+'</strong><small>'+E(({project:'Файл проекта',export:'Экспорт',artifact:'Сохранённый артефакт',build:'Сборка'})[f.kind]||'Файл')+' · '+E(size(f.size))+(f.text_layers?.length?' · '+f.text_layers.length+' текст. сл.':'')+(f.width?' · '+f.width+' × '+f.height:'')+(!f.verified?' · '+(f.available?(f.kind==='artifact'?'Формат не подтверждён':'Снимок, оригинал не подтверждён'):'Файл недоступен'):'')+'</small></div>'+(f.available?'<a class="secondary download" href="'+E(url(f))+'" download>Скачать ↓</a>':tag('Нет файла','bad'))+'</div>').join('')+'</div>':'<p class="hint">'+(required?'Файлы ещё не найдены.':'Отдельных итоговых файлов нет. Текстовый ответ доступен ниже.')+'</p>')+'</section>';
}
function outputModeField(chat=false,checked=false){return '<label class="check"><input type="checkbox" '+(chat?'id="chat-files-required"':'name="files_required"')+' '+((chat&&state.filesRequired)||checked?'checked':'')+'> Требуются итоговые файлы</label>'}
function renameTask(id){const t=state.detail?.id===id?state.detail:state.tasks.find(x=>x.id===id);if(!t)return;openModal('Переименовать задачу',field('Название','title','Короткое название',taskTitle(t)),async d=>{await api('/api/projects/'+state.id+'/tasks/'+id+'/rename',{title:d.title})})}
function followTask(id){const t=state.detail?.id===id?state.detail:null;if(!t)return;openModal('Доработать поручение #'+taskNumber(t),'<p class="hint">'+E(taskTitle(t))+' — прежнее ТЗ, результат и список файлов передадутся новой задаче. Рабочие файлы могут быть изменены.</p>'+area('Что изменить?','prompt','Например: сделай фон прозрачным и экспортируй PNG')+'<label class="check"><input type="checkbox" name="inherit_references" checked> Использовать прежние референсы</label>'+refFields()+(t.mode==='discussion'?'':outputModeField(false,t.output_mode==='files'||Boolean(t.deliverables?.length))),async d=>{if(!d.prompt.trim())throw Error('Опишите правки');const r=await api('/api/projects/'+state.id+'/tasks/'+id+'/follow-up',{prompt:d.prompt,inherit_references:d.inherit_references==='on',attachments:await encodeReferences(d.references),output_mode:d.files_required==='on'?'files':'auto'});state.selected=r.id;state.detailTab='overview';state.tab='tasks';state.archive=false},'Запустить доработку')}
function contextField(){
  const previous=state.tasks.filter(t=>['done','failed','needs_review','cancelled'].includes(t.status)).slice(0,40);
  if(!previous.length)return '';
  return '<label>Контекст из предыдущего поручения</label><select id="chat-parent"><option value="">Не использовать</option>'+previous.map(t=>'<option value="'+t.id+'" '+(state.chatParent===t.id?'selected':'')+'>#'+taskNumber(t)+' · '+E(taskTitle(t))+'</option>').join('')+'</select>'+(state.chatParent?'<label class="check"><input type="checkbox" id="chat-inherit" '+(state.chatInherit!==false?'checked':'')+'> Перенести прежние референсы</label>':'');
}
function renderChat(){
  if(!state.team&&!state.agents.length)return '<div class="panel"><h2>Создайте команду проекта</h2><p class="hint">'+E(presetDescription(current()?.environment?.profile||'general'))+'</p>'+actions('team-preset','Создать команду по шаблону','primary')+actions('agent','Добавить вручную')+'</div>';
  if(!state.team)return '<div class="empty"><h2>Настройте команду проекта</h2><p>Выберите руководителя, независимого QA и добавьте исполнителей.</p><button class="primary" data-act="team">Настроить команду</button></div>';
  const c=state.team, able=state.agents.length>=3&&c.reviewer_id;
  if(!able&&state.chatMode==='workflow')state.chatMode='discussion';
  let html='<article class="panel team-head"><div class="row"><div><h3>Руководитель: '+E(roleName(c.leader_id))+'</h3><div class="hint">QA: '+E(roleName(c.reviewer_id))+' · '+E(c.max_rounds)+' попытки · '+E(c.max_calls)+' вызовов · '+E(c.max_minutes)+' мин</div></div><button class="secondary" data-act="team">Настроить</button></div></article>';

  html+='<form id="chat-form" class="panel chat-composer"><label for="chat-mode">Режим</label><select id="chat-mode" name="mode"><option value="discussion" '+(state.chatMode==='discussion'?'selected':'')+'>Обсудить с руководителем</option><option value="workflow" '+(state.chatMode==='workflow'?'selected':'')+(able?'':' disabled')+'>Поручение команде</option></select><label for="chat-prompt">Сообщение</label><textarea id="chat-prompt" maxlength="12000" name="prompt" placeholder="Например: разработайте механику инвентаря и проверьте её критерии" required>'+E(state.chatDraft)+'</textarea>'+contextField()+refFields(true)+(state.chatMode==='workflow'?outputModeField(true):'')+'<div class="row chat-actions"><span class="hint">'+(state.chatMode==='workflow'&&c.approval?'План потребует согласования перед выполнением.':state.chatMode==='workflow'?'План запускается после формирования.':'Ответит руководитель, без исполнения задач.')+'</span><button class="primary" type="submit" '+(state.chatBusy||(!able&&state.chatMode==='workflow')?'disabled':'')+'>'+(state.chatBusy?'Отправка…':'Отправить')+'</button></div></form>';
  return html;
}
function chatMessage(t){
  const w=t.workflow||{}, steps=w.steps||[], participants=w.participants||{}, metrics=w.metrics||{};
  const person=id=>participants[String(id)]?.name||roleName(id);
  let s='<article class="chat-message">'+outputPanel(t)+'<details class="task-brief" data-detail="'+t.id+'-brief" '+(t.status==='waiting_approval'?'open':'')+'><summary>Исходное поручение'+(t.attachments?.length?' · '+t.attachments.length+' референс(а)':'')+'</summary>'+markdown(t.prompt)+referencePanel({...t,outputs:[]})+'</details><div class="chat-response">';
  if(t.mode==='workflow'&&t.status==='running'&&w.phase==='plan')s+='<p class="hint">Руководитель формирует план…</p>';
  if(t.control&&t.status==='running')s+='<p class="hint">Запрошена '+(t.control==='pause'?'пауза':'отмена')+' — после текущего этапа.</p>';
  if(steps.length){
    const progress=steps.filter(x=>x.status==='pass').length;
    s+='<div class="section-title"><h3>План и результаты</h3>'+tag(progress+' / '+steps.length+' QA PASS')+'</div><div class="workflow-steps">';
    for(const [i,step] of steps.entries()){
      s+='<details class="workflow-step step-compact" data-detail="'+t.id+'-step-'+i+'" '+(t.status==='waiting_approval'?'open':'')+'><summary><span class="step-title">'+E(step.title)+'<small>'+E(person(step.agent_id))+'</small></span>'+workflowTag(step.status)+'</summary><div class="hint">'+E(person(step.agent_id))+(step.depends_on.length?' · зависит от '+E(step.depends_on.join(', ')):'')+'</div>'+markdown(step.task)+'<div class="hint">Критерии</div>'+markdown(step.criteria)+(step.output_kind&&step.output_kind!=='auto'?'<div class="hint">Результат этапа: '+E(({text:'концепция / текст',files:'файлы',image:'изображение'})[step.output_kind]||step.output_kind)+'</div>':'')+(step.outputs?.length?'<div class="hint">Ожидаемые файлы: '+E(step.outputs.join(', '))+'</div>':'');
      for(const [a,attempt] of step.attempts.entries()){
        s+='<details data-detail="'+t.id+'-'+i+'-'+a+'"><summary>Попытка '+(a+1)+(attempt.review?(attempt.review.code==='missing_outputs'?' · Файлы не созданы':attempt.review.code==='qa_response_invalid'?' · Ошибка ответа QA':' · QA '+E(attempt.review.verdict)):'')+'</summary>';
        if(attempt.verified_outputs?.length)s+='<div class="hint">Проверенные файлы: '+E(attempt.verified_outputs.join(', '))+'</div>';
        if(attempt.work)s+='<div class="work-result">'+markdown(attempt.work)+'</div>';
        if(attempt.review_parts?.length)s+='<div class="hint">Проверка частей: '+E(attempt.review_parts.length)+' / '+E(attempt.review_total||attempt.review_parts.length)+'</div>'+attempt.review_parts.map(part=>'<div class="qa-result '+(part.verdict==='PASS'?'qa-good':'qa-bad')+'"><strong>Часть '+E(part.index)+' · '+E(part.verdict)+'</strong>'+markdown(part.feedback)+'</div>').join('');
        if(attempt.review_history?.length)s+='<div class="hint">Предыдущая проверка сохранена в истории.</div>';
        if(attempt.review)s+='<div class="qa-result '+(attempt.review.verdict==='PASS'?'qa-good':'qa-bad')+'"><strong>'+ (attempt.review.code==='missing_outputs'?'Проверка файлов · QA заблокирован':attempt.review.code==='qa_response_invalid'?'Ошибка ответа QA · изображение сохранено':'QA '+E(attempt.review.verdict))+'</strong>'+markdown(attempt.review.feedback)+'</div>';
        s+='</details>';
      }
      s+='</details>';
    }
    s+='</div>';
  }
  if(t.result&&t.status==='done'){s+='<section class="result-body"><h3>Итоговый отчёт</h3>'+markdown(t.result)+'</section>';}else if(t.result)s+='<details data-detail="'+t.id+'-report"><summary>Сохранённый отчёт</summary>'+markdown(t.result)+'</details>';

  return s+'</div></article>';
}
function teamModal(){
  if(!state.agents.length){toast('Сначала создайте агентов');state.tab='agents';render();return}
  const cfg=state.team||{};
  const lead=cfg.leader_id||state.agents.find(a=>/producer|lead|руковод/i.test(a.name+' '+a.role))?.id||state.agents[0].id;
  const qa=cfg.reviewer_id||state.agents.find(a=>/qa|test|тест/i.test(a.name+' '+a.role)&&a.id!==lead)?.id||0;
  const options=id=>state.agents.map(a=>'<option value="'+a.id+'" '+(a.id===id?'selected':'')+'>'+E(a.name)+' — '+E(a.role)+'</option>').join('');
  const limits=(name,label,values,current,unit)=>'<label>'+label+'</label><select name="'+name+'">'+[...new Set([...values,current])].sort((a,b)=>a-b).map(x=>'<option value="'+x+'" '+(x===current?'selected':'')+'>'+x+' '+unit+'</option>').join('')+'</select>';
  openModal('Команда проекта','<label>Руководитель</label><select name="leader_id">'+options(lead)+'</select><label>Независимый QA</label><select name="reviewer_id"><option value="0">Не назначен (только обсуждение)</option>'+options(qa)+'</select>'+limits('max_rounds','Максимум попыток на этап',[1,2,3,5,8,12],cfg.max_rounds||2,'')+limits('max_calls','Лимит вызовов модели',[12,24,36,48,72,96,120],cfg.max_calls||24,'')+limits('max_minutes','Лимит активного времени',[5,10,20,40,60,90,120,180],cfg.max_minutes||20,'мин')+'<label class="check"><input type="checkbox" name="approval" '+(cfg.approval===0?'':'checked')+'> Согласовывать план перед исполнением</label><label class="check"><input type="checkbox" name="require_tests" '+(!hasCap('python')?'disabled ':'')+(cfg.require_tests?'checked':'')+'> Требовать реальные Python-тесты для каждого этапа</label><label class="check"><input type="checkbox" name="require_godot" '+(!hasCap('godot')?'disabled ':'')+(cfg.require_godot?'checked':'')+'> Требовать Godot-тесты для каждого программного этапа</label><p class="hint">Выберите один режим QA. Интернет-ресерч включается отдельно для нужных агентов в их инструментах.</p>', async d=>{await api('/api/projects/'+state.id+'/team',{...d,approval:d.approval==='on',require_tests:d.require_tests==='on',require_godot:d.require_godot==='on'});state.tab='chat';if(!Number(d.reviewer_id))state.chatMode='discussion'});
}
function extendModal(id){
  const task=state.detail?.id===id?state.detail:state.chats.find(x=>x.id===id);if(!task?.workflow)return;
  const w=task.workflow,cfg=w.config;
  const options=(name,label,values,preferred)=>'<label>'+E(label)+'</label><select name="'+name+'">'+values.map(x=>'<option value="'+x+'" '+(x===preferred?'selected':'')+'>'+x+'</option>').join('')+'</select>';
  openModal('Увеличить лимиты','<p class="hint">Добавляет ресурс к текущему поручению. Уже принятые этапы и история сохранятся. Сейчас использовано '+E(w.calls||0)+' из '+E(cfg.max_calls)+' вызовов.</p>'+options('rounds','Дополнительные попытки на этап',[0,1,2,3,5,8,12],2)+options('calls','Дополнительные вызовы модели',[0,12,24,48,72,120],24)+options('minutes','Дополнительное активное время, мин',[0,10,20,40,60,120,180],20)+area('Что уточнить исполнителю (необязательно)','note','Например: ограничь ответ рабочим кодом'),async d=>{await api('/api/projects/'+state.id+'/chat/'+id+'/extend',d)},'Продолжить');
}
async function chatControl(id,action){
  if(action==='extend'){extendModal(id);return}
  if(action==='restart'){
    openModal('Начать заново','<p class="notice">Будет создано новое поручение с тем же ТЗ и референсами, текущими настройками команды и новым планом. Старые отчёты и файлы останутся. Изменения в репозитории не откатываются.</p>',async()=>{const r=await api('/api/projects/'+state.id+'/chat/'+id+'/restart',{});state.selected=r.id;state.detailTab='overview';state.archive=false},'Начать заново');return;
  }
  if(action==='resume'){
    const w=state.detail?.workflow,cfg=w?.config;
    const pending=w?.steps?.find(x=>x.status!=='pass');
    const renew=cfg&&((w.calls||0)>=cfg.max_calls||(w.active_seconds||0)>=cfg.max_minutes*60||(pending?.attempts?.length>=cfg.max_rounds&&pending.attempts.at(-1)?.review));
    if(w?.attention==='user_action'){openModal('Ответ команде','<p class="notice">'+E(taskAttention(state.detail)?.[1])+'</p><p class="hint">После отправки команда продолжит этап. Исчерпанные лимиты будут пополнены стандартной порцией.</p>'+area('Ваш ответ или описание выполненного действия','note','Уточните требования или укажите, что уже сделано'),async d=>{if(!d.note.trim())throw Error('Укажите ответ или выполненное действие');await api('/api/projects/'+state.id+'/chat/'+id+'/resume',d)},'Продолжить');return}
    if(renew&&!window.confirm('Продолжить с сохранённого этапа? Исчерпанные лимиты будут пополнены: до +2 попыток, +24 вызовов и +20 мин (только исчерпанные).'))return;
  }
  if(action==='cancel'&&!window.confirm('Отменить поручение? Завершённые результаты сохранятся.'))return;
  try{await api('/api/projects/'+state.id+'/chat/'+id+'/'+action,{});await refresh()}catch(e){toast(e.message)}
}
async function pollChat(){
  if(state.polling||!state.id||state.tab==='system'||state.tab==='trash'||$('#modal').open||$('#preview').open||state.chatBusy)return;
  state.polling=true;const pid=state.id;
  try{
    const before=JSON.stringify([state.tasks,state.detail,state.artifacts,state.journal,state.game,state.envInfo]);
    await loadProject(pid);
    if(pid===state.id&&before!==JSON.stringify([state.tasks,state.detail,state.artifacts,state.journal,state.game,state.envInfo]))render();
  }catch{}finally{state.polling=false}
}
document.addEventListener('input',e=>{if(e.target.id==='chat-prompt')state.chatDraft=e.target.value;if(e.target.id==='task-search'){state.search=e.target.value;render()}if(e.target.id==='game-search'){state.gameSearch=e.target.value;render()}});
document.addEventListener('change',async e=>{if(e.target.id==='chat-refs'){const files=[...e.target.files];if(files.length>3||files.some(f=>f.size>4*1024**2)){toast('До 3 изображений по 4 МиБ');return}state.chatRefs=files;state.visionHint='Проверяем vision модели руководителя…';const pid=state.id,model=state.agents.find(a=>a.id===state.team?.leader_id)?.model;render();try{const info=model?await api('/api/models/vision?model='+encodeURIComponent(model)):null;if(pid===state.id){state.visionHint=info?.vision?'Руководитель поддерживает изображения.':'Vision руководителя не подтвержден: он получит только названия и размеры.';render()}}catch{if(pid===state.id){state.visionHint='Не удалось проверить vision модели';render()}}return}if(e.target.id==='chat-parent'){state.chatParent=Number(e.target.value)||null;state.chatInherit=true;render()}if(e.target.id==='chat-inherit')state.chatInherit=e.target.checked;if(e.target.id==='chat-files-required')state.filesRequired=e.target.checked;if(e.target.id==='chat-mode'){state.chatMode=e.target.value;render()}});
document.addEventListener('submit',async e=>{
  if(e.target.id!=='chat-form')return;
  e.preventDefault();if(state.chatBusy||!state.chatDraft.trim())return;
  const pid=state.id;state.chatBusy=true;render();
  try{
    const refs=await encodeReferences(state.chatRefs);const task=await api('/api/projects/'+pid+'/chat',{mode:state.chatMode,prompt:state.chatDraft,attachments:refs,output_mode:state.filesRequired?'files':'auto',parent_task_id:state.chatParent||null,inherit_references:state.chatInherit!==false});
    if(state.id===pid){state.selected=task.id;state.detailTab='overview';state.chatDraft='';state.chatRefs=[];state.filesRequired=false;state.chatParent=null;state.chatInherit=true;state.visionHint='';await refresh();window.scrollTo(0,0)}
  }catch(err){toast(err.message)}finally{state.chatBusy=false;render()}
});
function catalogModels(){return state.modelCatalog?.models||[]}
function modelCatalogPanel(){
  const data=state.modelCatalog||{},filter=state.modelFilter||'all',j=data.job||{},ij=data.image_job||{},active=j.status==='running',progress=active&&j.kind==='image'?ij:j;
  const items=catalogModels().filter(m=>filter==='all'||m.tags?.includes(filter));
  const status=m=>m.architecture_supported===false?tag('Не поддерживается','bad'):m.ready?tag('Готова','good'):m.installed?tag('Нужна среда','warn'):tag('Не скачана');
  const fit=m=>{const c=m.compat||{};return tag(({likely:'Вероятно GPU',offload:'Возможен offload',tight:'Мало памяти',unknown:'Нет данных'})[c.status]||'Нет данных',({likely:'good',offload:'warn',tight:'bad'})[c.status]||'')+' <span class="hint">'+fmt(c.estimate)+'</span>'};
  return '<div class="section-title"><h2>Каталог моделей</h2></div>'+ (data.error?'<div class="notice">'+E(data.error)+'</div>':'')+
    (j.status?'<article class="panel"><div class="row"><strong>'+E(active?'Загрузка модели':j.status==='error'?'Ошибка загрузки':'Модель готова')+'</strong>'+tag(j.status,active?'warn':j.status==='error'?'bad':'good')+'</div><p class="hint">'+E(progress.message||j.message)+'</p>'+(progress.total?'<progress max="'+Number(progress.total)+'" value="'+Number(progress.bytes||0)+'"></progress>':'')+(active&&j.kind==='image'?'<button class="secondary" data-model-cancel="1">Отменить</button>':'')+'</article>':'')+
    '<div class="model-filters">'+['all',...(data.tags||[])].map(t=>'<button class="'+(filter===t?'primary':'secondary')+'" data-model-filter="'+E(t)+'">'+E(t==='all'?'Все':t)+'</button>').join('')+'</div>'+
    '<article class="panel tablewrap"><table><thead><tr><th>Модель</th><th>Возможности</th><th>Веса / статус</th><th>Совместимость</th><th></th></tr></thead><tbody>'+items.map(m=>'<tr><td><strong>'+E(m.name)+'</strong><div class="hint">'+E(m.source||'')+(m.family?' · '+E(m.family):'')+'</div></td><td><div class="model-tags">'+(m.tags||[]).map(t=>tag(t)).join('')+'</div></td><td>'+fmt(m.size)+'<div>'+status(m)+'</div></td><td>'+fit(m)+'</td><td><div class="meta"><button class="secondary" data-model-tags="'+E(m.id)+'">Теги</button>'+(m.kind==='image'&&!m.ready?'<button class="primary" data-model-install="'+E(m.id)+'" '+(active||!m.supported?'disabled':'')+'>'+(m.installed?'Настроить':'Загрузить')+'</button>':'')+((m.installed||m.registered)?'<button class="secondary" data-model-remove="'+E(m.id)+'" '+(active?'disabled':'')+'>Удалить</button>':'')+'</div></td></tr>').join('')+(!items.length?'<tr><td colspan="5" class="muted">Нет моделей с выбранным тегом.</td></tr>':'')+'</tbody></table></article><p class="hint">Совместимость — приблизительная оценка памяти, для LLM при 16K. visual/vision означает анализ изображений, image-generation — генерацию. Автотеги могут быть неполными; добавьте свои. Изображения создаются локально.</p><details class="panel"><summary>Локальные движки</summary><p class="hint">Текст: '+E(localStatus().online?'Ollama подключён':'Ollama недоступен')+' · Изображения: '+E(data.image_runtime?.installed?'Diffusers установлен':'среда установится при загрузке модели')+'</p><div class="meta">'+(data.image_runtime?.installed?'<button class="secondary" data-remove-runtime="image">Удалить среду (веса сохранятся)</button>':'')+(data.image_runtime?.legacy?.safe?'<button class="secondary" data-remove-runtime="legacy">Удалить старую среду ComfyUI</button>':'')+'</div>'+(data.image_runtime?.log?'<pre class="logs">'+E(data.image_runtime.log)+'</pre>':'')+'</details>';
}
function imageModelFields(a){
  if(!hasCap('image_generation'))return a?.image_model?'<input type="hidden" name="image_model" value="">':'';
  const items=catalogModels().filter(m=>m.kind==='image'&&m.ready);
  return '<label>Графическая модель (генерация)</label><select name="image_model"><option value="">Не назначена</option>'+items.map(m=>'<option value="'+E(m.id)+'" '+(a?.image_model===m.id?'selected':'')+'>'+E(m.name)+'</option>').join('')+(a?.image_model&&!items.some(m=>m.id===a.image_model)?'<option value="'+E(a.image_model)+'" selected>Назначенная модель (не готова)</option>':'')+'</select><p class="hint">LLM ведёт диалог и вызывает генерацию. '+(items.length?'Выбор модели включает запись и генерацию изображений.':'Загрузите графическую модель в разделе «Система и модели».')+'</p>';
}
function modelTagsModal(id){const m=catalogModels().find(x=>x.id===id);if(!m)return;openModal('Теги · '+m.name,'<p class="hint">Автоматические теги сохраняются. Дополнительные можно менять.</p>'+(state.modelCatalog.tags||[]).map(t=>'<label class="check"><input type="checkbox" name="model_tag" value="'+E(t)+'" '+(m.manual_tags?.includes(t)?'checked':'')+'>'+E(t)+'</label>').join(''),d=>api('/api/model-catalog',{action:'tags',id,tags:d.model_tags}),'Сохранить')}
async function pollModels(){if(state.tab!=='system'||state.modelPolling)return;state.modelPolling=true;try{const next=await api('/api/model-catalog');if(JSON.stringify(next)!==JSON.stringify(state.modelCatalog)){const finished=state.modelCatalog?.job?.status==='running'&&next.job?.status!=='running';state.modelCatalog=next;if(finished){state.status=await api('/api/status');side()}renderSystem()}}catch(e){}finally{state.modelPolling=false}}
function performanceModal(){
  const mode=state.status?.performance?.mode||'balanced';
  openModal('Производительность','<label>Режим обработки моделей</label><select name="mode">'+[['maximum','Максимальный'],['balanced','Сбалансированный'],['background','Фоновый']].map(([k,v])=>'<option value="'+k+'" '+(k===mode?'selected':'')+'>'+v+'</option>').join('')+'</select><p class="hint">Все режимы используют общую очередь. Максимальный резервирует меньше VRAM; сбалансированный — 3 ГиБ; фоновый использует послойную выгрузку и ограничивает площадь изображения до 768 × 768. Это не ограничение GPU-Util. Новые генерации применяют настройку.</p>',async d=>{const p=await api('/api/performance',{mode:d.mode});state.status.performance=p},'Сохранить')
}
function renderSystem(){let h=state.status?.hardware||{},m=localStatus(), gpu=h.gpus?.[0];$('#content').innerHTML='<div class="topline"><div><h1>Система и модели</h1><p class="muted">Все локальные модели и ресурсы машины.</p></div><button class="primary" data-act="pull">+ Добавить модель</button></div><div class="grid"><article class="panel"><div class="muted">Видеокарта</div><h3>'+E(gpu?.name||'NVIDIA GPU не обнаружена')+'</h3><div class="numbers">'+fmt(gpu?.free)+'</div><div class="hint">Свободно из '+fmt(gpu?.total)+'</div></article><article class="panel"><div class="muted">Оперативная память</div><div class="numbers">'+fmt(h.ram_available)+'</div><div class="hint">Доступно из '+fmt(h.ram_total)+'</div></article><article class="panel"><div class="muted">Процессор</div><h3>'+E(h.cpu||'—')+'</h3><div class="hint">Диск: '+fmt(h.disk_free)+' свободно</div></article></div><article class="panel"><div class="row"><div><h3>Производительность</h3><span class="hint">'+E(({maximum:'Максимальный',balanced:'Сбалансированный',background:'Фоновый'})[state.status?.performance?.mode]||'Сбалансированный')+' · очередь GPU: 1</span></div><button class="secondary" data-act="performance">Настроить</button></div></article>'+modelCatalogPanel()+'<div class="section-title"><h2>Запущенные модели</h2></div><article class="panel"><pre class="tasktext">'+E(m.running?.map(x=>x.name+' · VRAM '+fmt(x.size_vram)+' / '+fmt(x.size)).join('\n')||'Нет загруженных моделей')+'</pre></article><div class="section-title"><h2>Исполнитель кода</h2>'+tag(state.status?.runner?.installed?'Bubblewrap установлен':'Недоступен',state.status?.runner?.installed?'good':'warn')+'</div><article class="panel"><p class="hint">'+E(state.status?.runner?.installed?'Python / unittest · изоляция сети и файлов · до 30 секунд. Работоспособность проверяется при запуске.':'Для включения выполните ./install.sh --no-model в папке RootWasp.')+'</p><button class="secondary" data-act="check-runner" '+(state.runnerBusy?'disabled':'')+'>'+(state.runnerBusy?'Проверяем…':'Проверить песочницу')+'</button>'+(state.runnerCheck?'<div class="tasktext">'+tag(state.runnerCheck.status,state.runnerCheck.status==='passed'?'good':'bad')+' '+E(state.runnerCheck.test_count)+' тест(ов)<pre class="logs">'+E(state.runnerCheck.output)+'</pre></div>':'')+'</article>'+updatePanel()}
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
function renderPurgeSummary(){
  const result=state.purgeSummary;if(!result)return '';
  return '<section class="panel stacked"><div class="row"><div><h3>Проект удалён: '+E(result.name)+'</h3><span class="hint">Результаты очистки</span></div><button class="secondary" data-dismiss-purge>Закрыть</button></div>'+
    (result.done.length?result.done.map(x=>'<div class="list-row">'+E(x.label)+'<span class="tag good">Удалено · '+E(cleanupSize(x.bytes))+'</span></div>').join(''):'')+
    (result.saved.length?'<p class="notice">'+result.saved.map(x=>E(x)).join('<br>')+'</p>':'')+'</section>';
}
function cleanupSize(n){if(n==null)return 'размер неизвестен';if(n>=1024**3)return (n/1024**3).toFixed(2)+' ГиБ';if(n>=1024**2)return (n/1024**2).toFixed(1)+' МиБ';if(n>=1024)return Math.ceil(n/1024)+' КиБ';return n+' Б'}
function cleanupFields(plan){
  const reason={used_by_projects:'Используется в других проектах',component_busy:'Компонент занят установкой или запуском',tasks_running:'Есть задачи в очереди или в работе',unsafe_path:'Путь небезопасен или недоступен для проверки'};
  const shared=plan.shared||[];
  let out='<label>Очистка компонентов</label>';
  if(plan.private)out+='<div class="cleanup-item"><strong>Приватные компоненты проекта</strong><small>'+E(cleanupSize(plan.private.bytes))+' · '+(plan.private.safe?'будут удалены автоматически':'небезопасный путь, будет сохранён')+'</small></div>';
  if(!shared.length)out+='<p class="hint">Нет подходящих общих установленных компонентов для очистки.</p>';
  for(const x of shared){
    const users=(x.used_by||[]).map(p=>p.name+(p.trash?' (в корзине)':'')).join(', ');
    out+='<div class="cleanup-item"><label class="check"><input type="checkbox" name="cleanup" value="'+E(x.id)+'" '+(x.eligible?'checked':'disabled')+'><span>'+E(x.label)+' · '+E(cleanupSize(x.bytes))+'</span></label>'+(!x.eligible?'<small>'+E(reason[x.reason]||'Будет сохранён')+(users?': '+E(users):'')+'</small>':'<small>Не используется другими проектами</small>')+'</div>';
  }
  out+='<div class="row"><strong>Общие компоненты к удалению</strong><strong id="cleanup-total">'+E(cleanupSize(shared.filter(x=>x.eligible&&x.bytes!=null).reduce((a,x)=>a+x.bytes,0)))+'</strong></div><p class="hint">Размер — сумма размеров файлов, фактически освобождённое место может отличаться. Системные компоненты, Ollama и внешние установки не удаляются.</p>';
  return out;
}
async function purgeProject(p){
  const plan=await api('/api/projects/'+p.id+'/purge');
  openModal('Удалить проект навсегда','<p class="notice">Задачи, агенты, артефакты и управляемый репозиторий будут удалены без возможности восстановления. Внешний оригинал не удаляется. Скачайте архив перед удалением.</p>'+
    (p.repo?archiveLink(p.id):'')+cleanupFields(plan)+'<label>Введите точное название '+E(p.name)+'</label><input name="confirmation" required>',async d=>{
      const r=await api('/api/projects/'+p.id+'/purge',{confirmation:d.confirmation,delete_repo:true,cleanup:d.cleanup});
      const saved=(r.cleanup||[]).filter(x=>x.status!=='removed').map(x=>x.label+': '+x.error);
      if(r.preserved_repo)saved.push('Репозиторий сохранён: '+r.preserved_repo);
      if(r.preserved_builds)saved.push('Сборки сохранены: '+r.preserved_builds);
      const done=(r.cleanup||[]).filter(x=>x.status==='removed');
      state.purgeSummary={name:p.name,done,saved};
      toast(saved.length?'Проект удалён. Сохранено: '+saved.join('; '):'Проект удалён'+(done.length?' · очищено '+cleanupSize(done.reduce((a,x)=>a+(x.bytes||0),0)):''));
    },'Удалить навсегда');
  const map=new Map((plan.shared||[]).map(x=>[x.id,x.bytes||0]));
  const total=()=>{$('#cleanup-total').textContent=cleanupSize([...$('#modal-form').querySelectorAll('input[name="cleanup"]:checked')].reduce((a,x)=>a+(map.get(x.value)||0),0))};
  $('#modal-fields').querySelectorAll('input[name="cleanup"]').forEach(x=>x.addEventListener('change',total));
}
function openModal(title,fields,action,submit='Сохранить'){modalAction=action;$('#modal-title').textContent=title;$('#modal-fields').innerHTML=fields;$('#modal-error').textContent='';$('#modal-submit').textContent=submit;$('#modal-submit').disabled=false;$('#modal').showModal()}
function field(label,name,placeholder='',value=''){return '<label>'+E(label)+'</label><input name="'+name+'" value="'+E(value)+'" placeholder="'+E(placeholder)+'" required>'}
function area(label,name,placeholder=''){return '<label>'+E(label)+'</label><textarea name="'+name+'" placeholder="'+E(placeholder)+'"></textarea>'}
function environmentFields(env={profile:'general',capabilities:[],design_mode:'direct'}){
  return '<label>Профиль проекта</label><select name="profile">'+Object.entries(profileLabels).map(([k,v])=>'<option value="'+k+'" '+(env.profile===k?'selected':'')+'>'+E(v)+'</option>').join('')+'</select><div id="custom-capabilities" '+(env.profile==='custom'?'':'hidden')+'><label>Инструменты своего окружения</label>'+Object.entries(capabilityLabels).map(([k,v])=>'<label class="check"><input type="checkbox" name="capability" value="'+k+'" '+(env.capabilities.includes(k)?'checked':'')+'>'+E(v)+'</label>').join('')+'</div><div id="design-mode" '+(env.profile==='design'?'':'hidden')+'><label>Процесс дизайна</label><select name="design_mode"><option value="direct" '+(env.design_mode==='direct'?'selected':'')+'>Прямой дизайн · итоговая генерация с текстом</option><option value="layout" '+(env.design_mode!=='direct'?'selected':'')+'>Редактируемая типографика · отдельная вёрстка</option></select><p class="hint">Прямой режим исключает Layout Designer из новых поручений. Для точных редактируемых надписей выберите вёрстку.</p></div><p class="hint">Профиль определяет инструменты проекта; разрешения задаются отдельно у агентов.</p>';
}
function bindEnvironmentFields(){const f=$('#modal-form');f.elements.profile.addEventListener('change',()=>{$('#custom-capabilities').hidden=f.elements.profile.value!=='custom';$('#design-mode').hidden=f.elements.profile.value!=='design';if($('#preset-preview'))$('#preset-preview').textContent=presetDescription(f.elements.profile.value)})}
function projectModal(){const models=localStatus().models;openModal('Новый проект',field('Название','name','Новый проект')+area('Описание','description','Цели и контекст проекта')+environmentFields()+(models.length?'<label class="check"><input type="checkbox" name="team_template" checked>Создать команду по выбранному шаблону</label><p class="hint" id="preset-preview">'+E(presetDescription('general'))+'</p>'+presetModelFields(models):'<p class="notice">Чтобы автоматически создать команду, сначала скачайте локальную языковую модель. Команду можно создать позднее.</p>')+'<label>Импорт существующего проекта (необязательно)</label><input name="import_path" placeholder="/home/user/projects/game"><p class="hint">При указании пути создаётся отдельная копия и предлагается окружение по результатам сканирования.</p><label class="check"><input type="checkbox" name="create_workspace" checked>Создать отдельную рабочую папку с шаблоном (снимите для подключения GitHub)</label>',async d=>{let r=await api('/api/projects',{name:d.name,description:d.description,environment:{profile:d.profile,capabilities:d.capabilities,design_mode:d.design_mode||"direct"},create_workspace:d.create_workspace==='on'&&!d.import_path,import_path:d.import_path,team_template:d.team_template==='on',model:d.model,qa_model:d.qa_model});if(r.team_error)toast('Проект создан, команда: '+r.team_error);else if(r.team?.vision_qa===false)toast('Команда создана. Выберите vision-модель для QA');state.id=r.id;state.game=null;state.envInfo=null;state.selected=null;state.detail=null;state.tab='environment';state.chatParent=null;state.chatInherit=true;state.filesRequired=false;state.chatDraft='';state.chatRefs=[];state.visionHint='';state.team=null;state.chats=[]},'Создать');bindEnvironmentFields()}
function environmentModal(){openModal('Настроить окружение',environmentFields(current().environment)+'<p class="hint">Остановите активные задачи перед изменением профиля. Если команда требует тесты отключаемого движка, сначала измените требования QA.</p>',async d=>{await api('/api/projects/'+state.id+'/environment',{profile:d.profile,capabilities:d.capabilities,design_mode:d.design_mode||'layout'});state.game=null;state.envInfo=null;state.tab='environment'});bindEnvironmentFields()}
function agentModal(id){if(!current())return;const a=state.agents.find(x=>x.id===id);let models=localStatus().models.filter(m=>!catalogModels().some(x=>x.name===m.name&&x.kind==='other')).map(m=>m.name);if(a&&!models.includes(a.model))models.push(a.model);const saved=a?JSON.parse(a.tools):[];openModal(a?'Настройка агента':'Новый агент',field('Имя','name','Исполнитель',a?.name||'')+field('Роль','role','Специалист проекта',a?.role||'')+(models.length?'<label>Языковая модель (LLM)</label><select name="model">'+models.map(m=>'<option '+(a?.model===m?'selected':'')+'>'+E(m)+'</option>').join('')+'</select>':field('Тег локальной модели','model','qwen3.5:9b-q4_K_M',a?.model||''))+imageModelFields(a)+'<label>Контекст</label><select name="context">'+[4096,8192,16384,32768,65536].map(n=>'<option value="'+n+'" '+(n===(a?.context||16384)?'selected':'')+'>'+n/1024+'K</option>').join('')+'</select><div id="compat" class="hint"></div><label>Инструкции</label><textarea name="prompt" placeholder="Что агент должен делать?">'+E(a?.prompt||'')+'</textarea><label>Инструменты</label>'+[['list','Список файлов проекта'],['read','Чтение файлов проекта'],['write','Запись и редактирование файлов проекта · сохранение артефактов'],...adapterCatalog().map(x=>[x.permission,x.permission_label]),['research','Интернет-ресерч (публичный HTTPS, запросы видны внешнему поисковику)'],['delegate','Делегировать другим агентам проекта']].filter(([id])=>permissionAllowed(id)).map(([id,l])=>'<label class="check"><input type="checkbox" name="tool" value="'+id+'" '+(saved.includes(id)?'checked':'')+'>'+l+'</label>').join(''),async d=>api('/api/projects/'+state.id+'/agents'+(a?'/'+a.id:''),{...d,tools:[...d.tools,...saved.filter(t=>!permissionAllowed(t))]}));const form=$('#modal-form'), update=()=>{let [c,t,v]=modelInfo(form.elements.model.value,Number(form.elements.context.value));$('#compat').innerHTML=tag(t,c)+' '+(v?'Оценка '+fmt(v):'Сначала загрузите модель')};form.elements.image_model?.addEventListener('change',()=>{if(form.elements.image_model.value){for(const id of ['write','image_generation']){const el=form.querySelector('input[name=tool][value='+id+']');if(el)el.checked=true}}});form.elements.model.addEventListener('change',update);form.elements.context.addEventListener('change',update);update()}
function taskModal(id){if(!state.agents.length){toast('Сначала создайте агента');return}openModal('Новое поручение','<label>Агент</label><select name="agent_id">'+state.agents.map(a=>'<option value="'+a.id+'" '+(a.id===id?'selected':'')+'>'+E(a.name)+'</option>').join('')+'</select>'+area('Задача','prompt','Опишите цель и критерии готовности.')+refFields()+outputModeField(),async d=>{const r=await api('/api/projects/'+state.id+'/tasks',{agent_id:d.agent_id,prompt:d.prompt,attachments:await encodeReferences(d.references),output_mode:d.files_required==='on'?'files':'auto'});state.selected=r.id;state.detailTab='overview';state.tab='tasks';state.archive=false},'Запустить')}
function repoModal(local){openModal(local?'Подключить локальный Git':'Подключить GitHub',local?field('Путь к локальной копии','path','/home/user/projects/game'):'<p class="hint">Публичный HTTPS-репозиторий. Приватный можно подключить из локальной копии.</p>'+field('URL репозитория','url','https://github.com/owner/repo'),async d=>{await api('/api/projects/'+state.id+'/repo',{...d,mode:local?'local':'github'});state.tab='environment'},'Подключить')}
function pullModal(){
  let inspection=null,inspectedRepo='';
  openModal('Добавить модель','<label>Источник</label><select name="source"><option value="pull">Ollama · LLM</option><option value="hf_auto">Hugging Face · импорт по ссылке</option><option value="hf_gguf">Hugging Face · GGUF (LLM)</option><option value="hf_image">Hugging Face · SD 1.x/SDXL (checkpoint)</option></select><div id="source-ollama">'+field('Тег Ollama','name','qwen3.5:9b-q4_K_M')+'</div><div id="source-hf" hidden>'+field('Репозиторий Hugging Face','repo','https://huggingface.co/owner/repository')+'<div id="source-auto" hidden><button type="button" class="secondary" id="hf-inspect">Проверить модель</button><div id="hf-info" class="hint"></div><div id="hf-candidates" hidden><label>Файл модели</label><select name="auto_file"></select></div></div><div id="source-gguf">'+field('Квантизация или GGUF-файл (необязательно)','variant','Q4_K_M')+'</div><div id="source-image">'+field('Точный путь к checkpoint .safetensors','file','model.safetensors')+'</div></div><p class="hint">Импорт по ссылке определяет формат, проверяет доступность и оценивает размер модели. Поддерживаемые text-to-image pipeline запускаются локально без сторонних приложений. Закрытые модели требуют доступа у владельца.</p>',async d=>{
    if(d.source==='hf_auto'){
      if(!inspection||inspectedRepo!==d.repo.trim())throw Error('Сначала нажмите «Проверить модель».');
      if(!inspection.supported)throw Error(inspection.reason);
      if(inspection.kind==='pipeline'&&!confirm('Загрузить '+fmt(inspection.size)+' весов и обновить графический движок при необходимости?'))throw Error('Загрузка отменена.');
      return api('/api/model-catalog',{action:'hf_auto',repo:d.repo,file:d.auto_file,revision:inspection.revision,confirm:true});
    }
    return api('/api/model-catalog',{action:d.source,name:d.name,repo:d.repo,variant:d.variant,file:d.file})
  },'Загрузить');
  const form=$('#modal-form'),update=()=>{
    const v=form.elements.source.value;$('#source-ollama').hidden=v!=='pull';$('#source-hf').hidden=v==='pull';$('#source-auto').hidden=v!=='hf_auto';$('#source-gguf').hidden=v!=='hf_gguf';$('#source-image').hidden=v!=='hf_image';
    for(const name of ['name','repo','variant','file']){const el=form.elements[name];el.required=name==='name'?v==='pull':name==='repo'?v!=='pull':name==='file'?v==='hf_image':false;el.disabled=name==='name'?v!=='pull':name==='repo'?v==='pull':name==='file'?v!=='hf_image':v!=='hf_gguf'}
  };
  $('#hf-inspect').onclick=async()=>{
    const repo=form.elements.repo.value.trim(),box=$('#hf-info'),btn=$('#hf-inspect');if(!repo||busy)return;
    btn.disabled=true;inspection=null;box.textContent='Проверяем репозиторий…';$('#hf-candidates').hidden=true;
    try{
      const data=await api('/api/model-catalog',{action:'inspect_hf',repo});if(form.elements.repo.value.trim()!==repo)return;
      inspection=data;inspectedRepo=repo;
      box.innerHTML=tag(data.supported?'Доступна':'Не поддерживается',data.supported?'good':'warn')+' '+E(data.pipeline||data.kind||data.pipeline_tag||'')+(data.size?' · '+fmt(data.size):'')+'<p>'+E(data.reason)+'</p>'+(data.estimate?'<p>Оценка VRAM: '+fmt(data.estimate)+'</p>':'')+(data.ram_estimate?'<p>Оценка RAM: '+fmt(data.ram_estimate)+'</p>':'')+(data.runtime_weights?'<p>Веса в памяти: '+fmt(data.runtime_weights)+'</p>':'')+(data.alternative?'<p class="hint">Меньше скачивание: <a href="'+E(data.alternative)+'" target="_blank" rel="noopener noreferrer">полная BF16-сборка сообщества</a>. Можно вставить эту ссылку и проверить отдельно.</p>':'');
      const list=data.candidates||[];$('#hf-candidates').hidden=!list.length;form.elements.auto_file.innerHTML=list.map(x=>'<option value="'+E(x.file)+'">'+E(x.file)+(x.size?' · '+fmt(x.size):'')+'</option>').join('');
    }catch(e){box.textContent=e.message}finally{btn.disabled=false}
  };
  form.elements.source.addEventListener('change',update);form.elements.repo.addEventListener('input',()=>{inspection=null;$('#hf-info').textContent='';$('#hf-candidates').hidden=true});update();
}
$('#modal-form').addEventListener('submit',async e=>{e.preventDefault();if(busy)return;busy=true;$('#modal-submit').disabled=true;$('#modal-error').textContent='';const f=new FormData(e.target), d=Object.fromEntries(f);d.tools=f.getAll('tool');d.capabilities=f.getAll('capability');d.references=f.getAll('references');d.cleanup=f.getAll('cleanup');d.model_tags=f.getAll('model_tag');try{await modalAction(d);$('#modal').close();await refresh()}catch(e){$('#modal-error').textContent=e.message}finally{busy=false;$('#modal-submit').disabled=false}});
$('#close-modal').onclick=$('#cancel-modal').onclick=()=>{if(!busy)$('#modal').close()};$('#modal').addEventListener('cancel',e=>{if(busy)e.preventDefault()});
$('#check-updates').onclick=checkUpdates;$('#new-project').onclick=projectModal;$('#settings').onclick=()=>{state.tab='system';render();pollModels()};$('#refresh').onclick=()=>refresh().catch(e=>toast(e.message));
async function selectTab(tab){
  state.tab=tab;state.selected=null;state.detail=null;state.detailTab='overview';state.search='';state.gameSearch='';state.game=null;state.envInfo=null;state.scan=null;
  if(state.id&&tab!=='trash'&&tab!=='system')await loadProject(state.id,true);
  render();window.scrollTo(0,0);
}
async function showArtifact(id){
  const a=await api('/api/projects/'+state.id+'/artifacts/'+id);
  $('#preview-title').textContent=a.name;if(/\.md$/i.test(a.name)||['report','deliverable'].includes(a.kind)&&!/[.](svg|json|txt|py|gd|html)$/i.test(a.name)){$('#preview-content').innerHTML=markdown(a.content)}else{$('#preview-content').innerHTML='<pre>'+E(a.content)+'</pre>'}
  $('#preview-download').href='/api/projects/'+state.id+'/artifacts/'+id+'/download';$('#preview').showModal();
}
async function trashProject(){
  if(!confirm('Переместить проект «'+current().name+'» в корзину? Данные и репозиторий сохранятся до окончательного удаления. В корзине можно выгрузить архив.'))return;
  await api('/api/projects/'+state.id+'/trash',{});state.selected=null;state.detail=null;state.id=null;state.tab='trash';await refresh();
}
$('#trash-nav').onclick=()=>selectTab('trash').catch(e=>toast(e.message));
$('#preview-close').onclick=()=>$('#preview').close();
document.addEventListener('click',async e=>{
 const b=e.target.closest('button');if(!b)return;
 try{
  if(b.dataset.modelFilter){state.modelFilter=b.dataset.modelFilter;renderSystem();return}
  if(b.dataset.modelTags){modelTagsModal(b.dataset.modelTags);return}
  if(b.dataset.modelInstall){await api('/api/model-catalog',{action:'install_image',id:b.dataset.modelInstall});await pollModels();return}
  if(b.dataset.modelCancel){await api('/api/model-catalog',{action:'cancel_image'});await pollModels();return}
  if(b.dataset.removeRuntime){const legacy=b.dataset.removeRuntime==='legacy';if(confirm(legacy?'Удалить только прежнюю приватную среду ComfyUI? Модели и проекты сохранятся.':'Удалить приватную среду графической генерации? Веса сохранятся.')){await api('/api/model-catalog',{action:legacy?'remove_legacy':'remove_runtime',confirm:true});await refresh()}return}
  if(b.dataset.modelRemove){if(confirm('Удалить локальные веса модели? Модели назначенные агентам будут защищены.')){await api('/api/model-catalog',{action:'remove',id:b.dataset.modelRemove,confirm:true});await refresh()}return}
  if(b.dataset.removeRef!==undefined){state.chatRefs.splice(Number(b.dataset.removeRef),1);render();return}
  if(b.dataset.disableAdapter){await disableAdapter(b.dataset.disableAdapter);return}
  if(b.dataset.enableAdapter){await enableAdapter(b.dataset.enableAdapter);return}
  if(b.dataset.configAdapter){configAdapter(b.dataset.configAdapter);return}
  if(b.dataset.installAdapter){await installAdapter(b.dataset.installAdapter);return}
  if(b.dataset.runAdapter){manualAdapter(b.dataset.runAdapter,b.dataset.adapterTool);return}
  if(b.dataset.project){state.id=Number(b.dataset.project);state.game=null;state.envInfo=null;state.scan=null;state.gameSearch='';state.tab='chat';state.selected=null;state.detail=null;state.detailTab='overview';state.chatDraft='';state.chatRefs=[];state.visionHint='';state.chatMode='workflow';state.filesRequired=false;state.chatParent=null;state.chatInherit=true;state.team=null;state.agents=[];state.tasks=[];state.archive=false;render();await refresh();window.scrollTo(0,0);return}
  if(b.dataset.tab){await selectTab(b.dataset.tab);return}
  if(b.dataset.openTask){state.selected=Number(b.dataset.openTask);state.detailTab=b.dataset.taskTab||'overview';if(!['chat','tasks'].includes(state.tab))state.tab='tasks';await loadProject(state.id);render();document.querySelector('.task-detail')?.scrollIntoView({block:'start'});return}
  if(b.hasAttribute('data-close-task')){state.selected=null;state.detail=null;state.tab='tasks';render();window.scrollTo(0,0);return}
  if(b.dataset.detailTab){state.detailTab=b.dataset.detailTab;render();return}
  if(b.dataset.archiveView){state.archive=b.dataset.archiveView==='1';state.selected=null;state.detail=null;render();return}
  if(b.dataset.archive||b.dataset.unarchive){const id=Number(b.dataset.archive||b.dataset.unarchive);await api('/api/projects/'+state.id+'/tasks/'+id+'/'+(b.dataset.archive?'archive':'unarchive'),{});if(state.selected===id){state.selected=null;state.detail=null}await loadProject(state.id);render();return}
  if(b.dataset.stopTask){if(confirm('Остановить текущий вызов модели или исполнение кода? Уже сохранённые результаты останутся.')){await api('/api/projects/'+state.id+'/tasks/'+b.dataset.stopTask+'/stop',{});await loadProject(state.id);render()}return}
  if(b.hasAttribute('data-dismiss-purge')){state.purgeSummary=null;render();return}
  if(b.dataset.purge){const p=state.trash.find(x=>x.id===Number(b.dataset.purge));if(p)await purgeProject(p);return}
  if(b.dataset.restore){await api('/api/projects/'+b.dataset.restore+'/restore',{});await refresh();return}
  if(b.dataset.gameFile){await gameFile(b.dataset.gameFile);return}
  if(b.dataset.renameTask){renameTask(Number(b.dataset.renameTask));return}
  if(b.dataset.followTask){followTask(Number(b.dataset.followTask));return}
  if(b.dataset.openResults){const r=await api('/api/projects/'+state.id+'/tasks/'+b.dataset.openResults+'/open-results',{});toast((r.requested?'Папка результатов: ':'Не удалось открыть. Файлы сохранены: ')+r.path);return}
  if(b.dataset.artifact){await showArtifact(Number(b.dataset.artifact));return}
  if(b.dataset.chatAction){await chatControl(Number(b.dataset.chatId),b.dataset.chatAction);return}
  if(b.dataset.task)taskModal(Number(b.dataset.task));if(b.dataset.edit)agentModal(Number(b.dataset.edit));
  if(b.dataset.act)await ({project:projectModal,'design-team':designTeam,'team-preset':teamPreset,'edit-project':editProject,'repo-rename':repoRename,'repo-open':repoOpen,'import-project':importProject,'scan-project':scanProject,'apply-scan':applyScan,'godot-global':godotGlobal,'godot-install':godotInstall,environment:environmentModal,'files-init':()=>fileAction('init'),'files-adopt':()=>{if(confirm('Импортировать копию? Оригинал сохранится.'))return fileAction('adopt')},agent:agentModal,team:teamModal,task:()=>taskModal(),repo:()=>repoModal(false),local:()=>repoModal(true),pull:pullModal,'model-manager':()=>selectTab('system'),'check-runner':checkRunner,'performance':performanceModal,'check-update':checkUpdates,'apply-update':applyUpdate,'trash-project':trashProject,'game-init':()=>gameAction('init'),'game-adopt':()=>{if(confirm('Импортировать копию? Оригинальные файлы не будут изменены.'))return gameAction('adopt')},'game-check':()=>gameAction('check'),'game-build':()=>gameAction('build'),'game-source':()=>gameAction('source'),'game-team':gameTeam,'game-new-file':newGameFile,'game-upload':uploadGameAsset,'game-checkpoint':gameCheckpoint,'game-restore':gameRestore}[b.dataset.act]||(()=>{}))();
 }catch(err){toast(err.message)}
});
refresh().catch(e=>toast(e.message));pollUpdate();setInterval(pollChat,2000);setInterval(()=>{if(updatePending())pollUpdate()},2000);setInterval(pollModels,3000);
