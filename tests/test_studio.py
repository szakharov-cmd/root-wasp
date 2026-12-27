import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import server

class StudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.data=pathlib.Path(self.tmp.name)
        self.patch=patch.object(server,"DATA",self.data)
        self.patch.start()
        server.init()
        self.pid=server.execute("insert into projects(name) values(?)",("RPG",))
        self.other=server.execute("insert into projects(name) values(?)",("Personal",))
        self.root=self.data/"repos"/str(self.pid)
        self.root.mkdir()
        (self.root/"hello.txt").write_text("original")
        server.execute("update projects set repo=? where id=?",(str(self.root),self.pid))
    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()
    def agent(self,name,pid=None,tools=()):
        return server.execute("insert into agents(project_id,name,role,model,prompt,tools,context) values(?,?,?,?,?,?,?)",(pid or self.pid,name,"role","local:latest","",json.dumps(tools),16384))
    def task(self,aid):
        return server.execute("insert into tasks(project_id,agent_id,prompt,created) values(?,?,?,?)",(self.pid,aid,"Do a task",0))
    def test_scoped_path(self):
        self.assertEqual(server.path_for(self.root,"hello.txt"),self.root/"hello.txt")
        for p in ("../outside","/etc/passwd",".git/config"):
            with self.assertRaises(ValueError):server.path_for(self.root,p)
        (self.root/"symlink").symlink_to("/etc")
        with self.assertRaises(ValueError):server.path_for(self.root,"symlink/passwd")
    def test_compat(self):
        h={"gpus":[{"free":16*1024**3}],"ram_available":27*1024**3}
        self.assertEqual(server.compatibility(6*1024**3,16384,h)["status"],"likely")
        self.assertEqual(server.compatibility(23*1024**3,16384,h)["status"],"offload")
    def test_real_delegation_engine_mock_llm(self):
        producer=self.agent("Producer",tools=["delegate"])
        self.agent("Developer",tools=["write"])
        self.agent("Private",self.other,tools=["read"])
        responses=[
            {"message":{"tool_calls":[{"function":{"name":"delegate","arguments":{"agent":"Developer","task":"Write a file"}}}]}},
            {"message":{"tool_calls":[{"function":{"name":"write_file","arguments":{"path":"hello.txt","content":"new content"}}}]}},
            {"message":{"content":"Written"}},
            {"message":{"content":"Done"}},
        ]
        def fake(path,data=None,timeout=0):
            if path=="/api/tags":return {"models":[{"name":"local:latest","size":1000}]}
            if path=="/api/ps":return {"models":[]}
            return responses.pop(0)
        tid=self.task(producer)
        with patch.object(server,"ollama",side_effect=fake):server.run_task(tid)
        task=server.one("select * from tasks where id=?",(tid,))
        self.assertEqual(task["status"],"done",task["result"])
        self.assertEqual((self.root/"hello.txt").read_text(),"new content")
        self.assertIn("Developer: write_file",task["logs"])
        self.assertNotIn("Private:",task["logs"])
    def test_final_token_limit_retries_without_repeating_delegation(self):
        producer=self.agent("Producer",tools=["delegate"])
        dev=self.agent("Developer")
        qa=self.agent("QA")
        model="qwen3.5:9b-q4_K_M"
        for aid in (producer,dev,qa):
            server.execute("update agents set model=? where id=?",(model,aid))
        def delegate(name):
            return {"message":{"thinking":"internal trace", "tool_calls":[
                {"function":{"name":"delegate","arguments":{"agent":name,"task":"help"}}}]},
                "done_reason":"stop"}
        responses=[delegate("Developer"),
            {"message":{"content":"Implementation"}, "done_reason":"stop"},
            delegate("QA"),
            {"message":{"content":"PASS"}, "done_reason":"stop"},
            {"message":{"thinking":"long internal trace","content":""},
                "done_reason":"length","eval_count":4096,"eval_duration":60_000_000_000},
            {"message":{"content":"Implementation reviewed: PASS"}, "done_reason":"stop"}]
        requests=[]
        def fake(path,data=None,timeout=0):
            if path=="/api/tags": return {"models":[{"name":model,"size":1000}]}
            if path=="/api/ps": return {"models":[]}
            requests.append(json.loads(json.dumps(data)))
            return responses.pop(0)
        tid=self.task(producer)
        with patch.object(server,"ollama",side_effect=fake), patch.dict(server.os.environ,{"STUDIO_QWEN_THINK":"0"}):
            server.run_task(tid)
        task=server.one("select * from tasks where id=?",(tid,))
        self.assertEqual(task["status"],"done",task["result"])
        self.assertEqual(len(requests),6)
        self.assertEqual(requests[-2]["options"]["num_predict"],4096)
        self.assertEqual(requests[-1]["options"]["num_predict"],8192)
        self.assertIs(requests[-1]["think"],False)
        self.assertEqual(requests[-1]["messages"],requests[-2]["messages"])
        self.assertIn("Implementation",json.dumps(requests[-1]["messages"]))
        self.assertIn("PASS",json.dumps(requests[-1]["messages"]))
        self.assertIn("internal trace",json.dumps(requests[-1]["messages"]))
        self.assertNotIn("internal trace",task["logs"])
        self.assertIn("retrying same step",task["logs"])
        self.assertIn("68.3 tok/s",task["logs"])

    def test_truncated_partial_answer_not_marked_done(self):
        tid=self.task(self.agent("Tester"))
        def fake(path,data=None,timeout=0):
            if path=="/api/tags": return {"models":[{"name":"local:latest","size":1000}]}
            if path=="/api/ps": return {"models":[]}
            return {"message":{"content":"Partial code"}, "done_reason":"length",
                    "eval_count":data["options"]["num_predict"]}
        with patch.object(server,"ollama",side_effect=fake): server.run_task(tid)
        task=server.one("select * from tasks where id=?",(tid,))
        self.assertEqual(task["status"],"failed")
        self.assertIn("reason=length",task["result"])
        self.assertIn("answer=partial",task["result"])
        self.assertIn("Task failed",task["logs"])

    def test_truncated_tool_call_not_executed_before_retry(self):
        aid=self.agent("Developer",tools=["write"])
        tid=self.task(aid)
        responses=[
            {"done_reason":"length","message":{"tool_calls":[
                {"function":{"name":"write_file","arguments":{"path":"hello.txt","content":"partial"}}}]}},
            {"done_reason":"stop","message":{"content":"No write needed"}}]
        def fake(path,data=None,timeout=0):
            if path=="/api/tags": return {"models":[{"name":"local:latest","size":1000}]}
            if path=="/api/ps": return {"models":[]}
            return responses.pop(0)
        with patch.object(server,"ollama",side_effect=fake): server.run_task(tid)
        self.assertEqual((self.root/"hello.txt").read_text(),"original")
        self.assertEqual(server.one("select status from tasks where id=?",(tid,))["status"],"done")

    def test_save_artifact_without_repo_and_permission(self):
        server.execute("update projects set repo='' where id=?",(self.pid,))
        for permission in (True,False):
            aid=self.agent("Writer"+str(permission),tools=["write"] if permission else [])
            tid=self.task(aid)
            responses=[{"message":{"tool_calls":[{"function":{"name":"save_artifact","arguments":{"name":"design.md","content":"Design draft"}}}]}},{"message":{"content":"Done"}}]
            def fake(path,data=None,timeout=0):
                if path=="/api/tags":return {"models":[{"name":"local:latest","size":1000}]}
                if path=="/api/ps":return {"models":[]}
                return responses.pop(0)
            with patch.object(server,"ollama",side_effect=fake):server.run_task(tid)
            files=server.rows("select * from artifacts where task_id=? and name='design.md'",(tid,))
            self.assertEqual(bool(files),permission)
            if permission:self.assertEqual(files[0]["content"],"Design draft")

    def test_remote_models_blocked(self):
        for model in ["test:cloud","test-cloud","cloud"]:
            with self.assertRaises(ValueError): server.agent_data({"name":"Test","model":model})
    def test_interrupted(self):
        tid=self.task(self.agent("A"))
        server.init()
        self.assertEqual(server.one("select status from tasks where id=?",(tid,))["status"],"interrupted")
if __name__=="__main__":unittest.main()
