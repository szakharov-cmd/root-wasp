"""Local ComfyUI adapter using only fixed, audited native SD/SDXL graphs."""
import json
import hashlib
import tempfile
import os
import pathlib
import re
import secrets
import time
import urllib.request
import urllib.parse
import uuid
import base64

import attachments
import components
import game
import comfy_runtime

MAX_IMAGE=12*1024**2
MAX_JSON=4*1024**2
MAX_SECONDS=600

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError("ComfyUI redirects are not permitted")

HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())

def request(port,path,data=None,*,raw=False,body=None,content_type="application/json",timeout=8):
    if not isinstance(port,int) or not 1024<=port<=65535 or not path.startswith("/") or path.startswith("//"):raise ValueError("Invalid local ComfyUI endpoint")
    req=urllib.request.Request(f"http://127.0.0.1:{port}"+path,data=body if body is not None else json.dumps(data).encode() if data is not None else None,headers={"Content-Type":content_type})
    with HTTP.open(req,timeout=timeout) as r:
        limit=MAX_IMAGE if raw else MAX_JSON
        value=r.read(limit+1)
    if len(value)>limit:raise ValueError("ComfyUI response exceeds size limit")
    return value if raw else (json.loads(value) if value else {})

def settings(api,pid):
    return components.config(api,pid).get("comfyui",{})

def choices(port):
    node=request(port,"/object_info/CheckpointLoaderSimple",timeout=3)["CheckpointLoaderSimple"]
    values=node["input"]["required"]["ckpt_name"][0]
    return [x for x in values if isinstance(x,str) and x.lower().endswith(".safetensors") and len(x)<=300][:500]

def status(api,pid):
    cfg=settings(api,pid);port=cfg.get("port",8188);available=[];error=""
    managed=cfg.get("mode")=="managed";runtime=comfy_runtime.status(api)
    try:
        if managed and not runtime["running"]:raise ValueError("Managed ComfyUI is stopped")
        available=choices(port);online=True
    except (OSError,ValueError,TypeError,KeyError,IndexError) as e:online=False;error=str(e)[:250]
    checkpoint=cfg.get("checkpoint","")
    return {"installed":online,"ready":online and checkpoint in available and bool(cfg.get("exclusive")),"sandbox":False,
            "path":f"http://127.0.0.1:{port}","port":port,"checkpoints":available,"selection":cfg,"error":error,"runtime":runtime,
            "setup_hint":"Start a trusted local ComfyUI instance on 127.0.0.1:8188, install an SDXL/SD 1.5 safetensors checkpoint, then select it here. No cloud API or custom nodes. Use a dedicated idle instance."}

def configure(api,pid,data):
    if data.get("mode")!="local":raise ValueError("Only a local ComfyUI server is supported")
    game.require_idle(api,pid)
    port=int(data.get("port",8188))
    if not 1024<=port<=65535:raise ValueError("Invalid local port")
    checkpoint=data.get("checkpoint","")
    if not isinstance(checkpoint,str) or len(checkpoint)>300:raise ValueError("Invalid checkpoint")
    if checkpoint and checkpoint not in choices(port):raise ValueError("Select an installed safetensors checkpoint")
    if checkpoint and data.get("exclusive") is not True:raise ValueError("Confirm that this instance is dedicated to RootWasp jobs")
    cfg=components.config(api,pid);cfg["comfyui"]={"mode":"local","port":port,"checkpoint":checkpoint,"exclusive":data.get("exclusive") is True}
    api.execute("update projects set components=? where id=?",(json.dumps(cfg),pid))
    return status(api,pid)

def number(args,key,default,low,high,integer=False):
    x=args.get(key,default)
    if isinstance(x,bool) or not isinstance(x,(int,float)) or not low<=x<=high or (integer and not isinstance(x,int)):raise ValueError("Invalid "+key)
    return x

def graph(checkpoint,args,prefix,uploaded=None):
    prompt=args.get("prompt");negative=args.get("negative","")
    if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>4000 or not isinstance(negative,str) or len(negative)>2000:raise ValueError("Invalid image prompt")
    w=number(args,"width",1024,256,1536,True);h=number(args,"height",1024,256,1536,True)
    if w%64 or h%64 or w*h>1572864:raise ValueError("Dimensions must be multiples of 64, at most 1.5 Mi pixels")
    steps=number(args,"steps",26,8,50,True)
    cfg=number(args,"cfg",6,1,12)
    seed=number(args,"seed",secrets.randbits(32),0,4294967295,True)
    denoise=number(args,"denoise",.65,.15,.95) if uploaded else 1.0
    def node(cls,**inputs):return {"class_type":cls,"inputs":inputs}
    g={"1":node("CheckpointLoaderSimple",ckpt_name=checkpoint),
       "2":node("CLIPTextEncode",text=prompt,clip=["1",1]),
       "3":node("CLIPTextEncode",text=negative,clip=["1",1]),
       "5":node("KSampler",model=["1",0],positive=["2",0],negative=["3",0],latent_image=["4",0],seed=seed,steps=steps,cfg=cfg,sampler_name="euler",scheduler="normal",denoise=denoise),
       "6":node("VAEDecode",samples=["5",0],vae=["1",2]),
       "7":node("SaveImage",images=["6",0],filename_prefix=prefix)}
    if uploaded:
        g.update({"8":node("LoadImage",image=uploaded),"9":node("ImageScale",image=["8",0],upscale_method="lanczos",width=w,height=h,crop="center"),"4":node("VAEEncode",pixels=["9",0],vae=["1",2])})
    else:g["4"]=node("EmptyLatentImage",width=w,height=h,batch_size=1)
    return g,{"width":w,"height":h,"seed":seed,"steps":steps,"cfg":cfg,"denoise":denoise,"checkpoint":checkpoint,"prompt":prompt,"negative":negative}

def upload(port,raw):
    mime,_,_=attachments.dimensions(raw)
    if len(raw)>MAX_IMAGE:raise ValueError("Reference too large")
    boundary="rootwasp"+uuid.uuid4().hex;name="rootwasp-"+uuid.uuid4().hex+(".png" if mime=="image/png" else ".jpg")
    body=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n").encode()+raw+f"\r\n--{boundary}--\r\n".encode()
    obj=request(port,"/upload/image",body=body,content_type="multipart/form-data; boundary="+boundary)
    if obj.get("name")!=name or obj.get("subfolder","") not in ("",None) or obj.get("type","input")!="input":raise ValueError("Unexpected uploaded reference metadata")
    return name

def queue(port):
    q=request(port,"/queue",timeout=4)
    return q.get("queue_running",[]),q.get("queue_pending",[])

def stop_owned(port,prompt_id):
    try:
        running,pending=queue(port)
        if any(isinstance(x,list) and len(x)>1 and x[1]==prompt_id for x in pending):request(port,"/queue",{"delete":[prompt_id]},timeout=4)
        running,_=queue(port)
        if len(running)==1 and isinstance(running[0],list) and running[0][1]==prompt_id:request(port,"/interrupt",{"prompt_id":prompt_id},timeout=4)
    except (OSError,ValueError,TypeError,IndexError):pass

def free_idle(port):
    try:
        running,pending=queue(port)
        if not running and not pending:request(port,"/free",{"unload_models":True,"free_memory":True},timeout=5)
    except (OSError,ValueError,TypeError):pass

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
                if f.get("adapter")=="comfyui" and f.get("sha256")==digest:return digest
                raise ValueError("Existing output was modified or belongs to another operation")
    raise ValueError("Only a recorded image generated in this task may be replaced")

def execute(api,pid,name,args,permissions,deadline,cancel,*,tid,image_model=None):
    start=time.monotonic();limit=min(start+MAX_SECONDS,deadline if deadline is not None else start+MAX_SECONDS)
    result={"status":"error","exit_code":None,"test_count":0,"output":"","duration":0}
    prompt_id=None;port=None;owns_run=False
    def check():
        if cancel():raise ValueError("Generation cancelled")
        if time.monotonic()>=limit:raise ValueError("ComfyUI generation timed out")
    try:
        root=game.managed(api,pid)
        cfg=settings(api,pid)
        if image_model:
            import model_catalog
            record=model_catalog.resolve_image(api,image_model,require_runtime=True)
            cfg={"mode":"managed","port":comfy_runtime.PORT,"checkpoint":record["filename"],"exclusive":True}
        port=cfg.get("port",8188);checkpoint=cfg.get("checkpoint","")
        if cfg.get("mode")=="managed":
            port=comfy_runtime.PORT
            if comfy_runtime.busy(api):raise ValueError("Managed ComfyUI is installing; wait for completion")
            if not comfy_runtime.process(api):
                check();release_ollama(api);comfy_runtime.start(api,lambda:cancel() or time.monotonic()>=limit);check()
        if not cfg.get("exclusive") or not checkpoint or checkpoint not in choices(port):raise ValueError("Configure a dedicated local ComfyUI instance and select an installed SD/SDXL checkpoint")
        target=game.path(api,root,args["output"])
        if target.suffix.lower()!=".png":raise ValueError("Choose a relative PNG output path")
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
        # Validate graph arguments before sending any image or submitting work.
        prefix="rootwasp-"+uuid.uuid4().hex
        graph(checkpoint,args,prefix,"reference.png" if reference else None)
        running,pending=queue(port)
        if running or pending:raise ValueError("ComfyUI queue is busy; wait for other jobs")
        check();release_ollama(api);check()
        uploaded=upload(port,reference) if reference else None
        g,meta=graph(checkpoint,args,prefix,uploaded)
        check()
        obj=request(port,"/prompt",{"prompt":g,"client_id":uuid.uuid4().hex},timeout=8)
        prompt_id=obj.get("prompt_id");owns_run=bool(isinstance(prompt_id,str) and re.fullmatch(r"[a-zA-Z0-9-]{1,80}",prompt_id))
        if not owns_run:raise ValueError("ComfyUI rejected graph: "+str(obj.get("error","missing prompt ID"))[:300])
        while True:
            check();h=request(port,"/history/"+prompt_id,timeout=5).get(prompt_id)
            if h:
                state=h.get("status",{})
                if state.get("status_str")=="error":raise ValueError("ComfyUI execution failed: "+str(state.get("messages",[]))[-800:])
                images=h.get("outputs",{}).get("7",{}).get("images",[])
                if images:
                    if len(images)!=1:raise ValueError("Unexpected image count")
                    f=images[0];filename=f.get("filename","")
                    if not isinstance(filename,str) or not filename.startswith(prefix) or pathlib.PurePosixPath(filename).name!=filename or f.get("subfolder","")!="" or f.get("type")!="output":raise ValueError("Unrecognized ComfyUI output")
                    raw=request(port,"/view?"+urllib.parse.urlencode({"filename":filename,"subfolder":"","type":"output"}),raw=True,timeout=10)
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
                    result.update(status="completed",exit_code=0,files=[{"path":str(target.relative_to(root)),"format":"png","width":w,"height":h,"size":len(raw),"adapter":"comfyui","sha256":hashlib.sha256(raw).hexdigest(),"settings":meta}],output="Generated PNG: "+str(target.relative_to(root))+"; seed "+str(meta["seed"]))
                    return result
                if state.get("completed"):raise ValueError("ComfyUI completed without PNG output")
            time.sleep(.8)
    except (OSError,ValueError,TypeError,KeyError,IndexError) as e:
        result["output"]=str(e);result["status"]="cancelled" if cancel() else "error"
        if owns_run:stop_owned(port,prompt_id)
        return result
    finally:
        if owns_run:free_idle(port)
        result["duration"]=round(time.monotonic()-start,3)

def visual_outputs(api,pid,tid):
    """Select up to two verified PNG/JPEG outputs for actual local vision review."""
    import deliverables
    found=[]
    for f in deliverables.collect(api,pid,tid):
        if f["kind"]!="export" or not f["verified"] or not f["path"].lower().endswith((".png",".jpg",".jpeg")):continue
        p=deliverables.project_path(api,pid,f["path"])
        if not p or p.stat().st_size>MAX_IMAGE:continue
        try:
            raw=p.read_bytes();attachments.dimensions(raw)
            found.append((f["path"],base64.b64encode(raw).decode()))
        except (ValueError,OSError):continue
        if len(found)==2:break
    return found
