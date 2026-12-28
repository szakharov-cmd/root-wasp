"""Task-scoped actual outputs, not model claims or incidental QA reports."""
import json
import hashlib
import pathlib
import re
import stat
import tempfile
import shutil

FORMATS = "svg|png|jpe?g|webp|pdf|eps|ai|psd|fig|blend|zip|pck|docx|xlsx|pptx|csv|json|html|md|txt|wav|mp3|mp4"
MAX_FILES = 1000

def mode(data):
    value=data.get("output_mode","auto")
    if value not in ("auto","files"):raise ValueError("Invalid output mode")
    return value

def requested_formats(prompt):
    # Only explicit output verbs + format names. The planner handles semantic intent.
    p=prompt.lower()
    if not re.search(r"\b(?:экспорт\w*|сохран\w*|выгруз\w*|созда\w*|сгенер\w*|сдела\w*|подготов\w*|export\w*|save\w*|creat\w*|generat\w*|deliver\w*)\b",p):return []
    formats=set(re.findall(r"(?<![\w/])(?:"+FORMATS+r")(?!\w)",p))
    # "AI assistant" is not a request for an Illustrator .ai file.
    if "ai" in formats and not re.search(r"(?:\.|формат[еа]?\s+|format\s+|\bas\s+|\bв\s+)ai\b",p):formats.remove("ai")
    return sorted(formats)

def expectations(value):
    if not isinstance(value,list) or len(value)>40:raise ValueError("Expected outputs must be a list of up to 40 relative file names")
    result=[]
    for path in value:
        if not isinstance(path,str) or not path.strip() or len(path)>240 or "\x00" in path:raise ValueError("Invalid expected output")
        p=pathlib.PurePosixPath(path.strip())
        if p.is_absolute() or ".." in p.parts or not p.name or any(x.startswith(".") for x in p.parts) or "\\" in str(p):
            raise ValueError("Expected output must be a plain relative file path")
        if str(p) not in result:result.append(str(p))
    return result

def project_path(api,pid,name):
    try:
        p=api.game.path(api,api.project_repo(pid),name)
        if p.is_file() and stat.S_ISREG(p.stat().st_mode) and 0<p.stat().st_size<=api.game.MAX_GAME_BYTES:return p
    except (OSError,ValueError,TypeError):pass

def build_path(api,pid,key):
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{32}\.(pck|zip)",key):return None
    d=api.DATA/"builds"/str(pid);p=d/key
    if d.is_symlink() or d.parent.is_symlink() or p.is_symlink():return None
    if p.is_file() and p.stat().st_size>0:return p

def textual_file_valid(name,content):
    suffix=pathlib.PurePosixPath(name).suffix.lower()
    if suffix in (".png",".jpg",".jpeg",".webp",".psd",".ai",".fig",".blend",".zip",".pck",".docx",".xlsx",".pptx",".wav",".mp3",".mp4"):
        return False
    if suffix==".pdf":return content.startswith("%PDF-")
    if suffix==".eps":return content.startswith("%!PS-Adobe-") and "EPSF" in content[:100]
    if suffix==".svg":return bool(re.search(r"<svg(?:\s|/?>)",content,re.I))
    return bool(content.strip())

def collect(api,pid,tid):
    api.one("select id from tasks where project_id=? and id=? and status<>'deleted'",(pid,tid))
    rows=api.rows("select id,key,name,kind,content,agent_id,length(cast(content as blob)) size from artifacts where task_id=? and (kind in ('file','export') or key like 'saved:%') order by id desc limit ?",(tid,MAX_FILES))
    found={}
    for a in rows:
        if a["kind"]=="file":
            name=str(pathlib.PurePosixPath(a["name"]))
            key=("project",name)
            if key in found:continue
            p=project_path(api,pid,name)
            # A saved text snapshot is always downloadable; live file is verified against it.
            try:live=bool(p and p.stat().st_size==a["size"] and p.read_bytes()==a["content"].encode() and textual_file_valid(name,a["content"]))
            except OSError:live=False
            found[key]={"name":name,"kind":"project","size":a["size"],"available":a["size"]>0,"verified":live,"artifact_id":a["id"],"record_id":a["id"],"agent_id":a["agent_id"],"path":name}
        elif a["kind"]=="export":
            try:items=json.loads(a["content"])
            except (TypeError,ValueError):continue
            if not isinstance(items,list):continue
            for f in items:
                if not isinstance(f,dict) or not isinstance(f.get("path"),str):continue
                name=str(pathlib.PurePosixPath(f["path"]));key=("project",name)
                if key in found:continue
                p=project_path(api,pid,name)
                try:valid=bool(p and p.stat().st_size==f.get("size") and (not f.get("sha256") or hashlib.sha256(p.read_bytes()).hexdigest()==f["sha256"]))
                except OSError:valid=False
                found[key]={"name":name,"kind":"export","path":name,"size":f.get("size",0),"available":valid,"verified":valid,"width":f.get("width"),"height":f.get("height"),"record_id":a["id"],"agent_id":a["agent_id"],"adapter":f.get("adapter"),"text_layers":f.get("text_layers")}
        else:
            key=("artifact",a["name"])
            if key not in found:
                found[key]={"name":a["name"],"kind":"artifact","size":a["size"],"available":a["size"]>0,"verified":textual_file_valid(a["name"],a["content"]),"artifact_id":a["id"],"record_id":a["id"],"agent_id":a["agent_id"]}
    for b in api.rows("select id,filename,file_key,size from game_builds where task_id=? and project_id=? order by id desc",(tid,pid)):
        p=build_path(api,pid,b["file_key"]);ok=bool(p and p.stat().st_size==b["size"])
        found[("build",b["id"]) ]={"name":b["filename"],"kind":"build","size":b["size"],"available":ok,"verified":ok,"build_id":b["id"]}
    return list(found.values())

RASTER_EXTENSIONS=(".png",".jpg",".jpeg")
def stage_outputs(api,task,agent_id,after=0):
    """Only live, verified files recorded by this executor in this attempt."""
    return [f for f in collect(api,task["project_id"],task["id"])
            if f["verified"] and f.get("agent_id")==agent_id and f.get("record_id",0)>after]

def stage_missing(items,expected,kind):
    names={f["name"] for f in items}
    absent=[p for p in expected if p not in names]
    if kind=="image" and not any(f["kind"]=="export" and f["name"].lower().endswith(RASTER_EXTENSIONS) for f in items):
        absent.append("actual PNG/JPEG image produced by an image/export tool")
    elif kind=="files" and not items and not absent:
        absent.append("at least one actual output file")
    return absent

def missing(api,task,expected=(),require=False):
    items=collect(api,task["project_id"],task["id"])
    actual=[f["name"] for f in items if f["verified"]]
    absent=[p for p in expected if p not in actual]
    formats=[] if expected else requested_formats(task["prompt"])
    for ext in formats:
        if not any(pathlib.PurePosixPath(p).suffix.lower().lstrip(".")==ext or (ext in ("jpg","jpeg") and pathlib.PurePosixPath(p).suffix.lower() in (".jpg",".jpeg")) for p in actual):
            absent.append("*."+ext)
    if (require or task.get("output_mode")=="files" or expected or formats) and not actual and not absent:absent.append("at least one actual output file")
    return list(dict.fromkeys(absent))

def feedback(absent):
    return "Missing or unverified required output files: "+", ".join(absent)+". Create the actual files using write_file, save_artifact or the appropriate adapter; a text report is not a file."

def open_folder(api,pid,tid):
    """Materialize an independent, bounded copy of the task's downloadable results."""
    items=[x for x in collect(api,pid,tid) if x["available"]]
    if not items:raise ValueError("No downloadable task outputs")
    if len(items)>MAX_FILES or sum(x["size"] for x in items)>512*1024**2:raise ValueError("Output folder exceeds 512 MiB; download files individually")
    import repositories
    base=api.DATA/"results"/str(pid)/str(tid)
    for p in (base,base.parent,base.parent.parent):
        if p.is_symlink():raise ValueError("Unsafe output folder")
    base.mkdir(parents=True,exist_ok=True)
    dest=pathlib.Path(tempfile.mkdtemp(prefix="files-",dir=base))
    try:
        for i,x in enumerate(items,1):
            # Flat names prefixed with an ordinal avoid collisions and directory traversal.
            name=pathlib.PurePosixPath(x["name"]).name
            name=re.sub(r"[\x00-\x1f/\\]","_",name)[:160] or "file"
            target=dest/f"{i:03d}-{name}"
            if x.get("artifact_id"):
                a=api.one("select content from artifacts where task_id=? and id=?",(tid,x["artifact_id"]))
                target.write_bytes(a["content"].encode())
            elif x["kind"]=="export":
                p=project_path(api,pid,x["path"])
                if not p or p.stat().st_size!=x["size"]:raise ValueError("Export file changed")
                shutil.copyfile(p,target)
            elif x["kind"]=="build":
                b=api.one("select file_key from game_builds where task_id=? and project_id=? and id=?",(tid,pid,x["build_id"]))
                p=build_path(api,pid,b["file_key"])
                if not p or p.stat().st_size!=x["size"]:raise ValueError("Build file changed")
                shutil.copyfile(p,target)
    except Exception:
        shutil.rmtree(dest,ignore_errors=True);raise
    try:return repositories.open_path(dest)
    except (OSError,ValueError) as e:return {"requested":False,"path":str(dest),"error":str(e)}
