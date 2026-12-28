"""Persistent, bounded sequential project workflows. No new OS permissions."""
import json
import hashlib
import pathlib
import re
import time
import project_env
import adapter_registry as registry
import attachments
import workspace
import deliverables
import image_adapter

ACTIVE = ("queued", "running", "waiting_approval", "paused", "interrupted")
MAX_PLAN = 6
MAX_ROUNDS = 12
MAX_CALLS = 120
MAX_MINUTES = 180

def init(c):
    columns={r[1] for r in c.execute("pragma table_info(tasks)")}
    if "mode" not in columns:
        c.execute("alter table tasks add column mode text not null default 'direct'")
    c.executescript("""
    create table if not exists project_team(
      project_id integer primary key, leader_id integer not null, reviewer_id integer,
      max_rounds integer not null default 2, max_calls integer not null default 24,
      max_minutes integer not null default 20, approval integer not null default 1);
    create table if not exists team_runs(
      task_id integer primary key, state text not null, control text not null default '');
    """)

    columns={r[1] for r in c.execute("pragma table_info(project_team)")}
    if "require_tests" not in columns:
        c.execute("alter table project_team add column require_tests integer not null default 0")
    if "require_godot" not in columns:
        c.execute("alter table project_team add column require_godot integer not null default 0")

def team(api,pid):
    r=api.rows("select * from project_team where project_id=?",(pid,))
    return r[0] if r else None

def save_team(api,pid,data):
    leader=int(data["leader_id"]); reviewer=int(data.get("reviewer_id") or 0)
    ids={a["id"] for a in api.rows("select id from agents where project_id=?",(pid,))}
    if leader not in ids or (reviewer and reviewer not in ids) or leader==reviewer:
        raise ValueError("Select distinct agents from this project")
    rounds=int(data.get("max_rounds",2)); calls=int(data.get("max_calls",24)); minutes=int(data.get("max_minutes",20))
    if not 1<=rounds<=MAX_ROUNDS or not 1<=calls<=MAX_CALLS or not 1<=minutes<=MAX_MINUTES:
        raise ValueError("Invalid execution limits")
    approval=int(data.get("approval",True))
    if approval not in (0,1): raise ValueError("Invalid approval option")
    require_tests=int(data.get("require_tests",False))
    if require_tests not in (0,1): raise ValueError("Invalid testing option")
    if require_tests and (not reviewer or "execute" not in json.loads(api.one("select tools from agents where id=?",(reviewer,))["tools"])):
        raise ValueError("Enable code execution on the independent QA agent first")
    require_godot=int(data.get("require_godot",False))
    if require_godot not in (0,1) or (require_godot and require_tests):raise ValueError("Choose only one required test mode")
    if require_godot and (not reviewer or not {"godot","read"}.issubset(json.loads(api.one("select tools from agents where id=?",(reviewer,))["tools"]))):
        raise ValueError("Enable Godot and read tools on independent QA")
    project_env.validate_gates(project_env.get(api,pid),{"require_tests":require_tests,"require_godot":require_godot})
    api.execute("""insert into project_team(project_id,leader_id,reviewer_id,max_rounds,max_calls,max_minutes,approval,require_tests,require_godot)
      values(?,?,?,?,?,?,?,?,?) on conflict(project_id) do update set leader_id=excluded.leader_id,
      reviewer_id=excluded.reviewer_id,max_rounds=excluded.max_rounds,max_calls=excluded.max_calls,
      max_minutes=excluded.max_minutes,approval=excluded.approval,require_tests=excluded.require_tests,require_godot=excluded.require_godot""",
      (pid,leader,reviewer or None,rounds,calls,minutes,approval,require_tests,require_godot))
    return team(api,pid)

def create(api,pid,data,source_id=None):
    cfg=team(api,pid)
    if not cfg: raise ValueError("Configure project team first")
    mode=data.get("mode","workflow")
    if mode not in ("workflow","discussion"): raise ValueError("Invalid chat mode")
    prompt=str(data.get("prompt","")).strip()
    if not prompt or len(prompt)>12000: raise ValueError("Enter a task of up to 12000 characters")
    agents={a["id"]:a for a in api.rows("select * from agents where project_id=?",(pid,))}
    if cfg["leader_id"] not in agents: raise ValueError("Leader unavailable")
    env=project_env.get(api,pid)
    if mode=="workflow":
        project_env.validate_gates(env,cfg)
        if cfg["reviewer_id"] not in agents or cfg["reviewer_id"]==cfg["leader_id"]:
            raise ValueError("Select an independent QA agent")
        if cfg.get("require_tests") and "execute" not in json.loads(agents[cfg["reviewer_id"]]["tools"]):
            raise ValueError("Enable code execution on QA or disable required tests")
        if cfg.get("require_godot"):
            if not {"godot","read"}.issubset(json.loads(agents[cfg["reviewer_id"]]["tools"])):
                raise ValueError("Enable Godot and read tools on QA")
            api.game.game_root(api.project_repo(pid))
        if not set(agents)-{cfg["leader_id"],cfg["reviewer_id"]}:
            raise ValueError("Add at least one executor")
    # Keep configuration and permissions stable even if the team is edited later.
    state={"environment":env,"config":cfg, "agents":{str(k):v for k,v in agents.items()}, "phase":"plan" if mode=="workflow" else "discussion",
           "steps":[], "approved":False,"metrics":{},"calls":0,"active_seconds":0,"error":"",
           "repo":api.one("select repo from projects where id=?",(pid,))["repo"]}
    refs=attachments.prepare(data)
    parent=data.get("parent_task_id")
    context=workspace.follow_context(api,pid,int(parent)) if parent else ""
    output_mode=deliverables.mode(data) if mode=="workflow" else "auto"
    with api.db() as c:
        c.execute("begin immediate")
        if source_id is not None:
            source=c.execute("select * from tasks where id=? and project_id=? and mode in ('workflow','discussion')",(source_id,pid)).fetchone()
            if not source or source["status"] not in ("failed","needs_review","paused","interrupted","cancelled","done"):
                raise ValueError("Stop the original task before restarting")
            state["restarted_from"]=source_id
            parent=source["parent_task_id"];context=source["context_snapshot"];output_mode=source["output_mode"]
            refs=[tuple(r) for r in c.execute("select name,mime,width,height,data from task_attachments where task_id=? order by id",(source_id,))]
            if source["status"] in ("paused","interrupted"):
                c.execute("update tasks set status='cancelled' where id=?",(source_id,))
                c.execute("update team_runs set control='cancel' where task_id=?",(source_id,))
        elif parent and data.get("inherit_references",True):
            refs=[tuple(r) for r in c.execute("select name,mime,width,height,data from task_attachments where task_id=?",(int(parent),))]+refs
            if len(refs)>attachments.MAX_COUNT:raise ValueError("Select up to three references including inherited images")
        tid=c.execute("insert into tasks(project_id,agent_id,prompt,created,mode,output_mode,parent_task_id,context_snapshot) values(?,?,?,?,?,?,?,?)",
                      (pid,cfg["leader_id"],prompt,time.time(),mode,output_mode,int(parent) if parent else None,context)).lastrowid
        c.execute("insert into team_runs(task_id,state) values(?,?)",(tid,json.dumps(state,ensure_ascii=False)))
        attachments.store(c,tid,refs)
    api.POOL.submit(run,api,tid)
    return {"id":tid}

def get_run(api,tid):
    r=api.one("select * from team_runs where task_id=?",(tid,))
    return json.loads(r["state"]),r["control"]

def public_state(state):
    return {k:v for k,v in state.items() if k!="agents"} | {
        "participants":{k:{"id":v["id"],"name":v["name"],"role":v["role"]} for k,v in state["agents"].items()}}

def chats(api,pid):
    items=api.rows("select * from tasks where project_id=? and mode in ('workflow','discussion') order by id desc limit 50",(pid,))
    for item in items:
        state,control=get_run(api,item["id"])
        item["workflow"]=public_state(state)
        item["control"]=control
        item["executions"]=api.executions(item["id"])
    return list(reversed(items))

def control(api,pid,tid,action,data=None):
    data=data or {}
    if action=="restart":
        source=api.one("select prompt,mode from tasks where id=? and project_id=? and mode in ('workflow','discussion')",(tid,pid))
        return create(api,pid,{"prompt":source["prompt"],"mode":source["mode"]},source_id=tid)
    with api.db() as c:
        c.execute("begin immediate")
        task=c.execute("select * from tasks where id=? and project_id=? and mode in ('workflow','discussion')",(tid,pid)).fetchone()
        if not task: raise ValueError("Task not found in this project")
        r=c.execute("select * from team_runs where task_id=?",(tid,)).fetchone()
        state=json.loads(r["state"]); status=task["status"]
        enqueue=False
        if action in ("approve","resume","extend"):
            env=project_env.get(api,pid,c)
            if "environment" in state and project_env.normalize(state["environment"])!=env:raise ValueError("Project environment changed; create a new task")
            if task["mode"]=="workflow":project_env.validate_gates(env,state["config"])
        if action=="approve" and status=="waiting_approval":
            state["approved"]=True
            c.execute("update team_runs set state=?,control='' where task_id=?",(json.dumps(state,ensure_ascii=False),tid))
            c.execute("update tasks set status='queued',stop_requested=0,archived=0 where id=?",(tid,)); enqueue=True
        elif action in ("resume","extend") and status in ("needs_review","failed","paused","interrupted"):
            cfg=state["config"]
            pending=next((x for x in state["steps"] if x["status"]!="pass"),None)
            exhausted_rounds=bool(pending and pending["attempts"] and pending["attempts"][-1].get("review") and pending["attempts"][-1]["review"].get("code")!="qa_response_invalid" and len(pending["attempts"])>=cfg["max_rounds"])
            if action=="resume":
                # Renew only an exhausted limit. Each confirmation remains bounded,
                # while lifetime usage and all accepted work are retained.
                increments=(2 if exhausted_rounds else 0,
                            24 if state["calls"]>=cfg["max_calls"] else 0,
                            20 if state["active_seconds"]>=cfg["max_minutes"]*60 else 0)
            else:
                increments=(int(data.get("rounds",0)),int(data.get("calls",0)),int(data.get("minutes",0)))
                if not any(increments): raise ValueError("Choose positive additional limits")
            for key,extra,cap in zip(("max_rounds","max_calls","max_minutes"),increments,(MAX_ROUNDS,MAX_CALLS,MAX_MINUTES)):
                if not 0<=extra<=cap: raise ValueError("Maximum additional workflow limit exceeded: "+key)
                cfg[key]+=extra
            note=str(data.get("note","")).strip()[:4000]
            current_repo=c.execute("select repo from projects where id=?",(pid,)).fetchone()["repo"]
            if "repo" in state and state["repo"]!=current_repo:
                raise ValueError("Project repository changed; create a new task instead of continuing old file operations")
            state["repo"]=current_repo
            # Permissions cannot be broadened by resuming an old workflow.
            live={str(a["id"]):a for a in c.execute("select * from agents where project_id=?",(pid,))}
            for aid,snapshot in state["agents"].items():
                if aid not in live: raise ValueError("A saved team agent is no longer available")
                current_tools=set(json.loads(live[aid]["tools"]))
                snapshot["tools"]=json.dumps([x for x in json.loads(snapshot["tools"]) if x in current_tools])
                if state.get("attention")=="context_limit" or api.is_context_error(state.get("error","")):
                    if snapshot["model"]==live[aid]["model"]:snapshot["context"]=live[aid]["context"]
            pending=next((x for x in state["steps"] if x["status"]!="pass"),None)
            if pending:
                if note:pending["continuation_note"]=note
                attempts=pending["attempts"]
                last=attempts[-1] if attempts else None
                if last and last.get("work") and last.get("review") and (not note or last["review"].get("code")=="qa_response_invalid"):
                    review=last["review"]
                    # Older releases rejected long artifacts without asking QA.
                    # Re-review that exact immutable result rather than coding again.
                    if review.get("code") in ("review_limit","execution_infrastructure","qa_response_invalid") or review.get("feedback","").startswith("Result is too long to review safely"):
                        last.setdefault("review_history",[]).append(review)
                        last["review"]=None
                        if review.get("code")=="execution_infrastructure":last.pop("execution_review",None)
                        pending["status"]="reviewing"
            state["error"]=""
            state.pop("attention",None)
            state["phase"]="discussion" if task["mode"]=="discussion" else "execution" if state["steps"] else "plan"
            state.setdefault("extensions",[]).append({"time":time.time(),"rounds":increments[0],"calls":increments[1],"minutes":increments[2],"note":note})
            c.execute("update team_runs set state=?,control='' where task_id=?",(json.dumps(state,ensure_ascii=False),tid))
            c.execute("update tasks set status='queued',result='',stop_requested=0,archived=0 where id=?",(tid,)); enqueue=True
        elif action=="pause" and status in ("queued","running"):
            c.execute("update team_runs set control='pause' where task_id=?",(tid,))
            if status=="queued":
                c.execute("update tasks set status='paused' where id=?",(tid,))
        elif action=="cancel" and status in ACTIVE:
            c.execute("update team_runs set control='cancel' where task_id=?",(tid,))
            if status!="running":
                c.execute("update tasks set status='cancelled' where id=?",(tid,))
        else: raise ValueError("Action not allowed in current task state")
    if enqueue:
        if action in ("resume","extend"):api.log(tid,"Workflow "+action+"; additional limits: "+str(increments),"continuation")
        api.POOL.submit(run,api,tid)
    return {"id":tid}

def parse_json(text):
    text=text.strip()
    if text.startswith("```"):
        text=re.sub(r"^```(?:json)?\s*|\s*```$","",text,flags=re.I)
    value=json.loads(text)
    if not isinstance(value,dict): raise ValueError("Expected JSON object")
    return value

def plan_validate(text,allowed):
    value=parse_json(text).get("steps")
    if not isinstance(value,list) or not 1<=len(value)<=MAX_PLAN:
        raise ValueError("Plan needs 1–6 steps")
    seen=set(); result=[]
    for step in value:
        if not isinstance(step,dict): raise ValueError("Invalid step")
        sid=str(step.get("id","")); aid=int(step.get("agent_id",0))
        deps=step.get("depends_on",[])
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}",sid) or sid in seen:
            raise ValueError("Invalid or duplicate step ID")
        if aid not in allowed: raise ValueError("Executor is not in this project or is the leader/QA")
        if not isinstance(deps,list) or any(not isinstance(d,str) or d not in seen for d in deps):
            raise ValueError("Dependencies must reference earlier steps")
        title=str(step.get("title","")).strip(); task=str(step.get("task","")).strip(); criteria=str(step.get("criteria","")).strip()
        if not title or not task or not criteria: raise ValueError("Each step needs title, task and acceptance criteria")
        kind=step.get("output_kind","auto")
        if kind not in ("auto","text","files","image"):raise ValueError("Invalid step output_kind")
        outputs=deliverables.expectations(step.get("outputs",[]))
        if kind=="text" and outputs:raise ValueError("A text-only step cannot declare output files")
        result.append({"id":sid,"agent_id":aid,"title":title[:150],"task":task[:4000],
                       "output_kind":kind,"outputs":outputs,
                       "criteria":criteria[:2000],"depends_on":list(dict.fromkeys(deps)),
                       "status":"pending","attempts":[]})
        seen.add(sid)
    return result

def path_basename(path):return pathlib.PurePosixPath(path).name

def rewrite_paths(value,aliases):
    # Replace full path tokens, not arbitrary substrings or filenames within paths.
    if not aliases:return value
    pattern=r"(?<![\w/.-])(?:"+ "|".join(re.escape(x) for x in sorted(aliases,key=len,reverse=True))+r")(?![\w/.-])"
    return re.sub(pattern,lambda m:aliases[m.group()],value)

def apply_output_aliases(state,aliases):
    if not aliases:return
    existing=state.setdefault("path_aliases",{})
    for k,v in list(existing.items()):existing[k]=aliases.get(v,v)
    existing.update(aliases)
    for step in state["steps"]:
        step["outputs"]=list(dict.fromkeys(aliases.get(p,p) for p in step.get("outputs",[])))
        for key in ("task","criteria"):step[key]=rewrite_paths(step[key],aliases)
    state["expected_outputs"]=list(dict.fromkeys(aliases.get(p,p) for p in state.get("expected_outputs",[])))

def normalize_plan_paths(state):
    # Planner often uses the same filename once bare and once in deliverables/.
    # Only collapse an unambiguous bare alias; distinct nested paths remain distinct.
    paths=set(state.get("expected_outputs",[]))
    for step in state["steps"]:paths.update(step.get("outputs",[]))
    aliases={}
    for path in sorted(paths):
        if "/" in path:continue
        matched=[p for p in paths if "/" in p and path_basename(p)==path]
        if len(matched)==1:aliases[path]=matched[0]
    apply_output_aliases(state,aliases)

def design_paths(api,task,state):
    """Allocate collision-free output names; never delete or overwrite a foreign file."""
    if not state["steps"]:return
    try:root=api.project_repo(task["project_id"])
    except (OSError,ValueError):return
    actual={f["name"]:f for f in deliverables.collect(api,task["project_id"],task["id"]) if f["verified"]}
    owners={}
    for step in state["steps"]:
        for p in step.get("outputs",[]):owners.setdefault(p,set()).add(step["agent_id"])
    paths=set(owners)
    paths.update(state.get("expected_outputs",[]))
    aliases={}
    for path in sorted(paths):
        if path in actual and (path not in owners or actual[path].get("agent_id") in owners[path]):continue
        try:target=api.game.path(api,root,path)
        except (OSError,ValueError):continue
        if not target.exists():continue
        # A previous task or user-authored file owns this path. Leave it intact.
        parent=pathlib.PurePosixPath("deliverables",f"task-{task['id']}")
        base=pathlib.PurePosixPath(path);candidate=str(parent/base.name)
        n=1
        while candidate in paths or candidate in aliases.values() or api.game.path(api,root,candidate).exists():
            n+=1;candidate=str(parent/(base.stem+f"-{n}"+base.suffix))
        aliases[path]=candidate
        api.log(task["id"],f"Existing file preserved: {path}; task output allocated: {candidate}","output_check")
    apply_output_aliases(state,aliases)

def stage_baseline(step,current):
    # All attempts of this one step, not earlier steps/tasks, own the partial
    # files. Persisted artifact IDs make resumes safe even with the same agent.
    return step.get("attempts",[current])[0].get("artifact_after",current.get("artifact_after",0))

def stage_items(api,task,step,current):
    items=deliverables.stage_outputs(api,task,step["agent_id"],stage_baseline(step,current))
    outputs=set(step.get("outputs",[]))
    if outputs:
        items=[f for f in items if f["name"] in outputs or step.get("requires_layout") and f.get("adapter")=="layout"]
    return items


def step_contracts(state,env):
    """Fill explicit contracts and migrate old plans without asking the model again."""
    steps=state["steps"]
    if not steps:return
    agents=state["agents"]
    normalize_plan_paths(state)
    def permissions(step):
        return set(project_env.allowed(env,json.loads(agents[str(step["agent_id"])]["tools"])))
    for step in steps:
        kind=step.get("output_kind","auto");outputs=step.setdefault("outputs",[])
        if kind=="auto":
            perms=permissions(step)
            if "image_generation" in perms:
                kind="image"
            elif outputs:
                kind="files"
            elif env["profile"]=="design" and "write" in perms:
                agent=agents[str(step["agent_id"])]
                if "inkscape" in perms or re.search(r"designer|illustrator|artist|дизайнер|художник",agent["name"]+" "+agent["role"],re.I):
                    kind="files"
        if kind=="files" and ("image_generation" in permissions(step) or any(p.lower().endswith(deliverables.RASTER_EXTENSIONS) for p in outputs)):
            kind="image"
        step["output_kind"]=kind
        agent=agents[str(step["agent_id"])]
        if env["profile"]=="design" and kind!="text" and "layout" in permissions(step) and (agent["name"]=="Layout Designer" or agent["role"]=="Typography and composition"):
            step["requires_layout"]=True
    if env["profile"]=="design":
        for art in steps:
            later=background_layouts(state,art)
            if later and art["id"] not in later[0]["depends_on"]:
                later[0]["depends_on"].append(art["id"])
    # Old plans specified only final paths. Route them to the stage that can
    # produce them, never to a later text-only summary.
    assigned={p for step in steps for p in step["outputs"]}
    for path in state.get("expected_outputs",[]):
        if path in assigned:continue
        raster=path.lower().endswith(deliverables.RASTER_EXTENSIONS)
        layout_candidates=[x for x in steps if x.get("requires_layout") and "inkscape" in permissions(x)]
        background=bool(re.search(r"(^|[_ .-])(bg|background|фон)([_ .-]|$)",path_basename(path).lower()))
        candidates=layout_candidates if raster and not background and env["profile"]=="design" and layout_candidates else (
            [x for x in steps if x["output_kind"]=="image"] if raster else [x for x in steps if x["output_kind"]=="files"])
        if not candidates:candidates=[x for x in steps if x["output_kind"]!="text" and "write" in permissions(x)]
        if not candidates:candidates=[steps[-1]]
        target=candidates[-1];target["outputs"].append(path)
        if target["output_kind"] in ("text","auto") or raster and target.get("requires_layout"):target["output_kind"]="image" if raster else "files"
        assigned.add(path)
    # Repair old hybrid plans that made the artist generate the final ad PNG in
    # addition to a separately named background. Typography is composed later.
    if env["profile"]=="design":
        final=set(state.get("expected_outputs",[]))
        for layout in [x for x in steps if x.get("requires_layout") and "inkscape" in permissions(x)]:
            for art in [x for x in steps if x["id"] in layout["depends_on"] and "image_generation" in permissions(x)]:
                rasters=[p for p in art["outputs"] if p.lower().endswith(deliverables.RASTER_EXTENSIONS)]
                background=[p for p in rasters if re.search(r"(^|[_ .-])(bg|background|фон)([_ .-]|$)",path_basename(p).lower())]
                if not background:continue
                for path in rasters:
                    if path in final and path not in background:
                        art["outputs"].remove(path)
                        if path not in layout["outputs"]:layout["outputs"].append(path)
                        layout["output_kind"]="image"
                        art["task"]+="\nFinal export "+path+" belongs to the downstream layout stage; produce only the background."
                        layout["task"]+="\nExport final composition to "+path+" after creating the editable SVG."


BACKGROUND_REVIEW_VERSION = 1

def is_layout_stage(state,step):
    if step["output_kind"]=="text":return False
    agent=state["agents"][str(step["agent_id"])]
    perms=set(json.loads(agent["tools"]))
    return bool(step.get("requires_layout") or (
        {"layout","inkscape"}&perms and "image_generation" not in perms and
        re.search(r"typograph|layout|typeset|типограф|компонов|макет|в[её]рст",step["title"]+" "+step["task"]+" "+agent["role"],re.I)))

def background_layouts(state,step):
    if state.get("environment",{}).get("profile")!="design" or state.get("environment",{}).get("design_mode")=="direct" or step["output_kind"]!="image" or is_layout_stage(state,step):
        return []
    agent=state["agents"][str(step["agent_id"])]
    if "image_generation" not in json.loads(agent["tools"]):return []
    return [later for later in state["steps"][state["steps"].index(step)+1:] if is_layout_stage(state,later)]

def background_stage(state,step):
    """A raster producer before a separately planned typography/composition step."""
    return bool(background_layouts(state,step))

BACKGROUND_SCOPE = (
    "Background artwork only. This is a PRE-TYPOGRAPHY intermediate asset, not the finished design. "
    "Review ONLY the actual artwork: visual subject, composition, colors, image defects, reference fidelity "
    "and adequate negative space for later text. No final letters, title, copy, font, kerning, text alignment, "
    "text legibility, editable text layers or final layout/export are required now. Their absence is intentional. "
    "Reject accidental pseudo-lettering as an artwork defect, not absence of typography. "
    "The full brief and planner's criteria are context only; any later-phase requirements MUST be deferred. "
    "This scope takes priority over the agent's general role and every conflicting criterion."
)

def clear_review_cache(attempt):
    for key in ("visual_review","visual_parts","adapter_review","review_parts","review_total"):
        attempt.pop(key,None)

def visual_review_validate(text,background=False):
    result=review_validate(text)
    if not background or result["verdict"]=="PASS" or result.get("code")=="user_action":return result
    issues=parse_json(text).get("issues")
    categories={"artwork","composition","color","reference","negative_space","pseudo_text","image_defect","typography","final_layout"}
    if not isinstance(issues,list) or not issues or any(not isinstance(x,dict) or x.get("category") not in categories or not isinstance(x.get("feedback"),str) or not x["feedback"].strip() for x in issues):
        raise ValueError("Background FAIL needs categorized, concrete visual issues")
    blocking=[x["feedback"] for x in issues if x["category"] not in ("typography","final_layout")]
    if not blocking:return {"verdict":"PASS","feedback":"Typography/final-layout observations deferred to the downstream layout stage."}
    return {"verdict":"FAIL","feedback":"; ".join(blocking)[:12000]}

def migrate_background_review(state,step):
    """One-time re-review of pre-update rejects; never discard their image."""
    if not background_stage(state,step) or step["status"]=="pass" or not step["attempts"]:return
    current=step["attempts"][-1]
    if current.get("background_review_version")==BACKGROUND_REVIEW_VERSION:return
    review=current.get("review") or {}
    if current.get("work") and not step.get("continuation_note") and review.get("code") not in ("missing_outputs","dependency_changed","user_action","qa_response_invalid"):
        if review:current.setdefault("review_history",[]).append(review)
        current["review"]=None
        current["scope_recheck"]=True
        step.pop("revision_after",None)
        clear_review_cache(current)
        step["status"]="reviewing"
    current["background_review_version"]=BACKGROUND_REVIEW_VERSION

def tool_arguments(api,agent,tid,name,args):
    """Enforce the already approved design stage's canonical output paths."""
    if name not in ("generate_image","compose_layout","inkscape_export") or not isinstance(args,dict):return args
    task=api.one("select * from tasks where id=?",(tid,))
    if task["mode"]!="workflow":return args
    state,_=get_run(api,tid)
    if state.get("environment",{}).get("profile")!="design":return args
    step=next((x for x in state["steps"] if x["status"]=="working" and x["agent_id"]==agent["id"]),None)
    if not step:return args
    args=dict(args);requested=args.get("output")
    if not isinstance(requested,str):return args
    # Invalid path input remains rejected by the normal path validator. Never
    # turn an attempted path traversal into an allowed output.
    requested=deliverables.expectations([requested])[0]
    aliases=state.get("path_aliases",{})
    canonical=aliases.get(requested,requested)
    suffix=".png" if name=="generate_image" else ".svg" if name=="compose_layout" else "."+str(args.get("format",""))
    expected=[p for p in step.get("outputs",[]) if p.lower().endswith(suffix)]
    if expected and canonical not in expected:
        same=[p for p in expected if path_basename(p)==path_basename(canonical)]
        if len(same)==1:canonical=same[0]
        elif len(expected)==1:canonical=expected[0]
        else:raise ValueError("Choose exactly one planned output path: "+", ".join(expected))
    if not expected and step.get("outputs") and name=="generate_image":
        raise ValueError("This stage has no planned PNG output; use the assigned layout/export tool instead")
    if not expected:
        root=api.project_repo(task["project_id"])
        target=api.game.path(api,root,canonical)
        existing={f["name"] for f in stage_items(api,task,step,step["attempts"][-1])}
        if target.exists() and canonical not in existing:
            base=pathlib.PurePosixPath(canonical)
            parent=pathlib.PurePosixPath("deliverables",f"task-{tid}")
            canonical=str(parent/base.name)
            n=1
            while api.game.path(api,root,canonical).exists() and canonical not in existing:
                n+=1;canonical=str(parent/(base.stem+f"-{n}"+base.suffix))
    if canonical!=requested:
        api.log(tid,f"Canonical output path: {requested} → {canonical}","output_check",agent["id"])
    args["output"]=canonical
    files=deliverables.collect(api,task["project_id"],tid);actual={f["name"] for f in files if f["verified"]}
    for key in ("source","reference"):
        if isinstance(args.get(key),str):
            path=args[key];candidate=aliases.get(path,path)
            if candidate in actual:args[key]=candidate
            elif path not in actual:
                matches=[p for p in actual if path_basename(p)==path_basename(path)]
                if len(matches)==1 and "/" not in path:args[key]=matches[0]
    previous=step["attempts"][-2]["review"] if len(step["attempts"])>1 else None
    own=any(f["name"]==canonical and f["agent_id"]==agent["id"] and f["verified"] and f.get("record_id",0)>stage_baseline(step,step["attempts"][-1]) for f in files if f.get("agent_id") is not None)
    if own and (step.get("revision_after") is not None or previous and previous.get("verdict")=="FAIL" and previous.get("code") not in ("missing_outputs","dependency_changed","user_action","qa_response_invalid")):
        args["replace"]=True
    return args


def stage_check(api,task,step,current):
    kind=step.get("output_kind","auto")
    if kind not in ("files","image"):return [],[],[]
    items=stage_items(api,task,step,current)
    missing=deliverables.stage_missing(items,step["outputs"],kind)
    attempts=step.get("attempts",[])
    previous=attempts[-2].get("review") if len(attempts)>1 and current is attempts[-1] else None
    revision_after=step.get("revision_after")
    if revision_after is None and not current.get("scope_recheck") and previous and previous.get("verdict")=="FAIL" and previous.get("code") not in ("missing_outputs","dependency_changed","user_action","qa_response_invalid"):
        revision_after=current.get("artifact_after",0)
        step["revision_after"]=revision_after
    if revision_after is not None and not any(f.get("record_id",0)>revision_after for f in items):
        missing.append("a real revised output after QA feedback")
    if step.get("requires_layout") and not any(f.get("adapter")=="layout" and f.get("text_layers") for f in items):
        missing.append("editable SVG with actual text layers produced by compose_layout")
    # Only actual readable pixels from this step. No user references or old
    # task exports may stand in for the designer's result.
    visuals=[]
    if kind=="image" or any(f["name"].lower().endswith(deliverables.RASTER_EXTENSIONS) for f in items):
        visuals=image_adapter.visual_outputs(api,task["project_id"],task["id"],items=items)
        names={name for name,_ in visuals}
        expected_images=[p for p in step["outputs"] if p.lower().endswith(deliverables.RASTER_EXTENSIONS)]
        missing.extend(p+" (unreadable image)" for p in expected_images if p not in names and p not in missing)
        if kind=="image" and not visuals and not missing:missing.append("readable PNG/JPEG image")
    return items,list(dict.fromkeys(missing)),visuals


def reopen_missing_stages(api,task,state):
    invalid=set()
    for step in state["steps"]:
        attempts=step["attempts"]
        if not attempts:continue
        current=attempts[-1]
        lost=[]
        # Legacy passes had no evidence record. Modern stages were already
        # checked at handoff; later steps may legitimately revise their files.
        if step["status"]=="pass" and "verified_outputs" not in current:
            items,lost,_=stage_check(api,task,step,current)
            if not lost:current["verified_outputs"]=[f["name"] for f in items]
        elif step["status"]=="pass" and step.get("outputs") and state.get("environment",{}).get("profile")=="design":
            actual={f["name"] for f in deliverables.collect(api,task["project_id"],task["id"]) if f["verified"]}
            lost=[path for path in step["outputs"] if path not in actual]
        upstream=any(dep in invalid for dep in step["depends_on"])
        if lost or upstream:
            invalid.add(step["id"])
            if current.get("review"):current.setdefault("review_history",[]).append(current["review"])
            current["review"]={"verdict":"FAIL","code":"missing_outputs" if lost else "dependency_changed",
                "feedback":deliverables.feedback(lost) if lost else "An upstream output was missing or invalidated. Wait for the repaired dependency and complete this stage again."}
            step["status"]="fail"
            api.log(task["id"],"Reopening "+step["id"]+": "+current["review"]["feedback"][:1000],"output_check",step["agent_id"])
    return bool(invalid)


def review_validate(text):
    result=parse_json(text)
    verdict=str(result.get("verdict","")).upper()
    feedback=str(result.get("feedback","")).strip()
    if verdict not in ("PASS","FAIL","NEEDS_USER") or not feedback:
        raise ValueError("QA did not return valid PASS/FAIL/NEEDS_USER and feedback")
    if verdict=="NEEDS_USER":
        return {"verdict":"FAIL","code":"user_action","feedback":feedback[:12000]}
    return {"verdict":verdict,"feedback":feedback[:12000]}

def split_review(text,limit):
    """Cover every character, preferring line boundaries; never discard content."""
    chunks=[]
    start=0
    while start<len(text):
        end=min(start+limit,len(text))
        if end<len(text):
            newline=text.rfind("\n",start+limit//2,end)
            if newline>=start: end=newline+1
        chunks.append(text[start:end])
        start=end
    return chunks

def limited_agent(agent,allowed):
    copy=dict(agent)
    copy["tools"]=json.dumps([x for x in json.loads(agent["tools"]) if x in allowed])
    return copy

class Stop(Exception):
    pass

def run(api,tid):
    # A queued job may have been paused/cancelled before the single worker starts.
    with api.db() as c:
        c.execute("begin immediate")
        task=c.execute("select * from tasks where id=? and status='queued'",(tid,)).fetchone()
        if not task: return
        task=dict(task)
        c.execute("update tasks set status='running' where id=?",(tid,))
    state,_=get_run(api,tid)
    cfg=state["config"]; agents=state["agents"]; leader=agents[str(cfg["leader_id"])]
    elapsed_start=time.monotonic()
    budget=[cfg["max_calls"]-state["calls"]]
    deadline=elapsed_start+max(0,cfg["max_minutes"]*60-state["active_seconds"])
    def save(status=None,result=None):
        nonlocal elapsed_start
        now=time.monotonic()
        state["active_seconds"]+=max(0,now-elapsed_start)
        elapsed_start=now
        with api.db() as c:
            c.execute("update team_runs set state=? where task_id=?",(json.dumps(state,ensure_ascii=False),tid))
            if status is not None:
                c.execute("update tasks set status=case when stop_requested=1 then 'cancelled' else ? end,result=? where id=?",(status,result or "",tid))
        if status:
            if result: api.artifact(tid,"report","result.md","report",result,task["agent_id"])
            api.log(tid,"Workflow "+status,"task_end")
    def boundary():
        api.check_stop(tid)
        control_value=api.one("select control from team_runs where task_id=?",(tid,))["control"]
        if control_value in ("pause","cancel"):
            save("paused" if control_value=="pause" else "cancelled")
            api.log(tid,"Workflow paused/cancelled at a safe step boundary")
            raise Stop()
        if time.monotonic()>=deadline: raise ValueError("Workflow time limit reached")
    def meter(agent,event):
        aid=str(agent["id"])
        m=state["metrics"].setdefault(aid,{"calls":0,"tokens":0,"input_tokens":0,"seconds":0})
        if event.get("start"):
            state["calls"]+=1; m["calls"]+=1
        else:
            m["tokens"]+=int(event.get("eval_count") or 0)
            m["input_tokens"]+=int(event.get("prompt_eval_count") or 0)
            m["seconds"]+=float(event.get("seconds") or 0)
        save()
    def model_json(agent,prompt,token_limit=2048,images=None,scope=""):
        boundary()
        # Explicit JSON mode, no delegation or writes during planning/review.
        installed={x["name"] for x in api.models()["models"]}
        if agent["model"] not in installed: raise ValueError("Configured local model unavailable: "+agent["model"])
        a=limited_agent(agent,())
        if state.get("environment",{}).get("design_mode")=="direct" and agent["id"]==cfg["leader_id"]:
            a={**a,"prompt":a["prompt"]+"\nDIRECT MODE takes precedence over old template instructions: use a single complete raster generation stage, no separate layout."}
        messages=[{"role":"system","content":"You are "+a["name"]+" ("+a["role"]+"). "+a["prompt"]+"\nIn this phase return only the requested JSON object. No tools or delegation."+("\nMANDATORY STAGE SCOPE: "+scope if scope else "")},
                  {"role":"user","content":prompt}]
        if images:messages[-1]["images"]=images
        # Visual QA gets explicit ordered pixels only. Text QA sees reference
        # metadata, not repeated image payloads on every part or review call.
        pixels=None if images is not None else agent["id"]!=cfg["reviewer_id"]
        msg=api.chat_step(a,messages,[],tid,budget,output_format="json",meter=meter,deadline=deadline,token_limit=token_limit,reference_pixels=pixels)
        return (msg.get("content") or "").strip()
    def text_agent(agent,prompt,allow,history=False):
        boundary()
        a=limited_agent(agent,allow)
        if "image_generation" in json.loads(a["tools"]):
            if state.get("environment",{}).get("design_mode")=="direct":
                a={**a,"prompt":a["prompt"]+"\nDIRECT MODE overrides old background-only instructions: generate the finished artwork including requested final lettering in the actual PNG. Do not leave text for a later agent."}
            elif any(x["agent_id"]==agent["id"] and x["status"]=="working" and background_stage(state,x) for x in state["steps"]):
                a={**a,"prompt":a["prompt"]+"\nEDITABLE LAYOUT MODE overrides direct generation instructions for this background: create artwork without any final lettering. The downstream layout specialist adds exact text."}
        return api.run_agent(a,prompt,tid,budget=budget,
                             meter=meter,deadline=deadline,history_enabled=history,**({"reference_pixels":False} if agent["id"]==cfg["reviewer_id"] else {}))
    def report():
        parts=[]
        for step in state["steps"]:
            parts.append(f"## {step['title']} — {step['status']}")
            if step["attempts"]:
                last=step["attempts"][-1]
                if last.get("work"): parts.append(last["work"])
                if last.get("review"): parts.append(("**Output validation:** " if last["review"].get("code")=="missing_outputs" else "**QA response invalid (review pending):** " if last["review"].get("code")=="qa_response_invalid" else "**QA "+last["review"]["verdict"]+":** ")+last["review"]["feedback"])
        return "\n\n".join(parts)
    try:
        api.log(tid,"Workflow started","task_start",leader["id"])
        boundary()
        env=project_env.get(api,task["project_id"])
        if "environment" in state and project_env.normalize(state["environment"])!=env:raise ValueError("Project environment changed; create a new task")
        if task["mode"]=="workflow":project_env.validate_gates(env,cfg)
        if task["mode"]=="discussion":
            result=text_agent(leader,task["prompt"]+workspace.context_prompt(task)+"\nStart your final answer with a line TITLE: a concise semantic title in the user's language, then the actual answer.",("read","list","research"),history=True)
            result=workspace.title_answer(api,tid,result)
            state["phase"]="done"; save("done",result); return
        allowed={int(k):v for k,v in agents.items() if int(k) not in (cfg["leader_id"],cfg["reviewer_id"])}
        if cfg.get("require_godot"):
            allowed={k:v for k,v in allowed.items() if {"read","list","write","godot"}.issubset(json.loads(v["tools"]))}
            if not allowed:raise ValueError("Godot workflow requires an executor with read, list, write and Godot permissions")
        direct_design=env.get("profile")=="design" and env.get("design_mode")=="direct"
        if direct_design and not state["steps"]:
            allowed={k:v for k,v in allowed.items() if not ("layout" in json.loads(v["tools"]) and "image_generation" not in json.loads(v["tools"]))}
            if not allowed:raise ValueError("Direct design mode needs an Image Artist or Vector Designer executor")
        if not state["steps"]:
            roster=json.dumps([{"agent_id":a["id"],"name":a["name"],"role":a["role"],"tools":project_env.allowed(env,json.loads(a["tools"]))} for a in allowed.values()],ensure_ascii=False)
            project=api.one("select * from projects where id=?",(task["project_id"],))
            history=api.rows("select prompt,result from tasks where project_id=? and mode in ('workflow','discussion') and status='done' and id!=? order by id desc limit 3",(task["project_id"],tid))
            context="\n".join(f"Previous request: {x['prompt'][:1000]}\nResult: {x['result'][:2000]}" for x in reversed(history))[:6000]
            prompt=("Plan 1–6 ordered tasks for the requested project.\nProject: "+project["name"]+" "+project["description"]+"\nRecent completed chat:\n"+context+
                    "\nProject environment: "+env["profile"]+"; enabled capabilities: "+", ".join(env["capabilities"])+"\nRequest: "+task["prompt"]+"\nAllowed executors: "+roster+
                    '\nReturn JSON: {"title":"Short semantic title in user language","requires_files":true,"outputs":["deliverables/file.svg"],"steps":[{"id":"s1","agent_id":2,"title":"Title","task":"Instructions","criteria":"Acceptance criteria","output_kind":"files","outputs":["deliverables/file.svg"],"depends_on":[]}]}'
                    "\nUse requires_files=true if the user needs actual project or standalone deliverable files, not just advice. Outputs are exact relative paths or standalone artifact names expected at completion; choose realistic names, and use [] if unspecified or no files requested. For each step set output_kind to text (concept/brief only, no files), files (actual saved files), or image (actual raster output from a tool), and outputs to exact paths produced by THIS step. Assign all final paths to the actual producing steps. Assign file-producing steps to agents with appropriate permissions. Image Artist must call generate_image and produce a real PNG, not merely a prompt or description. Vector Designer must create actual editable files. Never ask QA to inspect files on concept-only steps. Dependencies may only reference preceding step IDs. The platform handles QA separately. Use the user's language. Title summarizes the goal in 3–8 words, not the beginning of the prompt.")
            if direct_design:
                prompt+="\nDIRECT DESIGN MODE: produce finished raster artwork and requested lettering together via Image Artist. Do not plan a separate background or typography/layout stage. Review the finished image, including spelling and legibility. Use Vector Designer only for explicitly requested editable vector graphics. If exact editable text layers are essential, ask the user to select Editable layout mode before starting."
            elif env["profile"]=="design" and any("layout" in json.loads(a["tools"]) for a in allowed.values()):
                prompt+="\nDESIGN TYPOGRAPHY WORKFLOW: for any poster, cover, banner or illustration requiring exact text, assign Image Artist a text-free background PNG with space for type; assign Layout Designer a dependent files step producing an editable SVG using compose_layout on that actual background. All required text must be Unicode text layers, not synthetic letters in generated art. Export PNG/PDF if requested, while keeping SVG as an editable output. Review background solely on art and available text space; review typography in downstream layout. Never include final wording, typography, or layout acceptance criteria in the background stage. Make layout explicitly depend on the background stage. Use Vector Designer for purely vector work. For text-free illustrations omit layout."
            if env["profile"]=="design":
                prompt+=f"\nUse unique new design output paths under deliverables/task-{tid}/ unless the user explicitly requires a different path. Reuse the exact same relative path in outputs, stage instructions and dependency references. Only the background stage generates its PNG; final artwork with text is exported by the layout stage." if not direct_design else f"\nUse unique output paths under deliverables/task-{tid}/; Image Artist produces final PNG with typography."
            prompt+=workspace.context_prompt(task)
            if task["output_mode"]=="files":prompt+="\nUser explicitly requires actual output files."
            if cfg.get("require_godot"): prompt+="\nThis is a Godot 4 game repository. Every step must be a small runnable code change with testable criteria; select executors with file-write permission. Fold design into implementation steps. The independent QA runs engine tests."
            if cfg.get("require_tests"): prompt+="\nEach step must produce testable Python code; every step requires real unittest validation. Combine non-code planning into executable steps."
            for attempt in range(2):
                raw=model_json(leader,prompt)
                try:
                    parsed=parse_json(raw)
                    steps=plan_validate(raw,allowed)
                    expected=deliverables.expectations(parsed.get("outputs",[]))
                    required=parsed.get("requires_files",False)
                    if not isinstance(required,bool):raise ValueError("requires_files must be boolean")
                    state["steps"]=steps;state["expected_outputs"]=expected;state["requires_files"]=required or bool(expected)
                    step_contracts(state,env)
                    if direct_design and any(is_layout_stage(state,x) and any(y["output_kind"]=="image" and "image_generation" in json.loads(agents[str(y["agent_id"])]["tools"]) for y in steps[:steps.index(x)]) for x in steps):raise ValueError("Direct design mode cannot add a separate layout stage after image generation")
                    if env["profile"]=="design":design_paths(api,task,state)
                    if state["requires_files"] or task["output_mode"]=="files":
                        if all(x["output_kind"]=="text" for x in steps):raise ValueError("File request needs a production step, not only text concepts")
                    for x in steps:
                        perms=set(project_env.allowed(env,json.loads(allowed[x["agent_id"]]["tools"])))
                        if x["output_kind"]=="image" and not ({"image_generation","inkscape"}&perms):
                            raise ValueError("Image step needs an executor with image generation/export permission")
                        if x["output_kind"]=="files" and not ({"write","inkscape","godot","image_generation","layout"}&perms):
                            raise ValueError("File step needs an executor with file production permission")
                    workspace.auto_title(api,tid,parsed.get("title") or steps[0]["title"])
                    break
                except (ValueError,TypeError,KeyError) as e:
                    state["steps"]=[];state.pop("expected_outputs",None);state.pop("requires_files",None)
                    if attempt: raise ValueError("Invalid plan: "+str(e))
                    prompt += "\nYour previous plan was invalid: "+str(e)+". Return corrected JSON."
            state["phase"]="execution"
            save()
            boundary()
            if cfg["approval"] and not state["approved"]:
                api.log(tid,"Plan ready; waiting for user approval")
                save("waiting_approval"); return
        if cfg["approval"] and not state["approved"]:
            save("waiting_approval"); return
        step_contracts(state,env)
        if env["profile"]=="design":design_paths(api,task,state)
        reopen_missing_stages(api,task,state);save()
        reviewer=agents[str(cfg["reviewer_id"])]
        for step in state["steps"]:
            if step["status"]=="pass": continue
            migrate_background_review(state,step)
            if step["attempts"] and not step.get("continuation_note"):
                old=step["attempts"][-1];review=old.get("review") or {}
                if old.get("work") and "Invalid visual QA response:" in review.get("feedback","") and not old.get("invalid_visual_recheck"):
                    old.setdefault("review_history",[]).append(review)
                    old["review"]=None;old["invalid_visual_recheck"]=True;old["scope_recheck"]=True
                    clear_review_cache(old);step.pop("revision_after",None);step["status"]="reviewing"
            save()
            boundary()
            for dep in step["depends_on"]:
                if not any(x["id"]==dep and x["status"]=="pass" for x in state["steps"]):
                    raise ValueError("Required dependency did not pass QA")
            while step["status"]!="pass":
                boundary()
                attempts=step["attempts"]
                if attempts and attempts[-1].get("work") and (attempts[-1].get("review") or {}).get("code")=="missing_outputs" and not step.get("continuation_note") and step["output_kind"] in ("files","image"):
                    previous_attempt=attempts[-1]
                    _,still_missing,_=stage_check(api,task,step,previous_attempt)
                    if step is state["steps"][-1]:still_missing+=deliverables.missing(api,task,state.get("expected_outputs",[]),state.get("requires_files",False))
                    if not still_missing:
                        previous_attempt.setdefault("review_history",[]).append(previous_attempt["review"])
                        previous_attempt["review"]=None;step["status"]="reviewing"
                        api.log(tid,f"Workflow {step['id']}: verified existing partial outputs; review without repeating execution","output_check",step["agent_id"])
                        save()
                if not attempts or attempts[-1].get("review"):
                    if len(attempts)>=cfg["max_rounds"]:
                        state["phase"]="needs_review"; state["attention"]="round_limit"; save("needs_review",report()); return
                    attempts.append({"work":"","review":None,"artifact_after":api.one("select coalesce(max(id),0) as last from artifacts where task_id=?",(tid,))["last"],"execution_after":api.one("select coalesce(max(id),0) as last from execution_runs where task_id=?",(tid,))["last"]})
                current=attempts[-1]
                layout_later=background_stage(state,step)
                if layout_later:current["background_review_version"]=BACKGROUND_REVIEW_VERSION
                if not current["work"]:
                    step["status"]="working"; save()
                    previous="\n".join(
                        f"{dep['title']}: {dep['attempts'][-1]['work'][:4000]}\nVerified files: {', '.join(dep['attempts'][-1].get('verified_outputs',[]))}"
                        for dep in state["steps"] if dep["id"] in step["depends_on"]
                    )[:10000]
                    fixes=attempts[-2]["review"]["feedback"] if len(attempts)>1 else ""
                    prior=attempts[-2]["work"] if len(attempts)>1 else ""
                    prompt=f"Project request: {task['prompt'][:6000]}\nYour step: {step['task']}\nAcceptance criteria: {step['criteria']}\nDependencies:\n{previous}"
                    if fixes:
                        executor=agents[str(step["agent_id"])]
                        prior_limit=max(1000,min(24000,(executor["context"]-min(4096,executor["context"]//4))*2-len(prompt)-len(fixes[:4000])-len(executor["prompt"])-2000))
                        prior_text=prior[:prior_limit]
                        if len(prior)>prior_limit: prior_text+="\n[Previous result is longer than context allowance; the rest is not shown.]"
                        prompt+=f"\nRevise previous result:\n{prior_text}\nQA feedback:\n{fixes[:4000]}"
                    prompt+=workspace.context_prompt(task)[:max(1000,min(6000,agents[str(step["agent_id"])]["context"]//2))]
                    if step["outputs"]:prompt+="\nCanonical required paths produced by THIS step (use exactly these paths): "+", ".join(step["outputs"])
                    if state.get("path_aliases"):prompt+="\nAuthoritative renamed paths: "+json.dumps(state["path_aliases"],ensure_ascii=False)[:3000]
                    if step["output_kind"] in ("files","image"):
                        existing=stage_items(api,task,step,current)
                        names={f["name"] for f in existing}
                        pending=[p for p in step["outputs"] if p not in names]
                        if names:prompt+="\nVerified files already created by this stage (preserve unless actual QA requests a revision): "+", ".join(sorted(names))
                        if pending:prompt+="\nStill missing: "+", ".join(pending)+". Create only missing outputs. Do not generate existing files again."
                        if step.get("revision_after") is not None or len(attempts)>1 and attempts[-2]["review"].get("code") not in ("missing_outputs","dependency_changed","user_action","qa_response_invalid"):prompt+="\nActual QA requested revision: use replace=true for your own recorded file when changing it. Keep unaffected files."

                    if step["output_kind"] in ("files","image"):prompt+="\nActual file creation is required at THIS step. Use the available file creation/export tools, wait for their success, then report concrete saved paths. A textual promise is not an output."
                    if step["output_kind"]=="image":
                        prompt+="\nProduce a real PNG/JPEG image through the available image/export tool. If generate_image is available, use it for the artwork; do not just describe a prompt or invent a file path."
                        import runtime_policy
                        if runtime_policy.get(api)["mode"]=="background":prompt+="\nGlobal background mode: image area maximum 589824 pixels (e.g. 768x768). If larger dimensions are essential, ask the user to switch mode."
                    elif step["output_kind"]=="text":prompt+="\nThis is a concept/text-only stage: do not claim that images or files have been produced; downstream stages create them."
                    elif step is state["steps"][-1] and (task["output_mode"]=="files" or state.get("requires_files")):prompt+="\nActual file creation is required. Report concrete saved paths."
                    if layout_later:prompt+="\nThis is the background artwork stage. Generate NO final text or pseudo-lettering. Leave space for the exact text to be added by Layout Designer next."
                    if step.get("continuation_note"): prompt+="\nUser clarification: "+step["continuation_note"]
                    prompt+="\nReturn a complete, concise actual deliverable, not repeated explanations. Address only this step and note limitations. Do not delegate; the platform manages the workflow."
                    if len(attempts)>1 and attempts[-2]["review"].get("code") in ("missing_outputs","dependency_changed"):
                        api.log(tid,f"Workflow {step['id']}: retry incomplete files (attempt {len(attempts)})","output_retry",step["agent_id"])
                    else:
                        sender=cfg["reviewer_id"] if len(attempts)>1 else cfg["leader_id"]
                        api.log(tid,f"Workflow {step['id']}: executor round {len(attempts)}","handoff",source=sender,target=step["agent_id"])
                    if cfg.get("require_godot"):prompt+="\nImplement the actual Godot project files using write_file. Inspect existing files first; keep the project runnable. Use godot_check after changes. Return a concise list of changed paths and limitations."
                    current["work"]=text_agent(agents[str(step["agent_id"])],prompt,("read","list","write","research",*registry.permissions()))
                    step["status"]="reviewing"; save()
                    api.artifact(tid,f"step:{step['id']}:{len(attempts)}",step["id"]+f"-attempt-{len(attempts)}.md","deliverable",current["work"],step["agent_id"])
                boundary()
                items,absent,visuals=stage_check(api,task,step,current)
                if step is state["steps"][-1]:
                    if env["profile"]=="design" and reopen_missing_stages(api,task,state):
                        state["attention"]="missing_outputs";state["phase"]="needs_review";save("needs_review",report());return
                    absent=list(dict.fromkeys(absent+deliverables.missing(api,task,state.get("expected_outputs",[]),state.get("requires_files",False))))
                if absent:
                    feedback=deliverables.feedback(absent)
                    if step["output_kind"]=="image":feedback+=" Use generate_image or an appropriate image export tool; do not return a prompt or a description instead."
                    if step.get("requires_layout"):feedback+=" Use compose_layout on the actual background image and preserve the exact requested Unicode text."
                    errors=[r for r in api.executions(tid,step["agent_id"],current.get("execution_after",0)) if r["status"]=="error"]
                    if errors:feedback+=" Latest tool error in this attempt: "+errors[-1]["output"][-1000:]
                    current["verified_outputs"]=[f["name"] for f in items]
                    current["missing_outputs"]=absent
                    current["review"]={"verdict":"FAIL","code":"missing_outputs","feedback":feedback}
                    step["status"]="fail"
                    api.log(tid,f"Workflow {step['id']}: output validation blocked QA; "+feedback[:1000],"output_check",step["agent_id"])
                    save()
                    # A blocked visual/design stage gets bounded repair attempts
                    # from the producer, not a pointless call to QA.
                    repeat=len(attempts)>1 and set(attempts[-2].get("missing_outputs",[]))==set(absent) and set(attempts[-2].get("verified_outputs",[]))==set(current["verified_outputs"])
                    if env["profile"]=="design" and not repeat and len(attempts)<cfg["max_rounds"] and budget[0]>0:continue
                    if repeat:
                        current["review"]["feedback"]+=" No progress on the same missing files; automatic retry stopped. Verified files were retained."
                    state["attention"]="missing_outputs";state["phase"]="needs_review"
                    save("needs_review",report());return
                current["verified_outputs"]=[f["name"] for f in items]
                save()
                api.log(tid,f"Workflow {step['id']}: independent QA","handoff",source=step["agent_id"],target=reviewer["id"])
                qa_base=f"Request: {task['prompt'][:3000]}\nStep: {step['task']}\nCriteria: {step['criteria']}"
                if task.get("context_snapshot"):qa_base+="\nPrior task context (excerpt): "+task["context_snapshot"][:2000]
                if items:qa_base+="\nPlatform-verified actual output files produced by this step: "+", ".join(current["verified_outputs"])[:3000]+". Inspect only these paths; do not invent other files."
                elif step["output_kind"]=="text":qa_base+="\nThis is a concept/text-only stage. Review the text and criteria only; no file or image is expected until a later production step. Do not review nonexistent files or reject this stage for missing downstream outputs."
                else:qa_base+="\nNo actual output files were verified for this step. Review only the text evidence; do not claim to inspect nonexistent files."

                if layout_later:qa_base+="\n"+BACKGROUND_SCOPE
                layers=[{"path":f["name"],"texts":f["text_layers"]} for f in items if f.get("text_layers")]
                if layers:qa_base+="\nActual hash-verified editable text layers: "+json.dumps(layers,ensure_ascii=False)[:3000]+". Check exact required wording, case and punctuation; visual appearance requires actual rendered pixels."
                if step.get("continuation_note"):qa_base+="\nUser clarification: "+step["continuation_note"]
                if cfg.get("require_godot"):
                    if "execution_review" not in current:
                        api.log(tid,f"Workflow {step['id']}: independent Godot tests")
                        before=api.executions(tid,reviewer["id"])
                        baseline=before[-1]["id"] if before else 0
                        text_agent(reviewer,qa_base+"\nExecutor report (not proof): "+current["work"][:6000]+"\nRead the actual project files. Call godot_test with an independent GDScript script extending SceneTree, using real assertions against the actual code/scenes. On success print ROOTWASP_TESTS_PASSED: N with the positive number of assertions and quit(0); on any failure quit(1). The tool also imports and smoke-runs the project. Do not repair or substitute implementation. A passing recorded Godot test is mandatory.",("read","list","godot"))
                        actual=[r for r in api.executions(tid,reviewer["id"],baseline) if r["tool"] in ("godot_check","godot_test")]
                        latest=actual[-1] if actual else None
                        passed=bool(latest and latest["tool"]=="godot_test" and latest["status"]=="passed" and latest["test_count"]>0)
                        current["execution_review"]={"passed":passed,"infrastructure":bool(latest and latest["status"]=="error"),"run_id":latest["id"] if latest else None,
                            "feedback":f"Godot run #{latest['id']}: {latest['status']}; {latest['test_count']} assertions. "+latest["output"][-1200:] if latest else "QA did not execute Godot tests."}
                        save()
                    check=current["execution_review"]
                    if not check["passed"]:
                        current["review"]={"verdict":"FAIL","feedback":check["feedback"]}
                        if check.get("infrastructure"):
                            current["review"]["code"]="execution_infrastructure"
                            step["status"]="fail";state["phase"]="needs_review";state["attention"]="execution_infrastructure";save("needs_review",report());return
                    else:qa_base+="\nRecorded Godot validation: "+check["feedback"]
                if cfg.get("require_tests"):
                    if "execution_review" not in current:
                        api.log(tid,f"Workflow {step['id']}: independent execution")
                        before=api.executions(tid,reviewer["id"])
                        baseline=before[-1]["id"] if before else 0
                        allowance=max(1000,min(20000,(reviewer["context"]-4096)*2-len(qa_base)-len(reviewer["prompt"])-2000))
                        work=current["work"]
                        if len(work)>allowance:
                            evidence="Deliverable too long for safe inline copying; use run_tests on the connected repository (if present)."
                        else: evidence="Exact executor deliverable:\n"+work
                        text_agent(reviewer,qa_base+"\n"+evidence+"\nIndependently verify the exact implementation with executable unittest tests. Use run_python_tests with unchanged implementation and your own tests for inline code, or run_tests for the connected repository. Test the acceptance criteria. Do not repair, substitute or invent implementation or test results. A real positive test count is mandatory. Return a short factual summary.",("read","list","execute"))
                        actual=[r for r in api.executions(tid,reviewer["id"],baseline) if r["tool"] in ("run_tests","run_python_tests")]
                        latest=actual[-1] if actual else None
                        passed=bool(latest and latest["status"]=="passed" and latest["test_count"]>0)
                        current["execution_review"]={"passed":passed,"run_id":latest["id"] if latest else None,
                            "feedback":f"Execution #{latest['id']}: {latest['status']}; {latest['test_count']} tests. "+latest["output"][-1200:] if latest else "QA did not execute any tests."}
                        save()
                    check=current["execution_review"]
                    if not check["passed"]:
                        current["review"]={"verdict":"FAIL","feedback":check["feedback"]}
                    else: qa_base+="\nVerified runner result: "+check["feedback"]
                if current.get("review") is None and not cfg.get("require_tests") and not cfg.get("require_godot"):
                    review_perms=registry.review_permissions(env)&set(json.loads(reviewer["tools"]))
                    if env["profile"]=="design" and not any(f["name"].lower().endswith(".svg") for f in items):
                        review_perms-={"inkscape","layout"}
                    if review_perms and (items or step["output_kind"]=="auto" and env["profile"]!="design") and "adapter_review" not in current:
                        current["adapter_review"]=text_agent(reviewer,qa_base+"\nExecutor report: "+current["work"][:5000]+"\nInspect actual relevant project files with read-only adapter tools where applicable. Use recorded evidence. Do not invent visual assessment or modify files.",("read","list",*review_perms))
                        save()
                    if current.get("adapter_review"):qa_base+="\nIndependent technical inspection: "+current["adapter_review"][:4000]
                if current.get("review") is None and "image_generation" in env["capabilities"] and step["output_kind"]!="text":
                    # Legacy untyped final steps retain the old visual review behavior.
                    if step["output_kind"]=="auto" and step is state["steps"][-1]:visuals=image_adapter.visual_outputs(api,task["project_id"],tid)
                    if visuals:
                        if not attachments.vision(api,reviewer["model"]):
                            current["review"]={"verdict":"FAIL","code":"user_action","feedback":"Raster output exists, but the configured QA model has no confirmed vision capability. Select a local vision QA model and restart or create a follow-up; inspect the saved image yourself in the meantime."}
                        else:
                            if "visual_review" not in current:
                                refs=attachments.vision_references(api,tid)
                                parts=current.setdefault("visual_parts",[])
                                # One output at a time; user references remain explicitly
                                # ordered, all are included. Resume retains completed reviews.
                                for index,(name,pixels) in enumerate(visuals):
                                    if any(x["verdict"]!="PASS" for x in parts):break
                                    fingerprint=hashlib.sha256((pixels+"".join(r[1] for r in refs)).encode()).hexdigest()
                                    if index<len(parts) and parts[index].get("fingerprint")==fingerprint:continue
                                    if index<len(parts):del parts[index:]
                                    boundary()
                                    api.log(tid,"Visual QA: actual output pixels supplied: "+name,"reference",reviewer["id"])
                                    brief=(f"Request (overall context): {task['prompt'][:3000]}\nStep: {step['task'][:1500]}\nCriteria: {step['criteria'][:1500]}")
                                    if layout_later:brief+="\n"+BACKGROUND_SCOPE
                                    names=", ".join(r[0] for r in refs)
                                    visual_prompt=brief+"\nThe first image is ACTUAL OUTPUT: "+name+(
                                        ". Remaining images are user references in this order: "+names if refs else ". No user reference images.")
                                    visual_prompt+=(
                                        ". Assess actual artwork quality, composition, negative space and visible defects only." if layout_later else
                                        ". Assess composition, legibility, quality, adherence to the brief and obvious defects in the supplied actual pixels.")
                                    visual_prompt+=" Previews may be downscaled; do not claim to verify details outside their resolution. Return JSON verdict PASS or FAIL and nonempty feedback. Use only supplied evidence."
                                    if layout_later:visual_prompt+=' For FAIL include issues: [{"category":"artwork|composition|color|reference|negative_space|pseudo_text|image_defect|typography|final_layout","feedback":"concrete visible issue"}]. Use exact single category values. Typography and final_layout are deferred and do not block this stage. Only FAIL for actual in-scope artwork defects.'
                                    v=None
                                    for retry in range(2):
                                        raw=model_json(reviewer,visual_prompt+('\nYour previous response was invalid. Return exactly one JSON object with verdict, feedback and required issue categories. Do not return prose or markdown.' if retry else ""),token_limit=1024,images=[pixels,*[r[1] for r in refs]],scope=BACKGROUND_SCOPE if layout_later else "")
                                        try:
                                            v=visual_review_validate(raw,layout_later)
                                            break
                                        except (ValueError,TypeError,KeyError) as e:
                                            api.log(tid,"Invalid visual QA response; retry review only: "+str(e),"output_check",reviewer["id"])
                                    if v is None:
                                        current["review"]={"verdict":"FAIL","code":"qa_response_invalid","feedback":"Visual QA could not return a valid review for "+name+" after two attempts. Existing output is preserved. Continue to retry QA only; no designer revision was requested."}
                                        step["status"]="reviewing";state["attention"]="qa_response_invalid";state["phase"]="needs_review"
                                        save("needs_review",report());return
                                    parts.append({"image":name,"fingerprint":fingerprint,**v});save()
                                    if v["verdict"]!="PASS":break
                                bad=next((x for x in parts if x["verdict"]!="PASS"),None)
                                feedback="\n".join(x["image"]+": "+x["feedback"][:1000] for x in parts)
                                current["visual_review"]={"verdict":"FAIL" if bad else "PASS","feedback":feedback,"images":[x["image"] for x in parts]}
                                if bad and bad.get("code"):current["visual_review"]["code"]=bad["code"]
                                save()
                            v=current["visual_review"]
                            if v["verdict"]!="PASS":current["review"]={**v,"feedback":"Visual QA: "+v["feedback"]}
                            else:
                                qa_base+="\nRecorded visual QA of "+", ".join(v["images"])+": "+v["feedback"][:2500]
                                direct_pixels=direct_design and step["output_kind"]=="image" and items and all(f["name"] in v["images"] for f in items)
                                if layout_later or direct_pixels:
                                    # A verified raster deliverable is judged on actual pixels.
                                    # Do not let a second text-only QA invent visual defects.
                                    current["review"]={**v,"feedback":("Background visual QA: " if layout_later else "Final visual QA: ")+v["feedback"]}
                if current.get("review") is None:
                    # Reserve room for reviewer instructions, response and JSON overhead.
                    # This is intentionally a conservative character estimate, not an
                    # exact tokenizer; larger results are reviewed in complete parts.
                    room=(reviewer["context"]-min(2048,reviewer["context"]//2))*2-len(qa_base)-len(reviewer["prompt"])-2000
                    review_limit=max(1000,min(20000,room))
                    chunks=split_review(current["work"],review_limit)
                    def review_json(prompt):
                        raw=model_json(reviewer,prompt+"\nException: if and only if a concrete decision, asset, or manual action from the user is essential and agents cannot proceed, return JSON verdict NEEDS_USER with the exact request in feedback. Do not use this for ordinary correctable defects.",token_limit=1024)
                        try: return review_validate(raw)
                        except (ValueError,TypeError,KeyError) as e:
                            return {"verdict":"FAIL","feedback":"Invalid QA response: "+str(e)}
                    if room<1000:
                        current["review"]={"verdict":"FAIL","code":"review_evidence_limit","feedback":"The QA prompt and criteria exceed the configured reviewer context. Shorten this step or increase reviewer context for a new task."}
                    elif len(chunks)==1:
                        qa_prompt=qa_base+"\nExecutor result:\n"+chunks[0]+"\nReview against acceptance criteria. Return JSON verdict PASS or FAIL and concise actionable feedback. Do not claim personally executing code; use recorded runner evidence if provided. FAIL if evidence is missing."
                        current["review"]=review_json(qa_prompt)
                    else:
                        parts=current.setdefault("review_parts",[])
                        current["review_total"]=len(chunks)
                        save()
                        # Completed part notes are persistent, including on pause or
                        # budget exhaustion. One failed part is enough to reject.
                        for index in range(len(parts),len(chunks)):
                            if any(p["verdict"]=="FAIL" for p in parts): break
                            boundary()
                            api.log(tid,f"Workflow {step['id']}: QA part {index+1}/{len(chunks)}")
                            context=chunks[index-1][-300:] if index else ""
                            prompt=qa_base+f"\nPart {index+1} of {len(chunks)} of one deliverable. Prior boundary context: {context}\nFull text of this part:\n{chunks[index]}\nReview local correctness and evidence relevant to the acceptance criteria. Do not reject merely because other parts contain other criteria. Return JSON verdict PASS/FAIL and concrete evidence or issues in feedback (max 800 characters). Do not claim execution."
                            part=review_json(prompt)
                            parts.append({"index":index+1,**part})
                            save()
                            if part["verdict"]=="FAIL": break
                        bad=next((x for x in parts if x["verdict"]=="FAIL"),None)
                        if bad:
                            current["review"]={"verdict":"FAIL","feedback":f"QA part {bad['index']}/{len(chunks)}: "+bad["feedback"]}
                            if bad.get("code"):current["review"]["code"]=bad["code"]
                        else:
                            boundary()
                            # A global review is required even if every isolated part
                            # passes; summaries are evidence, not proof of execution.
                            evidence="\n".join(f"Part {x['index']}: {x['feedback']}" for x in parts)
                            if len(evidence)>max(2000,room):
                                current["review"]={"verdict":"FAIL","code":"review_evidence_limit","feedback":"The cross-part QA evidence exceeds the reviewer context. Split this step or use a larger reviewer context."}
                            else:
                                current["review"]=review_json(qa_base+"\nAll parts were reviewed independently. Evidence from each part:\n"+evidence+"\nCheck cross-part consistency and coverage of every acceptance criterion. Return JSON PASS/FAIL and specific feedback. PASS only if the combined evidence supports all criteria; otherwise FAIL. Do not claim execution.")
                step["status"]="pass" if current["review"]["verdict"]=="PASS" else "fail"
                if step["status"]=="pass":step.pop("revision_after",None)
                elif step["output_kind"] in ("files","image") and current["review"].get("code") not in ("user_action","review_evidence_limit","execution_infrastructure"):
                    step["revision_after"]=api.one("select coalesce(max(id),0) as last from artifacts where task_id=?",(tid,))["last"]
                api.log(tid,f"Workflow {step['id']}: {step['status'].upper()}")
                save()
                if current["review"].get("code")=="user_action":
                    state["attention"]="user_action";state["phase"]="needs_review";save("needs_review",report());return
                if current["review"].get("code")=="review_evidence_limit":
                    current["review"]=None;step["status"]="reviewing"
                    raise api.ContextOverflow("QA evidence exceeds the configured context. Increase QA context in Team settings, then Continue. Completed work is preserved.")
                boundary() if step["status"]!="pass" else None
        if reopen_missing_stages(api,task,state):
            state["attention"]="missing_outputs";state["phase"]="needs_review";save("needs_review",report());return
        absent=deliverables.missing(api,task,state.get("expected_outputs",[]),state.get("requires_files",False))
        if absent:
            last=state["steps"][-1];attempt=last["attempts"][-1]
            if attempt.get("review"):attempt.setdefault("review_history",[]).append(attempt["review"])
            attempt["review"]={"verdict":"FAIL","code":"missing_outputs","feedback":deliverables.feedback(absent)}
            last["status"]="fail";state["attention"]="missing_outputs";state["phase"]="needs_review";save("needs_review",report());return
        state["phase"]="done"; save("done",report())
    except Stop:
        return
    except api.TaskStopped:
        state["phase"]="cancelled"; save("cancelled",report())
    except Exception as e:
        state["error"]=str(e)
        state["attention"]=("context_limit" if isinstance(e,api.ContextOverflow) or api.is_context_error(e) else
                            "call_limit" if "call budget exhausted" in str(e) else
                            "time_limit" if "time limit reached" in str(e).lower() else "execution_error")
        api.log(tid,"Workflow failed: "+str(e))
        save("failed",str(e)+"\n\n"+report())
