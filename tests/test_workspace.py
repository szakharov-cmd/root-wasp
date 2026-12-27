import json
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch
import server, workspace, jobs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name));p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=server.execute("insert into projects(name) values('A')")
        self.other=server.execute("insert into projects(name) values('B')")
        self.aid=server.execute("insert into agents(project_id,name,role,model,prompt) values(?,?,?,?,?)",(self.pid,"Dev","Developer","local:latest",""))
        self.tid=server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(self.pid,self.aid,"task","done",time.time()))

    def test_artifacts_are_scoped_and_versioned(self):
        server.artifact(self.tid,"report","result.md","report","one",self.aid)
        server.artifact(self.tid,"report","result.md","report","two",self.aid)
        server.artifact(self.tid,"report","result.md","report","two",self.aid)
        items=workspace.artifacts(server,self.pid)
        self.assertEqual(len(items),2)
        self.assertEqual(workspace.get_artifact(server,self.pid,items[0]["id"])["content"],"two")
        self.assertEqual(workspace.artifacts(server,self.other),[])
        with self.assertRaises(ValueError):workspace.get_artifact(server,self.other,items[0]["id"])

    def test_actual_outputs_snapshot_and_missing(self):
        import deliverables
        root=server.DATA/"repos"/str(self.pid);root.mkdir()
        server.execute("update projects set repo=? where id=?",(str(root),self.pid))
        path=root/"logo.svg";path.write_text("<svg/>")
        server.artifact(self.tid,"file:1:logo.svg","logo.svg","file","<svg/>",self.aid)
        server.artifact(self.tid,"report","result.md","report","I made a PNG",self.aid)
        server.artifact(self.tid,"saved:1","notes.md","deliverable","notes",self.aid)
        task=server.one("select * from tasks where id=?",(self.tid,))
        self.assertEqual(deliverables.missing(server,task,["logo.svg","image.png"]),["image.png"])
        names={x["name"]:x for x in deliverables.collect(server,self.pid,self.tid)}
        self.assertEqual(set(names),{"logo.svg","notes.md"})
        self.assertTrue(names["logo.svg"]["verified"])
        path.write_text("changed")
        self.assertEqual(deliverables.missing(server,task,["logo.svg"]),["logo.svg"])
        self.assertTrue(deliverables.collect(server,self.pid,self.tid)[1]["available"])
        with patch("repositories.open_path",side_effect=lambda p:{"path":str(p),"requested":True}):
            folder=pathlib.Path(deliverables.open_folder(server,self.pid,self.tid)["path"])
        self.assertTrue(any(p.read_text()=="<svg/>" for p in folder.iterdir()))
        with self.assertRaises(ValueError):deliverables.collect(server,self.other,self.tid)

    def test_archive_and_trash_are_reversible(self):
        workspace.archive(server,self.pid,self.tid,True)
        self.assertEqual(workspace.list_tasks(server,self.pid)[0]["archived"],1)
        workspace.archive(server,self.pid,self.tid,False)
        workspace.trash(server,self.pid,True)
        self.assertEqual(server.one("select deleted from projects where id=?",(self.pid,))["deleted"],1)
        workspace.trash(server,self.pid,False)
        self.assertEqual(len(workspace.list_tasks(server,self.pid)),1)
        server.execute("update tasks set status='running' where id=?",(self.tid,))
        with self.assertRaises(ValueError):workspace.trash(server,self.pid,True)
        with self.assertRaises(ValueError):workspace.archive(server,self.pid,self.tid,True)
        with self.assertRaises(ValueError):workspace.archive(server,self.other,self.tid,True)

    def test_permanent_deletion_requires_trash_and_confirmation(self):
        repo=server.DATA/"repos"/str(self.pid);repo.mkdir()
        (repo/"game.txt").write_text("keep")
        server.execute("update projects set repo=? where id=?",(str(repo),self.pid))
        server.artifact(self.tid,"report","result.md","report","keep until purge")
        with self.assertRaises(ValueError):workspace.purge(server,self.pid,"A")
        workspace.trash(server,self.pid,True)
        with self.assertRaises(ValueError):workspace.purge(server,self.pid,"B")
        result=workspace.purge(server,self.pid,"A")
        self.assertEqual(result["preserved_repo"],str(repo))
        self.assertTrue((repo/"game.txt").exists())
        self.assertEqual(workspace.list_tasks(server,self.pid),[])
        self.assertEqual(workspace.artifacts(server,self.pid),[])
        self.assertEqual(server.one("select status from tasks where id=?",(self.tid,))["status"],"deleted")
        server.artifact(self.tid,"late","late.md","report","late write")
        self.assertEqual(workspace.artifacts(server,self.pid),[])
        with self.assertRaises(ValueError):workspace.trash(server,self.pid,False)

    def test_detail_journal_and_samples(self):
        server.log(self.tid,"handoff","handoff",source=self.aid,target=self.aid)
        server.execute("insert into resource_samples(task_id,time,cpu,ram_used,ram_total) values(?,?,?,?,?)",(self.tid,time.time(),25,100,200))
        detail=workspace.detail(server,self.pid,self.tid)
        self.assertEqual(detail["samples"][0]["cpu"],25)
        self.assertEqual(detail["events"][0]["kind"],"handoff")
        with self.assertRaises(ValueError):workspace.detail(server,self.other,self.tid)

    def test_stop_queued_does_not_run(self):
        server.execute("update tasks set status='queued' where id=?",(self.tid,))
        server.stop_task(self.pid,self.tid)
        with patch.object(server,"run_agent") as run:
            server.run_task(self.tid)
            run.assert_not_called()
        self.assertEqual(server.one("select status from tasks where id=?",(self.tid,))["status"],"cancelled")

    def test_migration_recovers_old_output(self):
        server.execute("update tasks set result='old answer',logs=? where id=?",(json.dumps([{"time":1,"message":"old log"}]),self.tid))
        server.init();server.init()
        self.assertEqual(len(workspace.artifacts(server,self.pid)),1)
        self.assertEqual(len(workspace.journal(server,self.pid,self.tid)),1)

    def test_workspace_http_routes(self):
        server.artifact(self.tid,"report","result.md","report","download me",self.aid)
        aid=workspace.artifacts(server,self.pid)[0]["id"]
        web=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        thread=threading.Thread(target=web.serve_forever,daemon=True);thread.start()
        self.addCleanup(web.server_close);self.addCleanup(web.shutdown)
        with patch.object(server,"PORT",web.server_port):
            def req(path,data=None):
                r=urllib.request.Request(f"http://127.0.0.1:{web.server_port}"+path,
                    data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json"})
                for attempt in range(5):
                    try:return urllib.request.urlopen(r,timeout=3)
                    except urllib.error.HTTPError as e:
                        if e.code!=409 or attempt==4:raise
                        time.sleep(.025)
            base=f"/api/projects/{self.pid}"
            with req(base+"/workspace") as r:self.assertEqual(json.load(r)[0]["id"],self.tid)
            with req(base+f"/tasks/{self.tid}") as r:self.assertEqual(json.load(r)["artifacts"][0]["id"],aid)
            with req(base+f"/artifacts/{aid}/download") as r:
                self.assertEqual(r.read(),b"download me")
                self.assertIn("attachment",r.headers["Content-Disposition"])
            with self.assertRaises(urllib.error.HTTPError):req(f"/api/projects/{self.other}/artifacts/{aid}")
            with req(base+f"/tasks/{self.tid}/rename",{"title":"Updated title"}) as r:self.assertEqual(json.load(r)["title"],"Updated title")
            with req(base+"/workspace") as r:self.assertEqual(json.load(r)[0]["title"],"Updated title")
            with self.assertRaises(urllib.error.HTTPError):req(f"/api/projects/{self.other}/tasks/{self.tid}/rename",{"title":"Other"})
            with req(base+f"/tasks/{self.tid}/archive",{}) as r:self.assertEqual(r.status,200)
            with req(base+"/trash",{}) as r:self.assertEqual(r.status,200)
            with self.assertRaises(urllib.error.HTTPError):req(base+"/workspace")
            with req(base+"/restore",{}) as r:self.assertEqual(r.status,200)
            with req(base+"/workspace") as r:self.assertEqual(json.load(r)[0]["archived"],1)

    def test_stop_disconnects_only_request(self):
        started=threading.Event(); release=threading.Event(); finished=threading.Event(); errors=[]
        class Slow(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                started.set();release.wait(5)
                try:self.send_response(200);self.end_headers();self.wfile.write(b'{}')
                except OSError:pass
        http=ThreadingHTTPServer(("127.0.0.1",0),Slow)
        thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown);self.addCleanup(release.set)
        server.execute("update tasks set status='running' where id=?",(self.tid,))
        def run():
            try:
                with jobs.context(self.tid,lambda:server.check_stop(self.tid)):
                    jobs.chat(http.server_port,{},10)
            except Exception as e:errors.append(e)
            finally:finished.set()
        threading.Thread(target=run,daemon=True).start()
        self.assertTrue(started.wait(3))
        with self.assertRaises(ValueError):server.stop_task(self.other,self.tid)
        server.stop_task(self.pid,self.tid)
        self.assertTrue(finished.wait(3))
        self.assertIsInstance(errors[0],jobs.TaskStopped)

if __name__=="__main__":unittest.main()
