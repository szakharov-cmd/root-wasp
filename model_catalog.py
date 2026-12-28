"""Unified local model catalog; Ollama GGUF and verified single-file SD/SDXL."""
import hashlib
import json
import re
import shutil
import struct
import threading
import time
import urllib.parse
import urllib.request
import image_runtime as runtime

TAGS=("llm","visual","vision","image-generation","text-to-image","image-to-image","coding","thinking","tools","embedding","multilingual","audio")
BASE_ID="image:sdxl-base"
LOCK=threading.RLock()
JOBS={}
CACHE={}
MAX_CHECKPOINT=20*1024**3

def init(c):
    if "image_model" not in {r[1] for r in c.execute("pragma table_info(agents)")}:
        c.execute("alter table agents add column image_model text not null default ''")
    c.execute("create table if not exists image_models(id text primary key,name text not null,filename text not null unique,repo text not null,revision text not null,source_file text not null,sha256 text not null,size integer not null,family text not null)")
    if "manifest" not in {r[1] for r in c.execute("pragma table_info(image_models)")}:c.execute("alter table image_models add column manifest text not null default '[]'")
    c.execute("create table if not exists model_labels(id text primary key,tags text not null)")

def migrate_permissions(c):
    # Preserve existing agent/project roles; old tool names are never exposed.
    if "environment" in {r[1] for r in c.execute("pragma table_info(projects)")}:
        for p in c.execute("select id,environment from projects where environment<>''").fetchall():
            try:
                env=json.loads(p["environment"])
                if "comfyui" in env.get("capabilities",[]):
                    env["capabilities"]=["image_generation" if x=="comfyui" else x for x in env["capabilities"]]
                    c.execute("update projects set environment=? where id=?",(json.dumps(env),p["id"]))
            except (ValueError,TypeError):continue
    for a in c.execute("select id,tools,prompt from agents").fetchall():
        try:tools=json.loads(a["tools"])
        except (ValueError,TypeError):continue
        if "comfyui" in tools or "comfyui_generate" in a["prompt"]:
            tools=list(dict.fromkeys("image_generation" if t=="comfyui" else t for t in tools))
            c.execute("update agents set tools=?,prompt=? where id=?",(json.dumps(tools),a["prompt"].replace("comfyui_generate","generate_image"),a["id"]))

def migrate_legacy(api,c):
    # Move only the owned model directory, never delete old dependencies or unknown files.
    old=api.DATA/"comfyui-models";new=api.DATA/"image-models"
    if old.is_dir() and not old.is_symlink() and not new.exists() and not new.is_symlink():
        old.rename(new)
    records={r["filename"]:r for r in image_records(api,c)}
    if old.is_dir() and not old.is_symlink() and new.is_dir() and not new.is_symlink():
        for filename in records:
            src=old/filename;dst=new/filename
            if src.is_file() and not src.is_symlink() and not dst.exists() and not dst.is_symlink():src.rename(dst)
    for r in records.values():
        if r["family"]=="SD 1.x/2.x" and image_installed(api,r):
            try:family=checkpoint_family(model_path(api,r))
            except (OSError,ValueError,TypeError):family="unsupported"
            c.execute("update image_models set family=? where id=?",(family,r["id"]))
    for p in c.execute("select id,components from projects").fetchall():
        try:cfg=json.loads(p["components"])
        except (ValueError,TypeError):continue
        if "comfyui" not in cfg:continue
        legacy=cfg.pop("comfyui")
        record=records.get(legacy.get("checkpoint","")) if isinstance(legacy,dict) else None
        if record and image_installed(api,record):
            for a in c.execute("select id,tools,image_model from agents where project_id=?",(p["id"],)).fetchall():
                if not a["image_model"] and "image_generation" in json.loads(a["tools"]):
                    c.execute("update agents set image_model=? where id=?",(record["id"],a["id"]))
        c.execute("update projects set components=? where id=?",(json.dumps(cfg),p["id"]))

def key(api):return str(api.DATA)
def job(api):
    with LOCK:return dict(JOBS.get(key(api),{}))
def busy(api):return job(api).get("status")=="running"
def update(api,status,message,**extra):
    with LOCK:JOBS[key(api)]={"status":status,"message":str(message)[-1500:],**extra}

def image_records(api,c=None):
    if c is None:
        with api.db() as conn:return image_records(api,conn)
    base={"id":BASE_ID,"name":"Stable Diffusion XL 1.0","filename":runtime.MODEL,"repo":"stabilityai/stable-diffusion-xl-base-1.0","revision":"555650df76ae326d925288bf936fc9b2438e3d6c","source_file":runtime.MODEL,"sha256":runtime.MODEL_SHA,"size":6940000000,"family":"SDXL"}
    return [base]+[dict(r) for r in c.execute("select * from image_models order by name").fetchall()]

def model_path(api,record):
    filename=record["filename"]
    pattern=r"hf-pipeline-[a-f0-9]{24}" if record["family"].startswith("pipeline:") else r"[a-zA-Z0-9._-]{1,140}\.safetensors"
    if not re.fullmatch(pattern,filename):raise ValueError("Invalid managed model name")
    _,folder=runtime.paths(api)
    path=folder/filename
    if path.is_symlink():raise ValueError("Unsafe checkpoint path")
    return path

def image_installed(api,record):
    try:
        p=model_path(api,record)
        if record["family"].startswith("pipeline:"):
            files=json.loads(record.get("manifest","[]"))
            if not p.is_dir() or not files:return False
            for f in files:
                child=p/f["name"]
                if not child.is_relative_to(p) or ".." in child.relative_to(p).parts or any(x.is_symlink() for x in (child,*child.parents) if x.is_relative_to(p)) or not child.is_file() or child.stat().st_size!=f["size"]:return False
            return True
        return p.is_file() and (p.stat().st_size>6*1024**3 if record["id"]==BASE_ID else p.stat().st_size==record["size"])
    except (OSError,ValueError):return False

def supported_family(family):
    from hf_import import PIPELINES
    return family in ("SDXL","SD1") or (family.startswith("pipeline:") and family.split(":",1)[1] in PIPELINES)

def resolve_image(api,model_id,require_runtime=False):
    if not isinstance(model_id,str):raise ValueError("Invalid image model")
    record=next((x for x in image_records(api) if x["id"]==model_id),None)
    if not record or not image_installed(api,record):raise ValueError("Image model is not installed; open the model catalog")
    if not supported_family(record["family"]):raise ValueError("This checkpoint is not supported by direct image inference (SDXL / SD 1.x required)")
    if require_runtime and (not runtime.installed(runtime.paths(api)[0]) or (record["family"].startswith("pipeline:") and not runtime.modern_installed(runtime.paths(api)[0]))):raise ValueError("Install the image model runtime from the model catalog")
    return record

def default_image(api):
    try:return next((r["id"] for r in image_records(api) if image_installed(api,r) and supported_family(r["family"])),"")
    except (OSError,ValueError):return ""

def capabilities(api,name):
    k=(key(api),name);cached=CACHE.get(k)
    if cached and time.monotonic()-cached[0]<600:return cached[1]
    try:
        info=api.ollama("/api/show",{"model":name},timeout=3)
        caps=info.get("capabilities",[])
        caps=[x for x in caps if isinstance(x,str)] if isinstance(caps,list) else []
    except (OSError,ValueError,TypeError):caps=[]
    CACHE[k]=(time.monotonic(),caps)
    return caps

def automatic_tags(name,caps):
    tags=[]
    if not caps or "completion" in caps:tags.append("llm")
    if "vision" in caps:tags+=["visual","vision"]
    if "thinking" in caps:tags.append("thinking")
    if "tools" in caps:tags.append("tools")
    if "embedding" in caps:tags.append("embedding")
    if any(x in name.casefold() for x in ("coder","codellama","codegemma","starcoder","deepseek-coder","devstral")):tags.append("coding")
    return tags

def catalog(api,ollama=None,hw=None):
    ollama=api.models() if ollama is None else ollama;hw=api.hardware() if hw is None else hw
    labels={x["id"]:json.loads(x["tags"]) for x in api.rows("select * from model_labels")}
    items=[]
    for item in ollama["models"]:
        name=item["name"];mid="llm:"+name;caps=capabilities(api,name);auto=automatic_tags(name,caps)
        items.append({"id":mid,"name":name,"provider":"ollama","kind":"language" if "llm" in auto else "other","installed":True,"ready":True,"size":item.get("size",0),"tags":sorted(set(auto+labels.get(mid,[]))),"manual_tags":labels.get(mid,[]),"capabilities":caps,"tag_source":"detected / inferred","source":"Hugging Face" if name.startswith(("hf.co/","huggingface.co/")) else "Ollama","compat":api.compatibility(item.get("size",0),16384,hw)})
    try:ready=runtime.installed(runtime.paths(api)[0])
    except (OSError,ValueError):ready=False
    gpu=max((x["total"] for x in hw.get("gpus",[])),default=0)
    supported=bool(hw.get("gpus")) and hw.get("platform")=="Linux" and __import__("platform").machine()=="x86_64"
    for r in image_records(api):
        present=image_installed(api,r);estimate=max(8*1024**3,r["size"]+3*1024**3)
        if r["family"].startswith("pipeline:"):
            import hf_import
            profile=hf_import.memory_profile(r["repo"],r["family"].split(":",1)[1],json.loads(r["manifest"]))
            estimate=profile["estimate"]
        state="likely" if supported and gpu>=estimate else "tight" if supported else "unknown"
        items.append({"id":r["id"],"name":r["name"],"provider":"image_generation","kind":"image","installed":present,"ready":present and ready and supported_family(r["family"]) and (not r["family"].startswith("pipeline:") or runtime.modern_installed(api.ROOT/".rootwasp/image-runtime")),"size":r["size"],"tags":sorted(set(["visual","image-generation","text-to-image",*(["image-to-image"] if r["family"] in ("SDXL","SD1","pipeline:StableDiffusionPipeline","pipeline:StableDiffusionXLPipeline","pipeline:Flux2KleinPipeline") else []),*labels.get(r["id"],[])])),"manual_tags":labels.get(r["id"],[]),"source":"Hugging Face","repo":r["repo"],"family":r["family"],"architecture_supported":supported_family(r["family"]),"registered":r["id"]!=BASE_ID,"compat":{"status":state,"estimate":estimate,"reason":"Estimated total VRAM; Linux NVIDIA required"},"supported":supported and supported_family(r["family"])})
    return {"models":items,"job":job(api),"image_job":runtime.job(api),"tags":list(TAGS),"image_runtime":{"installed":ready,"running":bool(runtime.process(api)),"job":runtime.job(api),"legacy":runtime.legacy_info(api),"log":runtime.tail((api.ROOT/".rootwasp/image-runtime/install.log"))}}

def hf_repo(value):
    value=str(value or "").strip()
    if "://" in value:
        url=urllib.parse.urlsplit(value)
        if url.scheme!="https" or url.netloc not in ("huggingface.co","hf.co") or url.query or url.fragment:raise ValueError("Use a public Hugging Face model repository URL")
        value=url.path.strip("/")
    elif value.startswith(("hf.co/","huggingface.co/")):value=value.split("/",1)[1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",value) or ".." in value or "--" in value:raise ValueError("Use owner/repository (public Hugging Face model)")
    return value

def hf_language(repo,variant):
    repo=hf_repo(repo);variant=str(variant or "").strip()
    if variant and not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}",variant):raise ValueError("Invalid GGUF quantization or filename")
    return "hf.co/"+repo+(":"+variant if variant else "")

def file_name(value):
    value=str(value or "").strip()
    if len(value)>240 or not value.lower().endswith(".safetensors") or not re.fullmatch(r"[A-Za-z0-9_./-]+",value) or any(x in ("",".","..") for x in value.split("/")):raise ValueError("Enter the exact repository path to a .safetensors checkpoint")
    return value

def hf_metadata(repo,source):
    url="https://huggingface.co/api/models/"+repo+"?blobs=true"
    with urllib.request.urlopen(url,timeout=20) as r:
        if not r.geturl().startswith("https://huggingface.co/"):raise ValueError("Unexpected Hugging Face metadata redirect")
        raw=r.read(8*1024**2+1)
    if len(raw)>8*1024**2:raise ValueError("Model metadata too large")
    obj=json.loads(raw)
    if obj.get("private") or obj.get("gated"):raise ValueError("Only public, non-gated models are supported")
    revision=obj.get("sha","")
    if not re.fullmatch(r"[a-f0-9]{40}",revision):raise ValueError("Missing immutable repository revision")
    item=next((x for x in obj.get("siblings",[]) if x.get("rfilename")==source),{})
    lfs=item.get("lfs") or {};sha=lfs.get("sha256","");size=lfs.get("size",item.get("size"))
    if not re.fullmatch(r"[a-f0-9]{64}",sha) or not isinstance(size,int) or not 1<=size<=MAX_CHECKPOINT:raise ValueError("Checkpoint must have public LFS SHA-256 and be at most 20 GiB")
    return revision,sha,size

def checkpoint_family(path):
    # Safetensors is non-executable. Check the header for a complete SD checkpoint
    # (UNet + VAE + text encoder), not arbitrary LoRA/FLUX/transformers weights.
    with path.open("rb") as f:
        header=f.read(8)
        if len(header)!=8:raise ValueError("Invalid safetensors header")
        n=struct.unpack("<Q",header)[0]
        if not 2<=n<=32*1024**2 or n>path.stat().st_size-8:raise ValueError("Invalid safetensors header length")
        obj=json.loads(f.read(n))
    if not isinstance(obj,dict):raise ValueError("Invalid safetensors tensor map")
    keys=obj.keys()
    if not any(k.startswith("model.diffusion_model.") for k in keys) or not any(k.startswith("first_stage_model.") for k in keys):raise ValueError("Only complete SD/SDXL checkpoints are supported, not LoRA or split weights")
    if any(k.startswith("conditioner.embedders.") for k in keys):return "SDXL"
    if any(k.startswith("cond_stage_model.") for k in keys):
        dims={tuple(v.get("shape",[]))[-1] for k,v in obj.items() if k.endswith("attn2.to_k.weight") and isinstance(v,dict) and v.get("shape")}
        if dims=={768}:return "SD1"
        raise ValueError("Only SD 1.x (768-dimensional cross-attention) and SDXL are supported; SD 2.x is not yet supported")
    raise ValueError("Checkpoint has no supported text encoder")

def image_import(api,repo,source):
    repo=hf_repo(repo);source=file_name(source)
    revision,sha,size=hf_metadata(repo,source)
    mid="image:hf-"+sha[:24];filename="hf-"+sha[:24]+".safetensors"
    record={"id":mid,"name":repo+" / "+source.rsplit("/",1)[-1],"filename":filename,"repo":repo,"revision":revision,"source_file":source,"sha256":sha,"size":size,"family":""}
    download_image(api,record)
    return mid

def download_image(api,r):
    root,folder=runtime.paths(api);folder.mkdir(parents=True,exist_ok=True)
    final=model_path(api,r)
    if final.exists():
        digest=hashlib.sha256()
        with final.open("rb") as f:
            for chunk in iter(lambda:f.read(1024**2),b""):runtime.check(api);digest.update(chunk)
        if digest.hexdigest()!=r["sha256"]:raise ValueError("Existing checkpoint checksum differs; refusing overwrite")
        family=checkpoint_family(final)
    else:
        if shutil.disk_usage(folder).free<r["size"]+1024**3:raise ValueError("Not enough disk space for checkpoint")
        partial=final.with_name(final.name+".partial")
        if partial.is_symlink():raise ValueError("Unsafe checkpoint temporary path")
        partial.unlink(missing_ok=True)
        try:
            url="https://huggingface.co/"+r["repo"]+"/resolve/"+r["revision"]+"/"+urllib.parse.quote(r["source_file"],safe="/")
            runtime.download(api,url,partial,r["size"],"Downloading "+r["name"],r["sha256"])
            if partial.stat().st_size!=r["size"]:raise ValueError("Checkpoint size mismatch")
            family=checkpoint_family(partial);runtime.check(api)
            if final.exists() or final.is_symlink():raise ValueError("Checkpoint path already exists")
            partial.rename(final)
        finally:partial.unlink(missing_ok=True)
    api.execute("insert into image_models(id,name,filename,repo,revision,source_file,sha256,size,family) values(?,?,?,?,?,?,?,?,?) on conflict(id) do update set family=excluded.family",tuple(r[k] for k in ("id","name","filename","repo","revision","source_file","sha256","size"))+(family,))

def ensure_idle(api):
    if busy(api) or runtime.busy(api):raise ValueError("Wait for the current model operation")
    if api.rows("select id from tasks where status in ('queued','running')"):raise ValueError("Wait for active tasks before changing installed models")

def pull(api,name):
    if not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,360}",name) or api.remote_model(name):raise ValueError("Local model tag required")
    # Same private Ollama service; no external inference. Ollama verifies its blobs.
    req=urllib.request.Request(api.OLLAMA+"/api/pull",data=json.dumps({"model":name,"stream":True}).encode(),headers={"Content-Type":"application/json"})
    with api.LOCAL_HTTP.open(req,timeout=1800) as response:
        success=False
        for line in response:
            if len(line)>1024*1024:raise ValueError("Unexpected Ollama download response")
            o=json.loads(line)
            if o.get("error"):raise ValueError(str(o["error"]))
            update(api,"running",o.get("status","Downloading"),bytes=o.get("completed",0),total=o.get("total",0))
            success=o.get("status")=="success"
        if not success:raise ValueError("Download did not complete")

def start_job(api,kind,fn):
    ensure_idle(api)
    update(api,"running","Preparing model download",kind=kind)
    if kind=="image":
        with runtime.LOCK:
            runtime.CANCELS[runtime.key(api)]=threading.Event()
            runtime.OWNERS[runtime.key(api)]=None
            runtime.update(api,"running","Preparing image model")
    def worker():
        try:
            fn()
            if kind=="image":runtime.update(api,"ready","Image model installed")
            update(api,"ready","Model installed")
        except Exception as e:
            if kind=="image":runtime.update(api,"error",str(e))
            update(api,"error",str(e))
    threading.Thread(target=worker,daemon=True).start()
    return {"status":"running"}

def references(api,mid):
    # Preserve agents and projects in trash.
    with api.db() as c:
        if mid.startswith("llm:"):
            return [r["name"] for r in c.execute("select distinct p.name from projects p join agents a on a.project_id=p.id where p.deleted<>2 and a.model=?",(mid[4:],))]
        users=[]
        for p in c.execute("select id,name,components from projects where deleted<>2").fetchall():
            if c.execute("select 1 from agents where project_id=? and image_model=?",(p["id"],mid)).fetchone():users.append(p["name"])
        return users

def action(api,data):
    op=data.get("action")
    if op=="inspect_hf":
        import hf_import
        plan=hf_import.inspect(api,data.get("repo"))
        return {k:v for k,v in plan.items() if k!="files"}
    if op=="hf_auto":
        import hf_import
        plan=hf_import.inspect(api,data.get("repo"))
        if not plan["supported"]:raise ValueError(plan["reason"])
        if data.get("revision") and data["revision"]!=plan["revision"]:raise ValueError("Repository changed since inspection; inspect again")
        if plan["kind"]=="gguf":
            variant=data.get("file") or ""
            if variant and variant not in {x["file"] for x in plan["candidates"]}:raise ValueError("Select an available GGUF")
            return action(api,{"action":"hf_gguf","repo":plan["repo"],"variant":variant})
        if plan["kind"]=="checkpoint":
            chosen=data.get("file") or (plan["candidates"][0]["file"] if len(plan["candidates"])==1 else None)
            if chosen not in {x["file"] for x in plan["candidates"]}:raise ValueError("Select a checkpoint file")
            return action(api,{"action":"hf_image","repo":plan["repo"],"file":chosen})
        if data.get("confirm") is not True:raise ValueError("Confirm pipeline download")
        root,models_dir=runtime.paths(api)
        if shutil.disk_usage(api.DATA).free<plan["size"]+1024**3:raise ValueError("Not enough disk space for the pipeline")
        if not runtime.installed(root):
            if shutil.disk_usage(api.ROOT).free<22*1024**3:raise ValueError("At least 22 GiB free disk space required for the image runtime")
            if api.ROOT.stat().st_dev==api.DATA.stat().st_dev and shutil.disk_usage(api.DATA).free<plan["size"]+23*1024**3:raise ValueError("Not enough shared disk space for both the model and image runtime")
        if not runtime.supported(api)[0]:raise ValueError("Linux x86_64 with NVIDIA required")
        import hashlib
        digest=hashlib.sha256((plan["repo"]+"@"+plan["revision"]).encode()).hexdigest()
        record={"id":"image:pipeline-"+digest[:24],"filename":"hf-pipeline-"+digest[:24],"name":plan["repo"],"repo":plan["repo"],"revision":plan["revision"],"source_file":"model_index.json","sha256":digest,"size":plan["size"],"family":"pipeline:"+plan["pipeline"],"manifest":json.dumps(plan["files"])}
        def work():
            # Register first so failures can be retried or cleaned up from the catalog.
            api.execute("insert into image_models(id,name,filename,repo,revision,source_file,sha256,size,family,manifest) values(?,?,?,?,?,?,?,?,?,?) on conflict(id) do nothing",tuple(record[k] for k in ("id","name","filename","repo","revision","source_file","sha256","size","family","manifest")))
            runtime.install_runtime(api);runtime.ensure_modern(api);hf_import.download(api,record,plan["files"])
        return start_job(api,"image",work)
    if op=="remove_legacy":
        ensure_idle(api)
        if data.get("confirm") is not True:raise ValueError("Confirm old runtime removal")
        runtime.remove_legacy(api);return {"status":"ready"}
    if op=="remove_runtime":
        ensure_idle(api)
        if data.get("confirm") is not True:raise ValueError("Confirm image runtime removal")
        if api.rows("select a.id from agents a join projects p on p.id=a.project_id where p.deleted<>2 and a.image_model<>''"):raise ValueError("Unassign image models before removing their runtime")
        import managed_cleanup
        runtime.stop(api);managed_cleanup.remove_paths(api,(runtime.paths(api)[0],))
        return {"status":"ready"}
    if op=="tags":
        mid=data.get("id");tags=data.get("tags")
        if not isinstance(tags,list) or any(x not in TAGS for x in tags):raise ValueError("Invalid model tags")
        if mid not in {x["id"] for x in catalog(api)["models"]}:raise ValueError("Unknown model")
        api.execute("insert into model_labels(id,tags) values(?,?) on conflict(id) do update set tags=excluded.tags",(mid,json.dumps(sorted(set(tags)))))
        return {"status":"ready"}
    if op=="cancel_image":
        if runtime.busy(api) and busy(api) and job(api).get("kind")=="image":runtime.CANCELS[runtime.key(api)].set()
        return {"status":"cancelling"}
    if op=="pull":
        name=str(data.get("name","")).strip()
        if not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,360}",name) or api.remote_model(name):raise ValueError("Local model tag required")
        return start_job(api,"language",lambda:pull(api,name))
    if op=="hf_gguf":
        name=hf_language(data.get("repo"),data.get("variant"))
        if api.remote_model(name):raise ValueError("Only local models are supported")
        return start_job(api,"language",lambda:pull(api,name))
    if op in ("hf_image","install_image"):
        if not runtime.supported(api)[0]:raise ValueError("Image model runtime needs Linux x86_64 with NVIDIA")
        if op=="hf_image":
            repo=hf_repo(data.get("repo"));source=file_name(data.get("file"))
            fn=lambda:image_import(api,repo,source)
        else:
            r=next((x for x in image_records(api) if x["id"]==data.get("id")),None)
            if not r:raise ValueError("Unknown graphic model")
            if not supported_family(r["family"]):raise ValueError("Unsupported checkpoint architecture")
            if r["family"].startswith("pipeline:"):
                import hf_import
                profile=hf_import.memory_profile(r["repo"],r["family"].split(":",1)[1],json.loads(r["manifest"]))
                if not image_installed(api,r) and not hf_import.hardware_ok(profile,api.hardware()):raise ValueError("Pipeline exceeds estimated available RAM/VRAM")
                def fn():
                    runtime.ensure_modern(api);hf_import.download(api,r,json.loads(r["manifest"]))
            else:fn=(lambda:runtime.download_model(api)) if r["id"]==BASE_ID else (lambda:download_image(api,r))
        def work():
            runtime.stop(api)
            if op=="hf_image":fn();runtime.install_runtime(api)
            else:runtime.install_runtime(api);fn()
        return start_job(api,"image",work)
    if op=="remove":
        ensure_idle(api)
        if data.get("confirm") is not True:raise ValueError("Confirm model removal")
        mid=data.get("id","")
        if not isinstance(mid,str):raise ValueError("Unknown model")
        users=references(api,mid)
        if users:raise ValueError("Model used in: "+", ".join(users))
        if mid.startswith("llm:"):
            name=mid[4:]
            if name not in {x["name"] for x in api.models()["models"]}:raise ValueError("Unknown installed local model")
            req=urllib.request.Request(api.OLLAMA+"/api/delete",data=json.dumps({"model":name}).encode(),headers={"Content-Type":"application/json"},method="DELETE")
            with api.LOCAL_HTTP.open(req,timeout=60) as response:response.read(4096)
        else:
            record=next((x for x in image_records(api) if x["id"]==mid),None)
            if not record:raise ValueError("Unknown image model")
            import managed_cleanup
            runtime.stop(api);p=model_path(api,record);managed_cleanup.remove_paths(api,(p,p.with_name(p.name+".partial")))
        return {"status":"ready"}
    raise ValueError("Unknown model operation")
