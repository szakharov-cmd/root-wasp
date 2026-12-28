"""Plan and remove only adapter-declared, RootWasp-owned files.

HTTP mutations are serialized by server.MUTATION. The purge preflight checks
references under its write transaction; cleanup checks again after commit.
There is no client-supplied path, shell command or system package removal.
"""
import json
import os
import pathlib
import shutil
import stat
import subprocess


def godot_paths(api):
    return (api.ROOT/".rootwasp/godot",)


def godot_referenced(api,project):
    selected=project["selection"].get("godot",{})
    if selected:
        # Private engines are in a distinct project directory. A global selection
        # can explicitly point at the installer-managed shared engine.
        if selected.get("mode")=="private":return False
        path=selected.get("path")
        if not path:return True  # unknown selection: fail closed
        return pathlib.Path(path).expanduser().resolve().is_relative_to(godot_paths(api)[0].resolve())
    # Without a selection, engine() prefers the shared bundled engine.
    return "godot" in project["capabilities"]


def comfy_runtime_paths(api):
    return (api.ROOT/".rootwasp/comfyui",)


def comfy_model_paths(api):
    import comfy_runtime
    models=api.DATA/"comfyui-models"
    return (models/comfy_runtime.MODEL,models/(comfy_runtime.MODEL+".partial"))


def comfy_referenced(api,project):
    import comfy_runtime
    selected=project["selection"].get("comfyui",{})
    if project.get("image_models"):return True
    if not selected:return False
    # Keep both the explicit managed instance and legacy local configurations
    # pointed at its port, even if a capability was temporarily disabled.
    return selected.get("mode")=="managed" or str(selected.get("port",""))==str(comfy_runtime.PORT)


def stop_comfy(api):
    import comfy_runtime
    comfy_runtime.stop(api)


def comfy_busy(api):
    import comfy_runtime
    return comfy_runtime.busy(api)


def snapshot(api,c):
    import project_env
    result=[]
    for p in c.execute("select * from projects where deleted<>2 order by id").fetchall():
        try:
            selection=json.loads(p["components"])
            if not isinstance(selection,dict) or any(not isinstance(v,dict) for v in selection.values()):raise ValueError("Invalid components")
            caps=project_env.get(api,p["id"],c)["capabilities"]
            valid=True
        except (ValueError,TypeError,KeyError,OSError):
            selection={};caps=[];valid=False
        result.append({"id":p["id"],"name":p["name"],"trash":p["deleted"]==1,
                       "selection":selection,"capabilities":caps,"valid":valid,
                       "image_models":[r[0] for r in c.execute("select distinct image_model from agents where project_id=? and image_model<>''",(p["id"],))]})
    return result


def exists(path):
    return path.exists() or path.is_symlink()


def safe_path(api,path):
    """The declaration is trusted, but refuse symlink ancestors and mountpoints."""
    p=pathlib.Path(path)
    # Use lexical containment, not resolve(), since resolve follows symlinks.
    if not p.is_absolute() or ".." in p.parts:raise ValueError("Unsafe managed component path")
    bases=(api.ROOT/".rootwasp",api.DATA)
    base=next((x for x in bases if p!=x and p.is_relative_to(x)),None)
    if base is None:raise ValueError("Component is outside managed storage")
    # Include the trusted data/root anchor's parents in the symlink check.
    for ancestor in (p,*p.parents):
        if ancestor.is_symlink():raise ValueError("Component path contains a symbolic link")
        if ancestor==base.parent:break
    if exists(p):
        if os.path.ismount(p):raise ValueError("Component is a mount point")
        mode=p.lstat().st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):raise ValueError("Unexpected component file type")
    return p


def logical_size(api,path):
    p=safe_path(api,path)
    if not exists(p):return 0
    if p.is_file():return p.stat().st_size
    total=0;device=p.stat().st_dev
    def error(exc):raise exc
    for root,dirs,files in os.walk(p,followlinks=False,onerror=error):
        for name in list(dirs):
            child=pathlib.Path(root)/name
            if child.is_symlink():dirs.remove(name);continue
            if os.path.ismount(child) or child.stat().st_dev!=device:raise ValueError("Nested mount in component")
        for name in files:
            child=pathlib.Path(root)/name
            info=child.lstat()
            if stat.S_ISREG(info.st_mode):
                if os.path.ismount(child) or info.st_dev!=device:raise ValueError("Nested mount in component")
                total+=info.st_size
    return total


def definitions(api,c=None):
    import adapter_registry
    import model_catalog
    items=[(a,r) for a in adapter_registry.REGISTRY.values() for r in a.cleanup]
    adapter=adapter_registry.REGISTRY.get("comfyui")
    if adapter:
        for record in model_catalog.image_records(api,c)[1:]:
            def paths(api,r=record):
                p=model_catalog.model_path(api,r)
                return (p,p.with_name(p.name+".partial"))
            def referenced(api,project,r=record):
                selected=project["selection"].get("comfyui",{})
                return r["id"] in project.get("image_models",[]) or (comfy_referenced(api,project) and selected.get("checkpoint")==r["filename"])
            items.append((adapter,adapter_registry.ManagedResource("image-model:"+record["id"],record["name"],paths,referenced,stop_comfy,comfy_busy)))
    return items


def blockers(api,c,resource,projects,pid):
    users=[]
    for p in projects:
        if p["id"]==pid:continue
        try:uses=not p["valid"] or resource.referenced(api,p)
        except (OSError,ValueError,TypeError,RuntimeError):uses=True
        if uses:users.append({"id":p["id"],"name":p["name"],"trash":p["trash"]})
    reason=""
    if users:reason="used_by_projects"
    elif resource.busy and resource.busy(api):reason="component_busy"
    elif c.execute("select 1 from tasks where status in ('queued','running') limit 1").fetchone():reason="tasks_running"
    return users,reason


def plan(api,pid,c=None):
    if c is None:
        with api.db() as conn:return plan(api,pid,conn)
    projects=snapshot(api,c);target=next((p for p in projects if p["id"]==pid),None)
    if not target or not target["trash"]:raise ValueError("Move the project to trash before planning deletion")
    options=[]
    for adapter,r in definitions(api,c):
        try:relevant=target["valid"] and (r.referenced(api,target) or (not r.id.startswith("image-model:") and adapter.capability in target["capabilities"]))
        except (ValueError,OSError,RuntimeError,TypeError):relevant=False
        if not relevant:continue
        try:paths=r.paths(api)
        except (OSError,ValueError):continue
        if not any(exists(p) for p in paths):continue
        users,reason=blockers(api,c,r,projects,pid)
        size=None
        try:size=sum(logical_size(api,p) for p in paths)
        except (ValueError,OSError):reason=reason or "unsafe_path"
        options.append({"id":r.id,"label":r.label,"bytes":size,"eligible":not reason,"reason":reason,"used_by":users})
    private=api.DATA/"components"/str(pid)
    private_info=None
    if exists(private):
        try:private_info={"bytes":logical_size(api,private),"safe":True}
        except (OSError,ValueError):private_info={"bytes":None,"safe":False}
    return {"shared":options,"private":private_info}


def validate(api,pid,requested,c):
    if requested is None:requested=[]
    if not isinstance(requested,list) or len(requested)>64 or any(not isinstance(x,str) for x in requested) or len(set(requested))!=len(requested):
        raise ValueError("Invalid cleanup selection")
    if not requested:return []
    current={x["id"]:x for x in plan(api,pid,c)["shared"]}
    for name in requested:
        if name not in current or not current[name]["eligible"]:
            raise ValueError("Cleanup selection changed or is still used: "+name+". Reopen the deletion dialog.")
    return requested


def remove_paths(api,paths):
    # Preflight every path before deleting any in the group. Recheck after
    # stopping a service, and reject nested mounts, but never follow symlinks.
    for p in paths:logical_size(api,p)
    for p in paths:
        p=safe_path(api,p)
        if not exists(p):continue
        if p.is_dir():shutil.rmtree(p)
        else:p.unlink()


def remove_selected(api,pid,requested):
    catalog={r.id:r for _,r in definitions(api)}
    results=[]
    for name in requested:
        r=catalog[name]
        try:
            with api.db() as c:
                users,reason=blockers(api,c,r,snapshot(api,c),pid)
            if reason:raise ValueError("Component is now in use or busy: "+reason)
            paths=r.paths(api)
            size=sum(logical_size(api,p) for p in paths)
            if r.prepare_remove:r.prepare_remove(api)
            remove_paths(api,paths)
            results.append({"id":name,"label":r.label,"status":"removed","bytes":size})
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
            results.append({"id":name,"label":r.label,"status":"preserved","error":str(e)})
    return results


def remove_private(api,pid):
    import components
    path=api.DATA/"components"/str(pid)
    if not exists(path):return None
    try:
        if components.busy(api,pid):raise ValueError("Component installation in progress")
        size=logical_size(api,path)
        remove_paths(api,(path,))
        return {"id":"project-private","label":"Приватные компоненты проекта","status":"removed","bytes":size}
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
        return {"id":"project-private","label":"Приватные компоненты проекта","status":"preserved","error":str(e)}
