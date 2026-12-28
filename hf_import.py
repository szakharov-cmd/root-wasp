"""Public Hugging Face URL inspection and data-only Diffusers repositories."""
import hashlib
import json
import pathlib
import re
import shutil
import urllib.parse
import urllib.request

GIB=1024**3
PIPELINES={"StableDiffusionPipeline":"SD1","StableDiffusionXLPipeline":"SDXL","ZImagePipeline":"ZImage","Krea2Pipeline":"Krea2","Flux2KleinPipeline":"Flux2Klein"}
COMPONENTS={"UNet2DConditionModel","AutoencoderKL","AutoencoderKLQwenImage","CLIPTextModel","CLIPTextModelWithProjection","CLIPTokenizer","CLIPTokenizerFast","CLIPImageProcessor","StableDiffusionSafetyChecker","EulerDiscreteScheduler","EulerAncestralDiscreteScheduler","DDIMScheduler","DDPMScheduler","PNDMScheduler","DPMSolverMultistepScheduler","LMSDiscreteScheduler","FlowMatchEulerDiscreteScheduler","ZImageTransformer2DModel","Krea2Transformer2DModel","Flux2Transformer2DModel","AutoencoderKLFlux2","Qwen3ForCausalLM","Qwen3Model","Qwen3VLModel","Qwen2Tokenizer","Qwen2TokenizerFast","AutoTokenizer","PreTrainedTokenizerFast"}
FOLDERS={"scheduler","unet","vae","text_encoder","text_encoder_2","tokenizer","tokenizer_2","feature_extractor","safety_checker","transformer"}
def json_get(url,max_bytes=8*1024**2):
    with urllib.request.urlopen(url,timeout=20) as r:
        if not r.geturl().startswith("https://huggingface.co/"):raise ValueError("Unexpected Hugging Face redirect")
        raw=r.read(max_bytes+1)
    if len(raw)>max_bytes:raise ValueError("Hugging Face metadata too large")
    obj=json.loads(raw)
    if not isinstance(obj,dict):raise ValueError("Invalid Hugging Face metadata")
    return obj

def validate_index(index):
    cls=index.get("_class_name")
    if cls not in PIPELINES:raise ValueError("Unsupported Diffusers pipeline: "+str(cls))
    for k,v in index.items():
        if isinstance(v,list) and len(v)==2 and (v[0] is None or isinstance(v[0],str)):
            if v==[None,None]:continue
            if k not in FOLDERS or v[0] not in ("diffusers","transformers","stable_diffusion") or v[1] not in COMPONENTS:raise ValueError("Unsupported pipeline component: "+str(k))
    return cls

def manifest_for(obj,index):
    files=[];weights={}
    for s in obj.get("siblings",[]):
        name=s.get("rfilename","")
        if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9_./-]{1,240}",name) or any(x in (".","..","") for x in name.split("/")):continue
        parts=name.split("/")
        if name!="model_index.json" and (len(parts)!=2 or parts[0] not in FOLDERS or not index.get(parts[0]) or index.get(parts[0])==[None,None]):continue
        filename=parts[-1]
        is_weight=filename.endswith(".safetensors")
        if is_weight and re.search(r"\.(fp16|bf16|fp32|non_ema|ema)\.",filename):continue
        # FLUX Klein's Qwen tokenizer ships its chat template separately.
        # This one data-only template is needed for apply_chat_template. Do not
        # accept arbitrary templates or executable code from model repositories.
        chat_template=index["_class_name"]=="Flux2KleinPipeline" and name=="tokenizer/chat_template.jinja"
        if not is_weight and not chat_template and not filename.endswith((".json",".txt",".model",".tiktoken")):continue
        lfs=s.get("lfs") or {};size=lfs.get("size",s.get("size"));sha=lfs.get("sha256","");blob=s.get("blobId","")
        if not isinstance(size,int) or size<1 or size>40*GIB:raise ValueError("Missing or invalid file size: "+name)
        if is_weight and not re.fullmatch(r"[a-f0-9]{64}",sha):raise ValueError("Missing checkpoint SHA-256: "+name)
        if not is_weight and size>32*1024**2:raise ValueError("Oversized configuration file: "+name)
        if is_weight:weights[parts[0]]=weights.get(parts[0],0)+size
        files.append({"name":name,"size":size,"sha256":sha if re.fullmatch(r"[a-f0-9]{64}",sha) else "","blob":blob if re.fullmatch(r"[a-f0-9]{40}",blob) else ""})
    required={"vae","text_encoder","transformer" if index["_class_name"] in ("ZImagePipeline","Krea2Pipeline","Flux2KleinPipeline") else "unet"}
    if index.get("text_encoder_2") not in (None,[None,None]):required.add("text_encoder_2")
    if not required.issubset(weights) or not any(f["name"]=="model_index.json" for f in files):raise ValueError("Repository does not contain a complete supported unquantized safetensors pipeline")
    if index["_class_name"]=="Flux2KleinPipeline":
        template=next((f for f in files if f["name"]=="tokenizer/chat_template.jinja"),None)
        if index.get("is_distilled") is not True or not template or template["size"]>64*1024 or not (template["sha256"] or template["blob"]):
            raise ValueError("FLUX.2 Klein 4B requires the official distilled config and checksum-verified tokenizer chat template")
    if len(files)>300 or sum(f["size"] for f in files)>100*GIB:raise ValueError("Pipeline exceeds managed download limits")
    return files,weights

def memory_profile(repo,cls,files):
    """Disk bytes are not runtime bytes. Known official Z-Turbo stores its
    6B transformer in FP32, whereas our worker loads it directly in BF16.
    Other repositories remain conservatively estimated from on-disk files.
    """
    parts={}
    for f in files:
        if f["name"].endswith(".safetensors"):
            part=f["name"].split("/")[0];parts[part]=parts.get(part,0)+f["size"]
    total=sum(f["size"] for f in files)
    runtime_parts=dict(parts)
    converted=(repo.casefold()=="tongyi-mai/z-image-turbo" and cls=="ZImagePipeline"
        and 22*GIB<=parts.get("transformer",0)<=24*GIB
        and 7*GIB<=parts.get("text_encoder",0)<=8*GIB
        and not set(parts)-{"transformer","text_encoder","vae"})
    if converted:runtime_parts["transformer"]=(parts["transformer"]+1)//2
    runtime_total=total-sum(parts.values())+sum(runtime_parts.values())
    largest=max(runtime_parts.values(),default=total)
    return {"estimate":largest+3*GIB,"ram_estimate":runtime_total+(4 if converted else 3)*GIB,
            "runtime_weights":sum(runtime_parts.values()),"memory_mode":"bf16_cpu_offload" if converted else "cpu_offload"}

def hardware_ok(profile,hw):
    gpu=max((g["total"] for g in hw.get("gpus",[])),default=0)
    return bool(gpu and profile["estimate"]<=gpu and profile["ram_estimate"]<=hw.get("ram_available",0))


def inspect(api,repo):
    import model_catalog
    repo=model_catalog.hf_repo(repo)
    obj=json_get("https://huggingface.co/api/models/"+repo+"?blobs=true")
    revision=obj.get("sha","")
    result={"repo":repo,"revision":revision,"pipeline_tag":obj.get("pipeline_tag",""),"library":obj.get("library_name",""),"gated":bool(obj.get("gated") or obj.get("private")),"supported":False,"reason":"","size":0}
    siblings=obj.get("siblings",[])
    if result["gated"]:
        result["reason"]="Hugging Face requires sign-in and license acceptance for this repository. RootWasp uses public downloads only; no cloud inference or authorization is performed."
        return result
    if not re.fullmatch(r"[a-f0-9]{40}",revision):raise ValueError("Missing immutable Hugging Face revision")
    names=[s.get("rfilename","") for s in siblings]
    if "model_index.json" in names:
        try:
            index=json_get("https://huggingface.co/"+repo+"/resolve/"+revision+"/model_index.json",128*1024)
            cls=validate_index(index)
            if cls=="Flux2KleinPipeline" and repo.casefold()!="black-forest-labs/flux.2-klein-4b":raise ValueError("Only official public FLUX.2 Klein 4B is initially supported; other variants are not validated")
            files,weights=manifest_for(obj,index)
            total=sum(x["size"] for x in files)
            profile=memory_profile(repo,cls,files)
            result.update(kind="pipeline",pipeline=cls,family=PIPELINES[cls],size=total,files=files,**profile,hardware_ok=hardware_ok(profile,api.hardware()))
            if repo.casefold()=="tongyi-mai/z-image-turbo":
                result["alternative"]="https://huggingface.co/dimitribarbot/Z-Image-Turbo-BF16"
            if not result["hardware_ok"]:result["reason"]="Estimated inference RAM/VRAM exceeds available resources. Choose a smaller compatible pipeline or close other applications. Download remains blocked."
            elif profile["memory_mode"]=="bf16_cpu_offload":
                result.update(supported=True,reason="Official FP32 transformer is loaded in BF16 with CPU offload. Disk download is larger than runtime weights; memory estimates are approximate.")
            else:result.update(supported=True,reason="Compatible pipeline format; memory estimate is approximate. Images are generated locally.")
        except (ValueError,TypeError,KeyError,OSError) as e:result["reason"]=str(e)
        return result
    candidates=[s for s in siblings if isinstance(s.get("rfilename"),str) and "/" not in s["rfilename"] and s["rfilename"].endswith(".safetensors") and (s.get("lfs") or {}).get("sha256")]
    if candidates:
        result.update(kind="checkpoint",candidates=[{"file":s["rfilename"],"size":s.get("size") or s["lfs"].get("size",0)} for s in candidates],supported=True,reason="Select a full SD 1.x/SDXL checkpoint. Architecture is checked after download.")
        return result
    gguf=[n for n in names if isinstance(n,str) and n.lower().endswith(".gguf")]
    if gguf and obj.get("pipeline_tag") not in ("text-to-image","image-to-image") and not any(t in (obj.get("tags") or []) for t in ("text-to-image","image-to-image")):
        result.update(kind="gguf",supported=True,candidates=[{"file":n} for n in gguf if "/" not in n],reason="Compatible GGUF format must be supported by Ollama.")
        return result
    result["reason"]="No supported complete pipeline or checkpoint was found."
    return result

def download(api,record,files):
    import image_runtime as runtime
    import model_catalog
    target=model_catalog.model_path(api,record)
    if target.exists():
        if model_catalog.image_installed(api,record):return
        raise ValueError("Existing pipeline directory is incomplete; remove it from the model catalog first")
    target.parent.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(target.parent).free<record["size"]+GIB:raise ValueError("Not enough disk space for pipeline")
    partial=target.with_name(target.name+".partial")
    if partial.is_symlink():raise ValueError("Unsafe temporary pipeline path")
    if partial.exists():raise ValueError("Incomplete prior pipeline; remove it from the catalog first")
    partial.mkdir(mode=0o700)
    try:
        for index,f in enumerate(files):
            runtime.check(api)
            dst=partial/f["name"]
            if not dst.is_relative_to(partial) or ".." in dst.relative_to(partial).parts:raise ValueError("Invalid pipeline file path")
            dst.parent.mkdir(parents=True,exist_ok=True)
            url="https://huggingface.co/"+record["repo"]+"/resolve/"+record["revision"]+"/"+urllib.parse.quote(f["name"],safe="/")
            runtime.download(api,url,dst,f["size"],f"Pipeline {index+1}/{len(files)}: {f['name']}",f["sha256"] or None)
            if dst.stat().st_size!=f["size"]:raise ValueError("Pipeline file size mismatch")
            if f["blob"] and not f["sha256"]:
                raw=dst.read_bytes()
                if hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()!=f["blob"]:raise ValueError("Configuration checksum mismatch")
        if validate_index(json.loads((partial/"model_index.json").read_text()))!=record["family"].split(":",1)[1]:raise ValueError("Pipeline architecture changed")
        runtime.check(api);partial.rename(target)
    finally:
        if partial.exists():shutil.rmtree(partial)
