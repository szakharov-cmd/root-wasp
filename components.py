"""Known component detection and checksum-pinned private Godot installation."""
import hashlib
import json
import os
import pathlib
import platform
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile

VERSION="4.5.1"
ASSET="Godot_v4.5.1-stable_linux.x86_64.zip"
SHA256="02ec53d1cc7dbb9cc6355393c61b9ab43d1244751a124f10248a4802830788cd"
URL="https://github.com/godotengine/godot-builds/releases/download/4.5.1-stable/"+ASSET
LOCK=threading.Lock()
JOBS={}
DISCOVERY_CACHE={}

def init(c):
    if "components" not in {r[1] for r in c.execute("pragma table_info(projects)")}:
        c.execute("alter table projects add column components text not null default '{}'")

def directory(api,pid):
    base=api.DATA/"components";p=base/str(pid)
    if base.is_symlink() or p.is_symlink():raise ValueError("Unsafe component location")
    return p

def candidates(app_root,include_private=True):
    home=pathlib.Path.home()
    names=("godot4","godot","godot-mono","Godot","Godot_v4.5.1-stable_linux.x86_64")
    folders=[pathlib.Path("/usr/bin"),pathlib.Path("/usr/local/bin"),home/".local/bin",home/"bin",pathlib.Path("/opt"),pathlib.Path("/opt/godot"),home/"Applications",home/".local/share/Steam/steamapps/common/Godot Engine",home/".steam/steam/steamapps/common/Godot Engine"]
    paths=[app_root/".rootwasp/godot/godot"] if include_private else []
    paths.extend(shutil.which(x) for x in names)
    for folder in folders:
        paths.extend(folder/n for n in names)
        if folder in (home/"Applications",pathlib.Path("/opt/godot"),home/".local/share/Steam/steamapps/common/Godot Engine",home/".steam/steam/steamapps/common/Godot Engine"):
            if folder.is_dir():
                paths.extend(sorted(folder.glob("Godot_v4*linux*x86_64"))[:12])
                paths.extend(sorted(folder.glob("godot*"))[:12]);paths.extend(sorted(folder.glob("Godot*"))[:12])
    return paths

def probe(candidate):
    if not candidate:return None
    p=pathlib.Path(candidate).expanduser().resolve()
    # The sandbox can mount a native binary, not a wrapper or Flatpak/AppImage.
    if not p.is_file() or not os.access(p,os.X_OK):return None
    try:
        with p.open("rb") as f:
            header=f.read(12)
            if header[:4]!=b"\x7fELF" or header[8:10]==b"AI":return None
        v=subprocess.check_output([str(p),"--version"],text=True,timeout=4,stderr=subprocess.DEVNULL).strip()
        if v.startswith("4."):return {"path":str(p),"version":v[:100]}
    except (OSError,subprocess.SubprocessError):pass
    return None

def discover(app_root,include_private=True):
    key=(str(app_root),include_private);cached=DISCOVERY_CACHE.get(key)
    if cached and time.monotonic()-cached[0]<10:return cached[1]
    seen=set();found=[]
    for candidate in candidates(app_root,include_private):
        if not candidate:continue
        p=pathlib.Path(candidate).resolve()
        if p in seen:continue
        seen.add(p)
        item=probe(p)
        if item:found.append(item)
        if len(found)>=8:break
    DISCOVERY_CACHE[key]=(time.monotonic(),found)
    return found

def config(api,pid):
    return json.loads(api.one("select components from projects where id=?",(pid,))["components"])

def engine(api,pid):
    selected=config(api,pid).get("godot")
    if selected:
        p=directory(api,pid)/"godot" if selected.get("mode")=="private" else selected.get("path")
        match=probe(p)
        return (pathlib.Path(match["path"]),match["version"]) if match else (None,None)
    import game
    return game.engine(api.ROOT)

def status(api,pid):
    import runner
    binary,version=engine(api,pid)
    with LOCK:job=dict(JOBS.get((str(api.DATA),pid),{}))
    found=discover(api.ROOT)
    flatpak=shutil.which("flatpak")
    flatpak_found=False
    if flatpak:
        try:flatpak_found=subprocess.run([flatpak,"info","org.godotengine.Godot"],capture_output=True,timeout=3).returncode==0
        except (OSError,subprocess.SubprocessError):pass
    return {"installed":bool(binary),"path":str(binary) if binary else None,"version":version,"sandbox":runner.status()["installed"],"candidates":found,"selection":config(api,pid).get("godot",{}),"job":job,"flatpak":flatpak_found,"can_install":platform.machine()=="x86_64"}

def select(api,pid,data):
    import game,project_env
    project_env.require(api,pid,"godot")
    game.require_idle(api,pid)
    mode=data.get("mode")
    key=(str(api.DATA),pid)
    with LOCK:
        if JOBS.get(key,{}).get("status")=="running":raise ValueError("Godot is being installed")
    if mode=="global":
        value=data.get("path")
        if not isinstance(value,str) or not pathlib.Path(value).expanduser().is_absolute():raise ValueError("Choose an absolute Godot executable path")
        p=pathlib.Path(value).expanduser().resolve()
        if p.is_relative_to(api.DATA.resolve()):raise ValueError("Do not execute binaries from project files")
        # Only user-confirmed native executable; no agent access to component selection.
        item=probe(p)
        if not item:raise ValueError("Not a native Godot 4 executable. AppImage/Flatpak wrappers are not supported by the sandbox.")
        cfg=config(api,pid);cfg["godot"]={"mode":"global","path":item["path"]}
        api.execute("update projects set components=? where id=?",(json.dumps(cfg),pid))
        return {"status":"ready"}
    if mode!="private":raise ValueError("Unknown component option")
    if platform.machine()!="x86_64":raise ValueError("Private Godot download is x86_64 only")
    dest=directory(api,pid)
    with LOCK:JOBS[key]={"status":"running","message":"Downloading Godot "+VERSION}
    def worker():
        try:
            dest.mkdir(parents=True,exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="download-",dir=dest) as tmp:
                temp=pathlib.Path(tmp);archive=temp/"godot.zip"
                with urllib.request.urlopen(URL,timeout=30) as r, archive.open("wb") as out:
                    total=0;digest=hashlib.sha256()
                    while True:
                        chunk=r.read(1024*1024)
                        if not chunk:break
                        total+=len(chunk)
                        if total>128*1024**2:raise ValueError("Godot download too large")
                        digest.update(chunk);out.write(chunk)
                        with LOCK:JOBS[key]={"status":"running","message":"Downloaded "+str(total//1024**2)+" MiB"}
                if digest.hexdigest()!=SHA256:raise ValueError("Godot checksum mismatch")
                expected="Godot_v4.5.1-stable_linux.x86_64";binary=temp/"godot"
                with zipfile.ZipFile(archive) as z, z.open(expected) as src,binary.open("wb") as out:shutil.copyfileobj(src,out)
                binary.chmod(0o755)
                if not probe(binary):raise ValueError("Downloaded engine failed version verification")
                # Refuse to attach to a removed project.
                if api.one("select deleted from projects where id=?",(pid,))["deleted"]!=0:raise ValueError("Project was deleted")
                os.replace(binary,dest/"godot")
                cfg=config(api,pid);cfg["godot"]={"mode":"private"}
                api.execute("update projects set components=? where id=?",(json.dumps(cfg),pid))
            with LOCK:JOBS[key]={"status":"ready","message":"Godot installed"}
        except Exception as e:
            with LOCK:JOBS[key]={"status":"error","message":str(e)[:500]}
    threading.Thread(target=worker,daemon=True).start()
    return {"status":"running"}

def busy(api,pid):
    import image_runtime
    with LOCK:godot_busy=JOBS.get((str(api.DATA),pid),{}).get("status")=="running"
    import model_catalog
    return godot_busy or model_catalog.busy(api) or (image_runtime.busy(api) and image_runtime.owner(api) in (None,pid))
