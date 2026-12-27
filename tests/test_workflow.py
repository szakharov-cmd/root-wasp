import json
import pathlib
import tempfile
import unittest
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import server
import workflow

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(self.temp.name))
        p.start(); self.addCleanup(p.stop)
        server.init()
        self.pid=server.execute("insert into projects(name) values(?)",("Studio",))
        self.other=server.execute("insert into projects(name) values(?)",("Other",))
        self.ids={}
        for name,pid in (("Producer",self.pid),("Developer",self.pid),("QA",self.pid),("Private",self.other)):
            self.ids[name]=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",
                (pid,name,name,"local:latest","",json.dumps(["delegate","write","read"])))
        self.cfg={"leader_id":self.ids["Producer"],"reviewer_id":self.ids["QA"],"approval":True,"max_rounds":2}
        workflow.save_team(server,self.pid,self.cfg)
        p=patch.object(server.POOL,"submit")
        self.submit=p.start(); self.addCleanup(p.stop)
        self.requests=[]

    def fake_model(self,responses):
        def fake(path,data=None,timeout=0):
            if path=="/api/tags":return {"models":[{"name":"local:latest","size":1000}]}
            if path=="/api/ps":return {"models":[]}
            self.requests.append(json.loads(json.dumps(data)))
            value=responses.pop(0)
            if callable(value): value=value()
            return {"message":{"content":value},"done_reason":"stop","eval_count":12,"prompt_eval_count":20}
        return patch.object(server,"ollama",side_effect=fake)

    def plan(self,steps=1):
        return json.dumps({"steps":[{"id":f"s{i}","agent_id":self.ids["Developer"],"title":f"Step {i}","task":"Write function","criteria":"Correct result","depends_on":[f"s{i-1}"] if i>1 else []} for i in range(1,steps+1)]})
    def create(self,mode="workflow"):
        return workflow.create(server,self.pid,{"prompt":"Implement interval merge","mode":mode})["id"]
    def task(self,tid):return server.one("select * from tasks where id=?",(tid,))
    def state(self,tid):return workflow.get_run(server,tid)[0]

    def test_approval_and_revision_then_qa_pass(self):
        tid=self.create()
        responses=[self.plan(),"draft implementation",'{"verdict":"FAIL","feedback":"handle empty input"}',"fixed implementation",'{"verdict":"PASS","feedback":"reviewed"}']
        with self.fake_model(responses):
            workflow.run(server,tid)
            self.assertEqual(self.task(tid)["status"],"waiting_approval")
            self.assertEqual(len(self.requests),1)
            workflow.control(server,self.pid,tid,"approve")
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        state=self.state(tid)
        self.assertEqual(state["steps"][0]["status"],"pass")
        self.assertEqual(len(state["steps"][0]["attempts"]),2)
        self.assertIn("handle empty input",json.dumps(self.requests[3]))
        self.assertNotIn("delegate", [x["function"]["name"] for x in self.requests[1].get("tools",[])])
        self.assertNotIn("tools",self.requests[2]) # independent QA cannot write or delegate
        self.assertEqual(state["calls"],5)
        self.assertEqual(state["metrics"][str(self.ids["Developer"])]["tokens"],24)
        self.assertNotIn("agents",workflow.chats(server,self.pid)[0]["workflow"])

    def test_dependency_pass_and_failure_stops_successor(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        with self.fake_model([self.plan(2),"deliverable",'{"verdict":"PASS","feedback":"good"}',"step two",'{"verdict":"FAIL","feedback":"not good"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        self.assertIn("deliverable",json.dumps(self.requests[3]))
        self.assertEqual(self.state(tid)["steps"][1]["status"],"fail")
        tid2=self.create()
        with self.fake_model([self.plan(2),"bad",'{"verdict":"FAIL","feedback":"no"}']):
            workflow.run(server,tid2)
        self.assertEqual(self.task(tid2)["status"],"needs_review")
        self.assertEqual(self.state(tid2)["steps"][1]["status"],"pending")

    def test_pause_resume_preserves_completed_work(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        def paused():
            workflow.control(server,self.pid,tid,"pause")
            return "persisted work"
        with self.fake_model([self.plan(),paused]):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"paused")
        self.assertEqual(self.state(tid)["steps"][0]["attempts"][0]["work"],"persisted work")
        workflow.control(server,self.pid,tid,"resume")
        with self.fake_model(['{"verdict":"PASS","feedback":"good"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(self.state(tid)["calls"],3)

    def test_scope_and_invalid_plan(self):
        with self.assertRaises(ValueError):
            workflow.save_team(server,self.pid,{**self.cfg,"reviewer_id":self.ids["Private"]})
        bad=json.dumps({"steps":[{"id":"s1","agent_id":self.ids["Private"],"title":"x","task":"x","criteria":"x","depends_on":[]}]})
        tid=self.create()
        with self.fake_model([bad,bad]): workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"failed")
        self.assertEqual(self.state(tid)["steps"],[])
        with self.assertRaises(ValueError):
            workflow.control(server,self.other,tid,"resume")

    def test_discussion_leader_only_and_cancel(self):
        tid=self.create("discussion")
        with self.fake_model(["discuss answer"]): workflow.run(server,tid)
        self.assertEqual(self.task(tid)["result"],"discuss answer")
        self.assertEqual([x["function"]["name"] for x in self.requests[-1].get("tools",[])],["read_file"])
        tid=self.create()
        workflow.control(server,self.pid,tid,"cancel")
        workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"cancelled")

    def test_restart_resume_review_without_repeating_work(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        def paused():
            workflow.control(server,self.pid,tid,"pause")
            return "finished before restart"
        with self.fake_model([self.plan(),paused]): workflow.run(server,tid)
        server.execute("update tasks set status='running' where id=?",(tid,))
        server.init()
        self.assertEqual(self.task(tid)["status"],"interrupted")
        workflow.control(server,self.pid,tid,"resume")
        with self.fake_model(['{"verdict":"PASS","feedback":"good"}']):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(len(self.state(tid)["steps"][0]["attempts"]),1)

    def test_budget_limit_keeps_plan_and_no_extra_calls(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        state=self.state(tid); state["calls"]=state["config"]["max_calls"]
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        with self.fake_model([]):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"failed")
        self.assertIn("budget",self.task(tid)["result"])
        self.assertEqual(len(self.requests),0)

    def test_http_project_chat_and_permission_checks(self):
        httpd=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
        port=httpd.server_address[1]
        def call(path,data=None):
            req=urllib.request.Request(f"http://127.0.0.1:{port}"+path,
                data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=5) as res:return json.load(res)
        try:
            with patch.object(server,"PORT",port),patch.object(server.updater,"DATA",server.DATA):
                self.assertEqual(call(f"/api/projects/{self.pid}/team")["leader_id"],self.ids["Producer"])
                tid=call(f"/api/projects/{self.pid}/chat",{"mode":"workflow","prompt":"Test"})["id"]
                self.assertEqual(call(f"/api/projects/{self.pid}/chat")[0]["id"],tid)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    call(f"/api/projects/{self.other}/chat/{tid}/cancel",{})
                self.assertEqual(err.exception.code,400)
                call(f"/api/projects/{self.pid}/chat/{tid}/cancel",{})
                self.assertEqual(self.task(tid)["status"],"cancelled")
        finally:
            httpd.shutdown();httpd.server_close();thread.join(timeout=5)

    def test_existing_database_migration_preserves_old_task(self):
        # Drop the new column (simulate a v1 database containing old completed work).
        with server.db() as c:
            c.execute("alter table tasks drop column mode")
            tid=c.execute("insert into tasks(project_id,agent_id,prompt,status,result,created) values(?,?,?,?,?,?)",
                (self.pid,self.ids["Producer"],"old","done","old result",0)).lastrowid
        server.init()
        old=self.task(tid)
        self.assertEqual(old["mode"],"direct")
        self.assertEqual(old["result"],"old result")
        self.assertEqual(old["status"],"done")
        self.assertEqual(workflow.chats(server,self.pid),[])

    def test_invalid_qa_never_passes(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        with self.fake_model([self.plan(),"work","PASS!"]):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")

if __name__=="__main__":unittest.main()
