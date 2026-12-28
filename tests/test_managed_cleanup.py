import json
import pathlib
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import server, workspace, project_env, managed_cleanup as cleanup, image_runtime, components

class ManagedCleanupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=pathlib.Path(tmp.name)
        for key,value in (("ROOT",self.root),("DATA",self.root/"data")):
            p=patch.object(server,key,value);p.start();self.addCleanup(p.stop)
        server.init()
        self.runtime=self.root/".rootwasp/image-runtime";self.runtime.mkdir(parents=True)
        (self.runtime/"fixture").write_bytes(b"runtime")
        self.models=server.DATA/"image-models";self.models.mkdir()
        (self.models/image_runtime.MODEL).write_bytes(b"model")
        (self.models/"user-extra.safetensors").write_bytes(b"must remain")
        self.addCleanup(lambda:image_runtime.JOBS.pop(str(self.root),None))
    def project(self,name,profile="design",selection=None,trash=False):
        pid=server.execute("insert into projects(name,environment,components) values(?,?,?)",(name,json.dumps(project_env.normalize({"profile":profile})),json.dumps(selection or {})))
        if trash:workspace.trash(server,pid,True)
        return pid
    def managed(self,name,trash=False):
        pid=self.project(name,trash=trash)
        server.execute("insert into agents(project_id,name,role,model,prompt,tools,image_model) values(?,?,?,?,?,?,?)",(pid,"Artist","art","local","",json.dumps(["image_generation","write"]),"image:sdxl-base"))
        return pid
    def plan(self,pid):
        return {x["id"]:x for x in cleanup.plan(server,pid)["shared"]}
    def test_selective_last_project_cleanup_preserves_external_files(self):
        pid=self.managed("Art",True)
        p=self.plan(pid)
        self.assertEqual(p["image-runtime"]["bytes"],7)
        self.assertEqual(p["image-sdxl"]["bytes"],5)
        self.assertTrue(all(x["eligible"] for x in p.values()))
        external=self.root/"external-comfy";external.mkdir();(external/"model").write_text("external")
        with patch.object(image_runtime,"stop") as stop:
            result=workspace.purge(server,pid,"Art",False,["image-runtime"])
            stop.assert_called_once_with(server)
        self.assertFalse(self.runtime.exists())
        self.assertTrue((self.models/image_runtime.MODEL).exists())
        self.assertTrue((self.models/"user-extra.safetensors").exists())
        self.assertTrue(external.exists())
        self.assertEqual(result["cleanup"][0]["status"],"removed")
    def test_shared_projects_including_trash_block_stale_selection(self):
        a=self.managed("A",True)
        self.assertTrue(self.plan(a)["image-runtime"]["eligible"])
        b=self.managed("B",True)
        c=self.managed("C")
        entry=self.plan(a)["image-runtime"]
        self.assertFalse(entry["eligible"])
        self.assertEqual({x["id"] for x in entry["used_by"]},{b,c})
        self.assertTrue(next(x["trash"] for x in entry["used_by"] if x["id"]==b))
        with self.assertRaisesRegex(ValueError,"selection changed"):
            workspace.purge(server,a,"A",False,["image-runtime"])
        self.assertEqual(server.one("select deleted from projects where id=?",(a,))["deleted"],1)
        self.assertTrue(self.runtime.exists())
        workspace.purge(server,a,"A")
        workspace.purge(server,b,"B")
        workspace.trash(server,c,True)
        self.assertTrue(self.plan(c)["image-runtime"]["eligible"])
        with patch.object(image_runtime,"stop"):
            result=workspace.purge(server,c,"C",False,["image-runtime","image-sdxl"])
        self.assertEqual({x["status"] for x in result["cleanup"]},{"removed"})
        self.assertFalse(self.runtime.exists())
        self.assertFalse((self.models/image_runtime.MODEL).exists())
        self.assertTrue((self.models/"user-extra.safetensors").exists())
    def test_external_port_and_disabled_selection(self):
        a=self.managed("A",True)
        self.project("External",selection={"comfyui":{"mode":"local","port":8188}})
        self.assertTrue(self.plan(a)["image-runtime"]["eligible"])
        other=self.project("Previously assigned",profile="general")
        server.execute("insert into agents(project_id,name,role,model,prompt,tools,image_model) values(?,?,?,?,?,?,?)",(other,"Artist","art","local","",json.dumps(["image_generation","write"]),"image:sdxl-base"))
        self.assertEqual(self.plan(a)["image-runtime"]["used_by"][0]["id"],other)
    def test_godot_implicit_reference_and_private_cleanup(self):
        engine=self.root/".rootwasp/godot";engine.mkdir()
        (engine/"godot").write_bytes(b"engine")
        a=self.project("Game","godot",trash=True)
        b=self.project("Game B","godot")
        self.assertEqual(self.plan(a)["godot-shared"]["used_by"][0]["id"],b)
        # Explicit system engine selection displaces the shared bundled engine.
        server.execute("update projects set components=? where id=?",(json.dumps({"godot":{"mode":"global","path":"/usr/bin/godot"}}),b))
        self.assertTrue(self.plan(a)["godot-shared"]["eligible"])
        private=components.directory(server,a);private.mkdir(parents=True);(private/"godot").write_bytes(b"private")
        other=components.directory(server,b);other.mkdir();(other/"godot").write_bytes(b"other")
        self.assertEqual(cleanup.plan(server,a)["private"]["bytes"],7)
        out=workspace.purge(server,a,"Game",False,["godot-shared"])
        self.assertFalse(engine.exists());self.assertFalse(private.exists());self.assertTrue(other.exists())
        self.assertEqual({x["id"] for x in out["cleanup"]},{"project-private","godot-shared"})
    def test_unknown_busy_and_symlink_paths_not_deleted(self):
        a=self.managed("A",True)
        with self.assertRaises(ValueError):workspace.purge(server,a,"A",False,["/usr/bin/python"])
        with patch.object(image_runtime,"busy",return_value=True):
            self.assertEqual(self.plan(a)["image-runtime"]["reason"],"component_busy")
            with self.assertRaises(ValueError):workspace.purge(server,a,"A",False,["image-runtime"])
        target=self.root/"outside";target.mkdir();(target/"keep").write_bytes(b"safe")
        import shutil
        shutil.rmtree(self.runtime);self.runtime.symlink_to(target,target_is_directory=True)
        self.assertEqual(self.plan(a)["image-runtime"]["reason"],"unsafe_path")
        with self.assertRaises(ValueError):workspace.purge(server,a,"A",False,["image-runtime"])
        private=server.DATA/"components"/str(a);private.parent.mkdir();private.symlink_to(target,target_is_directory=True)
        out=workspace.purge(server,a,"A")
        self.assertEqual(out["cleanup"][0]["status"],"preserved")
        self.assertTrue((target/"keep").exists())
    def test_running_tasks_block_shared_cleanup(self):
        a=self.managed("A",True);b=self.project("B","general")
        server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,0,'Task','running',0)",(b,))
        self.assertEqual(self.plan(a)["image-runtime"]["reason"],"tasks_running")
        with self.assertRaises(ValueError):workspace.purge(server,a,"A",False,["image-runtime"])
        self.assertTrue(self.runtime.exists())
    def test_filesystem_failure_reported_after_project_purge(self):
        a=self.managed("A",True)
        with patch.object(image_runtime,"stop",side_effect=OSError("cannot stop")):
            out=workspace.purge(server,a,"A",False,["image-runtime"])
        self.assertEqual(out["cleanup"][0]["status"],"preserved")
        self.assertTrue(self.runtime.exists())
        self.assertEqual(server.one("select deleted from projects where id=?",(a,))["deleted"],2)
    def test_http_preview_and_purge(self):
        a=self.managed("Art",True)
        http=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        with patch.object(server,"PORT",http.server_port),patch.object(image_runtime,"stop"):
            url=f"http://127.0.0.1:{http.server_port}/api/projects/{a}/purge"
            with urllib.request.urlopen(url) as r:self.assertTrue(json.load(r)["shared"][0]["eligible"])
            req=urllib.request.Request(url,data=json.dumps({"confirmation":"Art","delete_repo":True,"cleanup":["image-sdxl"]}).encode(),headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req) as r:self.assertEqual(json.load(r)["cleanup"][0]["id"],"image-sdxl")
        self.assertTrue(self.runtime.exists())
        self.assertFalse((self.models/image_runtime.MODEL).exists())
