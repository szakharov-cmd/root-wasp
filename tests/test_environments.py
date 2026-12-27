import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import server, project_env, workflow, game

class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name));p.start();self.addCleanup(p.stop)
        server.init()
    def project(self,profile="general",caps=()):
        env=project_env.normalize({"profile":profile,"capabilities":list(caps)})
        return server.execute("insert into projects(name,environment) values(?,?)",(profile,json.dumps(env)))
    def agent(self,pid,tools):
        return server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(pid,"A","role","local:latest","",json.dumps(tools)))
    def test_workspace_templates(self):
        for profile,expected,absent in (("general","README.md","project.godot"),("python","test_main.py","project.godot"),("design","brief.md","main.py"),("godot","project.godot","main.py")):
            pid=self.project(profile)
            root=pathlib.Path(project_env.init_workspace(server,pid)["path"])
            self.assertTrue((root/expected).is_file());self.assertFalse((root/absent).exists())
            self.assertEqual(game.git(root,"status","--short"),"")
        pid=self.project("custom",["godot","python","design"])
        root=pathlib.Path(project_env.init_workspace(server,pid)["path"])
        for f in ("project.godot","main.py","brief.md"):self.assertTrue((root/f).is_file())
    def test_migration_preserves_existing_capabilities(self):
        pid=server.execute("insert into projects(name) values('Legacy')")
        self.agent(pid,["execute","godot"])
        server.init()
        self.assertEqual(project_env.get(server,pid),{"profile":"custom","capabilities":["python","godot"]})
        self.assertTrue(server.one("select environment from projects where id=?",(pid,))["environment"])
    def test_scoped_tools_and_gate(self):
        pid=self.project("design")
        aid=self.agent(pid,["read","execute","godot"])
        agent=server.one("select * from agents where id=?",(aid,))
        tid=server.execute("insert into tasks(project_id,agent_id,prompt,created) values(?,?,?,0)",(pid,aid,"Test"))
        self.assertEqual(project_env.allowed(project_env.get(server,pid),["read","execute","godot"]),["read"])
        with patch.object(server.runner,"execute") as run:
            with self.assertRaises(ValueError):server.execute_code(agent,tid,"run_python_tests",{},["execute"],None)
            run.assert_not_called()
        with self.assertRaises(ValueError):server.start_game_job(pid,"godot_check")
        with self.assertRaises(ValueError):project_env.validate_gates(project_env.get(server,pid),{"require_tests":1})
        with self.assertRaises(ValueError):project_env.update(server,pid,{"profile":"python"})
        server.execute("update tasks set status='done' where id=?",(tid,))
        project_env.update(server,pid,{"profile":"python"})
        self.assertEqual(project_env.allowed(project_env.get(server,pid),["read","execute","godot"]),["read","execute"])
    def test_incompatible_gate_rolls_back(self):
        pid=self.project("python")
        a=self.agent(pid,[]);b=self.agent(pid,["execute"])
        workflow.save_team(server,pid,{"leader_id":a,"reviewer_id":b,"require_tests":True})
        with self.assertRaises(ValueError):project_env.update(server,pid,{"profile":"design"})
        self.assertEqual(project_env.get(server,pid)["profile"],"python")
    def test_old_workflow_cannot_resume_after_change(self):
        pid=self.project("general")
        a=self.agent(pid,[]);b=self.agent(pid,[]);self.agent(pid,[])
        workflow.save_team(server,pid,{"leader_id":a,"reviewer_id":b})
        with patch.object(server.POOL,"submit"):
            tid=workflow.create(server,pid,{"prompt":"Work"})["id"]
        server.execute("update tasks set status='needs_review' where id=?",(tid,))
        project_env.update(server,pid,{"profile":"design"})
        with self.assertRaisesRegex(ValueError,"environment changed"):workflow.control(server,pid,tid,"extend",{"rounds":1})
    def test_invalid_profiles(self):
        for env in ({"profile":"bad"},{"profile":"custom","capabilities":["bash"]},{"profile":"custom","capabilities":[{}]}):
            with self.assertRaises(ValueError):project_env.normalize(env)
