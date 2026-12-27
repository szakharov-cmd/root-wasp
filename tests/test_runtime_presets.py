import hashlib
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
import server, project_env, comfy_runtime as runtime, comfy_adapter, team_presets, workflow, attachments

class RuntimePresetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        base=pathlib.Path(tmp.name)
        for k,v in (("ROOT",base),("DATA",base/"data")):
            p=patch.object(server,k,v);p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=self.project("design")
        self.addCleanup(lambda:runtime.JOBS.pop(str(base),None))
    def project(self,profile,caps=None):
        env={"profile":profile}
        if caps is not None:env["capabilities"]=caps
        return server.execute("insert into projects(name,environment) values(?,?)",(profile,json.dumps(project_env.normalize(env))))
    def test_all_presets_and_existing_team_preservation(self):
        for profile,caps,names in [
            ("general",None,["Coordinator","Analyst","Assistant","QA"]),
            ("python",None,["Lead","Architect","Developer","QA"]),
            ("godot",None,["Producer","Game Designer","Game Developer","QA"]),
            ("design",None,["Art Director","Image Artist","Vector Designer","Visual QA"]),
            ("custom",["python","comfyui"],["Lead","Architect","Developer","Image Artist","QA"])]:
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
    def test_managed_install_action_selects_project_and_keeps_model_on_remove(self):
        root,models=runtime.paths(server)
        def setup(api):
            (root/"app").mkdir(parents=True)
            (root/"app/main.py").touch()
            (root/"venv/bin").mkdir(parents=True)
            (root/"venv/bin/python").touch()
            (root/"ready.json").write_text(json.dumps({"version":runtime.COMFY_VERSION}))
        def model(api):
            models.mkdir(parents=True);(models/runtime.MODEL).write_bytes(b"fixture")
        with patch.object(runtime,"supported",return_value=(True,16*runtime.GIB)),patch.object(runtime.shutil,"disk_usage",return_value=MagicMock(free=100*runtime.GIB)),patch.object(runtime,"install_runtime",side_effect=setup),patch.object(runtime,"download_model",side_effect=model),patch.object(runtime,"start") as start:
            runtime.action(server,self.pid,{"action":"install","with_model":True})
            until=time.monotonic()+3
            while runtime.busy(server) and time.monotonic()<until:time.sleep(.01)
            self.assertEqual(runtime.job(server)["status"],"ready",runtime.job(server))
            start.assert_called_once()
        self.assertTrue(runtime.installed(root))
        self.assertEqual(comfy_adapter.settings(server,self.pid)["mode"],"managed")
        self.assertEqual(comfy_adapter.settings(server,self.pid)["port"],8189)
        with self.assertRaises(ValueError):runtime.action(server,self.pid,{"action":"remove"})
        runtime.action(server,self.pid,{"action":"remove","confirm":True})
        self.assertFalse(root.exists())
        self.assertEqual((models/runtime.MODEL).read_bytes(),b"fixture")
        runtime.action(server,self.pid,{"action":"remove_model","confirm":True})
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
            with self.assertRaises(ValueError):runtime.action(server,self.pid,{"action":"remove","confirm":True})
            stop.assert_not_called()
    def test_external_port_remains_independent(self):
        with patch.object(comfy_adapter,"choices",return_value=["base.safetensors"]),patch.object(runtime,"supported",return_value=(False,0)):
            st=comfy_adapter.configure(server,self.pid,{"mode":"local","port":8188,"checkpoint":"base.safetensors","exclusive":True})
        self.assertTrue(st["ready"]);self.assertEqual(st["selection"]["mode"],"local")
        self.assertFalse(st["runtime"]["installed"])
