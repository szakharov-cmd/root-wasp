/* Dependency-free render smoke check; no browser required. Run: node tests/test_frontend.js */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes=new Map();
const node=id=>{if(!nodes.has(id))nodes.set(id,{innerHTML:'',textContent:'',classList:{toggle(){}},addEventListener(){},style:{},open:false});return nodes.get(id)};
const document={querySelector:node,querySelectorAll:()=>[],getElementById:node,addEventListener(){},activeElement:null};
const context=vm.createContext({document,window:{scrollTo(){},scrollY:0},console,setTimeout,clearTimeout,Date,JSON,Math});
const code=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
vm.runInContext(code.slice(0,code.lastIndexOf('refresh().catch(e=>toast(e.message));pollUpdate()')),context);
vm.runInContext(`
state.projects=[{id:1,name:'Deep Core',description:'RPG'}];state.id=1;state.status={ollama:{online:true,models:[]},hardware:{}};
state.agents=[{id:1,name:'Producer',role:'Lead',tools:'[]',model:'local:latest',context:16384},{id:2,name:'Developer',role:'Dev',tools:'[]',model:'local:latest',context:16384},{id:3,name:'QA',role:'QA',tools:'[]',model:'local:latest',context:16384}];
state.team={leader_id:1,reviewer_id:3,max_rounds:2,max_calls:24,max_minutes:20,approval:1};
state.tasks=[{id:1,agent_id:1,prompt:'Implement inventory',status:'running',created:1,archived:0},{id:2,agent_id:2,prompt:'OLD TASK',status:'done',created:1,archived:1}];
state.selected=1;
state.detail={...state.tasks[0],mode:'workflow',events:[{id:1,kind:'model_start',agent_id:2,time:2,message:'Started'},{id:2,kind:'model_end',agent_id:2,time:3,message:'Finished'},{id:3,kind:'handoff',source_id:2,target_id:3,time:4,message:'Ready for QA'}],samples:[{time:3,cpu:20,gpu:80,ram_used:1024,ram_total:2048,vram_used:1024,vram_total:2048}],artifacts:[{id:1,task_id:1,name:'result.md',kind:'report',size:10,created:3}],workflow:{steps:[],participants:{},metrics:{}}};
render();
`,context);
assert.match(node('#content').innerHTML,/data-stop-task="1"/);
assert.match(node('#content').innerHTML,/CPU 20%/);
assert.doesNotMatch(node('#content').innerHTML,/OLD TASK/);
for(const [tab,needle] of [['timeline','lane-track'],['resources','resource-chart'],['logs','Ready for QA'],['artifacts','result.md']]){
 vm.runInContext(`state.detailTab='${tab}';render();`,context);
 assert.ok(node('#content').innerHTML.includes(needle),tab);
}
vm.runInContext("state.tab='tasks';state.archive=true;state.selected=null;state.detail=null;render()",context);
assert.match(node('#content').innerHTML,/OLD TASK/);
assert.doesNotMatch(node('#content').innerHTML,/Implement inventory/);
vm.runInContext("state.tab='trash';state.trash=[{id:2,name:'Trash',description:''}];render()",context);
assert.match(node('#content').innerHTML,/data-purge="2"/);
vm.runInContext("state.tab='agents';render()",context);assert.match(node('#content').innerHTML,/Настроить команду/);
vm.runInContext("state.tab='system';render()",context);assert.match(node('#content').innerHTML,/Исполнитель кода/);
vm.runInContext("state.tab='game';state.game={connected:false,engine:{installed:false,sandbox:true},files:[]};render()",context);
assert.match(node('#content').innerHTML,/Создать проект Godot/);
vm.runInContext("state.game={connected:true,godot:true,managed:true,engine:{installed:true,sandbox:true,version:'4.5',path:'/usr/bin/godot'},path:'/tmp/game',files:[{path:'main.gd',size:50,text:true}],builds:[{id:1,task_id:1,filename:'game.pck',size:800,created:3,engine_version:'4.5'}],changes:' M main.gd',commits:'abcd123 Initial'};render()",context);
assert.match(node('#content').innerHTML,/data-game-file="main.gd"/);
assert.match(node('#content').innerHTML,/game\/builds\/1\/download/);
assert.match(node('#content').innerHTML,/data-act="game-restore"/);
console.log('Frontend render smoke check passed');
vm.runInContext("state.projects[0].environment={profile:'design',capabilities:['design']};state.tab='environment';state.envInfo={adapters:{design:{editors:[{name:'Krita',path:'/usr/bin/krita'}]}}};render()",context);
assert.doesNotMatch(node('#projects').innerHTML,/data-tab="game"/);
assert.match(node('#content').innerHTML,/Krita/);
assert.match(node('#content').innerHTML,/вручную/);
vm.runInContext("state.projects[0].environment={profile:'custom',capabilities:['godot','python']};state.tab='files';state.game={connected:true,managed:true,path:'/tmp/project',files:[{path:'main.py',text:true,size:40},{path:'assets/model.blend',text:false,size:100}]};render()",context);
assert.match(node('#projects').innerHTML,/data-tab="game"/);
assert.match(node('#content').innerHTML,/main.py/);
assert.match(node('#content').innerHTML,/files\/download/);
