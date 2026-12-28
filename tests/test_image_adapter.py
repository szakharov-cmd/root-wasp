import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch
import server, project_env, image_adapter as image, image_runtime, model_catalog, adapter_registry as registry, attachments, workflow
from test_adapters import png

class DirectImageTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name));p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=server.execute("insert into projects(name,environment) values(?,?)",("Art",json.dumps({"profile":"design"})))
        self.root=pathlib.Path(project_env.init_workspace(server,self.pid)["path"])
    def test_preset_and_permissions(self):
        self.assertEqual(project_env.get(server,self.pid)["capabilities"],["design","image_generation"])
        self.assertFalse((self.root/"project.godot").exists());self.assertFalse((self.root/"main.py").exists())
        with patch.object(server,"models",return_value={"models":[{"name":"local"},{"name":"vision"}]}),patch.object(attachments,"vision",return_value=True):
            result=server.create_design_team(self.pid,"local","vision")
        people=server.rows("select * from agents where project_id=? order by id",(self.pid,))
        self.assertEqual([x["name"] for x in people],["Art Director","Image Artist","Vector Designer","Visual QA"])
        self.assertEqual(people[-1]["model"],"vision")
        self.assertTrue(result["vision_qa"])
        self.assertIn("image_generation",json.loads(people[1]["tools"]))
        self.assertNotIn("image_generation",json.loads(people[-1]["tools"]))
        self.assertEqual(workflow.team(server,self.pid)["reviewer_id"],people[-1]["id"])
    def test_parameters(self):
        args={"prompt":"forest landscape","width":512,"height":768,"seed":45}
        m=image.parameters("base.safetensors",args)
        self.assertEqual(m["seed"],45);self.assertEqual(m["denoise"],1.0)
        self.assertEqual(image.parameters("base.safetensors",args,True)["denoise"],.65)
        with self.assertRaises(ValueError):image.parameters("base.safetensors",{**args,"width":513})
    def test_real_file_and_revision_with_mocked_service(self):
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Artist","art","local","",json.dumps(["write","image_generation"])))
        tid=server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(self.pid,aid,"Create","running",time.time()))
        agent=server.one("select * from agents where id=?",(aid,))
        args={"prompt":"forest","output":"deliverables/art.png","width":256,"height":256}
        raw=png(256,256);record=model_catalog.image_records(server)[0]
        agent["image_model"]=model_catalog.BASE_ID
        with patch.object(model_catalog,"resolve_image",return_value=record),patch.object(image,"release_ollama"),patch.object(image_runtime,"generate",return_value=raw) as gen:
            def run(args):return json.loads(server.execute_code(agent,tid,"generate_image",args,["write","image_generation"],None))
            result=run(args)
            self.assertEqual(result["status"],"completed",result)
            self.assertEqual(gen.call_args.args[1]["family"],"SDXL")
            self.assertEqual((self.root/"deliverables/art.png").read_bytes(),raw)
            self.assertEqual(len(image.visual_outputs(server,self.pid,tid)),1)
            self.assertEqual(run(args)["status"],"error")
            self.assertEqual(run({**args,"replace":True})["status"],"completed")
            (self.root/"deliverables/art.png").write_bytes(b"modified")
            self.assertEqual(run({**args,"replace":True})["status"],"error")
            self.assertEqual(image.visual_outputs(server,self.pid,tid),[])
