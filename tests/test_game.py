import base64
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import game, server, workflow

class GameTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(temp.name));p.start();self.addCleanup(p.stop)
        server.init();self.pid=server.execute("insert into projects(name) values(?)",("My Game",))
        self.root=pathlib.Path(game.init_project(server,self.pid)["path"])

    def test_scaffold_files_and_checkpoint(self):
        self.assertTrue((self.root/"project.godot").is_file())
        self.assertIn("Initialize Godot project",game.git(self.root,"log","-1","--oneline"))
        original=game.git(self.root,"rev-parse","HEAD").strip()
        f=game.read_file(server,self.pid,"main.gd")
        game.save_file(server,self.pid,{"path":"main.gd","content":f["content"]+"\n# test","sha":f["sha"]})
        with self.assertRaises(ValueError):game.save_file(server,self.pid,{"path":"main.gd","content":"bad","sha":f["sha"]})
        self.assertIn("main.gd",game.git(self.root,"status","--short"))
        game.checkpoint(server,self.pid,"Manual checkpoint")
        self.assertEqual(game.git(self.root,"status","--short"),"")
        game.restore_checkpoint(server,self.pid,original)
        self.assertNotIn("# test",(self.root/"main.gd").read_text())
        self.assertIn("Manual checkpoint",game.git(self.root,"log","--oneline"))
        with self.assertRaises(ValueError):game.save_file(server,self.pid,{"path":"../escape.gd","content":"bad"})

    def test_upload_and_source_zip(self):
        game.save_file(server,self.pid,{"path":"assets/picture.png","content":base64.b64encode(b"asset bytes").decode()},True)
        with self.assertRaises(ValueError):game.save_file(server,self.pid,{"path":"assets/picture.png","content":"YQ=="},True)
        (self.root/".env").write_text("private")
        dest=server.DATA/"source.zip";game.source_zip(self.root,dest)
        with game.zipfile.ZipFile(dest) as z:
            self.assertIn("assets/picture.png",z.namelist());self.assertNotIn(".env",z.namelist())
            self.assertFalse(any(x.startswith(".git/") for x in z.namelist()))

    def test_team_preset_and_no_model_job(self):
        with patch.object(server,"models",return_value={"models":[{"name":"local:latest"}]}):
            ids=game.create_team(server,self.pid,"local:latest")["agents"]
        cfg=workflow.team(server,self.pid);self.assertEqual(cfg["require_godot"],1)
        qa=server.one("select tools from agents where id=?",(ids[2],))
        self.assertEqual(set(json.loads(qa["tools"])),{"read","list","godot"})
        with patch.object(server.POOL,"submit"):
            tid=server.start_game_job(self.pid,"source_zip")["id"]
        server.run_game_job(tid,"source_zip")
        self.assertEqual(server.one("select status from tasks where id=?",(tid,))["status"],"done")
        b=server.one("select * from game_builds where task_id=?",(tid,))
        self.assertTrue((server.DATA/"builds"/str(self.pid)/b["file_key"]).is_file())

    def test_sandbox_command_and_missing_backend(self):
        cmd=game.command("/usr/bin/bwrap","/engine/bin","/snapshot","/scripts","/output","godot_build")
        self.assertIn("--unshare-all",cmd);self.assertIn("--disable-userns",cmd);self.assertNotIn("--share-net",cmd)
        self.assertEqual(cmd.count("--bind"),1)
        self.assertIn("/input",cmd);self.assertIn("/workspace",cmd)
        with patch.object(game.shutil,"which",return_value=None),patch.object(game.subprocess,"Popen") as start:
            result=game.execute(server.ROOT,self.root,"godot_check",{})
            self.assertEqual(result["status"],"error");start.assert_not_called()

    def test_godot_required_gate_rejects_text_only(self):
        with patch.object(server,"models",return_value={"models":[{"name":"local:latest"}]}):
            ids=game.create_team(server,self.pid,"local:latest")["agents"]
        cfg=workflow.team(server,self.pid);workflow.save_team(server,self.pid,{**cfg,"approval":False,"max_rounds":1})
        with patch.object(server.POOL,"submit"):
            tid=workflow.create(server,self.pid,{"prompt":"Implement movement"})["id"]
        plan=json.dumps({"steps":[{"id":"s1","agent_id":ids[1],"title":"Motion","task":"Write movement","criteria":"Moves","depends_on":[]}]})
        messages=iter([plan,"Implemented","I claim tests passed"])
        def fake(path,data=None,timeout=0):
            if path=="/api/tags":return {"models":[{"name":"local:latest","size":1000}]}
            if path=="/api/ps":return {"models":[]}
            return {"message":{"content":next(messages)},"done_reason":"stop"}
        with patch.object(server,"ollama",side_effect=fake):workflow.run(server,tid)
        task=server.one("select * from tasks where id=?",(tid,))
        self.assertEqual(task["status"],"needs_review",task["result"])
        self.assertIn("did not execute Godot tests",task["result"])

    def test_real_engine_scaffold_and_pack(self):
        binary,version=game.engine(server.ROOT)
        if not binary:self.skipTest("Godot 4 not installed")
        # Only run this repository's trusted scaffold, never model/user code, on the host.
        for args in (["--editor","--import"],["--quit-after","120","--fixed-fps","60"],["--export-pack","RootWasp Linux Pack",str(self.root/"sample.pck")]):
            r=subprocess.run([str(binary),"--headless","--path",str(self.root),*args],capture_output=True,text=True,timeout=40)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr)
            self.assertNotIn("SCRIPT ERROR:",r.stdout+r.stderr)
        with (self.root/"sample.pck").open("rb") as f:self.assertEqual(f.read(4),b"GDPC")
        empty=server.DATA/"empty";empty.mkdir()
        r=subprocess.run([str(binary),"--headless","--main-pack",str(self.root/"sample.pck"),"--quit-after","120","--fixed-fps","60"],cwd=empty,capture_output=True,text=True,timeout=40)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)

if __name__=="__main__": unittest.main()
