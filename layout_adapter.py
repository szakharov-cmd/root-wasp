"""Deterministic, editable text layers over actual artwork. No model or shell."""
import base64
import hashlib
import json
import math
import os
import pathlib
import re
import tempfile
import time
import xml.etree.ElementTree as ET

import attachments
import game
import vector_adapter

NS="http://www.w3.org/2000/svg"
XLINK="http://www.w3.org/1999/xlink"
ET.register_namespace("",NS)
ET.register_namespace("xlink",XLINK)
MAX_LAYERS=32
MAX_BACKGROUND=5*1024**2
FONTS=("sans-serif","serif","monospace","DejaVu Sans","DejaVu Serif","Liberation Sans","Liberation Serif")

def status(api,pid):
    return {"installed":True,"version":"SVG text layers","setup_hint":"Built-in SVG compositor. No additional runtime. Inkscape is optional for PNG/PDF export."}

def number(layer,key,low,high,default=None):
    value=layer.get(key,default)
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
        raise ValueError("Invalid text layer "+key)
    return value

def clean_layer(layer,w,h):
    if not isinstance(layer,dict) or set(layer)-{"text","x","y","size","color","font","weight","anchor","line_height"}:
        raise ValueError("Invalid text layer fields")
    text=layer.get("text")
    if not isinstance(text,str) or not text.strip() or len(text)>1000 or len(text.splitlines())>12 or any(ord(c)<32 and c!="\n" for c in text):
        raise ValueError("Text layer must contain 1–1000 characters and up to 12 lines")
    x=number(layer,"x",0,w);y=number(layer,"y",0,h);size=number(layer,"size",8,min(w,h))
    line_height=number(layer,"line_height",1,2.5,1.2)
    if y+(len(text.split("\n"))-1)*size*line_height>h:raise ValueError("Text layer extends below canvas")
    color=layer.get("color","#ffffff");font=layer.get("font","sans-serif");weight=layer.get("weight","normal");anchor=layer.get("anchor","start")
    if not isinstance(color,str) or not re.fullmatch(r"#[a-fA-F0-9]{6}",color):raise ValueError("Use #RRGGBB text color")
    if font not in FONTS or weight not in ("normal","bold") or anchor not in ("start","middle","end"):raise ValueError("Unsupported font, weight or anchor")
    return {"text":text,"x":x,"y":y,"size":size,"color":color,"font":font,"weight":weight,"anchor":anchor,"line_height":line_height}

def create_svg(raw,layers):
    if not raw or len(raw)>MAX_BACKGROUND:raise ValueError("Background must be a PNG/JPEG up to 5 MiB")
    mime,w,h=attachments.dimensions(raw)
    if not isinstance(layers,list) or not 1<=len(layers)<=MAX_LAYERS:raise ValueError("Provide 1–32 text layers")
    layers=[clean_layer(layer,w,h) for layer in layers]
    root=ET.Element("{"+NS+"}svg",{"width":str(w),"height":str(h),"viewBox":f"0 0 {w} {h}","version":"1.1"})
    background=ET.SubElement(root,"{"+NS+"}g",{"id":"artwork"})
    ET.SubElement(background,"{"+NS+"}image",{"id":"background","width":str(w),"height":str(h),"{"+XLINK+"}href":"data:"+mime+";base64,"+base64.b64encode(raw).decode()})
    group=ET.SubElement(root,"{"+NS+"}g",{"id":"editable-text"})
    for i,layer in enumerate(layers,1):
        node=ET.SubElement(group,"{"+NS+"}text",{"id":f"text-{i}","x":str(layer["x"]),"y":str(layer["y"]),"font-family":layer["font"],"font-size":str(layer["size"]),"font-weight":layer["weight"],"fill":layer["color"],"text-anchor":layer["anchor"],"{http://www.w3.org/XML/1998/namespace}space":"preserve"})
        for j,line in enumerate(layer["text"].split("\n")):
            span=ET.SubElement(node,"{"+NS+"}tspan",{"x":str(layer["x"]),"dy":str(0 if j==0 else layer["size"]*layer["line_height"])})
            span.text=line
    xml=ET.tostring(root,encoding="utf-8",xml_declaration=True)
    if len(xml)>vector_adapter.MAX_SVG:raise ValueError("Composed SVG exceeds 8 MiB")
    try:ET.fromstring(xml)
    except ET.ParseError as e:raise ValueError("Invalid Unicode/XML in text layer") from e
    return xml,w,h,layers

def previous_digest(api,tid,target,root,replace):
    if not target.exists():return None
    if replace is not True or not target.is_file() or target.stat().st_size>vector_adapter.MAX_SVG:raise ValueError("Choose a new SVG path or replace an unchanged layout from this task")
    rel=str(target.relative_to(root));digest=hashlib.sha256(target.read_bytes()).hexdigest()
    for a in api.rows("select content from artifacts where task_id=? and kind='export' order by id desc",(tid,)):
        for f in json.loads(a["content"]):
            if f.get("path")==rel:
                if f.get("adapter")=="layout" and f.get("sha256")==digest:return digest
                raise ValueError("Existing layout changed or belongs to another operation")
    raise ValueError("Only a recorded layout created by this task may be replaced")

def inspect_svg(source):
    raw,geometry=vector_adapter.svg_data(source)
    root=ET.fromstring(raw);layers=[]
    for node in root.iter("{"+NS+"}text"):
        spans=node.findall("{"+NS+"}tspan")
        value="\n".join("".join(x.itertext()) for x in spans) if spans else "".join(node.itertext())
        if len(layers)>=MAX_LAYERS or len(value)>1000:raise ValueError("Too many text layers or text too long")
        layers.append({"text":value,"x":node.get("x"),"y":node.get("y"),"font":node.get("font-family"),"size":node.get("font-size")})
    return {"geometry":geometry,"text_layers":layers,"has_embedded_background":any(n.get("{"+XLINK+"}href","").startswith("data:image/") for n in root.iter("{"+NS+"}image"))}

def execute(api,pid,tool,args,permissions,deadline,cancel,*,tid):
    start=time.monotonic();result={"status":"error","exit_code":None,"test_count":0,"output":""}
    try:
        if cancel() or (deadline is not None and time.monotonic()>=deadline):raise ValueError("Layout operation cancelled or timed out")
        root=api.project_repo(pid);source=game.path(api,root,args["source"])
        if tool=="inspect_layout":
            if source.suffix.lower()!=".svg":raise ValueError("Choose an actual SVG layout")
            info=inspect_svg(source)
            result.update(status="completed",exit_code=0,metadata=info,output=json.dumps(info,ensure_ascii=False))
        elif tool=="compose_layout":
            root=game.managed(api,pid);target=game.path(api,root,args["output"])
            if target.suffix.lower()!=".svg" or not source.is_file() or source.stat().st_size>MAX_BACKGROUND:raise ValueError("Choose an existing small PNG/JPEG and relative SVG output")
            background=source.read_bytes()
            if target.exists() and args.get("replace") is not True and api.one("select mode from tasks where id=?",(tid,))["mode"]=="workflow":
                previous_digest(api,tid,target,root,True)
                doc=ET.fromstring(target.read_bytes())
                embedded=next((x.get("{"+XLINK+"}href","") for x in doc.iter("{"+NS+"}image")),"")
                original=base64.b64decode(embedded.split(",",1)[1]) if embedded.startswith("data:image/") and "," in embedded else b""
                if original==background:
                    result.update(status="completed",exit_code=0,reused=True,output="Already composed and verified in this task: "+str(target.relative_to(root))+". Reuse it unless a revision is required.",duration=round(time.monotonic()-start,3))
                    return result
                # A repaired upstream background needs a new composition.
                args={**args,"replace":True}
            old=previous_digest(api,tid,target,root,args.get("replace"))
            raw,w,h,layers=create_svg(background,args["layers"])
            if cancel() or (deadline is not None and time.monotonic()>=deadline):raise ValueError("Layout operation cancelled or timed out")
            target=game.path(api,root,args["output"]);target.parent.mkdir(parents=True,exist_ok=True)
            if old:
                if previous_digest(api,tid,target,root,True)!=old:raise ValueError("Layout changed during composition")
                fd,tmp=tempfile.mkstemp(prefix=".rootwasp-layout-",dir=target.parent)
                try:
                    with os.fdopen(fd,"wb") as stream:stream.write(raw)
                    os.replace(tmp,target)
                finally:pathlib.Path(tmp).unlink(missing_ok=True)
            else:
                fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
                try:
                    with os.fdopen(fd,"wb") as stream:stream.write(raw)
                except Exception:target.unlink(missing_ok=True);raise
            result.update(status="completed",exit_code=0,files=[{"path":str(target.relative_to(root)),"format":"svg","width":w,"height":h,"size":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),"adapter":"layout","source_sha256":hashlib.sha256(background).hexdigest(),"text_layers":[x["text"] for x in layers]}],
                output=f"Saved editable SVG layout {target.relative_to(root)}; {len(layers)} actual text layers.")
        else:raise ValueError("Unknown layout operation")
    except (OSError,ValueError,TypeError,KeyError,OverflowError) as e:
        result["output"]=str(e);result["status"]="cancelled" if cancel() else "error"
    result["duration"]=round(time.monotonic()-start,3)
    return result
