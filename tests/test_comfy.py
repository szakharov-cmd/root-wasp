import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch
import server, project_env, comfy_adapter as comfy, adapter_registry as registry, attachments, workflow
from test_adapters import png

class ComfyTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name));p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=server.execute("insert into projects(name,environment) values(?,?)",("Art",json.dumps({"profile":"design"})))
        self.root=pathlib.Path(project_env.init_workspace(server,self.pid)["path"])
    def test_preset_and_permissions(self):
        self.assertEqual(project_env.get(server,self.pid)["capabilities"],["design","comfyui"])
        self.assertFalse((self.root/"project.godot").exists());self.assertFalse((self.root/"main.py").exists())
        with patch.object(server,"models",return_value={"models":[{"name":"local"},{"name":"vision"}]}),patch.object(attachments,"vision",return_value=True):
            result=server.create_design_team(self.pid,"local","vision")
        people=server.rows("select * from agents where project_id=? order by id",(self.pid,))
        self.assertEqual([x["name"] for x in people],["Art Director","Image Artist","Vector Designer","Visual QA"])
        self.assertEqual(people[-1]["model"],"vision")
        self.assertTrue(result["vision_qa"])
        self.assertIn("comfyui",json.loads(people[1]["tools"]))
        self.assertNotIn("comfyui",json.loads(people[-1]["tools"]))
        self.assertEqual(workflow.team(server,self.pid)["reviewer_id"],people[-1]["id"])
    def test_graph(self):
        args={"prompt":"forest landscape","width":512,"height":768,"seed":45}
        g,m=comfy.graph("base.safetensors",args,"test")
        self.assertEqual(g["4"]["class_type"],"EmptyLatentImage");self.assertEqual(m["seed"],45)
        g,m=comfy.graph("base.safetensors",args,"test","input.png")
        self.assertEqual(g["4"]["class_type"],"VAEEncode");self.assertEqual(m["denoise"],.65)
        with self.assertRaises(ValueError):comfy.graph("base.safetensors",{**args,"width":513},"test")
    def test_real_file_and_revision_with_mocked_service(self):
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Artist","art","local","",json.dumps(["write","comfyui"])))
        tid=server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(self.pid,aid,"Create","running",time.time()))
        agent=server.one("select * from agents where id=?",(aid,))
        args={"prompt":"forest","output":"deliverables/art.png","width":256,"height":256}
        image=png(256,256);submitted={}
        def fake(port,path,data=None,**kwargs):
            if path=="/prompt":
                submitted.update(data["prompt"]);return {"prompt_id":"test-id"}
            if path=="/history/test-id":return {"test-id":{"outputs":{"7":{"images":[{"filename":submitted["7"]["inputs"]["filename_prefix"]+"_0001.png","type":"output","subfolder":""}]}},"status":{"completed":True}}}
            if path.startswith("/view?"):return image
            if path=="/queue":return {"queue_running":[],"queue_pending":[]}
            if path=="/free":return {}
            raise AssertionError(path)
        with patch.object(comfy,"settings",return_value={"checkpoint":"base.safetensors","exclusive":True}),patch.object(comfy,"choices",return_value=["base.safetensors"]),patch.object(comfy,"release_ollama"),patch.object(comfy,"request",side_effect=fake):
            def run(args):return json.loads(server.execute_code(agent,tid,"comfyui_generate",args,["write","comfyui"],None))
            result=run(args)
            self.assertEqual(result["status"],"completed",result)
            self.assertEqual((self.root/"deliverables/art.png").read_bytes(),image)
            self.assertEqual(len(comfy.visual_outputs(server,self.pid,tid)),1)
            self.assertEqual(run(args)["status"],"error")
            self.assertEqual(run({**args,"replace":True})["status"],"completed")
            (self.root/"deliverables/art.png").write_bytes(b"modified")
            self.assertEqual(run({**args,"replace":True})["status"],"error")
            self.assertEqual(comfy.visual_outputs(server,self.pid,tid),[])
