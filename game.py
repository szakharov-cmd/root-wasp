"""Local Godot 4 project workspace and fixed, sandboxed game operations."""
import base64
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
import runner

TOOLS=("godot_check","godot_test")
MAX_ASSET=8*1024**2
MAX_GAME_BYTES=128*1024**2
MAX_PACK=128*1024**2
ASSETS={".png",".jpg",".jpeg",".webp",".wav",".ogg",".flac",".ttf",".otf",".blend",".kra",".xcf",".psd",".pdf",".svg"}
TEXT={".gd",".tscn",".tres",".godot",".cfg",".gdshader",".json",".md",".txt",".csv",".svg",".gitignore",".gitattributes",".uid",".import",".py",".toml",".yaml",".yml",".js",".ts",".html",".css",".sql",".xml",".ini",".sh",".rs",".go",".java",".cpp",".h",".c",".cs",".rst"}
PRESET='''[preset.0]
name="RootWasp Linux Pack"
platform="Linux"
runnable=true
dedicated_server=false
export_filter="all_resources"
include_filter=""
exclude_filter="tests/*,*.md"
export_path=""
script_export_mode=2
[preset.0.options]
binary_format/architecture="x86_64"
'''
MAIN_SCENE='''[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1"]

[node name="Main" type="Node2D"]
script = ExtResource("1")
'''
MAIN_SCRIPT='''extends Node2D
# Minimal original starter scene. Replace with the game's mechanics.
var player_position := Vector2(480, 270)

func _process(delta: float) -> void:
    var direction := Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
    player_position = (player_position + direction * 200.0 * delta).clamp(Vector2(24, 24), get_viewport_rect().size - Vector2(24, 24))
    queue_redraw()

func _draw() -> void:
    draw_circle(player_position, 18.0, Color("#77b7a0"))
    draw_string(ThemeDB.fallback_font, Vector2(22, 32), "RootWasp / Arrow keys to move", HORIZONTAL_ALIGNMENT_LEFT, -1, 18, Color("#d9e3dd"))
'''
def engine(root):
    for candidate in (root/".rootwasp/godot/godot",shutil.which("godot4"),shutil.which("godot")):
        if not candidate: continue
        p=pathlib.Path(candidate).resolve()
        if not p.is_file() or not os.access(p,os.X_OK): continue
        try:
            v=subprocess.check_output([str(p),"--version"],text=True,timeout=4,stderr=subprocess.DEVNULL).strip()
            if re.match(r"^4\.",v): return p,v
        except (OSError,subprocess.SubprocessError): continue
    return None,None

def status(root):
    p,v=engine(root)
    return {"installed":bool(p),"version":v,"path":str(p) if p else None,"sandbox":runner.status()["installed"]}

def managed(api,pid):
    root=api.project_repo(pid)
    expected=api.DATA/"repos"/str(pid)
    if root!=expected.resolve() or expected.is_symlink() or expected.parent.is_symlink(): raise ValueError("Create or import a managed project to edit files")
    return root

def require_idle(api,pid):
    if api.rows("select id from tasks where project_id=? and status in ('queued','running','waiting_approval','paused','interrupted')",(pid,)):
        raise ValueError("Finish or stop active tasks before changing the project manually")

def git(root,*args):
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",GIT_TERMINAL_PROMPT="0",GIT_CONFIG_COUNT="0")
    try:
        p=subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=RootWasp","-c","user.email=rootwasp@localhost","-C",str(root),*args],env=env,check=True,capture_output=True,text=True,timeout=30)
        return p.stdout
    except (OSError,subprocess.SubprocessError) as e:
        raise ValueError("Git: "+str(getattr(e,"stderr",None) or e)[:1000]) from e

def init_project(api,pid,extra=None):
    require_idle(api,pid)
    p=api.one("select * from projects where id=?",(pid,))
    if p["repo"]: raise ValueError("A repository is already attached; use it or create a separate project")
    dest=api.DATA/"repos"/str(pid)
    if dest.exists(): raise ValueError("Managed directory already exists")
    dest.mkdir()
    try:
        # JSON quoting handles newline/quote characters in the user-visible name.
        (dest/"project.godot").write_text('config_version=5\n\n[application]\nconfig/name='+json.dumps(p["name"],ensure_ascii=False)+'\nrun/main_scene="res://main.tscn"\nconfig/features=PackedStringArray("4.3", "GL Compatibility")\n\n[display]\nwindow/size/viewport_width=960\nwindow/size/viewport_height=540\n\n[rendering]\nrenderer/rendering_method="gl_compatibility"\nrenderer/rendering_method.mobile="gl_compatibility"\n\n[threading]\nworker_pool/max_threads=4\n',encoding="utf-8")
        (dest/"main.tscn").write_text(MAIN_SCENE);(dest/"main.gd").write_text(MAIN_SCRIPT)
        (dest/"export_presets.cfg").write_text(PRESET)
        (dest/".gitignore").write_text(".godot/\n.env*\n*.pck\n*.tmp\n")
        (dest/"README.md").write_text("# Game project\nOpen project.godot in Godot 4. The starter scene moves a circle with arrow keys.\n")
        (dest/"assets").mkdir(); (dest/"tests").mkdir()
        if extra:extra(dest)
        git(dest,"init"); git(dest,"add","-A");git(dest,"commit","-m","Initialize Godot project")
        api.execute("update projects set repo=? where id=?",(str(dest),pid))
        return {"path":str(dest)}
    except Exception:
        shutil.rmtree(dest);raise

def adopt(api,pid):
    require_idle(api,pid)
    src=game_root(api.project_repo(pid))
    dest=api.DATA/"repos"/str(pid)
    if src==dest.resolve() or dest.exists():raise ValueError("A managed checkout already exists")
    dest.mkdir()
    try:
        runner.snapshot(src,dest,max_bytes=MAX_GAME_BYTES,max_files=2500)
        if not (dest/".gitignore").exists():(dest/".gitignore").write_text(".godot/\n.env*\n*.pck\n")
        git(dest,"init");git(dest,"add","-A");git(dest,"commit","-m","Import local Godot project")
        api.execute("update projects set repo=? where id=?",(str(dest),pid))
        return {"path":str(dest)}
    except Exception:
        shutil.rmtree(dest);raise

def create_team(api,pid,model):
    require_idle(api,pid)
    if api.rows("select id from agents where project_id=?",(pid,)):raise ValueError("Project already has agents; configure them manually")
    if model not in {m["name"] for m in api.models()["models"]}:raise ValueError("Select an installed local model")
    game_root(api.project_repo(pid))
    roles=[
        ("Producer","Game director / producer","Plan small playable increments; clarify criteria and keep the game runnable.",["read","list"]),
        ("Developer","Godot 4 / GDScript developer","Inspect project and implement real .gd, .tscn and resource files. Use godot_check after changes. Keep code modular; no invented execution results.",["read","list","write","godot"]),
        ("QA","Independent game tester","Read actual implementation; use godot_test with independent assertions. Report runtime and gameplay limitations; never modify production files.",["read","list","godot"]),
    ]
    with api.db() as c:
        ids=[c.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(pid,name,role,model,prompt,json.dumps(tools))).lastrowid for name,role,prompt,tools in roles]
        c.execute("insert into project_team(project_id,leader_id,reviewer_id,max_rounds,max_calls,max_minutes,approval,require_tests,require_godot) values(?,?,?,?,?,?,?,?,?)",(pid,ids[0],ids[2],3,48,40,1,0,1))
    return {"agents":ids}

def game_root(root):
    if not (root/"project.godot").is_file() or (root/"project.godot").is_symlink(): raise ValueError("Godot project.godot must be in the repository root")
    return root

def path(api,root,name):
    if not isinstance(name,str) or len(name)>240: raise ValueError("Invalid file path")
    p=api.path_for(root,name)
    if p==root or any(runner.excluded(x) for x in p.relative_to(root).parts): raise ValueError("Protected file path")
    return p

def files(root):
    result=[]
    for base,dirs,fs in os.walk(root,followlinks=False):
        dirs[:]=sorted(d for d in dirs if not runner.excluded(d) and not pathlib.Path(base,d).is_symlink())
        for name in sorted(fs):
            f=pathlib.Path(base,name)
            if runner.excluded(name) or f.is_symlink() or not f.is_file(): continue
            result.append({"path":str(f.relative_to(root)),"size":f.stat().st_size,"text":f.suffix.lower() in TEXT or f.name in TEXT})
            if len(result)>=2000:return result
    return result

def read_file(api,pid,name):
    root=api.project_repo(pid);p=path(api,root,name)
    if p.suffix.lower() not in TEXT and p.name not in TEXT: raise ValueError("Only text project files can be edited")
    with p.open("rb") as f: data=f.read(128*1024+1)
    if len(data)>128*1024: raise ValueError("File too large for the editor")
    return {"path":name,"content":data.decode("utf-8"),"sha":hashlib.sha256(data).hexdigest()}

def save_file(api,pid,data,upload=False):
    require_idle(api,pid);root=managed(api,pid);p=path(api,root,data["path"])
    if upload:
        if p.suffix.lower() not in ASSETS: raise ValueError("Unsupported asset format")
        raw=base64.b64decode(data["content"],validate=True)
        if not raw or len(raw)>MAX_ASSET: raise ValueError("Asset must be between 1 byte and 8 MiB")
        if p.exists(): raise ValueError("Asset already exists; choose a different name")
    else:
        if p.suffix.lower() not in TEXT and p.name not in TEXT: raise ValueError("Unsupported text format")
        raw=data["content"].encode("utf-8")
        if len(raw)>128*1024: raise ValueError("Text file exceeds 128 KiB")
        if p.exists():
            if p.stat().st_size>128*1024 or hashlib.sha256(p.read_bytes()).hexdigest()!=data.get("sha"):
                raise ValueError("File changed; reopen before saving")
        elif data.get("sha"): raise ValueError("File no longer exists")
    p.parent.mkdir(parents=True,exist_ok=True)
    # Atomic replacement; no partially written file if interrupted.
    fd,tmp=tempfile.mkstemp(prefix=".rootwasp-write-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(raw)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    return {"path":str(p.relative_to(root)),"sha":hashlib.sha256(raw).hexdigest()}

def info(api,pid,include_engine=True):
    engine_info=status(api.ROOT) if include_engine else None
    p=api.one("select repo from projects where id=?",(pid,))
    if not p["repo"]:return {"connected":False,"godot":False,"managed":False,"files":[],"changes":"","commits":"","engine":engine_info}
    root=api.project_repo(pid)
    try: changes=git(root,"status","--short");commits=git(root,"log","-8","--oneline")
    except ValueError: changes="";commits=""
    return {"connected":True,"godot":(root/"project.godot").is_file(),"managed":root==(api.DATA/"repos"/str(pid)).resolve(),
            "path":str(root),"files":files(root),"changes":changes[:12000],"commits":commits[:4000],"engine":engine_info}

def checkpoint(api,pid,message):
    require_idle(api,pid);root=managed(api,pid)
    message=str(message).strip()[:160]
    if not message: raise ValueError("Provide checkpoint title")
    if not git(root,"status","--short").strip():raise ValueError("No changes to save")
    git(root,"add","-A");git(root,"commit","-m",message)
    return {"commit":git(root,"rev-parse","HEAD").strip()}

def restore_checkpoint(api,pid,revision):
    require_idle(api,pid);root=managed(api,pid)
    if not isinstance(revision,str) or not re.fullmatch(r"[a-fA-F0-9]{7,40}",revision):raise ValueError("Invalid checkpoint")
    commit=git(root,"rev-parse","--verify",revision+"^{commit}").strip()
    git(root,"merge-base","--is-ancestor",commit,"HEAD")
    # Keep every current tracked/untracked non-ignored change in an ordinary local commit.
    if git(root,"status","--short").strip():checkpoint(api,pid,"Before restoring "+commit[:8])
    git(root,"restore","--source="+commit,"--staged","--worktree","--",".")
    if git(root,"status","--short").strip():git(root,"commit","-m","Restore checkpoint "+commit[:8])
    return {"commit":git(root,"rev-parse","HEAD").strip()}

# Executed INSIDE the sandbox. Never accept arbitrary command-line options from agents.
ENTRY=r'''
import pathlib, shutil, subprocess, sys
mode=sys.argv[1]
shutil.copytree("/input","/workspace",dirs_exist_ok=True)
root=pathlib.Path("/workspace")
engine=["/engine/godot","--headless","--path",str(root),"--log-file","/tmp/godot.log"]
def step(argv):
    print("RootWasp engine:", " ".join(argv),flush=True)
    result=subprocess.run(engine+argv)
    if result.returncode: sys.exit(result.returncode)
step(["--editor","--import"])
step(["--quit-after","120","--fixed-fps","60"])
if mode=="godot_test":
    shutil.copyfile("/runner/qa.gd",root/".rootwasp_qa.gd")
    step(["--script","res://.rootwasp_qa.gd"])
if mode=="godot_build":
    shutil.copyfile("/runner/export_presets.cfg",root/"export_presets.cfg")
    step(["--export-pack","RootWasp Linux Pack","/workspace/rootwasp_game.pck"])
    pack=root/"rootwasp_game.pck"
    with pack.open("rb") as f:
        if f.read(4)!=b"GDPC":sys.exit("Invalid pack header")
    # Start the exported pack from outside the source directory.
    play=subprocess.run(["/engine/godot","--headless","--main-pack","/workspace/rootwasp_game.pck","--quit-after","120","--fixed-fps","60","--log-file","/tmp/godot-pack.log"],cwd="/tmp")
    if play.returncode:sys.exit(play.returncode)
    if pack.stat().st_size>128*1024**2:sys.exit("Pack too large")
    shutil.copyfile(pack,"/output.pck")
print("ROOTWASP_ENGINE_COMPLETED",flush=True)
'''

LIMITS=runner.LIMITS.replace("RLIMIT_CPU, 30","RLIMIT_CPU, 120").replace("RLIMIT_AS, 1024**3","RLIMIT_AS, 4*1024**3").replace("RLIMIT_FSIZE, 1024**2","RLIMIT_FSIZE, 128*1024**2").replace("RLIMIT_NOFILE, 64","RLIMIT_NOFILE, 256")

def command(bwrap,engine_path,source,scripts,output,mode):
    # Reuse the Python runner's strict namespace configuration, but use a writable tmpfs
    # for Godot imports. The only writable host bind is one pre-created build file.
    cmd=runner.command(bwrap,source,scripts,[])
    index=cmd.index("--ro-bind",cmd.index("--tmpfs"))
    cmd[index:index+3]=["--ro-bind",str(source),"/input","--size",str(384*1024**2),"--tmpfs","/workspace"]
    ix=cmd.index("--chdir")
    cmd[ix:ix]=["--ro-bind",str(engine_path),"/engine/godot"]
    if output:cmd[ix:ix]=["--bind",str(output),"/output.pck"]
    cmd=cmd[:-1] if cmd[-1]=="-B" else cmd
    return cmd+["-I","-B","/runner/entry.py",mode]

def execute(app_root,root,mode,args,timeout=120,cancel=None,pack_path=None):
    start=time.monotonic();result={"tool":mode,"status":"error","exit_code":None,"test_count":0,"output":""}
    try:
        bwrap=shutil.which("bwrap")
        if not bwrap:raise ValueError("Bubblewrap unavailable; no host fallback")
        binary,version=engine(app_root)
        if not binary:raise ValueError("Godot 4 is unavailable. Install it first.")
        game_root(root)
        if mode not in (*TOOLS,"godot_build"):raise ValueError("Invalid Godot operation")
        timeout=min(120,float(timeout))
        if timeout<=0:raise ValueError("Time budget exhausted")
        with tempfile.TemporaryDirectory(prefix="rootwasp-godot-") as tmp:
            src=pathlib.Path(tmp,"src");src.mkdir();scripts=pathlib.Path(tmp,"scripts");scripts.mkdir()
            # Source snapshot uses the same protected-name/link filters as Python.
            runner.snapshot(root,src,max_bytes=MAX_GAME_BYTES,max_files=2500)
            (scripts/"entry.py").write_text(ENTRY);(scripts/"export_presets.cfg").write_text(PRESET)
            if mode=="godot_test":(scripts/"qa.gd").write_text(runner.source(args.get("tests")))
            out=None
            if mode=="godot_build":
                if pack_path is None:raise ValueError("Build destination required")
                out=pathlib.Path(tmp,"output.pck");out.touch()
            threads=runner.uid_threads();inherited=runner.resource.getrlimit(runner.resource.RLIMIT_NPROC)[0]
            maxproc=threads+256 if inherited==runner.resource.RLIM_INFINITY else min(threads+256,inherited)
            if maxproc<threads+16:raise ValueError("Not enough process quota for Godot")
            remaining=timeout-(time.monotonic()-start)
            if remaining<=0:raise ValueError("Time budget exhausted during snapshot")
            with tempfile.TemporaryFile() as logs:
                proc=subprocess.Popen([sys.executable,"-I","-S","-c",LIMITS,str(maxproc),*command(bwrap,binary,src,scripts,out,mode)],stdin=subprocess.DEVNULL,stdout=logs,stderr=subprocess.STDOUT,start_new_session=True,env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
                deadline=time.monotonic()+remaining
                try:
                    while True:
                        try:result["exit_code"]=proc.wait(timeout=min(.25,max(0,deadline-time.monotonic())));break
                        except subprocess.TimeoutExpired:
                            if cancel and cancel():result["status"]="cancelled";break
                            if time.monotonic()>=deadline:result["status"]="timeout";break
                finally:
                    if proc.poll() is None:
                        try:os.killpg(proc.pid,signal.SIGKILL)
                        except ProcessLookupError:pass
                        proc.wait()
                logs.seek(0);first=logs.read(6000);logs.seek(0,2);length=logs.tell()
                logs.seek(max(0,length-10000));tail=logs.read()
                result["output"]=(first if length<=6000 else first+b"\n[... tail ...]\n"+tail).decode("utf-8","replace")
                # Scan all bounded log output (not only the displayed excerpt).
                logs.seek(0);bad=False;completed=False;count=0
                for line in logs:
                    line=re.sub(rb"\x1b\[[0-9;]*m",b"",line)
                    if re.search(rb"(^|\s)(SCRIPT ERROR|ERROR|Parse Error):",line):bad=True
                    if line.strip()==b"ROOTWASP_ENGINE_COMPLETED":completed=True
                    m=re.fullmatch(rb"ROOTWASP_TESTS_PASSED:\s*(\d+)\s*",line.strip())
                    if m:count=int(m.group(1))
                if result["status"] not in ("timeout","cancelled"):
                    passed=result["exit_code"]==0 and completed and not bad and (mode!="godot_test" or count>0)
                    result["test_count"]=count if mode=="godot_test" else (1 if passed else 0)
                    result["status"]="passed" if passed else "failed"
                    if result["output"].startswith("bwrap:"):result["status"]="error";result["output"]+="\nSandbox unavailable; no host fallback."
                    if passed and out:
                        with out.open("rb") as f:
                            if f.read(4)!=b"GDPC":raise ValueError("Build pack is invalid")
                        if out.stat().st_size>MAX_PACK:raise ValueError("Build pack exceeds limit")
                        shutil.copyfile(out,pack_path)
                        result["engine_version"]=version
    except (OSError,ValueError,TypeError,UnicodeError) as e:
        result["status"]="error";result["output"]+=str(e)
    result["duration"]=round(time.monotonic()-start,3)
    return result

def source_zip(root,destination):
    with tempfile.TemporaryDirectory() as temp:
        dest=pathlib.Path(temp,"snapshot");dest.mkdir()
        runner.snapshot(root,dest,max_bytes=MAX_GAME_BYTES,max_files=2500)
        with zipfile.ZipFile(destination,"w",zipfile.ZIP_DEFLATED) as z:
            for f in dest.rglob("*"):
                if f.is_file():z.write(f,str(f.relative_to(dest)))
