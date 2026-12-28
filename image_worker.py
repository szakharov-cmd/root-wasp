"""Trusted direct inference entry point. Never imports project code."""
import json
import pathlib
import sys

CONFIGS={
    "SDXL":("stabilityai/stable-diffusion-xl-base-1.0","be17f496d3a1ed63ceb853ba0e0a53fcf2516fbe"),
    "SD1":("stable-diffusion-v1-5/stable-diffusion-v1-5","main"),
}

def prepare(root):
    from huggingface_hub import snapshot_download
    for family,(repo,revision) in CONFIGS.items():
        snapshot_download(repo_id=repo,revision=revision,local_dir=root/family,allow_patterns=[
            "model_index.json","scheduler/*.json","unet/config.json","vae/config.json",
            "text_encoder/config.json","text_encoder_2/config.json","tokenizer/*.json","tokenizer/*.txt",
            "tokenizer_2/*.json","tokenizer_2/*.txt","feature_extractor/*.json"])

def generate_once(spec,force_sequential=False):
    import torch
    from PIL import Image, ImageOps
    from diffusers import StableDiffusionPipeline,StableDiffusionImg2ImgPipeline,StableDiffusionXLPipeline,StableDiffusionXLImg2ImgPipeline,EulerDiscreteScheduler
    req=json.loads(spec.read_text())
    family=req["family"];meta=req["settings"];reference=req.get("reference")
    if family not in CONFIGS and not family.startswith("pipeline:"):raise ValueError("Unsupported checkpoint architecture")
    if not torch.cuda.is_available():raise RuntimeError("CUDA unavailable")
    classes={"SDXL":(StableDiffusionXLPipeline,StableDiffusionXLImg2ImgPipeline),"SD1":(StableDiffusionPipeline,StableDiffusionImg2ImgPipeline)}
    if family.startswith("pipeline:"):
        import diffusers
        cls_name=family.split(":",1)[1]
        if cls_name not in ("StableDiffusionPipeline","StableDiffusionXLPipeline","ZImagePipeline","Krea2Pipeline","Flux2KleinPipeline"):raise ValueError("Unsupported pipeline")
        if reference and cls_name in ("ZImagePipeline","Krea2Pipeline"):raise ValueError("Text-to-image only")
        cls=getattr(diffusers,cls_name)
        kwargs={"local_files_only":True,"torch_dtype":torch.bfloat16 if cls_name in ("ZImagePipeline","Krea2Pipeline","Flux2KleinPipeline") else torch.float16,"use_safetensors":True,"low_cpu_mem_usage":True}
        if cls_name=="StableDiffusionPipeline":kwargs.update(safety_checker=None,feature_extractor=None,requires_safety_checker=False)
        pipe=cls.from_pretrained(req["checkpoint"],**kwargs)
        if reference and cls_name!="Flux2KleinPipeline":
            img_cls=StableDiffusionXLImg2ImgPipeline if cls_name=="StableDiffusionXLPipeline" else StableDiffusionImg2ImgPipeline
            pipe=img_cls.from_pipe(pipe)
    else:
        cls=classes[family][bool(reference)]
        kwargs={"config":str(pathlib.Path(req["config"])/family),"local_files_only":True,"torch_dtype":torch.float16}
        if family=="SD1":kwargs.update(safety_checker=None,feature_extractor=None,requires_safety_checker=False)
        pipe=cls.from_single_file(req["checkpoint"],**kwargs)
        pipe.scheduler=EulerDiscreteScheduler.from_config(pipe.scheduler.config)
    policy=req.get("performance",{})
    sequential=force_sequential
    components=[getattr(pipe,name,None) for name in ("transformer","unet","text_encoder","text_encoder_2","vae")]
    sizes=[sum(p.numel()*p.element_size() for p in module.parameters()) for module in components if module is not None and hasattr(module,"parameters")]
    if sizes:
        free,_=torch.cuda.mem_get_info()
        sequential=sequential or free<max(sizes)+policy.get("reserve_bytes",3*1024**3)
    if policy.get("mode")=="background":sequential=True
    if sequential:pipe.enable_sequential_cpu_offload()
    else:pipe.enable_model_cpu_offload()
    if hasattr(pipe.vae,"enable_tiling"):pipe.vae.enable_tiling()
    args={"prompt":meta["prompt"],"negative_prompt":meta["negative"],"num_inference_steps":meta["steps"],"guidance_scale":meta["cfg"],"generator":torch.Generator(device="cpu").manual_seed(meta["seed"])}
    if family=="pipeline:Flux2KleinPipeline":
        args.pop("negative_prompt",None)
        if meta["negative"]:args["prompt"]+=". Avoid: "+meta["negative"]
        args.update(width=meta["width"],height=meta["height"])
        if reference:
            with Image.open(reference) as im:args["image"]=im.convert("RGB").copy()
    elif reference:
        with Image.open(reference) as im:args["image"]=ImageOps.fit(im.convert("RGB"),(meta["width"],meta["height"]),method=Image.Resampling.LANCZOS)
        args["strength"]=meta["denoise"]
    else:args.update(width=meta["width"],height=meta["height"])
    with torch.inference_mode():image=pipe(**args).images[0]
    image.save(spec.parent/"result.png",format="PNG")

def generate(spec):
    import gc
    import torch
    retry=False
    try:
        generate_once(spec)
    except torch.cuda.OutOfMemoryError:
        retry=True
    if retry:
        # Leave the exception scope so the previous pipeline is released.
        gc.collect();torch.cuda.empty_cache()
        generate_once(spec,force_sequential=True)

if __name__=="__main__":
    if len(sys.argv)!=3:raise SystemExit("Expected prepare or generate and a local path")
    path=pathlib.Path(sys.argv[2])
    if sys.argv[1]=="prepare":prepare(path)
    elif sys.argv[1]=="generate":generate(path)
    else:raise SystemExit("Unknown worker command")
