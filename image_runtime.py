"""Private direct Diffusers runtime; no image server, shell, or custom code."""
import atexit
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
import urllib.request

VERSION="diffusers-0.35.1-torch-2.8-cu128-v1"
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
CUDA_INDEX="https://download.pytorch.org/whl/cu128"
CUDA_PACKAGES=("torch==2.8.0+cu128","torchvision==0.23.0+cu128")
IMAGE_SUPPORT=("safetensors==0.6.2","Pillow==11.3.0","numpy==1.26.4")
BASE_PACKAGES=("diffusers==0.35.1","transformers==4.55.4","accelerate==1.10.1","huggingface-hub==0.34.4",*IMAGE_SUPPORT)
MODERN_PACKAGES=("diffusers==0.39.0","transformers==4.57.6","huggingface-hub==0.36.0","accelerate==1.12.0",*IMAGE_SUPPORT)
# Check native TorchVision ops before attempting the lazy CLIP import. A
# missing operator is usually hidden by the outer Transformers exception.
CUDA_PAIR_PROBE="""import torch, torchvision
print("torch",torch.__version__,"torchvision",torchvision.__version__,"CUDA",torch.version.cuda,flush=True)
assert torch.__version__=="2.8.0+cu128", "Expected PyTorch 2.8.0+cu128"
assert torchvision.__version__=="0.23.0+cu128", "Expected TorchVision 0.23.0+cu128"
assert torch.version.cuda=="12.8", "Expected CUDA 12.8 wheel"
assert torchvision.extension._has_ops(), "TorchVision native operators failed to load"
torchvision.ops.nms(torch.tensor([[0.,0.,1.,1.]]), torch.tensor([1.]),0.5)
"""
IMAGE_IMPORT_PROBE="""from transformers import CLIPImageProcessor
from diffusers import StableDiffusionXLPipeline
"""
MODERN_IMPORT_PROBE=IMAGE_IMPORT_PROBE+"""from diffusers import ZImagePipeline,Krea2Pipeline,Flux2KleinPipeline
"""
GPU_PROBE="""import torch
assert torch.cuda.is_available(), "CUDA unavailable; check the NVIDIA driver and GPU"
print(torch.cuda.get_device_name(0),flush=True)
print(torch.ones(1,device="cuda"),flush=True)
"""

def paths(api):
    state=api.ROOT/".rootwasp"
    root=state/"image-runtime";models=api.DATA/"image-models"
    for p in (state,root,models,models/MODEL,root/"ready.json"):
        if p.is_symlink():raise ValueError("Unsafe managed image runtime path")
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
        return (root/"venv/bin/python").is_file() and json.loads((root/"ready.json").read_text())["version"]==VERSION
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
    return {"installed":installed(root),"running":bool(p),"version":VERSION,"supported":ok,
            "vram":vram,"compatibility":"likely" if ok and vram>=12*GIB else "limited" if ok else "unsupported",
            "model_installed":(models/MODEL).is_file() and (models/MODEL).stat().st_size>6*GIB,
            "model_name":MODEL,"job":job(api),"runtime_path":str(root),"models_path":str(models),
            "disk_free":shutil.disk_usage(api.DATA).free,"log":tail(root/"install.log",8192),"generation_log":tail(root/"generation.log")}

def tail(path,limit=2500):
    try:
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-limit));return f.read().decode("utf-8","replace")
    except OSError:return ""

def failure_summary(path,offset):
    """Keep the original exception, rather than only Diffusers' lazy wrapper."""
    try:
        with path.open("rb") as f:
            f.seek(max(offset,path.stat().st_size-65536))
            output=f.read(65536).decode("utf-8","replace")
    except OSError:return "See image-runtime/install.log"
    errors=[line.strip() for line in output.splitlines() if re.match(
        r"^(?:[\w.]+(?:Error|Exception)|Error|error):",line.strip())]
    if errors:
        # The first traceback exception is commonly the root cause. The last
        # exception is often a generic wrapper around it.
        first=errors[0][:430];last=errors[-1][:330]
        return first if first==last else first+" | "+last
    return output.strip()[-770:] or "See image-runtime/install.log"

def env(root):
    # Prevent uv/pip and Python settings from redirecting writes into the system.
    omit=("UV_","PIP_","PYTHON","GIT_","VIRTUAL_ENV","CONDA","HF_","HUGGING_FACE_","TRANSFORMERS_")
    e={k:v for k,v in os.environ.items() if not k.startswith(omit)}
    home=root/"home";home.mkdir(parents=True,exist_ok=True)
    e.update(HOME=str(home),XDG_CACHE_HOME=str(root/"cache"),XDG_CONFIG_HOME=str(home/".config"),
             XDG_DATA_HOME=str(home/".local/share"),UV_CACHE_DIR=str(root/"cache/uv"),
             UV_PYTHON_INSTALL_DIR=str(root/"python"),UV_NO_CONFIG="1",UV_LINK_MODE="copy",
             GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",GIT_TERMINAL_PROMPT="0",PYTHONNOUSERSITE="1",
             HF_HOME=str(root/"cache/huggingface"),HF_HUB_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",DO_NOT_TRACK="1")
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

def run(api,args,root,stage,timeout=3600,online=False):
    check(api);update(api,"running",stage)
    with (root/"install.log").open("ab") as log:
        log.write(("\n--- "+stage+" ---\n").encode());log.flush();offset=log.tell()
        p=subprocess.Popen([str(x) for x in args],cwd=root,env={**env(root),**({"HF_HUB_OFFLINE":"0"} if online else {})},stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        with LOCK:ACTIVE_INSTALLS[key(api)]=p
        try:
            until=time.monotonic()+timeout
            while p.poll() is None:
                check(api)
                if time.monotonic()>until:raise ValueError(stage+" timed out")
                time.sleep(.4)
            if p.returncode:raise ValueError(stage+" failed: "+failure_summary(root/"install.log",offset))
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

def install_cuda_pair(api,root,repair=False):
    py=root/"venv/bin/python"
    args=[root/"uv","pip","install","--python",py,"--index-url",CUDA_INDEX]
    if repair:args+=["--reinstall-package","torch","--reinstall-package","torchvision"]
    run(api,args+list(CUDA_PACKAGES),root,"Repairing matched CUDA PyTorch / TorchVision" if repair else "Installing NVIDIA PyTorch / CUDA 12.8")

def check_cuda_pair(api,root):
    run(api,[root/"venv/bin/python","-c",CUDA_PAIR_PROBE],root,"Checking PyTorch / TorchVision native operators",120)

def ensure_cuda_pair(api,root):
    try:check_cuda_pair(api,root)
    except ValueError:
        check(api)  # cancellation must never trigger a package reinstall
        install_cuda_pair(api,root,repair=True)
        check_cuda_pair(api,root)

def install_image_libraries(api,root,packages,stage,repair=False):
    # uv normally keeps installed compatible dependencies. Explicit local CUDA
    # wheel constraints also prevent a resolver from replacing Torch with a
    # different PyPI CPU/CUDA wheel while updating Diffusers/Transformers.
    constraint=root/"cuda-constraints.txt"
    if constraint.is_symlink():raise ValueError("Unsafe CUDA constraints path")
    constraint.write_text("\n".join(CUDA_PACKAGES)+"\n",encoding="utf-8")
    args=[root/"uv","pip","install","--python",root/"venv/bin/python","--constraint",constraint]
    if repair:
        for name in ("diffusers","transformers","Pillow","numpy","safetensors","tokenizers"):
            args+=["--reinstall-package",name]
    run(api,args+list(packages),root,stage)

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
    run(api,[uv,"python","install","3.12"],root,"Installing private Python 3.12",900)
    run(api,[uv,"venv","--python","3.12",root/"venv"],root,"Creating isolated environment",180)
    py=root/"venv/bin/python"
    install_cuda_pair(api,root)
    install_image_libraries(api,root,BASE_PACKAGES,"Installing image inference libraries")
    check_cuda_pair(api,root)
    run(api,[py,"-c",IMAGE_IMPORT_PROBE],root,"Checking base image processor support",120)
    # Only small trusted pipeline configs/tokenizers, not another copy of model weights.
    run(api,[py,api.ROOT/"image_worker.py","prepare",root/"configs"],root,"Downloading pipeline configuration files",600,online=True)
    run(api,[py,"-c",GPU_PROBE],root,"Checking GPU and CUDA",180)
    (root/"ready.json").write_text(json.dumps({"version":VERSION}))
    shutil.rmtree(root/"cache/uv",ignore_errors=True)

MODERN_VERSION="diffusers-0.39.0-transformers-4.57.6"
def modern_installed(root):
    try:return installed(root) and json.loads((root/"modern.json").read_text())["version"]==MODERN_VERSION
    except (OSError,ValueError,KeyError):return False

def ensure_modern(api):
    root,_=paths(api)
    if not installed(root):raise ValueError("Install the base image runtime first")
    py=root/"venv/bin/python";marker=root/"modern.json"
    if marker.is_symlink():raise ValueError("Unsafe modern runtime marker")
    was_ready=modern_installed(root)
    try:ensure_cuda_pair(api,root)
    except ValueError:
        check(api)
        marker.unlink(missing_ok=True)
        raise
    def imports():
        run(api,[py,"-c",MODERN_IMPORT_PROBE],root,"Checking modern pipeline support",120)
    if was_ready:
        try:imports()
        except ValueError:
            check(api)
            marker.unlink(missing_ok=True)
        else:
            run(api,[py,"-c",GPU_PROBE],root,"Checking GPU and CUDA",180)
            return
    # Update deliberately without --upgrade: only specific pins need to change.
    marker.unlink(missing_ok=True)
    install_image_libraries(api,root,MODERN_PACKAGES,"Updating direct image pipeline libraries")
    ensure_cuda_pair(api,root)
    try:imports()
    except ValueError:
        check(api)
        # Native ops are healthy; repair possibly damaged image dependencies
        # once, in the same private venv. Keep downloaded model weights intact.
        install_image_libraries(api,root,MODERN_PACKAGES,"Repairing image processor libraries",repair=True)
        ensure_cuda_pair(api,root)
        imports()
    run(api,[root/"uv","pip","check","--python",py],root,"Checking image library dependency consistency",120)
    run(api,[py,"-c",GPU_PROBE],root,"Checking GPU and CUDA",180)
    marker.write_text(json.dumps({"version":MODERN_VERSION}))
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

def stop(api):
    with LOCK:
        p=PROCS.pop(key(api),None)
    if p:terminate(p)

def generate(api,request,workdir,cancel,deadline):
    """Run a trusted worker once and release GPU memory on completion/cancellation."""
    root,_=paths(api)
    if not installed(root):raise ValueError("Install the graphical model runtime in the model catalog")
    if cancel():raise ValueError("Generation cancelled")
    spec=workdir/"request.json";spec.write_text(json.dumps(request),encoding="utf-8")
    logpath=workdir/"worker.log"
    with logpath.open("wb") as log:
        with LOCK:
            if process(api):raise ValueError("Image generation already running")
            p=subprocess.Popen([str(root/"venv/bin/python"),str(api.ROOT/"image_worker.py"),"generate",str(spec)],cwd=workdir,env=env(root),stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            PROCS[key(api)]=p
        try:
            while p.poll() is None:
                if cancel():raise ValueError("Generation cancelled")
                if time.monotonic()>=deadline:raise ValueError("Image generation timed out")
                time.sleep(.25)
            if p.returncode:raise ValueError("Image inference failed: "+tail(logpath)[-1600:])
            out=workdir/"result.png"
            if not out.is_file() or out.is_symlink() or out.stat().st_size>12*1024**2:raise ValueError("Image worker did not produce a valid PNG")
            return out.read_bytes()
        finally:
            terminate(p)
            with LOCK:PROCS.pop(key(api),None)
            try:(root/"generation.log").write_text(tail(logpath))
            except OSError:pass

def legacy_info(api):
    path=api.ROOT/".rootwasp/comfyui"
    present=path.is_dir() and not path.is_symlink()
    safe=False
    if present:
        try:
            marker=path/"ready.json"
            safe=not marker.is_symlink() and str(json.loads(marker.read_text()).get("version","")).startswith("v")
        except (OSError,ValueError,TypeError):pass
        # A failed old installer may have no ready marker, but its log and private uv are recognizable.
        safe=safe or ((path/"install.log").is_file() and (path/"uv").is_file())
    return {"present":present,"safe":safe}

def remove_legacy(api):
    import managed_cleanup
    path=api.ROOT/".rootwasp/comfyui"
    if not legacy_info(api)["safe"]:raise ValueError("Old runtime is missing or not recognized as RootWasp-managed; no files removed")
    managed_cleanup.remove_paths(api,(path,))

def shutdown():
    with LOCK:processes=list(PROCS.values())+list(ACTIVE_INSTALLS.values())
    for p in processes:
        try:terminate(p)
        except (OSError,subprocess.SubprocessError):pass
atexit.register(shutdown)
