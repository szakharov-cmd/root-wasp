"""Trusted adapter contract. Project files never load executable plugins."""
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple = ()
    permissions: tuple = ()
    manual: bool = False
    review: bool = False
    def schema(self):
        return {"type":"function","function":{"name":self.name,"description":self.description,
            "parameters":{"type":"object","properties":self.properties,"required":list(self.required)}}}

@dataclass(frozen=True)
class ManagedResource:
    # Only trusted built-in adapters supply paths and reference predicates.
    id: str
    label: str
    paths: Callable
    referenced: Callable
    prepare_remove: Callable | None = None
    busy: Callable | None = None

@dataclass(frozen=True)
class Adapter:
    id: str
    label: str
    capability: str
    permission: str
    permission_label: str
    description: str
    tools: tuple
    status: Callable
    execute: Callable
    configure: Callable | None = None
    instructions: str = ""
    setup_modes: tuple = ()
    task_aware: bool = False
    cleanup: tuple = ()
    # Adapters share one uniform execution result (status, exit_code, test_count,
    # output, duration), plus optional file metadata. No arbitrary shell adapter.

REGISTRY={}
TOOLS={}

def register(adapter):
    if adapter.id in REGISTRY or any(t.name in TOOLS for t in adapter.tools):
        raise ValueError("Duplicate adapter or tool name")
    known={r.id for a in REGISTRY.values() for r in a.cleanup}
    if len({r.id for r in adapter.cleanup})!=len(adapter.cleanup) or any(r.id in known for r in adapter.cleanup):raise ValueError("Duplicate managed resource ID")
    REGISTRY[adapter.id]=adapter
    for tool in adapter.tools:TOOLS[tool.name]=(adapter,tool)
    return adapter

def catalog():
    return [{"id":a.id,"label":a.label,"capability":a.capability,"permission":a.permission,
             "permission_label":a.permission_label,"description":a.description,
             "setup_modes":list(a.setup_modes),"tools":[{"name":t.name,"description":t.description,
                 "properties":t.properties,"required":list(t.required),"manual":t.manual,"review":t.review,
                 "permissions":list(t.permissions)} for t in a.tools]}
            for a in REGISTRY.values()]

def permission_capability(permission):
    a=next((x for x in REGISTRY.values() if x.permission==permission),None)
    return a.capability if a else None

def permissions():
    return {a.permission for a in REGISTRY.values()}

def exposed(config,permissions):
    return [t.schema() for a in REGISTRY.values() if a.capability in config["capabilities"] and a.permission in permissions
            for t in a.tools if set(t.permissions).issubset(permissions)]

def instructions(config,permissions):
    return "\n".join(a.instructions for a in REGISTRY.values() if a.capability in config["capabilities"] and a.permission in permissions and a.instructions)

def review_permissions(config):
    return {a.permission for a in REGISTRY.values() if a.capability in config["capabilities"] and any(t.review for t in a.tools)}

def run(api,pid,tid,name,args,permissions,deadline,manual=False,image_model=None):
    import project_env
    if name not in TOOLS:raise ValueError("Unknown adapter tool")
    a,t=TOOLS[name]
    if api.one("select project_id from tasks where id=?",(tid,))["project_id"]!=pid:raise ValueError("Task belongs to another project")
    project_env.require(api,pid,a.capability)
    if manual:
        if not t.manual:raise ValueError("This operation is not available for manual execution")
    elif a.permission not in permissions or not set(t.permissions).issubset(permissions):
        raise ValueError("Adapter tool permission denied")
    if not isinstance(args,dict) or any(k not in t.properties for k in args) or any(k not in args for k in t.required):
        raise ValueError("Invalid adapter tool arguments")
    api.check_stop(tid)
    cancel=lambda:bool(api.one("select stop_requested from tasks where id=?",(tid,))["stop_requested"])
    kwargs={"tid":tid} if a.task_aware else {}
    if a.id=="image_generation" and image_model:kwargs["image_model"]=image_model
    return a.execute(api,pid,name,args,permissions,deadline,cancel,**kwargs)
