"""Project-local capability profiles; installed runtimes are shared, permissions are not."""
import json
import pathlib
import shutil
import sys
import game
import runner
import repositories
import components
import builtin_adapters
import adapter_registry as registry

CAPABILITIES = {
    "python": {"label":"Python", "description":"Sandboxed Python and unittest execution", "permission":"execute"},
    "godot": {"label":"Godot 4", "description":"GDScript checks, tests and game builds", "permission":"godot"},
    "design": {"label":"Design", "description":"Design briefs, assets and sandboxed Inkscape export", "permission":"inkscape"},
}
for adapter in registry.REGISTRY.values():
    CAPABILITIES.setdefault(adapter.capability,{"label":adapter.label,"description":adapter.description,"permission":adapter.permission})
PROFILES = {
    "general": {"label":"General / assistant","capabilities":[]},
    "python": {"label":"Python / software","capabilities":["python"]},
    "godot": {"label":"2D game / Godot","capabilities":["godot"]},
    "design": {"label":"Design / visual assets","capabilities":["design","image_generation"]},
    "custom": {"label":"Custom","capabilities":[]},
}

def normalize(data):
    if not isinstance(data,dict):raise ValueError("Invalid environment")
    profile=data.get("profile","general")
    if not isinstance(profile,str) or profile not in PROFILES:raise ValueError("Unknown environment profile")
    caps=data.get("capabilities",[]) if profile=="custom" else PROFILES[profile]["capabilities"]
    if not isinstance(caps,list) or any(not isinstance(x,str) or x not in CAPABILITIES for x in caps):
        raise ValueError("Unknown environment capability")
    config={"profile":profile,"capabilities":[x for x in CAPABILITIES if x in caps]}
    if profile=="design" and "design_mode" in data:
        if data["design_mode"] not in ("direct","layout"):raise ValueError("Invalid design workflow mode")
        config["design_mode"]=data["design_mode"]
    return config

def infer(c,p):
    tools=set()
    for a in c.execute("select tools from agents where project_id=?",(p["id"],)):
        tools.update(json.loads(a["tools"]))
    team=c.execute("select require_tests,require_godot from project_team where project_id=?",(p["id"],)).fetchone()
    caps=[]
    if "execute" in tools or (team and team["require_tests"]):caps.append("python")
    if "godot" in tools or (team and team["require_godot"]) or (p["repo"] and (pathlib.Path(p["repo"])/"project.godot").is_file()):caps.append("godot")
    if {"inkscape","layout"}&tools:caps.append("design")
    if "image_generation" in tools:caps.append("image_generation")
    return normalize({"profile":caps[0] if len(caps)==1 and caps[0] in PROFILES else "custom" if caps else "general","capabilities":caps})

def init(c):
    if "environment" not in {r[1] for r in c.execute("pragma table_info(projects)")}:
        c.execute("alter table projects add column environment text not null default ''")
    for p in c.execute("select * from projects where environment=''").fetchall():
        c.execute("update projects set environment=? where id=?",(json.dumps(infer(c,p)),p["id"]))

def get(api,pid,c=None):
    if c is None:
        with api.db() as conn:return get(api,pid,conn)
    p=c.execute("select * from projects where id=?",(pid,)).fetchone()
    if not p:raise ValueError("Project not found")
    return normalize(json.loads(p["environment"])) if p["environment"] else infer(c,p)

def allowed(config,tools):
    caps=config["capabilities"]
    return [t for t in tools if registry.permission_capability(t) is None or registry.permission_capability(t) in caps]

def require(api,pid,cap):
    if cap not in get(api,pid)["capabilities"]:raise ValueError("Enable "+cap+" in the project environment first")

def validate_gates(config,team):
    if team.get("require_tests") and "python" not in config["capabilities"]:raise ValueError("Enable Python in project environment first")
    if team.get("require_godot") and "godot" not in config["capabilities"]:raise ValueError("Enable Godot in project environment first")

def update(api,pid,data):
    config=normalize(data)
    if components.busy(api,pid):raise ValueError("Wait until component installation finishes")
    game.require_idle(api,pid)
    with api.db() as c:
        c.execute("begin immediate")
        c.execute("update projects set environment=? where id=?",(json.dumps(config),pid))
        # Never silently downgrade required acceptance checks.
        team=c.execute("select * from project_team where project_id=?",(pid,)).fetchone()
        if team:validate_gates(config,dict(team))
    return config

def catalog():
    return {"profiles":PROFILES,"capabilities":CAPABILITIES,"adapters":registry.catalog()}

def status(api,pid):
    config=get(api,pid)
    adapters={}
    integrations=[]
    for item in registry.catalog():
        a=registry.REGISTRY[item["id"]]
        enabled=a.capability in config["capabilities"]
        info=a.status(api,pid) if enabled else {}
        integrations.append({**item,"enabled":enabled,"status":info})
        if enabled:adapters[a.id]=info
    if "design" in config["capabilities"]:
        adapters["design"]={"editors":[{"name":name,"path":shutil.which(cmd)} for name,cmd in (("Krita","krita"),("Blender","blender"),("GIMP","gimp"))],"manual":True}
    return {"environment":config,"adapters":adapters,"integrations":integrations}

def scaffold_extras(dest,config):
    (dest/"docs").mkdir(exist_ok=True)
    if "python" in config["capabilities"]:
        (dest/"main.py").write_text('def main():\n    return "Hello, RootWasp"\n\nif __name__ == "__main__":\n    print(main())\n')
        (dest/"test_main.py").write_text('import unittest\nfrom main import main\n\nclass TestMain(unittest.TestCase):\n    def test_main(self):\n        self.assertEqual(main(), "Hello, RootWasp")\n')
        with (dest/".gitignore").open("a") as f:f.write("\n__pycache__/\n.venv/\n")
    if "design" in config["capabilities"]:
        for folder in ("assets","deliverables"):
            (dest/folder).mkdir(exist_ok=True)
            (dest/folder/"README.md").write_text("# "+folder+"\n")
        (dest/"brief.md").write_text("# Design brief\n\n## Goal\n\n## Requirements\n\n## Deliverables\n\nChoose direct generation for finished raster designs, or editable layout for exact Unicode typography in SVG. Save actual outputs in deliverables/.\n")

def init_workspace(api,pid):
    config=get(api,pid)
    if "godot" in config["capabilities"]:return game.init_project(api,pid,lambda dest:scaffold_extras(dest,config))
    game.require_idle(api,pid)
    p=api.one("select * from projects where id=?",(pid,))
    if p["repo"]:raise ValueError("A repository is already attached")
    dest=repositories.allocate(api,pid)
    if dest.parent.is_symlink():raise ValueError("Managed directory must not be a symlink")
    dest.mkdir()
    try:
        (dest/"README.md").write_text("# "+p["name"]+"\n\n"+p["description"]+"\n",encoding="utf-8")
        (dest/".gitignore").write_text(".env*\n")
        scaffold_extras(dest,config)
        game.git(dest,"init");game.git(dest,"add","-A");game.git(dest,"commit","-m","Initialize project workspace")
        api.execute("update projects set repo=? where id=?",(str(dest),pid))
        return {"path":str(dest)}
    except Exception:
        shutil.rmtree(dest);raise

def adopt(api,pid):
    game.require_idle(api,pid)
    src=api.project_repo(pid)
    dest=repositories.allocate(api,pid)
    if src==dest.resolve() or dest.exists():raise ValueError("A managed checkout already exists")
    if dest.parent.is_symlink():raise ValueError("Managed directory must not be a symlink")
    dest.mkdir()
    try:
        runner.snapshot(src,dest,max_bytes=game.MAX_GAME_BYTES,max_files=2500)
        game.git(dest,"init");game.git(dest,"add","-A");game.git(dest,"commit","--allow-empty","-m","Import local project")
        api.execute("update projects set repo=? where id=?",(str(dest),pid))
        return {"path":str(dest)}
    except Exception:
        shutil.rmtree(dest);raise
