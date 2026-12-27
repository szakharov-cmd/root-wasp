"""Managed workspace paths, import detection, archives and safe repository moves."""
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
import runner

def name(value):
    value=re.sub(r'[^\w.-]+','-',str(value).strip(),flags=re.UNICODE).strip('.-')[:80]
    return value or "project"

def parent(api,pid):
    base=api.DATA/"repos"
    p=base/str(pid)
    if base.is_symlink() or p.is_symlink():raise ValueError("Unsafe workspace path")
    return p

def desired(api,pid):
    p=api.one("select name,repo_name from projects where id=?",(pid,))
    return parent(api,pid)/name(p["repo_name"] or p["name"])

def allocate(api,pid):
    dest=desired(api,pid)
    dest.parent.mkdir(exist_ok=True)
    if (dest.parent/".git").exists() or dest.exists() or dest.is_symlink():raise ValueError("Managed directory already exists")
    return dest

def is_managed(api,pid,root):
    try:
        base=parent(api,pid)
        root=pathlib.Path(root)
        # Existing installations used the ID directory itself.
        return not root.is_symlink() and (root==base or root.parent==base) and root.is_dir()
    except (ValueError,OSError):return False

def rename(api,pid,new):
    import game
    game.require_idle(api,pid)
    new=name(new)
    obj=api.one("select repo from projects where id=?",(pid,))
    if not obj["repo"]:
        api.execute("update projects set repo_name=? where id=?",(new,pid));return {"name":new}
    root=pathlib.Path(obj["repo"])
    if not is_managed(api,pid,root):raise ValueError("Import a managed copy before renaming a repository")
    base=parent(api,pid);dest=base/new
    if root==dest:return {"path":str(root),"name":new}
    if root!=base and (dest.exists() or dest.is_symlink()):raise ValueError("Repository name already exists")
    if root==base:
        # Legacy layout: move aside atomically, create namespace and move back under it.
        stage_dir=pathlib.Path(tempfile.mkdtemp(prefix=".rename-",dir=base.parent))
        stage=stage_dir/"repo"
        root.rename(stage)
        try:
            base.mkdir();stage.rename(dest)
            try:api.execute("update projects set repo=?,repo_name=? where id=?",(str(dest),new,pid))
            except Exception:dest.rename(stage);raise
        except Exception:
            # Never recursively clean up a staging directory that may contain the only copy.
            try:
                if base.exists():base.rmdir()
                stage.rename(root)
            except OSError as e:raise ValueError("Rename rollback failed. Repository may be at "+str(stage)+"; inspect it before retrying") from e
            raise
        finally:
            if stage_dir.exists() and not any(stage_dir.iterdir()):stage_dir.rmdir()
    else:
        root.rename(dest)
        try:api.execute("update projects set repo=?,repo_name=? where id=?",(str(dest),new,pid))
        except Exception:dest.rename(root);raise
    return {"path":str(dest),"name":new}

def scan(root):
    root=pathlib.Path(root)
    if not root.is_dir():raise ValueError("Project folder unavailable")
    evidence=[];caps=set();other=set();count=0
    for folder,dirs,files in os.walk(root,followlinks=False):
        rel=pathlib.Path(folder).relative_to(root)
        dirs[:]=[d for d in dirs if not runner.excluded(d) and not pathlib.Path(folder,d).is_symlink() and len(rel.parts)<3]
        for f in files:
            path=pathlib.Path(folder,f)
            if path.is_symlink() or not path.is_file() or runner.excluded(f):continue
            count+=1
            if count>3000:break
            low=f.lower();suffix=path.suffix.lower()
            cap=None
            if low=="project.godot":cap="godot"
            elif low in ("pyproject.toml","requirements.txt","setup.py","pipfile") or suffix==".py":cap="python"
            elif suffix in (".blend",".kra",".xcf",".psd",".svg",".ai"):cap="design"
            elif low=="package.json":other.add("Node.js")
            elif low=="cargo.toml":other.add("Rust")
            elif low.endswith(".uproject"):other.add("Unreal Engine")
            elif low=="projectversion.txt" and rel.name=="ProjectSettings":other.add("Unity")
            if cap and cap not in caps:
                caps.add(cap);evidence.append({"component":cap,"file":str(path.relative_to(root))})
        if count>3000:break
    import project_env
    profile=next(iter(caps)) if len(caps)==1 else "custom" if caps else "general"
    return {"environment":project_env.normalize({"profile":profile,"capabilities":list(caps)}),"evidence":evidence,"unsupported":sorted(other),"truncated":count>3000,
            "godot_at_root":(root/"project.godot").is_file()}

def import_source(api,pid,raw):
    import game
    game.require_idle(api,pid)
    if api.one("select repo from projects where id=?",(pid,))["repo"]:raise ValueError("Create an empty project before importing")
    root=pathlib.Path(str(raw)).expanduser().resolve()
    if not root.is_dir() or root in (pathlib.Path.home(),pathlib.Path("/")) or root.is_relative_to(api.DATA.resolve()) or api.DATA.resolve().is_relative_to(root):
        raise ValueError("Choose a dedicated project folder outside RootWasp data")
    report=scan(root)
    dest=allocate(api,pid);dest.mkdir()
    try:
        # No hooks or config from the source; copy bounded regular files, not links/secrets.
        runner.snapshot(root,dest,max_bytes=512*1024**2,max_files=12000)
        game.git(dest,"init");game.git(dest,"add","-A");game.git(dest,"commit","--allow-empty","-m","Import existing project")
        api.execute("update projects set repo=? where id=?",(str(dest),pid))
        return {"path":str(dest),"scan":report}
    except Exception:shutil.rmtree(dest);raise

def archive(api,pid,target):
    """Export a managed working tree, including ordinary Git history; links omitted."""
    import game
    game.require_idle(api,pid)
    root=api.project_repo(pid)
    total=count=0
    with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=3) as z:
        for folder,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=[d for d in dirs if not pathlib.Path(folder,d).is_symlink() and (d==".git" or not runner.excluded(d))]
            for f in files:
                p=pathlib.Path(folder,f)
                if p.is_symlink() or runner.excluded(f) or not stat.S_ISREG(p.stat().st_mode):continue
                total+=p.stat().st_size;count+=1
                if total>2*1024**3 or count>50000:raise ValueError("Archive exceeds 2 GiB or 50,000 files")
                z.write(p,str(p.relative_to(root)))
    return count

def open_folder(api,pid):
    return open_path(api.project_repo(pid))

def open_path(root):
    opener=shutil.which("xdg-open")
    if not opener:raise ValueError("xdg-open is not installed")
    proc=subprocess.Popen([opener,str(root)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    try:
        if proc.wait(timeout=.5)!=0:raise ValueError("Desktop opener failed; verify the graphical session and xdg-open")
    except subprocess.TimeoutExpired:pass
    return {"requested":True,"path":str(root)}
