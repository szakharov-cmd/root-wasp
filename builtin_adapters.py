"""Explicit built-in adapters. Register reviewed modules here, never from project files."""
from adapter_registry import Adapter,Tool,ManagedResource,register
import sys
import time
import runner
import game
import components
import vector_adapter
import layout_adapter
import image_adapter
import managed_cleanup as cleanup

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
    "Use actual Godot project files via list/read/write. Save .gd/.tscn files in the managed repository, never only in chat. godot_check imports and starts the actual project; godot_test runs independent assertions. Do not claim a visual playtest.",("global","private"),cleanup=(ManagedResource("godot-shared","Godot 4 · общий движок RootWasp",cleanup.godot_paths,cleanup.godot_referenced),)))
register(Adapter("inkscape","Inkscape 1.x","design","inkscape","Inkscape: проверка SVG и экспорт",
    "Create editable SVG through project file tools, inspect actual geometry and export files using a native sandboxed renderer.",
    (Tool("inkscape_inspect","Inspect an actual self-contained SVG, return page dimensions and object bounds; technical inspection, not visual QA.",{"source":S},("source",),("read",),True,True),
     Tool("inkscape_export","Export a self-contained SVG into a new PNG, PDF or EPS file inside managed project. Use actual relative paths. For exact PNG dimensions provide width and height; aspect ratio must match. In workflows only, replace=true revises an unchanged export from this same task; other files are never overwritten.",{
         "source":S,"output":S,"format":enum(("png","pdf","eps"),"png"),"area":enum(("page","drawing"),"page"),
         "dpi":I(36,600,96),"width":I(1,8192),"height":I(1,8192),"background":S,
         "opacity":{"type":"number","minimum":0,"maximum":1},"pdf_version":enum(("1.4","1.5")),"text_to_path":{"type":"boolean"},"replace":{"type":"boolean"}
         },("source","output","format"),("read","write"),True)),
    vector_adapter.status,vector_adapter.execute,vector_adapter.configure,
    "Create original editable SVG files using write_file. Export actual files using inkscape_export, inspect via inkscape_inspect. SVG must be self-contained; external links and active content are not supported. Report actual output paths and metadata. No visual QA or Adobe .ai export.",("global",),True))

register(Adapter("layout","Текст и вёрстка","design","layout","Редактируемые текстовые слои",
    "Built-in deterministic SVG compositor; embeds existing artwork and renders exact Unicode text as editable layers. No additional runtime.",
    (Tool("compose_layout","Create an editable SVG using an actual PNG/JPEG background from the project. Text is overlayed exactly, not drawn by a graphic model. Each layer has text, x and y (baseline, in background pixels), size, #RRGGBB color, font, weight, anchor and optional line_height. Preserve exact user spelling. Use replace=true only for this task's own unchanged layout.",{
        "source":S,"output":S,"replace":{"type":"boolean"},
        "layers":{"type":"array","minItems":1,"maxItems":32,"items":{"type":"object","properties":{
            "text":S,"x":{"type":"number"},"y":{"type":"number"},"size":{"type":"number"},"color":S,
            "font":enum(layout_adapter.FONTS,"sans-serif"),"weight":enum(("normal","bold"),"normal"),"anchor":enum(("start","middle","end"),"start"),"line_height":{"type":"number"}},"required":["text","x","y","size"]}}},("source","output","layers"),("read","write")),
     Tool("inspect_layout","Read actual SVG geometry and editable text layer strings. Compare the exact Unicode text with the original user request; this checks spelling, not visual layout.",{"source":S},("source",),("read",),False,True)),
    layout_adapter.status,layout_adapter.execute,None,
    "For text over generated artwork, use compose_layout with the real background PNG/JPEG, never ask the image model to render final typography. Keep exact case, punctuation, and language. Save editable SVG and export with Inkscape if required. inspect_layout reads actual text layers; never claim it verifies visual appearance.",(),True))

register(Adapter("image_generation","Генерация изображений · Diffusers","image_generation","image_generation","Генерация и правки растровых изображений",
    "Local text-to-image and image-to-image using a selected supported Diffusers pipeline or SDXL/SD checkpoint. Direct local inference, no cloud or custom code.",
    (Tool("generate_image","Generate one actual PNG in a new project path. English visual prompt, optional negative prompt. For image-to-image use reference_index (1–3 attached task images) or reference (relative PNG/JPEG project path), not both. Exact dimensions multiple of 64, maximum 1.5 Mi pixels (smaller in Background mode). Distilled FLUX.2 Klein uses four steps and guidance 1; Turbo pipelines have their own fixed settings; Use a new path, or replace=true only for a PNG already generated by this same task to correct QA feedback.",
      {"prompt":S,"negative":S,"output":S,"width":I(256,1536,1024),"height":I(256,1536,1024),"steps":I(4,50,26),"seed":I(0,4294967295),"cfg":{"type":"number","minimum":0,"maximum":12,"default":6},"replace":{"type":"boolean"},"reference":S,"reference_index":I(1,3),"denoise":{"type":"number","minimum":.15,"maximum":.95,"default":.65}},("prompt","output"),("write",),True),),
    image_adapter.status,image_adapter.execute,None,
    "For illustrative or textured art use generate_image instead of drawing primitive SVG lines. Use a detailed image prompt describing composition, palette, materials and lighting. For revisions use previous actual image path or task reference index and appropriate denoise. Save unique output PNG paths for new tasks; when revising a same-task PNG after QA feedback use replace=true to preserve the planned path; do not claim generation without a successful recorded tool result. Image generation is not an editable vector or native Illustrator exporter.",(),True,cleanup=(
        ManagedResource("image-runtime","Генерация изображений · Python, PyTorch и зависимости",cleanup.image_runtime_paths,cleanup.image_referenced,cleanup.stop_image,cleanup.image_busy),
        ManagedResource("image-sdxl","SDXL 1.0 · модель генерации",cleanup.image_model_paths,cleanup.base_image_referenced,cleanup.stop_image,cleanup.image_busy),)))
