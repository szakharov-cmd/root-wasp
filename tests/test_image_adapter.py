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
        self.assertEqual([x["name"] for x in people],["Art Director","Image Artist","Layout Designer","Vector Designer","Visual QA"])
        self.assertEqual(people[-1]["model"],"vision")
        self.assertTrue(result["vision_qa"])
        self.assertIn("image_generation",json.loads(people[1]["tools"]))
        self.assertNotIn("image_generation",json.loads(people[-1]["tools"]))
        self.assertEqual(workflow.team(server,self.pid)["reviewer_id"],people[-1]["id"])
    def test_upgrade_layout_keeps_agents_and_is_idempotent(self):
        with patch.object(server,"models",return_value={"models":[{"name":"local"},{"name":"vision"}]}),patch.object(attachments,"vision",return_value=True):
            original=server.create_design_team(self.pid,"local","vision")
            lid=original["agents"][2]
            server.execute("delete from agents where id=?",(lid,))
            old=server.rows("select id from agents where project_id=?",(self.pid,))
            first=server.create_design_team(self.pid,"local","vision",upgrade=True)
            second=server.create_design_team(self.pid,"local","vision",upgrade=True)
            self.assertEqual(first["agents"],second["agents"])
            self.assertTrue({x["id"] for x in old}.issubset({x["id"] for x in server.rows("select id from agents where project_id=?",(self.pid,))}))
            self.assertEqual(len(server.rows("select id from agents where project_id=?",(self.pid,))),5)

    def test_direct_team_can_enable_optional_layout_without_removing_agents(self):
        project_env.update(server,self.pid,{"profile":"design","design_mode":"direct"})
        with patch.object(server,"models",return_value={"models":[{"name":"local"},{"name":"vision"}]}),patch.object(attachments,"vision",return_value=True):
            original=server.create_design_team(self.pid,"local","vision")
            names=[a["name"] for a in server.rows("select name from agents where project_id=? order by id",(self.pid,))]
            self.assertEqual(names,["Art Director","Image Artist","Vector Designer","Visual QA"])
            server.create_design_team(self.pid,"local","vision",upgrade=True)
            self.assertEqual(len(server.rows("select id from agents where project_id=?",(self.pid,))),4)
            project_env.update(server,self.pid,{"profile":"design","design_mode":"layout"})
            server.create_design_team(self.pid,"local","vision",upgrade=True)
        agents=server.rows("select id,name from agents where project_id=?",(self.pid,))
        self.assertEqual(len(agents),5)
        self.assertIn("Layout Designer",[a["name"] for a in agents])
        self.assertTrue(set(original["agents"]).issubset({a["id"] for a in agents}))

    def test_distilled_parameters_accept_native_settings(self):
        flux=image.parameters("model",{"prompt":"Poster","steps":4,"cfg":1},family="pipeline:Flux2KleinPipeline")
        self.assertEqual((flux["steps"],flux["cfg"]),(4,1))
        turbo=image.parameters("model",{"prompt":"Poster","steps":9,"cfg":0},family="pipeline:ZImagePipeline")
        self.assertEqual((turbo["steps"],turbo["cfg"]),(9,0))
        with self.assertRaises(ValueError):image.parameters("model",{"prompt":"Poster","steps":4})
        with self.assertRaises(ValueError):image.parameters("model",{"prompt":"Poster","cfg":0})

    def test_layout_exact_unicode_and_verified_output(self):
        import layout_adapter, deliverables
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Layout Designer","Typography and composition","local","",json.dumps(["read","write","layout"])))
        tid=server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(self.pid,aid,"Create","running",time.time()))
        agent=server.one("select * from agents where id=?",(aid,))
        background=self.root/"art.png";background.write_bytes(png(512,512))
        requested='Привет, мир! & <точный текст>\nROOT WASP'
        args={"source":"art.png","output":"deliverables/poster.svg","layers":[{"text":requested,"x":256,"y":150,"size":32,"weight":"bold","anchor":"middle"}]}
        def run(tool,args,perms):return json.loads(server.execute_code(agent,tid,tool,args,perms,None))
        first=run("compose_layout",args,["read","write","layout"])
        self.assertEqual(first["status"],"completed",first)
        output=self.root/"deliverables/poster.svg"
        actual=layout_adapter.inspect_svg(output)
        self.assertEqual(actual["text_layers"][0]["text"],requested)
        self.assertTrue(actual["has_embedded_background"])
        outputs=deliverables.stage_outputs(server,server.one("select * from tasks where id=?",(tid,)),aid)
        self.assertEqual(outputs[0]["text_layers"],[requested])
        self.assertEqual(run("inspect_layout",{"source":"deliverables/poster.svg"},["read","layout"])["status"],"completed")
        self.assertEqual(run("compose_layout",{**args,"replace":True},["read","write","layout"])["status"],"completed")
        with self.assertRaises(ValueError):registry.run(server,self.pid,tid,"compose_layout",args,["read","layout"],None)
        self.assertEqual(run("compose_layout",{**args,"source":"../outside.png"},["read","write","layout"])["status"],"error")
        self.assertEqual(run("compose_layout",{**args,"layers":[{"text":"oops","x":-1,"y":1,"size":32}]},["read","write","layout"])["status"],"error")
        self.assertEqual(background.read_bytes(),png(512,512))
        output.write_text("changed")
        self.assertEqual(run("compose_layout",{**args,"replace":True},["read","write","layout"])["status"],"error")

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
            server.execute("update tasks set mode='workflow' where id=?",(tid,))
            count=gen.call_count
            reused=image.execute(server,self.pid,"generate_image",args,["write","image_generation"],None,lambda:False,tid=tid,image_model=model_catalog.BASE_ID)
            self.assertEqual(reused["status"],"completed",reused)
            self.assertTrue(reused["reused"]);self.assertNotIn("files",reused)
            self.assertEqual(gen.call_count,count)
            server.execute("update tasks set mode='direct' where id=?",(tid,))
            self.assertEqual(run({**args,"replace":True})["status"],"completed")
            (self.root/"deliverables/art.png").write_bytes(b"modified")
            self.assertEqual(run({**args,"replace":True})["status"],"error")
            self.assertEqual(image.visual_outputs(server,self.pid,tid),[])
