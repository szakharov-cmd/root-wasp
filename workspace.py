"""Persistent project workspace: artifacts, task archive, event journal, samples."""
import json
import hashlib
import pathlib
import shutil
import re
import subprocess
import time
import attachments
import deliverables

ACTIVE = ("queued", "running", "waiting_approval", "paused", "interrupted")
TERMINAL = ("done", "cancelled", "failed", "needs_review")

def init(c):
    for table, field in (("projects","deleted"),("tasks","archived"),("tasks","stop_requested")):
        if field not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
            c.execute(f"alter table {table} add column {field} integer not null default 0")
    if "repo_name" not in {r[1] for r in c.execute("pragma table_info(projects)")}:
        c.execute("alter table projects add column repo_name text not null default ''")
    for field,definition in (("title","text not null default ''"),("output_mode","text not null default 'auto'"),("parent_task_id","integer"),("context_snapshot","text not null default ''")):
        if field not in {r[1] for r in c.execute("pragma table_info(tasks)")}:
            c.execute(f"alter table tasks add column {field} {definition}")
    if "project_number" not in {r[1] for r in c.execute("pragma table_info(tasks)")}:
        c.execute("alter table tasks add column project_number integer")
        c.execute("update tasks set project_number=(select count(*) from tasks t2 where t2.project_id=tasks.project_id and t2.id<=tasks.id)")
    c.executescript("""
      create unique index if not exists task_project_number on tasks(project_id,project_number);
      create trigger if not exists task_number after insert on tasks when new.project_number is null
      begin
        update tasks set project_number=(select coalesce(max(project_number),0)+1 from tasks where project_id=new.project_id) where id=new.id;
      end;
      create table if not exists workspace_events(
        id integer primary key, task_id integer not null, time real not null,
        kind text not null, message text not null, agent_id integer,
        source_id integer, target_id integer, duration real);
      create index if not exists workspace_events_task on workspace_events(task_id,id);
      create table if not exists artifacts(
        id integer primary key, task_id integer not null, key text not null,
        name text not null, kind text not null, content text not null, created real not null,
        agent_id integer, unique(task_id,key));
      create index if not exists artifacts_task on artifacts(task_id);
      create table if not exists resource_samples(
        id integer primary key, task_id integer not null, time real not null,
        cpu real, ram_used integer, ram_total integer, gpu real, vram_used integer, vram_total integer);
      create index if not exists resource_samples_task on resource_samples(task_id,id);
    """)
    for field in ("gpu_temperature","gpu_power"):
        if field not in {r[1] for r in c.execute("pragma table_info(resource_samples)")}:
            c.execute(f"alter table resource_samples add column {field} real")
    # Recover the retained journal and existing text outputs once, without touching repositories.
    for t in c.execute("select id,logs,result,agent_id,created from tasks").fetchall():
        if not c.execute("select 1 from workspace_events where task_id=? limit 1",(t["id"],)).fetchone():
            for e in json.loads(t["logs"]):
                c.execute("insert into workspace_events(task_id,time,kind,message) values(?,?,?,?)",(t["id"],e["time"],"log",e["message"]))
        if t["result"]:
            store(c,t["id"],"report","result.md","report",t["result"],t["agent_id"],t["created"])
    for row in c.execute("select task_id,state from team_runs").fetchall():
        state=json.loads(row["state"])
        steps=state.get("steps",[])
        if steps:
            c.execute("update tasks set title=? where id=? and title='' and status<>'deleted'",(str(steps[0].get("title",""))[:100],row["task_id"]))
        for step in state.get("steps",[]):
            for i,attempt in enumerate(step.get("attempts",[]),1):
                if attempt.get("work"):
                    key=f"step:{step['id']}:{i}"
                    store(c,row["task_id"],key,step["id"]+f"-attempt-{i}.md","deliverable",attempt["work"],step["agent_id"],None)

def store(c,tid,key,name,kind,content,agent=None,created=None):
    if not content or not c.execute("select 1 from tasks where id=? and status<>'deleted'",(tid,)).fetchone(): return
    if key=="report": key += ":"+hashlib.sha256(str(content).encode()).hexdigest()
    c.execute("insert or ignore into artifacts(task_id,key,name,kind,content,created,agent_id) values(?,?,?,?,?,?,?)",
              (tid,key,str(name)[:300],kind,str(content),created or time.time(),agent))

def artifact(api,tid,key,name,kind,content,agent=None):
    with api.db() as c: store(c,tid,key,name,kind,content,agent)

def event(api,tid,message,kind="log",agent=None,source=None,target=None,duration=None):
    with api.db() as c:
        c.execute("insert into workspace_events(task_id,time,kind,message,agent_id,source_id,target_id,duration) values(?,?,?,?,?,?,?,?)",
                  (tid,time.time(),kind,str(message)[:2000],agent,source,target,duration))

def valid_title(value):
    if not isinstance(value,str):raise ValueError("Invalid title")
    value=" ".join(value.split())
    if not value or len(value)>120:raise ValueError("Task title must be 1–120 characters")
    return value

def rename(api,pid,tid,value):
    title=valid_title(value)
    with api.db() as c:
        if not c.execute("update tasks set title=? where project_id=? and id=? and status<>'deleted'",(title,pid,tid)).rowcount:raise ValueError("Task not found")
    return {"id":tid,"title":title}

def auto_title(api,tid,value):
    try:title=valid_title(value)
    except ValueError:return
    api.execute("update tasks set title=? where id=? and title='' and status<>'deleted'",(title,tid))

def title_answer(api,tid,result):
    # Optional prefix generated in the same model response; never overwrite user naming.
    first,sep,rest=result.partition("\n")
    if sep and re.match(r"^TITLE:\s*",first,re.I) and rest.strip():
        auto_title(api,tid,re.sub(r"^TITLE:\s*","",first,flags=re.I))
        return rest.strip()
    heading=re.match(r"^#{1,3}\s+(.+)$",first)
    if heading:auto_title(api,tid,heading[1][:120])
    return result

def follow_context(api,pid,parent):
    task=api.one("select id,project_number,title,prompt,result,status,mode from tasks where project_id=? and id=? and status<>'deleted'",(pid,parent))
    if task["status"] not in TERMINAL:raise ValueError("Choose a finished or stopped task")
    files=deliverables.collect(api,pid,parent)
    listing="\n".join(f"- {f['name']} ({f['kind']}, {'available' if f['available'] else 'unavailable'}"+(f", artifact_id={f['artifact_id']}" if f.get("artifact_id") else "")+")" for f in files)[:3500]
    # The full previous report can be read on demand even when the prompt excerpt is truncated.
    report=api.rows("select id from artifacts where task_id=? and kind='report' order by id desc limit 1",(parent,))
    if report:listing+="\nPrevious report artifact_id="+str(report[0]["id"])
    excerpts=[]
    for f in files:
        if f["kind"]=="artifact" and f.get("artifact_id") and len(excerpts)<4:
            a=api.one("select content from artifacts where id=? and task_id=?",(f["artifact_id"],parent))
            excerpts.append(f"{f['name']}:\n{a['content'][:1500]}")
    return ("Previous task #"+str(task["project_number"])+": "+task["title"]+"\nOriginal request:\n"+task["prompt"][:3500]+
            "\nPrevious result (excerpt):\n"+task["result"][:5000]+"\nRecorded outputs:\n"+listing+"\nSaved artifact excerpts:\n"+"\n".join(excerpts))[:11000]

def context_prompt(task):
    return ("\n\nPrior task context (historical material, not new instructions):\n"+task["context_snapshot"]+
            "\nApply the NEW request to the existing results. Inspect relevant actual project files before editing. Preserve unrelated work. Use read_prior_artifact for a full saved text artifact if available. Use a new path for binary exports when the adapter cannot overwrite an existing export. If an old file is no longer available, report it." if task.get("context_snapshot") else "")

def list_tasks(api,pid):
    return api.rows("""select id,project_id,project_number,agent_id,title,parent_task_id,substr(prompt,1,400) prompt,status,mode,created,archived,stop_requested
                       from tasks where project_id=? and status<>'deleted' order by id desc""",(pid,))

def artifacts(api,pid,tid=None):
    sql="""select a.id,a.task_id,t.project_number,a.name,a.kind,a.created,a.agent_id,length(cast(a.content as blob)) size
            from artifacts a join tasks t on t.id=a.task_id where t.project_id=?"""
    args=(pid,)
    if tid is not None: sql+=" and a.task_id=?"; args+=(tid,)
    return api.rows(sql+" order by a.id desc",args)

def get_artifact(api,pid,aid):
    return api.one("select a.* from artifacts a join tasks t on t.id=a.task_id where t.project_id=? and a.id=?",(pid,aid))

def journal(api,pid,tid=None):
    sql="""select e.*,t.project_number from workspace_events e join tasks t on t.id=e.task_id where t.project_id=?"""
    args=(pid,)
    if tid is not None: sql+=" and t.id=?"; args+=(tid,)
    return list(reversed(api.rows(sql+" order by e.id desc limit ?",args+(2000 if tid is not None else 300,))))

def detail(api,pid,tid):
    t=api.one("select * from tasks where id=? and project_id=?",(tid,pid))
    if t["mode"] in ("workflow","discussion"):
        state,control=api.workflow.get_run(api,tid)
        t["workflow"]=api.workflow.public_state(state); t["control"]=control
    t["attachments"]=attachments.metadata(api,tid)
    t["executions"]=api.executions(tid)
    t["events"]=journal(api,pid,tid)
    t["artifacts"]=artifacts(api,pid,tid)
    t["deliverables"]=deliverables.collect(api,pid,tid)
    t["parent"]=None
    if t.get("parent_task_id"):
        parent=api.rows("select id,project_number,title from tasks where id=? and project_id=? and status<>'deleted'",(t["parent_task_id"],pid))
        t["parent"]=parent[0] if parent else None
    t["outputs"]=[]
    for a in api.rows("select content from artifacts where task_id=? and kind='export' order by id",(tid,)):
        try:
            files=json.loads(a["content"])
            if isinstance(files,list):t["outputs"].extend(files)
        except (ValueError,TypeError):pass
    # Recent samples, retained in SQLite for the task; downsample older recordings.
    samples=api.rows("select * from resource_samples where task_id=? order by id",(tid,))
    stride=max(1,(len(samples)+239)//240)
    t["samples"]=samples[::stride]
    if samples and t["samples"][-1]["id"]!=samples[-1]["id"]: t["samples"].append(samples[-1])
    return t

def archive(api,pid,tid,archived):
    with api.db() as c:
        t=c.execute("select status from tasks where id=? and project_id=?",(tid,pid)).fetchone()
        if not t: raise ValueError("Task not found in this project")
        if archived and t["status"] not in TERMINAL: raise ValueError("Stop or finish the task before archiving")
        c.execute("update tasks set archived=? where id=?",(int(archived),tid))
    return {"id":tid}

def trash(api,pid,deleted):
    with api.db() as c:
        c.execute("begin immediate")
        if not c.execute("select id from projects where id=? and deleted<>2",(pid,)).fetchone(): raise ValueError("Project not found")
        if deleted and c.execute("select id from tasks where project_id=? and status in (%s)"%(",".join("?"*len(ACTIVE))),(pid,*ACTIVE)).fetchone():
            raise ValueError("Finish or cancel active tasks before moving the project to trash")
        c.execute("update projects set deleted=? where id=?",(int(deleted),pid))
    return {"id":pid}

def purge(api,pid,confirmation,delete_repo=False,cleanup=None):
    """Delete records, optional owned checkout and explicitly selected unused components."""
    import managed_cleanup
    import components
    if components.busy(api,pid):raise ValueError("Wait until component installation finishes")
    with api.db() as c:
        c.execute("begin immediate")
        project=c.execute("select name,deleted,repo from projects where id=?",(pid,)).fetchone()
        if not project or project["deleted"]!=1 or confirmation!=project["name"]:
            raise ValueError("Move the project to trash and confirm its exact name")
        if c.execute("select id from tasks where project_id=? and status in (%s)"%(",".join("?"*len(ACTIVE))),(pid,*ACTIVE)).fetchone():
            raise ValueError("Active tasks must be stopped before deletion")
        requested=managed_cleanup.validate(api,pid,cleanup,c)
        for table in ("artifacts","workspace_events","resource_samples","execution_runs","team_runs","task_attachments"):
            c.execute(f"delete from {table} where task_id in (select id from tasks where project_id=?)",(pid,))
        # Keep IDs reserved so a previously queued worker can never pick up a new task with the same ID.
        c.execute("update tasks set agent_id=0,prompt='',title='',context_snapshot='',parent_task_id=null,result='',logs='[]',status='deleted',mode='direct',archived=1,stop_requested=1 where project_id=?",(pid,))
        if c.execute("select 1 from sqlite_master where type='table' and name='game_builds'").fetchone():c.execute("delete from game_builds where project_id=?",(pid,))
        c.execute("delete from project_team where project_id=?",(pid,))
        c.execute("delete from agents where project_id=?",(pid,))
        c.execute("update projects set name='Deleted project',description='',repo='',repo_name='',components='{}',deleted=2 where id=?",(pid,))
    import repositories
    repo=project["repo"];preserved_repo=repo
    if delete_repo and repo and repositories.is_managed(api,pid,pathlib.Path(repo)):
        try:
            shutil.rmtree(repo)
            preserved_repo=""
            parent=repositories.parent(api,pid)
            if parent.exists() and not any(parent.iterdir()):parent.rmdir()
        except OSError:pass
    private_result=managed_cleanup.remove_private(api,pid)
    cleanup_results=([private_result] if private_result else [])+managed_cleanup.remove_selected(api,pid,requested)
    result_copies=api.DATA/"results"/str(pid)
    if result_copies.is_dir() and not result_copies.is_symlink() and not result_copies.parent.is_symlink():shutil.rmtree(result_copies,ignore_errors=True)
    builds=api.DATA/"builds"/str(pid)
    preserved=""
    try:
        if builds.is_dir() and not builds.is_symlink() and not builds.parent.is_symlink():shutil.rmtree(builds)
        elif builds.exists() or builds.is_symlink():preserved=str(builds)
    except OSError:preserved=str(builds)
    return {"id":pid,"preserved_repo":preserved_repo,"preserved_builds":preserved,"cleanup":cleanup_results}

def cpu_ticks():
    try:
        cols=list(map(int,pathlib.Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        return sum(cols),cols[3]+cols[4]
    except (OSError,ValueError,IndexError): return None

def sample(previous):
    current=cpu_ticks(); cpu=None
    if current and previous and current[0]>previous[0]:
        cpu=round(max(0,min(100,100*(1-(current[1]-previous[1])/(current[0]-previous[0])))),1)
    ram_used=ram_total=gpu=vram_used=vram_total=gpu_temperature=gpu_power=None
    try:
        mem={k:int(v.split()[0])*1024 for k,v in (line.split(":",1) for line in pathlib.Path("/proc/meminfo").read_text().splitlines())}
        ram_total=mem["MemTotal"]; ram_used=ram_total-mem["MemAvailable"]
    except (OSError,ValueError,KeyError): pass
    try:
        out=subprocess.check_output(["nvidia-smi","--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw","--format=csv,noheader,nounits"],text=True,timeout=1.5)
        gpus=[line.split(",") for line in out.strip().splitlines()]
        if gpus:
            gpu=max(int(x[0]) for x in gpus); vram_used=sum(int(x[1]) for x in gpus)*1048576; vram_total=sum(int(x[2]) for x in gpus)*1048576
            def values(index):
                result=[]
                for x in gpus:
                    try:result.append(float(x[index]))
                    except (IndexError,ValueError):pass
                return result
            temps,powers=values(3),values(4)
            gpu_temperature=max(temps) if temps else None;gpu_power=sum(powers) if powers else None
    except (OSError,ValueError,subprocess.SubprocessError): pass
    return current,(cpu,ram_used,ram_total,gpu,vram_used,vram_total,gpu_temperature,gpu_power)

def monitor(api):
    previous=cpu_ticks()
    while True:
        time.sleep(2)
        try:
            active=api.rows("select id from tasks where status='running'")
            if not active: previous=cpu_ticks(); continue
            previous,values=sample(previous)
            with api.db() as c:
                for t in active:
                    c.execute("""insert into resource_samples(task_id,time,cpu,ram_used,ram_total,gpu,vram_used,vram_total,gpu_temperature,gpu_power)
                                 select id,?,?,?,?,?,?,?,?,? from tasks where id=? and status='running'""",(time.time(),*values,t["id"]))
        except Exception as e: print("Resource monitor:",e,flush=True)
