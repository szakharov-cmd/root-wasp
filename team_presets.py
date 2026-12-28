"""Project profile presets. Applied only on explicit user opt-in to an empty team."""
import json
import game
import project_env
import attachments
import model_catalog

BASE=["read","list"]
def create(api,pid,model,qa_model=None):
    game.require_idle(api,pid)
    config=project_env.get(api,pid)
    caps=set(config["capabilities"]);profile=config["profile"]
    if api.rows("select id from agents where project_id=?",(pid,)):raise ValueError("Project already has agents. Configure existing team manually.")
    qa_model=qa_model or model
    installed={m["name"] for m in api.models()["models"]}
    if model not in installed or qa_model not in installed:raise ValueError("Select installed local models for the team and QA")
    if profile=="design":return api.create_design_team(pid,model,qa_model)
    if profile=="general":
        roles=[
            ("Coordinator","Personal assistant / coordinator","Clarify the goal, plan and delegate. Do not promise external actions not available to the team.",BASE),
            ("Analyst","Research and analysis","Analyze supplied information, compare approaches and distinguish facts from assumptions. Internet access requires user permission.",BASE+["write"]),
            ("Assistant","Task and document specialist","Produce practical summaries, plans and documents. Save artifacts when requested; ask for missing information.",BASE+["write"]),
            ("QA","Independent reviewer","Check completeness, factual evidence and user requirements without modifying deliverables.",BASE)]
    else:
        roles=[("Producer" if "godot" in caps else "Lead","Project lead","Plan small deliverable increments, choose specialists and set explicit acceptance criteria; require real tests for implementation tasks.",BASE)]
        if "godot" in caps:
            roles.extend([
                ("Game Designer","Gameplay and narrative designer","Design original mechanics, levels and narrative with concrete acceptance criteria. Save concise design artifacts.",BASE+["write"]),
                ("Game Developer","Godot 4 / GDScript","Implement real Godot files in the managed project, perform godot_check and independent executable checks; never invent results.",BASE+["write","godot"])])
        if "python" in caps:
            roles.extend([
                ("Architect","Software architecture","Review existing repository, design small interfaces and specify executable acceptance tests.",BASE+["write"]),
                ("Developer","Python engineer","Implement real files using write/edit, run unit tests using sandbox tools and report actual evidence.",BASE+["write","execute"])])
        if "image_generation" in caps:
            roles.append(("Image Artist","Generative visual artist","Use generate_image for genuine images; detailed prompt and reference, save actual PNG paths.",BASE+["write","image_generation"]))
        if "design" in caps:
            roles.append(("Vector Designer","Vector graphics","Create editable SVG and export using Inkscape. Do not claim raster is editable vector.",BASE+["write","inkscape"]))
        if len(roles)==1:roles.append(("Specialist","General project specialist","Complete the requested deliverable with supported tools.",BASE+["write"]))
        review=BASE+[perm for cap,perm in (("godot","godot"),("python","execute"),("design","inkscape")) if cap in caps]
        roles.append(("QA","Independent quality reviewer","Review actual deliverables, use available read-only and sandbox test tools for implementation. Assess actual pixels when provided; do not repair production files.",review))
    image_default=model_catalog.default_image(api) if "image_generation" in caps else ""
    with api.db() as c:
        c.execute("begin immediate")
        if c.execute("select 1 from agents where project_id=?",(pid,)).fetchone():raise ValueError("Project already has agents")
        ids=[c.execute("insert into agents(project_id,name,role,model,prompt,tools,image_model) values(?,?,?,?,?,?,?)",(pid,name,role,qa_model if i==len(roles)-1 else model,prompt,json.dumps(project_env.allowed(config,tools)),image_default if "image_generation" in tools else "")).lastrowid for i,(name,role,prompt,tools) in enumerate(roles)]
        c.execute("insert into project_team(project_id,leader_id,reviewer_id,max_rounds,max_calls,max_minutes,approval) values(?,?,?,?,?,?,?) on conflict(project_id) do update set leader_id=excluded.leader_id,reviewer_id=excluded.reviewer_id,max_rounds=excluded.max_rounds,max_calls=excluded.max_calls,max_minutes=excluded.max_minutes,approval=excluded.approval,require_tests=0,require_godot=0",(pid,ids[0],ids[-1],3,48,60,1))
    return {"agents":ids,"vision_qa":attachments.vision(api,qa_model) if "image_generation" in caps else None}
