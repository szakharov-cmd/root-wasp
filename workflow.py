"""Persistent, bounded sequential project workflows. No new OS permissions."""
import json
import re
import time

ACTIVE = ("queued", "running", "waiting_approval", "paused", "interrupted")
MAX_PLAN = 6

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

def team(api,pid):
    r=api.rows("select * from project_team where project_id=?",(pid,))
    return r[0] if r else None

def save_team(api,pid,data):
    leader=int(data["leader_id"]); reviewer=int(data.get("reviewer_id") or 0)
    ids={a["id"] for a in api.rows("select id from agents where project_id=?",(pid,))}
    if leader not in ids or (reviewer and reviewer not in ids) or leader==reviewer:
        raise ValueError("Select distinct agents from this project")
    rounds=int(data.get("max_rounds",2)); calls=int(data.get("max_calls",24)); minutes=int(data.get("max_minutes",20))
    if rounds not in (1,2,3) or calls not in (12,24,36,48) or minutes not in (5,10,20,40,60):
        raise ValueError("Invalid execution limits")
    approval=int(data.get("approval",True))
    if approval not in (0,1): raise ValueError("Invalid approval option")
    api.execute("""insert into project_team(project_id,leader_id,reviewer_id,max_rounds,max_calls,max_minutes,approval)
      values(?,?,?,?,?,?,?) on conflict(project_id) do update set leader_id=excluded.leader_id,
      reviewer_id=excluded.reviewer_id,max_rounds=excluded.max_rounds,max_calls=excluded.max_calls,
      max_minutes=excluded.max_minutes,approval=excluded.approval""",
      (pid,leader,reviewer or None,rounds,calls,minutes,approval))
    return team(api,pid)

def create(api,pid,data):
    cfg=team(api,pid)
    if not cfg: raise ValueError("Configure project team first")
    mode=data.get("mode","workflow")
    if mode not in ("workflow","discussion"): raise ValueError("Invalid chat mode")
    prompt=str(data.get("prompt","")).strip()
    if not prompt or len(prompt)>12000: raise ValueError("Enter a task of up to 12000 characters")
    agents={a["id"]:a for a in api.rows("select * from agents where project_id=?",(pid,))}
    if cfg["leader_id"] not in agents: raise ValueError("Leader unavailable")
    if mode=="workflow":
        if cfg["reviewer_id"] not in agents or cfg["reviewer_id"]==cfg["leader_id"]:
            raise ValueError("Select an independent QA agent")
        if not set(agents)-{cfg["leader_id"],cfg["reviewer_id"]}:
            raise ValueError("Add at least one executor")
    # Keep configuration and permissions stable even if the team is edited later.
    state={"config":cfg, "agents":{str(k):v for k,v in agents.items()}, "phase":"plan" if mode=="workflow" else "discussion",
           "steps":[], "approved":False,"metrics":{},"calls":0,"active_seconds":0,"error":""}
    with api.db() as c:
        tid=c.execute("insert into tasks(project_id,agent_id,prompt,created,mode) values(?,?,?,?,?)",
                      (pid,cfg["leader_id"],prompt,time.time(),mode)).lastrowid
        c.execute("insert into team_runs(task_id,state) values(?,?)",(tid,json.dumps(state,ensure_ascii=False)))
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
    return list(reversed(items))

def control(api,pid,tid,action):
    with api.db() as c:
        c.execute("begin immediate")
        task=c.execute("select * from tasks where id=? and project_id=? and mode in ('workflow','discussion')",(tid,pid)).fetchone()
        if not task: raise ValueError("Task not found in this project")
        r=c.execute("select * from team_runs where task_id=?",(tid,)).fetchone()
        state=json.loads(r["state"]); status=task["status"]
        enqueue=False
        if action=="approve" and status=="waiting_approval":
            state["approved"]=True
            c.execute("update team_runs set state=?,control='' where task_id=?",(json.dumps(state,ensure_ascii=False),tid))
            c.execute("update tasks set status='queued' where id=?",(tid,)); enqueue=True
        elif action=="resume" and status in ("paused","interrupted"):
            c.execute("update team_runs set control='' where task_id=?",(tid,))
            c.execute("update tasks set status='queued' where id=?",(tid,)); enqueue=True
        elif action=="pause" and status in ("queued","running"):
            c.execute("update team_runs set control='pause' where task_id=?",(tid,))
            if status=="queued":
                c.execute("update tasks set status='paused' where id=?",(tid,))
        elif action=="cancel" and status in ACTIVE:
            c.execute("update team_runs set control='cancel' where task_id=?",(tid,))
            if status!="running":
                c.execute("update tasks set status='cancelled' where id=?",(tid,))
        else: raise ValueError("Action not allowed in current task state")
    if enqueue: api.POOL.submit(run,api,tid)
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
        result.append({"id":sid,"agent_id":aid,"title":title[:150],"task":task[:4000],
                       "criteria":criteria[:2000],"depends_on":list(dict.fromkeys(deps)),
                       "status":"pending","attempts":[]})
        seen.add(sid)
    return result

def review_validate(text):
    result=parse_json(text)
    verdict=str(result.get("verdict","")).upper()
    feedback=str(result.get("feedback","")).strip()
    if verdict not in ("PASS","FAIL") or not feedback:
        raise ValueError("QA did not return valid PASS/FAIL and feedback")
    return {"verdict":verdict,"feedback":feedback[:12000]}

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
                c.execute("update tasks set status=?,result=? where id=?",(status,result or "",tid))
    def boundary():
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
    def model_json(agent,prompt):
        boundary()
        # Explicit JSON mode, no delegation or writes during planning/review.
        installed={x["name"] for x in api.models()["models"]}
        if agent["model"] not in installed: raise ValueError("Configured local model unavailable: "+agent["model"])
        a=limited_agent(agent,())
        messages=[{"role":"system","content":"You are "+a["name"]+" ("+a["role"]+"). "+a["prompt"]+"\nIn this phase return only the requested JSON object. No tools or delegation."},
                  {"role":"user","content":prompt}]
        msg=api.chat_step(a,messages,[],tid,budget,output_format="json",meter=meter,deadline=deadline)
        return (msg.get("content") or "").strip()
    def text_agent(agent,prompt,allow,history=False):
        boundary()
        return api.run_agent(limited_agent(agent,allow),prompt,tid,budget=budget,
                             meter=meter,deadline=deadline,history_enabled=history)
    def report():
        parts=[]
        for step in state["steps"]:
            parts.append(f"{step['title']} — {step['status']}")
            if step["attempts"]:
                last=step["attempts"][-1]
                if last.get("work"): parts.append(last["work"])
                if last.get("review"): parts.append("QA "+last["review"]["verdict"]+": "+last["review"]["feedback"])
        return "\n\n".join(parts)
    try:
        boundary()
        if task["mode"]=="discussion":
            result=text_agent(leader,task["prompt"],("read","list"),history=True)
            state["phase"]="done"; save("done",result); return
        allowed={int(k):v for k,v in agents.items() if int(k) not in (cfg["leader_id"],cfg["reviewer_id"])}
        if not state["steps"]:
            roster=json.dumps([{"agent_id":a["id"],"name":a["name"],"role":a["role"]} for a in allowed.values()],ensure_ascii=False)
            project=api.one("select * from projects where id=?",(task["project_id"],))
            history=api.rows("select prompt,result from tasks where project_id=? and mode in ('workflow','discussion') and status='done' and id!=? order by id desc limit 3",(task["project_id"],tid))
            context="\n".join(f"Previous request: {x['prompt'][:1000]}\nResult: {x['result'][:2000]}" for x in reversed(history))[:6000]
            prompt=("Plan 1–6 ordered tasks for the requested project.\nProject: "+project["name"]+" "+project["description"]+"\nRecent completed chat:\n"+context+
                    "\nRequest: "+task["prompt"]+"\nAllowed executors: "+roster+
                    '\nReturn JSON: {"steps":[{"id":"s1","agent_id":2,"title":"Title","task":"Instructions","criteria":"Acceptance criteria","depends_on":[]}]}'
                    "\nDependencies may only reference preceding step IDs. The platform handles QA separately. Use the user's language.")
            for attempt in range(2):
                raw=model_json(leader,prompt)
                try:
                    state["steps"]=plan_validate(raw,allowed); break
                except (ValueError,TypeError,KeyError) as e:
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
        reviewer=agents[str(cfg["reviewer_id"])]
        for step in state["steps"]:
            if step["status"]=="pass": continue
            boundary()
            for dep in step["depends_on"]:
                if not any(x["id"]==dep and x["status"]=="pass" for x in state["steps"]):
                    raise ValueError("Required dependency did not pass QA")
            while step["status"]!="pass":
                boundary()
                attempts=step["attempts"]
                if not attempts or attempts[-1].get("review"):
                    if len(attempts)>=cfg["max_rounds"]:
                        state["phase"]="needs_review"; save("needs_review",report()); return
                    attempts.append({"work":"","review":None})
                current=attempts[-1]
                if not current["work"]:
                    step["status"]="working"; save()
                    previous="\n".join(
                        f"{dep['title']}: {dep['attempts'][-1]['work'][:4000]}"
                        for dep in state["steps"] if dep["id"] in step["depends_on"]
                    )[:10000]
                    fixes=attempts[-2]["review"]["feedback"] if len(attempts)>1 else ""
                    prior=attempts[-2]["work"] if len(attempts)>1 else ""
                    prompt=f"Project request: {task['prompt'][:6000]}\nYour step: {step['task']}\nAcceptance criteria: {step['criteria']}\nDependencies:\n{previous}"
                    if fixes: prompt+=f"\nRevise previous result:\n{prior[:6000]}\nQA feedback:\n{fixes[:4000]}"
                    prompt+="\nReturn actual deliverable and note any limitations. Do not delegate; the platform manages the workflow."
                    api.log(tid,f"Workflow {step['id']}: executor round {len(attempts)}")
                    current["work"]=text_agent(agents[str(step["agent_id"])],prompt,("read","list","write"))
                    step["status"]="reviewing"; save()
                boundary()
                api.log(tid,f"Workflow {step['id']}: independent QA")
                review_limit=max(2000,min(16000,reviewer["context"]))
                if len(current["work"])>review_limit:
                    current["review"]={"verdict":"FAIL","feedback":"Result is too long to review safely in this step. Provide a shorter complete deliverable or split the request into smaller steps."}
                else:
                    qa_prompt=f"Review against acceptance criteria. Request: {task['prompt'][:3000]}\nStep: {step['task']}\nCriteria: {step['criteria']}\nExecutor result:\n{current['work']}\nReturn JSON with verdict PASS or FAIL and concrete feedback. Do not claim code execution; only review supplied result. FAIL if evidence is missing or incomplete."
                    # QA evaluates the persisted result without write or delegated tools.
                    raw=model_json(reviewer,qa_prompt)
                    try: current["review"]=review_validate(raw)
                    except (ValueError,TypeError,KeyError) as e:
                        current["review"]={"verdict":"FAIL","feedback":"Invalid QA response: "+str(e)}
                step["status"]="pass" if current["review"]["verdict"]=="PASS" else "fail"
                api.log(tid,f"Workflow {step['id']}: {step['status'].upper()}")
                save()
                boundary() if step["status"]!="pass" else None
        state["phase"]="done"; save("done",report())
    except Stop:
        return
    except Exception as e:
        state["error"]=str(e)
        api.log(tid,"Workflow failed: "+str(e))
        save("failed",str(e)+"\n\n"+report())
