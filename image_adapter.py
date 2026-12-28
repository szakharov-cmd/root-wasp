"""Direct image generation via one isolated, trusted Diffusers worker."""
import json
import hashlib
import tempfile
import os
import pathlib
import secrets
import time
import base64

import attachments
import game
import image_runtime
import runtime_policy

MAX_IMAGE=12*1024**2
MAX_SECONDS=600

def status(api,pid):
    import model_catalog
    r=image_runtime.status(api)
    return {"installed":r["installed"],"ready":r["installed"] and any(model_catalog.image_installed(api,x) for x in model_catalog.image_records(api)),
            "runtime":r,"models":[{"id":x["id"],"name":x["name"]} for x in model_catalog.image_records(api) if model_catalog.image_installed(api,x)],
            "setup_hint":"Install an image model in the model catalog and assign it to an agent."}

def number(args,key,default,low,high,integer=False):
    x=args.get(key,default)
    if isinstance(x,bool) or not isinstance(x,(int,float)) or not low<=x<=high or (integer and not isinstance(x,int)):raise ValueError("Invalid "+key)
    return x

def parameters(checkpoint,args,reference=False,performance=None,family=""):
    prompt=args.get("prompt");negative=args.get("negative","")
    if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>4000 or not isinstance(negative,str) or len(negative)>2000:raise ValueError("Invalid image prompt")
    mode=(performance or {}).get("mode","balanced")
    default=768 if mode=="background" else 1024
    w=number(args,"width",default,256,1536,True);h=number(args,"height",default,256,1536,True)
    if w%64 or h%64 or w*h>1572864:raise ValueError("Dimensions must be multiples of 64, at most 1.5 Mi pixels")
    if mode=="background" and w*h>768*768:raise ValueError("Background performance mode limits image area to 768 x 768 pixels. Request smaller dimensions or change System performance mode; output was not resized.")
    flux=family=="pipeline:Flux2KleinPipeline"
    turbo=family in ("pipeline:ZImagePipeline","pipeline:Krea2Pipeline")
    return {"width":w,"height":h,"seed":number(args,"seed",secrets.randbits(32),0,4294967295,True),
            "steps":number(args,"steps",4 if flux else 26,4 if flux else 8,50,True),"cfg":number(args,"cfg",1 if flux else 6,0 if turbo else 1,12),
            "denoise":number(args,"denoise",.65,.15,.95) if reference else 1.0,
            "checkpoint":checkpoint,"prompt":prompt,"negative":negative}

def release_ollama(api):
    for model in api.ollama("/api/ps",timeout=5).get("models",[]):
        name=model.get("name") or model.get("model")
        if isinstance(name,str) and not api.remote_model(name):
            api.ollama("/api/generate",{"model":name,"keep_alive":0,"stream":False},timeout=15)

def replacement_digest(api,tid,root,target,args):
    if not target.exists():return None
    if args.get("replace") is not True or not target.is_file() or target.stat().st_size>MAX_IMAGE:
        raise ValueError("Choose a new PNG path, or explicitly revise an image generated within this task")
    relative=str(target.relative_to(root))
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    for a in api.rows("select content from artifacts where task_id=? and kind='export' order by id desc",(tid,)):
        for f in json.loads(a["content"]):
            if f.get("path")==relative:
                if f.get("adapter") in ("image_generation","comfyui") and f.get("sha256")==digest:return digest
                raise ValueError("Existing output was modified or belongs to another operation")
    raise ValueError("Only a recorded image generated in this task may be replaced")

def execute(api,pid,name,args,permissions,deadline,cancel,*,tid,image_model=None):
    import model_catalog
    start=time.monotonic();limit=min(start+MAX_SECONDS,deadline if deadline is not None else start+MAX_SECONDS)
    result={"status":"error","exit_code":None,"test_count":0,"output":"","duration":0}
    def check():
        if cancel():raise ValueError("Generation cancelled")
        if time.monotonic()>=limit:raise ValueError("Image generation timed out")
    try:
        root=game.managed(api,pid)
        if not image_model:raise ValueError("Assign a graphic model to the agent in Team settings, or choose one for manual generation.")
        record=model_catalog.resolve_image(api,image_model,require_runtime=True)
        path=model_catalog.model_path(api,record)
        family=record["family"] if record["family"].startswith("pipeline:") else model_catalog.checkpoint_family(path) if record["id"]!=model_catalog.BASE_ID else "SDXL"
        if not model_catalog.supported_family(family):raise ValueError("Unsupported graphic model architecture")
        target=game.path(api,root,args["output"])
        if target.suffix.lower()!=".png":raise ValueError("Choose a relative PNG output path")
        # Idempotent workflow retries may ask for a file already generated in
        # this task. Return the existing evidence, not a new export record.
        if target.exists() and args.get("replace") is not True and api.one("select mode from tasks where id=?",(tid,))["mode"]=="workflow":
            replacement_digest(api,tid,root,target,{**args,"replace":True})
            result.update(status="completed",exit_code=0,reused=True,output="Already generated and verified in this task: "+str(target.relative_to(root))+". Reuse it; set replace=true only for an actual revision.")
            return result
        old_digest=replacement_digest(api,tid,root,target,args)
        if args.get("reference") and args.get("reference_index"):raise ValueError("Choose only one reference source")
        reference=None
        if args.get("reference"):
            p=game.path(api,root,args["reference"])
            if not p.is_file() or p.stat().st_size>MAX_IMAGE:raise ValueError("Reference unavailable or too large")
            reference=p.read_bytes()
        elif args.get("reference_index"):
            idx=number(args,"reference_index",1,1,3,True)
            refs=api.rows("select data from task_attachments where task_id=? order by id",(tid,))
            if idx>len(refs):raise ValueError("Task reference index unavailable")
            reference=refs[idx-1]["data"]
        if reference:attachments.dimensions(reference)
        if reference and family in ("pipeline:ZImagePipeline","pipeline:Krea2Pipeline"):raise ValueError("This pipeline currently supports text-to-image only; use a SD/SDXL model for img2img")
        performance=runtime_policy.get(api)
        meta=parameters(record["filename"],args,bool(reference),performance,family)
        if family in ("pipeline:ZImagePipeline","pipeline:Krea2Pipeline") and "turbo" in record["repo"].lower():
            meta["steps"]=9 if family=="pipeline:ZImagePipeline" else 8
            meta["cfg"]=0.0
        if family=="pipeline:Flux2KleinPipeline":
            meta["steps"]=4;meta["cfg"]=1.0
            if reference:meta["denoise"]=None  # native reference conditioning, no strength parameter
        meta["model_id"]=record["id"];meta["backend"]="diffusers"
        check();release_ollama(api);check()
        runtime_root,_=image_runtime.paths(api)
        with tempfile.TemporaryDirectory(prefix="rootwasp-image-") as tmp:
            work=pathlib.Path(tmp);ref=None
            if reference:
                ref=work/"reference";ref.write_bytes(reference)
            raw=image_runtime.generate(api,{"checkpoint":str(path),"family":family,"config":str(runtime_root/"configs"),"settings":meta,"performance":performance,"reference":str(ref) if ref else None},work,cancel,limit)
        mime,w,h=attachments.dimensions(raw)
        if mime!="image/png" or (w,h)!=(meta["width"],meta["height"]):raise ValueError("Generated PNG dimensions do not match request")
        check()
        target=game.path(api,root,args["output"]);target.parent.mkdir(parents=True,exist_ok=True)
        if old_digest:
            if replacement_digest(api,tid,root,target,args)!=old_digest:raise ValueError("Original image changed during generation")
            fd,temp=tempfile.mkstemp(dir=target.parent,prefix=".rootwasp-image-")
            try:
                with os.fdopen(fd,"wb") as stream:stream.write(raw)
                os.replace(temp,target)
            finally:pathlib.Path(temp).unlink(missing_ok=True)
        else:
            fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
            try:
                with os.fdopen(fd,"wb") as stream:stream.write(raw)
            except Exception:target.unlink(missing_ok=True);raise
        result.update(status="completed",exit_code=0,files=[{"path":str(target.relative_to(root)),"format":"png","width":w,"height":h,"size":len(raw),"adapter":"image_generation","sha256":hashlib.sha256(raw).hexdigest(),"settings":meta}],output="Generated PNG: "+str(target.relative_to(root))+"; seed "+str(meta["seed"]))
    except (OSError,ValueError,TypeError,KeyError,IndexError) as e:
        result["output"]=str(e);result["status"]="cancelled" if cancel() else "error"
    finally:result["duration"]=round(time.monotonic()-start,3)
    return result

def visual_outputs(api,pid,tid,items=None):
    """Read verified PNG/JPEG outputs; scoped stages may review up to 40 files."""
    import deliverables
    found=[]
    for f in (deliverables.collect(api,pid,tid) if items is None else items):
        if f["kind"]!="export" or not f["verified"] or not f["path"].lower().endswith((".png",".jpg",".jpeg")):continue
        p=deliverables.project_path(api,pid,f["path"])
        if not p or p.stat().st_size>MAX_IMAGE:continue
        try:
            raw=p.read_bytes();attachments.dimensions(raw)
            found.append((f["path"],base64.b64encode(raw).decode()))
        except (ValueError,OSError):continue
        if len(found)==(40 if items is not None else 2):break
    return found
