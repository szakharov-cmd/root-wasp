"""User-controlled private ComfyUI runtime. No shell, sudo, arbitrary URLs or nodes."""
import atexit
import hashlib
import json
import os
import pathlib
import platform
import shutil
import signal
import socket
import subprocess
import tarfile
import threading
import time
import urllib.request

PORT=8189
COMFY_VERSION="v0.50.0"
UV_VERSION="0.14.0"
UV_ASSET="uv-x86_64-unknown-linux-gnu.tar.gz"
MODEL="sd_xl_base_1.0.safetensors"
MODEL_URL="https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/555650df76ae326d925288bf936fc9b2438e3d6c/"+MODEL
MODEL_SHA="31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b"
LOCK=threading.RLock()
JOBS={}
PROCS={}
CANCELS={}
ACTIVE_INSTALLS={}
OWNERS={}
GIB=1024**3

def paths(api):
    state=api.ROOT/".rootwasp"
    root=state/"comfyui";models=api.DATA/"comfyui-models"
    for p in (state,root,models,models/MODEL,root/"ready.json"):
        if p.is_symlink():raise ValueError("Unsafe managed ComfyUI path")
    return root,models

def key(api):return str(api.ROOT.resolve())
def job(api):
    with LOCK:return dict(JOBS.get(key(api),{}))
def busy(api):return job(api).get("status")=="running"
def owner(api):return OWNERS.get(key(api))

def update(api,status,message,**extra):
    with LOCK:JOBS[key(api)]={"status":status,"message":str(message)[-1000:],**extra}

def installed(root):
    try:
        return (root/"app/main.py").is_file() and (root/"venv/bin/python").is_file() and json.loads((root/"ready.json").read_text())["version"]==COMFY_VERSION
    except (OSError,ValueError,KeyError):return False

def process(api):
    with LOCK:
        p=PROCS.get(key(api))
        if p and p.poll() is not None:PROCS.pop(key(api),None);p=None
        return p

def supported(api):
    hw=api.hardware();gpus=hw.get("gpus",[])
    return platform.system()=="Linux" and platform.machine()=="x86_64" and bool(gpus),max((g["total"] for g in gpus),default=0)

def status(api):
    root,models=paths(api)
    ok,vram=supported(api)
    p=process(api)
    return {"installed":installed(root),"running":bool(p),"port":PORT,"version":COMFY_VERSION,"supported":ok,
            "vram":vram,"compatibility":"likely" if ok and vram>=12*GIB else "limited" if ok else "unsupported",
            "model_installed":(models/MODEL).is_file() and (models/MODEL).stat().st_size>6*GIB,
            "model_name":MODEL,"job":job(api),"runtime_path":str(root),"models_path":str(models),
            "disk_free":shutil.disk_usage(api.DATA).free,"log":tail(root/"install.log"),"server_log":tail(root/"server.log")}

def tail(path):
    try:
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-2500));return f.read().decode("utf-8","replace")
    except OSError:return ""

def env(root):
    # Prevent uv/pip and Python settings from redirecting writes into the system.
    omit=("UV_","PIP_","PYTHON","GIT_","VIRTUAL_ENV","CONDA")
    e={k:v for k,v in os.environ.items() if not k.startswith(omit)}
    home=root/"home";home.mkdir(parents=True,exist_ok=True)
    e.update(HOME=str(home),XDG_CACHE_HOME=str(root/"cache"),XDG_CONFIG_HOME=str(home/".config"),
             XDG_DATA_HOME=str(home/".local/share"),UV_CACHE_DIR=str(root/"cache/uv"),
             UV_PYTHON_INSTALL_DIR=str(root/"python"),UV_NO_CONFIG="1",UV_LINK_MODE="copy",
             GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",GIT_TERMINAL_PROMPT="0",PYTHONNOUSERSITE="1",
             HF_HUB_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",DO_NOT_TRACK="1")
    return e

def check(api):
    if CANCELS.get(key(api),threading.Event()).is_set():raise ValueError("Operation cancelled")

def terminate(p):
    if p and p.poll() is None:
        try:os.killpg(p.pid,signal.SIGTERM)
        except ProcessLookupError:return
        try:p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            p.wait(timeout=5)

def run(api,args,root,stage,timeout=3600):
    check(api);update(api,"running",stage)
    with (root/"install.log").open("ab") as log:
        log.write(("\n--- "+stage+" ---\n").encode());log.flush()
        p=subprocess.Popen([str(x) for x in args],cwd=root,env=env(root),stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        with LOCK:ACTIVE_INSTALLS[key(api)]=p
        try:
            until=time.monotonic()+timeout
            while p.poll() is None:
                check(api)
                if time.monotonic()>until:raise ValueError(stage+" timed out")
                time.sleep(.4)
            if p.returncode:raise ValueError(stage+" failed: "+tail(root/"install.log")[-900:])
        finally:
            terminate(p)
            with LOCK:ACTIVE_INSTALLS.pop(key(api),None)

def download(api,url,dest,limit,stage,sha=None):
    if not url.startswith("https://"):raise ValueError("HTTPS required")
    digest=hashlib.sha256();n=0
    with urllib.request.urlopen(url,timeout=30) as r,dest.open("xb") as f:
        if not r.geturl().startswith("https://"):raise ValueError("Insecure download redirect")
        total=int(r.headers.get("Content-Length",0) or 0)
        if total>limit:raise ValueError("Download too large")
        last=0
        while True:
            check(api);chunk=r.read(1024**2)
            if not chunk:break
            n+=len(chunk)
            if n>limit:raise ValueError("Download too large")
            digest.update(chunk);f.write(chunk)
            if n-last>=32*1024**2:
                update(api,"running",stage,bytes=n,total=total or limit);last=n
        if total and n!=total:raise ValueError("Incomplete download")
    if sha and digest.hexdigest()!=sha:raise ValueError("Download checksum mismatch")
    return digest.hexdigest()

def install_runtime(api):
    root,models=paths(api)
    if installed(root):return
    if shutil.disk_usage(api.ROOT).free<22*GIB:raise ValueError("At least 22 GiB free disk space required for the runtime")
    if root.exists():shutil.rmtree(root)
    root.mkdir(parents=True,mode=0o700);models.mkdir(parents=True,exist_ok=True)
    # Pinned official uv release; check published digest and extract only the executable.
    base=f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/{UV_ASSET}"
    archive=root/"uv.tar.gz";digest_file=root/"uv.sha256"
    download(api,base+".sha256",digest_file,4096,"Downloading uv checksum")
    sha=digest_file.read_text().split()[0]
    if len(sha)!=64 or any(c not in "0123456789abcdef" for c in sha):raise ValueError("Invalid upstream uv checksum")
    download(api,base,archive,64*1024**2,"Downloading isolated package manager",sha)
    uv=root/"uv"
    with tarfile.open(archive,"r:gz") as t:
        member=t.getmember("uv-x86_64-unknown-linux-gnu/uv")
        if not member.isfile() or member.size>120*1024**2:raise ValueError("Invalid uv archive")
        with t.extractfile(member) as src,uv.open("xb") as out:shutil.copyfileobj(src,out)
    uv.chmod(0o700);archive.unlink();digest_file.unlink()
    run(api,["git","-c","core.hooksPath=/dev/null","clone","--depth","1","--branch",COMFY_VERSION,"https://github.com/Comfy-Org/ComfyUI.git",root/"app"],root,"Downloading ComfyUI",600)
    run(api,[uv,"python","install","3.12"],root,"Installing private Python 3.12",900)
    run(api,[uv,"venv","--python","3.12",root/"venv"],root,"Creating isolated environment",180)
    py=root/"venv/bin/python"
    run(api,[uv,"pip","install","--python",py,"--index","https://download.pytorch.org/whl/cu130","torch","torchvision","torchaudio"],root,"Installing NVIDIA PyTorch / CUDA 13.0")
    run(api,[uv,"pip","install","--python",py,"-r",root/"app/requirements.txt"],root,"Installing ComfyUI dependencies")
    run(api,[py,"-c","import torch; assert torch.cuda.is_available(), 'CUDA unavailable'; print(torch.cuda.get_device_name(0)); print(torch.ones(1,device='cuda'))"],root,"Checking GPU and CUDA",180)
    # A ready marker is written only after verification. Never install custom nodes.
    (root/"ready.json").write_text(json.dumps({"version":COMFY_VERSION}))
    shutil.rmtree(root/"cache/uv",ignore_errors=True)

def download_model(api):
    root,models=paths(api);models.mkdir(parents=True,exist_ok=True)
    final=models/MODEL
    if final.exists():
        # Keep user files; a same-name wrong file is not silently replaced.
        with final.open("rb") as f:
            digest=hashlib.sha256()
            for chunk in iter(lambda:f.read(1024**2),b""):check(api);digest.update(chunk)
        if digest.hexdigest()==MODEL_SHA:return
        raise ValueError("Existing SDXL file failed checksum; remove the managed model and retry")
    if shutil.disk_usage(models).free<8*GIB:raise ValueError("At least 8 GiB required for SDXL")
    partial=models/(MODEL+".partial")
    if partial.is_symlink():raise ValueError("Unsafe partial model path")
    partial.unlink(missing_ok=True)
    try:
        download(api,MODEL_URL,partial,8*GIB,"Downloading SDXL 1.0 (6.94 GB)",MODEL_SHA)
        os.replace(partial,final)
    finally:partial.unlink(missing_ok=True)

def start(api,cancel=lambda:False):
    import comfy_adapter
    with LOCK:
        root,models=paths(api)
        if not installed(root):raise ValueError("Install the private ComfyUI runtime first")
        if not process(api):
            with socket.socket() as s:
                try:s.bind(("127.0.0.1",PORT))
                except OSError:raise ValueError("Managed ComfyUI port 8189 is occupied; external processes are never stopped")
            models.mkdir(parents=True,exist_ok=True)
            config=root/"models.json";config.write_text(json.dumps({"rootwasp":{"base_path":str(models),"checkpoints":"."}}))
            py=root/"venv/bin/python";main=root/"app/main.py"
            help_text=subprocess.check_output([str(py),str(main),"--help"],cwd=root/"app",env=env(root),text=True,stderr=subprocess.STDOUT,timeout=30)
            if "--disable-all-custom-nodes" not in help_text:raise ValueError("ComfyUI cannot disable custom nodes")
            if "--offline" in help_text:offline=["--offline"]+ (["--disable-partner-nodes"] if "--disable-partner-nodes" in help_text else [])
            elif "--disable-api-nodes" in help_text:offline=["--disable-api-nodes"]
            else:raise ValueError("ComfyUI cannot disable remote API nodes")
            cmd=[py,main,"--listen","127.0.0.1","--port",str(PORT),"--disable-all-custom-nodes","--extra-model-paths-config",config,*offline]
            with (root/"server.log").open("wb") as log:
                p=subprocess.Popen([str(x) for x in cmd],cwd=root/"app",env=env(root),stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            PROCS[key(api)]=p
    until=time.monotonic()+90
    try:
        while time.monotonic()<until:
            if cancel():raise ValueError("ComfyUI startup cancelled")
            if not process(api):raise ValueError("ComfyUI exited: "+tail(root/"server.log")[-900:])
            try:comfy_adapter.choices(PORT);return
            except (OSError,ValueError,TypeError,KeyError,IndexError):time.sleep(.7)
        raise ValueError("ComfyUI startup timed out: "+tail(root/"server.log")[-900:])
    except Exception:
        stop(api);raise

def stop(api):
    with LOCK:
        p=PROCS.pop(key(api),None)
        if p:terminate(p)

def shutdown():
    with LOCK:
        for p in list(PROCS.values())+list(ACTIVE_INSTALLS.values()):
            try:terminate(p)
            except (OSError,subprocess.SubprocessError):pass
atexit.register(shutdown)

def select_project(api,pid):
    import components,project_env
    project_env.require(api,pid,"comfyui")
    if api.one("select deleted from projects where id=?",(pid,))["deleted"]!=0:raise ValueError("Project was deleted")
    cfg=components.config(api,pid)
    cfg["comfyui"]={"mode":"managed","port":PORT,"checkpoint":MODEL,"exclusive":True}
    api.execute("update projects set components=? where id=?",(json.dumps(cfg),pid))

def action(api,pid,data):
    import game
    op=data.get("action")
    if op=="cancel":
        with LOCK:
            if busy(api):CANCELS[key(api)].set()
        return {"status":"cancelling"}
    if op not in ("install","download","start","stop","remove","remove_model","use"):raise ValueError("Unknown ComfyUI operation")
    if busy(api):raise ValueError("Wait for the managed ComfyUI operation or cancel it")
    if api.rows("select id from tasks where status in ('queued','running')"):raise ValueError("Wait for queued or running tasks before managing ComfyUI")
    root,models=paths(api)
    if op=="use":
        game.require_idle(api,pid)
        if not installed(root):raise ValueError("Install ComfyUI first")
        select_project(api,pid);return {"status":"ready"}
    if op=="stop":stop(api);return {"status":"stopped"}
    if op in ("remove","remove_model"):
        if op=="remove" and api.rows("select a.id from agents a join projects p on p.id=a.project_id where p.deleted<>2 and a.image_model<>''"):
            raise ValueError("Unassign graphic models from agents before removing the shared runtime")
        if op=="remove_model" and api.rows("select a.id from agents a join projects p on p.id=a.project_id where p.deleted<>2 and a.image_model='image:sdxl-base'"):
            raise ValueError("SDXL is assigned to an agent; unassign it before deleting")
        if data.get("confirm") is not True:raise ValueError("Confirm managed component removal")
        stop(api)
        if op=="remove" and root.exists():shutil.rmtree(root)
        elif op=="remove_model":(models/MODEL).unlink(missing_ok=True)
        update(api,"ready","Managed runtime removed; model files retained" if op=="remove" else "Managed SDXL model removed")
        return {"status":"ready"}
    if not supported(api)[0]:raise ValueError("Managed installation currently requires Linux x86_64 and an NVIDIA GPU")
    if op in ("download","start") and not installed(root):raise ValueError("Install the managed runtime first")
    if op in ("install","download"):game.require_idle(api,pid)
    with LOCK:
        CANCELS[key(api)]=threading.Event();OWNERS[key(api)]=pid;update(api,"running","Preparing "+op)
    def worker():
        try:
            if op=="install":
                if data.get("with_model",True) and not installed(root) and not (models/MODEL).exists() and shutil.disk_usage(api.DATA).free<30*GIB:raise ValueError("At least 30 GiB free disk space recommended for runtime and SDXL")
                install_runtime(api)
                if data.get("with_model",True):download_model(api)
                check(api);select_project(api,pid)
            elif op=="download":
                stop(api);download_model(api);check(api);select_project(api,pid)
            if op=="start" or (op=="install" and data.get("with_model",True)) or op=="download":
                update(api,"running","Starting local ComfyUI");start(api,lambda:CANCELS[key(api)].is_set())
            check(api);update(api,"ready","Managed ComfyUI "+op+" completed")
        except Exception as e:
            if op in ("start","install","download"):stop(api)
            update(api,"cancelled" if CANCELS[key(api)].is_set() else "error",str(e))
    threading.Thread(target=worker,daemon=True).start()
    return {"status":"running"}
