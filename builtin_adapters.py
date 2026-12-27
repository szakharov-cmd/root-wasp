"""Explicit built-in adapters. Register reviewed modules here, never from project files."""
from adapter_registry import Adapter,Tool,register
import sys
import time
import runner
import game
import components
import vector_adapter

S={"type":"string"}
I=lambda low,high,default=None:{"type":"integer","minimum":low,"maximum":high,**({"default":default} if default is not None else {})}
def enum(values,default=None):return {"type":"string","enum":list(values),**({"default":default} if default is not None else {})}
def python_run(api,pid,name,args,permissions,deadline,cancel):
    root=api.project_repo(pid) if name=="run_tests" else None
    return runner.execute(name,args,root,30 if deadline is None else min(30,deadline-time.monotonic()),cancel=cancel)
def godot_run(api,pid,name,args,permissions,deadline,cancel):
    return game.execute(api.ROOT,api.project_repo(pid),name,args,120 if deadline is None else min(120,deadline-time.monotonic()),cancel,selected_engine=components.engine(api,pid))

register(Adapter("python","Python / unittest","python","execute","Python и unittest в песочнице",
    "Execute Python and test an isolated project snapshot.",
    (Tool("run_python","Execute inline Python in an isolated sandbox. Not a test verdict.",{"code":S},("code",)),
     Tool("run_python_tests","Execute inline Python implementation and independent unittest code importing solution.",{"code":S,"tests":S},("code","tests")),
     Tool("run_tests","Run existing Python unittest discovery in the read-only project snapshot.",{"directory":S},(),("read",))),
    lambda api,pid:{"installed":True,"version":sys.version.split()[0],"sandbox":runner.status()["installed"]},python_run,
    instructions="Use actual Python validation. Sandbox has no network; repository tests are read-only. Report actual tests, never invent a pass."))
register(Adapter("godot","Godot 4","godot","godot","Godot: проверка проекта и GDScript-тесты",
    "Headless engine checks, tests and game project workflow.",
    (Tool("godot_check","Import and smoke-run the connected Godot 4 project.",{},(),("read",)),
     Tool("godot_test","Run independent GDScript assertions extending SceneTree. Use quit(0) and print ROOTWASP_TESTS_PASSED: N only after N real assertions; quit(1) on failures.",{"tests":S},("tests",),("read",))),
    components.status,godot_run,components.select,
    "Use actual Godot project files via list/read/write. Save .gd/.tscn files in the managed repository, never only in chat. godot_check imports and starts the actual project; godot_test runs independent assertions. Do not claim a visual playtest.",("global","private")))
register(Adapter("inkscape","Inkscape 1.x","design","inkscape","Inkscape: проверка SVG и экспорт",
    "Create editable SVG through project file tools, inspect actual geometry and export files using a native sandboxed renderer.",
    (Tool("inkscape_inspect","Inspect an actual self-contained SVG, return page dimensions and object bounds; technical inspection, not visual QA.",{"source":S},("source",),("read",),True,True),
     Tool("inkscape_export","Export a self-contained SVG into a new PNG, PDF or EPS file inside managed project. Use actual relative paths. For exact PNG dimensions provide width and height; aspect ratio must match. Never overwrite.",{
         "source":S,"output":S,"format":enum(("png","pdf","eps"),"png"),"area":enum(("page","drawing"),"page"),
         "dpi":I(36,600,96),"width":I(1,8192),"height":I(1,8192),"background":S,
         "opacity":{"type":"number","minimum":0,"maximum":1},"pdf_version":enum(("1.4","1.5")),"text_to_path":{"type":"boolean"}
         },("source","output","format"),("read","write"),True)),
    vector_adapter.status,vector_adapter.execute,vector_adapter.configure,
    "Create original editable SVG files using write_file. Export actual files using inkscape_export, inspect via inkscape_inspect. SVG must be self-contained; external links and active content are not supported. Report actual output paths and metadata. No visual QA or Adobe .ai export.",("global",)))
