import io
import json
import pathlib
import tempfile
import unittest
import zipfile
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import server, repositories, workspace, project_env, components, research, game

class ProjectManagementTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name)/"data");p.start();self.addCleanup(p.stop)
        server.init();self.base=pathlib.Path(tmp.name)
    def project(self,name):
        return server.execute("insert into projects(name,environment) values(?,?)",(name,json.dumps({"profile":"general","capabilities":[]})))
    def task(self,pid):
        return server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,0,'Task','done',0)",(pid,))
    def test_project_number_is_stable(self):
        a,b=self.project("A"),self.project("B")
        a1,b1,a2=self.task(a),self.task(b),self.task(a)
        self.assertEqual([x["project_number"] for x in workspace.list_tasks(server,a)],[2,1])
        self.assertEqual(workspace.detail(server,b,b1)["project_number"],1)
        workspace.archive(server,a,a1,True);server.init();self.task(a)
        self.assertEqual([x["project_number"] for x in workspace.list_tasks(server,a)],[3,2,1])
    def test_named_repo_rename_and_archive_purge(self):
        pid=self.project("My Game");root=pathlib.Path(project_env.init_workspace(server,pid)["path"])
        self.assertEqual(root.name,"My-Game")
        (root/"notes.txt").write_text("uncommitted")
        (root/".env").write_text("not archived")
        before=game.git(root,"rev-parse","HEAD").strip()
        result=repositories.rename(server,pid,"New Name")
        dest=pathlib.Path(result["path"]);self.assertEqual(dest.name,"New-Name")
        self.assertFalse(root.exists());self.assertEqual(game.git(dest,"rev-parse","HEAD").strip(),before)
        self.assertEqual(game.managed(server,pid),dest)
        output=io.BytesIO()
        repositories.archive(server,pid,output)
        with zipfile.ZipFile(output) as z:
            self.assertEqual(z.read("notes.txt"),b"uncommitted");self.assertIn(".git/HEAD",z.namelist());self.assertNotIn(".env",z.namelist())
        workspace.trash(server,pid,True)
        self.assertEqual(workspace.purge(server,pid,"My Game",True)["preserved_repo"],"")
        self.assertFalse(dest.exists())
    def test_legacy_repo_rename(self):
        pid=self.project("Legacy");root=server.DATA/"repos"/str(pid);root.mkdir()
        (root/"file.txt").write_text("legacy")
        server.execute("update projects set repo=? where id=?",(str(root),pid))
        dest=pathlib.Path(repositories.rename(server,pid,"Legacy folder")["path"])
        self.assertEqual((dest/"file.txt").read_text(),"legacy")
        self.assertEqual(game.managed(server,pid),dest)
    def test_import_scan_no_original_changes_and_external_preserved(self):
        source=self.base/"Existing";source.mkdir()
        (source/"project.godot").write_text("config_version=5")
        (source/"helper.py").write_text("print(1)")
        (source/"package.json").write_text("{}")
        (source/".env").write_text("secret")
        pid=self.project("Imported")
        out=repositories.import_source(server,pid,str(source))
        self.assertEqual(out["scan"]["environment"]["capabilities"],["python","godot"])
        self.assertEqual(out["scan"]["unsupported"],["Node.js"])
        root=pathlib.Path(out["path"]);self.assertFalse((root/".env").exists())
        self.assertEqual((source/".env").read_text(),"secret")
        other=self.project("Attached")
        server.execute("update projects set repo=? where id=?",(str(source),other))
        workspace.trash(server,other,True);workspace.purge(server,other,"Attached",True)
        self.assertTrue(source.exists())
    def test_research_permission_and_private_addresses(self):
        aid=server.agent_data({"name":"Research","model":"local","tools":["research"]})
        self.assertIn("research",json.loads(aid[4]))
        with patch.object(research.socket,"getaddrinfo",return_value=[(2,1,6,"",("127.0.0.1",443))]):
            with self.assertRaises(ValueError):research.address("test.example")
        with patch.object(research.socket,"getaddrinfo",return_value=[(2,1,6,"",("8.8.8.8",443)),(2,1,6,"",("192.168.1.1",443))]):
            with self.assertRaises(ValueError):research.address("test.example")
        with self.assertRaises(ValueError):research.fetch("http://example.org")
        with self.assertRaises(ValueError):research.fetch("https://user:pass@example.org")
        with patch.object(research,"fetch",return_value=("https://example.org","<html><script>hidden</script><p>Evidence</p></html>","text/html")):
            self.assertEqual(research.read("https://example.org")["text"],"Evidence")
    def test_select_global_and_scoped_runtime(self):
        a,b=self.project("A"),self.project("B")
        project_env.update(server,a,{"profile":"godot"})
        with patch.object(components,"probe",return_value={"path":"/usr/bin/godot","version":"4.5.1"}):
            components.select(server,a,{"mode":"global","path":"/usr/bin/godot"})
            self.assertEqual(components.engine(server,a),(pathlib.Path("/usr/bin/godot"),"4.5.1"))
        self.assertEqual(components.config(server,b),{})
        with self.assertRaises(ValueError):components.select(server,b,{"mode":"global","path":"/usr/bin/godot"})
    def test_http_import_edit_and_archive(self):
        source=self.base/"Source";source.mkdir();(source/"test.py").write_text("print(1)")
        http=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        with patch.object(server,"PORT",http.server_port):
            def req(path,data=None):
                r=urllib.request.Request(f"http://127.0.0.1:{http.server_port}"+path,data=json.dumps(data).encode() if data is not None else None,headers={"Content-Type":"application/json"})
                return urllib.request.urlopen(r,timeout=10)
            with req("/api/projects",{"name":"Import","import_path":str(source)}) as r:pid=json.load(r)["id"]
            base=f"/api/projects/{pid}"
            with req(base+"/scan") as r:self.assertEqual(json.load(r)["environment"]["profile"],"python")
            with req(base+"/edit",{"name":"Edited","description":"New"}) as r:self.assertEqual(r.status,200)
            with req(base+"/repository/rename",{"name":"NewRepo"}) as r:root=pathlib.Path(json.load(r)["path"])
            with req(base+"/trash",{}) as r:self.assertEqual(r.status,200)
            with req(base+"/repository/archive") as r:
                with zipfile.ZipFile(io.BytesIO(r.read())) as z:self.assertIn("test.py",z.namelist())
            with req(base+"/purge",{"confirmation":"Edited","delete_repo":True}) as r:self.assertFalse(json.load(r)["preserved_repo"])
            self.assertFalse(root.exists());self.assertTrue(source.exists())
