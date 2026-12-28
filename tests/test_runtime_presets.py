import hashlib
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
import server, project_env, image_runtime as runtime, model_catalog as catalog, team_presets, workflow, attachments

class RuntimePresetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        base=pathlib.Path(tmp.name)
        for k,v in (("ROOT",base),("DATA",base/"data")):
            p=patch.object(server,k,v);p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=self.project("design")
        self.addCleanup(lambda:runtime.JOBS.pop(str(base),None))
        self.addCleanup(catalog.JOBS.clear)
    def project(self,profile,caps=None):
        env={"profile":profile}
        if caps is not None:env["capabilities"]=caps
        return server.execute("insert into projects(name,environment) values(?,?)",(profile,json.dumps(project_env.normalize(env))))
    def test_all_presets_and_existing_team_preservation(self):
        for profile,caps,names in [
            ("general",None,["Coordinator","Analyst","Assistant","QA"]),
            ("python",None,["Lead","Architect","Developer","QA"]),
            ("godot",None,["Producer","Game Designer","Game Developer","QA"]),
            ("design",None,["Art Director","Image Artist","Layout Designer","Vector Designer","Visual QA"]),
            ("custom",["python","image_generation"],["Lead","Architect","Developer","Image Artist","QA"])]:
            pid=self.project(profile,caps)
            with patch.object(server,"models",return_value={"models":[{"name":"local"},{"name":"vision"}]}),patch.object(attachments,"vision",return_value=True):
                result=team_presets.create(server,pid,"local","vision")
                with self.assertRaises(ValueError):team_presets.create(server,pid,"local","vision")
            agents=server.rows("select * from agents where project_id=? order by id",(pid,))
            self.assertEqual([x["name"] for x in agents],names)
            self.assertEqual(agents[-1]["model"],"vision")
            self.assertEqual(workflow.team(server,pid)["reviewer_id"],agents[-1]["id"])
            self.assertEqual(workflow.team(server,pid)["leader_id"],agents[0]["id"])
            self.assertEqual(result["agents"],[x["id"] for x in agents])
            self.assertNotIn("write",json.loads(agents[-1]["tools"]))
            for a in agents:
                self.assertEqual(json.loads(a["tools"]),project_env.allowed(project_env.get(server,pid),json.loads(a["tools"])))
    def test_preset_requires_local_models(self):
        with patch.object(server,"models",return_value={"models":[]}):
            with self.assertRaises(ValueError):team_presets.create(server,self.pid,"missing")
        self.assertEqual(server.rows("select * from agents where project_id=?",(self.pid,)),[])
    def test_managed_install_and_remove_runtime_preserves_model(self):
        root,models=runtime.paths(server)
        def setup(api):
            (root/"venv/bin").mkdir(parents=True)
            (root/"venv/bin/python").touch()
            (root/"ready.json").write_text(json.dumps({"version":runtime.VERSION}))
        def model(api):
            models.mkdir(parents=True);(models/runtime.MODEL).write_bytes(b"fixture")
        with patch.object(runtime,"supported",return_value=(True,16*runtime.GIB)),patch.object(runtime,"install_runtime",side_effect=setup),patch.object(runtime,"download_model",side_effect=model):
            catalog.action(server,{"action":"install_image","id":catalog.BASE_ID})
            until=time.monotonic()+3
            while catalog.busy(server) and time.monotonic()<until:time.sleep(.01)
            self.assertEqual(catalog.job(server)["status"],"ready",catalog.job(server))
        self.assertTrue(runtime.installed(root))
        with self.assertRaises(ValueError):catalog.action(server,{"action":"remove_runtime"})
        catalog.action(server,{"action":"remove_runtime","confirm":True})
        self.assertFalse(root.exists())
        self.assertEqual((models/runtime.MODEL).read_bytes(),b"fixture")
        catalog.action(server,{"action":"remove","id":catalog.BASE_ID,"confirm":True})
        self.assertFalse((models/runtime.MODEL).exists())
        self.assertTrue(server.one("select id from projects where id=?",(self.pid,)))
    def test_model_download_checksum_and_no_overwrite(self):
        root,models=runtime.paths(server);payload=b"trusted fixture"
        def receive(api,url,dest,limit,stage,sha):
            self.assertEqual(sha,hashlib.sha256(payload).hexdigest())
            dest.write_bytes(payload)
        with patch.object(runtime,"MODEL_SHA",hashlib.sha256(payload).hexdigest()),patch.object(runtime,"download",side_effect=receive),patch.object(runtime.shutil,"disk_usage",return_value=MagicMock(free=100*runtime.GIB)):
            runtime.download_model(server)
            self.assertEqual((models/runtime.MODEL).read_bytes(),payload)
            runtime.download_model(server)
            (models/runtime.MODEL).write_bytes(b"foreign")
            with self.assertRaises(ValueError):runtime.download_model(server)
            self.assertEqual((models/runtime.MODEL).read_bytes(),b"foreign")
    def test_refuse_runtime_removal_during_active_task(self):
        server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(self.pid,0,"Job","running",time.time()))
        with patch.object(runtime,"stop") as stop:
            with self.assertRaises(ValueError):catalog.action(server,{"action":"remove_runtime","confirm":True})
            stop.assert_not_called()
    def test_direct_worker_subprocess_and_cancellation(self):
        import sys
        root,_=runtime.paths(server)
        (root/"venv/bin").mkdir(parents=True)
        (root/"venv/bin/python").symlink_to(sys.executable)
        (root/"ready.json").write_text(json.dumps({"version":runtime.VERSION}))
        worker=server.ROOT/"image_worker.py"
        worker.write_text("import os,sys,pathlib,json,time\nassert os.environ['HF_HUB_OFFLINE']=='1'\np=pathlib.Path(sys.argv[2])\nif json.loads(p.read_text()).get('slow'):time.sleep(30)\n(p.parent/'result.png').write_bytes(b'fixture')\n")
        work=server.ROOT/"scratch";work.mkdir()
        self.assertEqual(runtime.generate(server,{},work,lambda:False,time.monotonic()+5),b"fixture")
        self.assertIsNone(runtime.process(server))
        t=time.monotonic()
        with self.assertRaisesRegex(ValueError,"cancelled"):
            runtime.generate(server,{"slow":True},work,lambda:time.monotonic()-t>.15,time.monotonic()+5)
        self.assertIsNone(runtime.process(server))
    def test_legacy_migration_and_safe_cleanup(self):
        root=server.ROOT/".rootwasp/comfyui";root.mkdir(parents=True)
        (root/"ready.json").write_text('{"version":"v0.50.0"}')
        old=server.DATA/"comfyui-models";old.mkdir()
        (old/runtime.MODEL).write_bytes(b"fixture")
        server.execute("update projects set environment=?,components=? where id=?",(json.dumps({"profile":"custom","capabilities":["comfyui"]}),json.dumps({"comfyui":{"mode":"managed","port":8189,"checkpoint":runtime.MODEL}}),self.pid))
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Artist","art","local","Use comfyui_generate",json.dumps(["write","comfyui"])))
        with patch.object(catalog,"image_installed",return_value=True):server.init()
        self.assertEqual(project_env.get(server,self.pid)["capabilities"],["image_generation"])
        agent=server.one("select * from agents where id=?",(aid,))
        self.assertEqual(agent["image_model"],catalog.BASE_ID)
        self.assertEqual(json.loads(agent["tools"]),["write","image_generation"])
        self.assertEqual(agent["prompt"],"Use generate_image")
        self.assertFalse(old.exists())
        self.assertTrue((server.DATA/"image-models"/runtime.MODEL).is_file())
        self.assertTrue(runtime.legacy_info(server)["safe"])
        catalog.action(server,{"action":"remove_legacy","confirm":True})
        self.assertFalse(root.exists())
        self.assertTrue((server.DATA/"image-models"/runtime.MODEL).is_file())
