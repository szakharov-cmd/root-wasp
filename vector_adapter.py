"""Inkscape CLI adapter: self-contained, original/user-supplied SVG to PNG/PDF/EPS."""
import json
import hashlib
import os
import pathlib
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import runner
import game
import components

MAX_SVG=8*1024**2
MAX_OUTPUT=32*1024**2
MAX_PIXELS=32*1024**2
FORMATS=("png","pdf","eps")

def probe(path):
    if not path:return None
    p=pathlib.Path(path).expanduser().resolve()
    if not p.is_file() or not os.access(p,os.X_OK):return None
    try:
        with p.open("rb") as f:header=f.read(12)
        if header[:4]!=b"\x7fELF" or header[8:10]==b"AI":return None
        version=subprocess.check_output([str(p),"--version"],text=True,timeout=4,stderr=subprocess.DEVNULL).strip()
        if re.match(r"^Inkscape 1\.",version):return {"path":str(p),"version":version[:160]}
    except (OSError,subprocess.SubprocessError):pass
    return None

def discover():
    found=[];seen=set()
    for path in (shutil.which("inkscape"),"/usr/bin/inkscape","/usr/local/bin/inkscape",pathlib.Path.home()/".local/bin/inkscape"):
        if not path:continue
        p=pathlib.Path(path).resolve()
        if p in seen:continue
        seen.add(p)
        item=probe(p)
        if item:found.append(item)
    return found

def selected(api,pid):
    cfg=components.config(api,pid).get("inkscape")
    return probe(cfg.get("path")) if cfg else next(iter(discover()),None)

def status(api,pid):
    item=selected(api,pid)
    return {"installed":bool(item),"path":item["path"] if item else None,"version":item["version"] if item else None,
            "sandbox":runner.status()["installed"],"candidates":discover(),"selection":components.config(api,pid).get("inkscape",{}),
            "can_install":False,"formats":list(FORMATS),"setup_hint":"Use native Inkscape 1.x installed by your Linux package manager. Private installers are not yet provided."}

def configure(api,pid,data):
    if data.get("mode")!="global":raise ValueError("Only a native global Inkscape is supported")
    game.require_idle(api,pid)
    path=data.get("path")
    if not isinstance(path,str) or not pathlib.Path(path).expanduser().is_absolute():raise ValueError("Choose an absolute Inkscape executable path")
    path=pathlib.Path(path).expanduser().resolve()
    if path.is_relative_to(api.DATA.resolve()):raise ValueError("Do not select executables from project files")
    item=probe(path)
    if not item:raise ValueError("Not a native Inkscape 1.x executable")
    cfg=components.config(api,pid);cfg["inkscape"]={"mode":"global","path":item["path"]}
    api.execute("update projects set components=? where id=?",(json.dumps(cfg),pid))
    return {"status":"ready"}

def svg_data(path):
    with path.open("rb") as f:raw=f.read(MAX_SVG+1)
    if not raw or len(raw)>MAX_SVG:raise ValueError("SVG must be nonempty and at most 8 MiB")
    try:text=raw.decode("utf-8")
    except UnicodeError:raise ValueError("Use UTF-8 SVG")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b",text,re.I):raise ValueError("SVG DTD and entities are not permitted")
    try:root=ET.fromstring(text)
    except ET.ParseError as e:raise ValueError("Invalid SVG XML: "+str(e))
    if root.tag!="{http://www.w3.org/2000/svg}svg":raise ValueError("Expected an SVG document")
    count=0
    for element in root.iter():
        count+=1
        if count>30000:raise ValueError("SVG contains too many elements")
        if element.tag.split("}")[-1].lower() in ("script","foreignobject"):raise ValueError("Active SVG content is not permitted")
        for key,value in element.attrib.items():
            name=key.split("}")[-1].lower()
            if name.startswith("on"):raise ValueError("SVG event handlers are not permitted")
            if name in ("href","src") and value and not (value.startswith("#") or re.match(r"^data:image/(?:png|jpeg|webp);base64,",value,re.I)):
                raise ValueError("Only self-contained SVGs: embed raster assets or use internal references")
    return raw,{"width":root.get("width"),"height":root.get("height"),"viewBox":root.get("viewBox"),"elements":count}

def integer(args,key,low,high,default=None):
    val=args.get(key,default)
    if val is None:return None
    if isinstance(val,bool) or not isinstance(val,int) or not low<=val<=high:raise ValueError(f"{key} must be an integer {low}–{high}")
    return val

def export_options(args,format):
    area=args.get("area","page")
    if area not in ("page","drawing"):raise ValueError("Invalid export area")
    dpi=integer(args,"dpi",36,600,96)
    width=integer(args,"width",1,8192);height=integer(args,"height",1,8192)
    if width and height and width*height>MAX_PIXELS:raise ValueError("Export exceeds pixel limit")
    if format!="png" and any(k in args for k in ("width","height","background","opacity")):raise ValueError("Pixel dimensions and background apply to PNG only")
    if format=="png" and any(k in args for k in ("pdf_version","text_to_path")):raise ValueError("Vector options apply to PDF or EPS only")
    if "pdf_version" in args and format!="pdf":raise ValueError("PDF version applies to PDF only")
    opts=["--export-area-"+area,"--export-dpi="+str(dpi)]
    if format=="png":
        if width:opts.append("--export-width="+str(width))
        elif height:opts.append("--export-height="+str(height))
        color=args.get("background")
        if color is not None:
            if not isinstance(color,str) or not re.fullmatch(r"#[0-9a-fA-F]{6}",color):raise ValueError("Background must be a #RRGGBB color")
            opts.append("--export-background="+color)
        opacity=args.get("opacity",1 if color else 0)
        if isinstance(opacity,bool) or not isinstance(opacity,(int,float)) or not 0<=opacity<=1:raise ValueError("Opacity must be 0–1")
        opts.append("--export-background-opacity="+str(opacity))
    else:
        convert=args.get("text_to_path",False)
        if not isinstance(convert,bool):raise ValueError("text_to_path must be boolean")
        if convert:opts.append("--export-text-to-path")
        if format=="pdf":
            v=args.get("pdf_version","1.5")
            if v not in ("1.4","1.5"):raise ValueError("PDF version must be 1.4 or 1.5")
            opts.append("--export-pdf-version="+v)
    return opts

def command(bwrap,binary,source,output,argv):
    # Reuse the runner's no-network, read-only /usr mount and isolated home.
    # No project source tree is mounted, just the validated SVG.
    cmd=runner.command(bwrap,source,source,[])
    index=cmd.index("--chdir")
    if pathlib.Path("/etc/fonts").is_dir():cmd[index:index]=["--ro-bind","/etc/fonts","/etc/fonts"];index=cmd.index("--chdir")
    cmd[index:index]=["--ro-bind",str(binary),"/engine/inkscape","--bind",str(output),"/output"]
    index=cmd.index("--")
    return cmd[:index+1]+["/engine/inkscape",*argv]

def validate_output(path,fmt,args):
    if path.is_symlink() or not path.is_file() or not stat.S_ISREG(path.stat().st_mode):raise ValueError("No regular export created")
    size=path.stat().st_size
    if not 0<size<=MAX_OUTPUT:raise ValueError("Export size exceeds limit")
    with path.open("rb") as f:head=f.read(32)
    info={"size":size,"format":fmt}
    if fmt=="png":
        if head[:8]!=b"\x89PNG\r\n\x1a\n" or head[12:16]!=b"IHDR":raise ValueError("Invalid PNG output")
        w,h=struct.unpack(">II",head[16:24])
        if not w or not h or w>8192 or h>8192 or w*h>MAX_PIXELS:raise ValueError("PNG dimensions exceed limits")
        if any(args.get(k) is not None and args[k]!=v for k,v in (("width",w),("height",h))):raise ValueError(f"Exported {w}x{h}; requested dimensions do not match page aspect ratio")
        info.update(width=w,height=h)
    elif fmt=="pdf":
        if not head.startswith(b"%PDF-"):raise ValueError("Invalid PDF output")
        requested=args.get("pdf_version","1.5")
        if not head.startswith(("%PDF-"+requested).encode()):raise ValueError("PDF version does not match request")
        info["pdf_version"]=requested
    elif not head.startswith(b"%!PS-Adobe-") or b"EPSF" not in head:raise ValueError("Invalid EPS output")
    return info

def execute(api,pid,tool,args,permissions,deadline,cancel,*,tid=None):
    start=time.monotonic();result={"tool":tool,"status":"error","exit_code":None,"test_count":0,"output":""}
    try:
        root=api.project_repo(pid)
        source=api.path_for(root,args["source"])
        if source.suffix.lower()!=".svg" or not source.is_file():raise ValueError("Choose an SVG file in the project")
        raw,geometry=svg_data(source)
        target=None;fmt=None;old_digest=None;source_digest=hashlib.sha256(raw).hexdigest()
        if tool=="inkscape_export":
            root=game.managed(api,pid)
            target=api.path_for(root,args["output"])
            fmt=args.get("format")
            if fmt not in FORMATS or target.suffix.lower()!="."+fmt:raise ValueError("Output extension must match PNG, PDF or EPS")
            if target.exists():
                if tid is None or api.one("select mode from tasks where id=?",(tid,))["mode"]!="workflow" or not target.is_file() or target.stat().st_size>MAX_OUTPUT:
                    raise ValueError("Output already exists; choose a different filename")
                digest=hashlib.sha256(target.read_bytes()).hexdigest();rel=str(target.relative_to(root))
                record=None
                for a in api.rows("select content from artifacts where task_id=? and kind='export' order by id desc",(tid,)):
                    record=next((f for f in json.loads(a["content"]) if f.get("path")==rel),None)
                    if record is not None:break
                if not record or record.get("adapter")!="inkscape" or record.get("sha256")!=digest:
                    raise ValueError("Existing export is not an unchanged output from this task; choose a new path")
                settings={k:v for k,v in args.items() if k not in ("source","output","format","replace")}
                if args.get("replace") is not True and record.get("source_sha256")==source_digest and record.get("settings")==settings:
                    return {**result,"status":"completed","exit_code":0,"reused":True,"duration":round(time.monotonic()-start,3),"output":"Already exported and verified: "+rel}
                old_digest=digest
            opts=export_options(args,fmt)
        elif tool!="inkscape_inspect":raise ValueError("Unknown Inkscape operation")
        engine=selected(api,pid);bwrap=shutil.which("bwrap")
        if not engine:raise ValueError("Inkscape 1.x unavailable; select a native installation in project adapters")
        if not bwrap:raise ValueError("Bubblewrap unavailable; no host fallback")
        timeout=min(60,deadline-time.monotonic()) if deadline is not None else 60
        if timeout<=0:raise ValueError("Time budget exhausted")
        with tempfile.TemporaryDirectory(prefix="rootwasp-vector-") as temp:
            inp=pathlib.Path(temp,"input");inp.mkdir();out=pathlib.Path(temp,"output");out.mkdir()
            (inp/"source.svg").write_bytes(raw)
            argv=["/workspace/source.svg","--query-all"] if not target else ["/workspace/source.svg",*opts,"--export-type="+fmt,"--export-filename=/output/result."+fmt]
            threads=runner.uid_threads();limit=runner.process_limit(threads,runner.resource.getrlimit(runner.resource.RLIMIT_NPROC)[0])
            if limit<threads+8:raise ValueError("Insufficient process limit for renderer")
            limits=runner.LIMITS.replace("RLIMIT_CPU, 30","RLIMIT_CPU, 60").replace("RLIMIT_AS, 1024**3","RLIMIT_AS, 3*1024**3").replace("RLIMIT_FSIZE, 1024**2","RLIMIT_FSIZE, 32*1024**2").replace("RLIMIT_NOFILE, 64","RLIMIT_NOFILE, 256")
            with tempfile.TemporaryFile() as logs:
                proc=subprocess.Popen([sys.executable,"-I","-S","-c",limits,str(limit),*command(bwrap,engine["path"],inp,out,argv)],stdin=subprocess.DEVNULL,stdout=logs,stderr=subprocess.STDOUT,start_new_session=True,env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
                end=time.monotonic()+timeout
                try:
                    while True:
                        try:result["exit_code"]=proc.wait(timeout=.25);break
                        except subprocess.TimeoutExpired:
                            if cancel():result["status"]="cancelled";break
                            if time.monotonic()>=end:result["status"]="timeout";break
                finally:
                    if proc.poll() is None:
                        try:os.killpg(proc.pid,signal.SIGKILL)
                        except ProcessLookupError:pass
                        proc.wait()
                logs.seek(0);result["output"]=logs.read(12000).decode("utf-8","replace")
            if result["status"] in ("cancelled","timeout"):return result|{"duration":round(time.monotonic()-start,3)}
            if result["exit_code"]!=0:
                result["status"]="error" if result["output"].startswith("bwrap:") else "failed"
                if result["status"]=="error":result["output"]+="\nSandbox unavailable; no host fallback."
            else:
                result["metadata"]=geometry
                if target:
                    candidate=out/("result."+fmt)
                    metadata=validate_output(candidate,fmt,args)
                    if cancel():raise ValueError("Operation cancelled before saving output")
                    target=api.path_for(root,args["output"]);target.parent.mkdir(parents=True,exist_ok=True)
                    if old_digest:
                        if not target.is_file() or target.stat().st_size>MAX_OUTPUT or hashlib.sha256(target.read_bytes()).hexdigest()!=old_digest:raise ValueError("Original export changed during rendering")
                        fd,tmp=tempfile.mkstemp(prefix=".rootwasp-vector-",dir=target.parent)
                        try:
                            with os.fdopen(fd,"wb") as dst,candidate.open("rb") as src:shutil.copyfileobj(src,dst)
                            os.replace(tmp,target)
                        finally:pathlib.Path(tmp).unlink(missing_ok=True)
                    else:
                        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
                        try:
                            with os.fdopen(fd,"wb") as dst,candidate.open("rb") as src:shutil.copyfileobj(src,dst)
                        except Exception:target.unlink(missing_ok=True);raise
                    metadata["settings"]={k:v for k,v in args.items() if k not in ("source","output","format","replace")}
                    metadata["source"]=str(source.relative_to(root))
                    metadata["source_sha256"]=source_digest
                    metadata["sha256"]=hashlib.sha256(target.read_bytes()).hexdigest()
                    metadata["adapter"]="inkscape"
                    result["files"]=[{"path":str(target.relative_to(root)),**metadata}]
                    result["output"]+="\nExport verified: "+json.dumps(result["files"][0])
                else:result["output"]="SVG geometry: "+json.dumps(geometry)+"\nObject bounds:\n"+result["output"]
                result["status"]="completed"
    except (OSError,ValueError,TypeError,KeyError) as e:
        result["status"]="error";result["output"]+=(("\n" if result["output"] else "")+str(e))
    result["duration"]=round(time.monotonic()-start,3)
    return result
