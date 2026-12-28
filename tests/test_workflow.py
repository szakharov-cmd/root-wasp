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

    def test_file_contract_blocks_text_claim_and_recovers(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        plan=json.loads(self.plan());plan.update(title="Interval merge implementation",requires_files=True,outputs=["solution.md"])
        with self.fake_model([json.dumps(plan),"I saved solution.md"]):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["title"],"Interval merge implementation")
        self.assertEqual(self.task(tid)["status"],"needs_review")
        self.assertEqual(self.state(tid)["attention"],"missing_outputs")
        self.assertEqual(self.state(tid)["calls"],2)  # no wasted QA call
        workflow.control(server,self.pid,tid,"resume")
        def saved():
            server.artifact(tid,"saved:test","solution.md","deliverable","actual output",self.ids["Developer"])
            return "Saved the actual file"
        with self.fake_model([saved,'{"verdict":"PASS","feedback":"verified"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertTrue(server.workspace.detail(server,self.pid,tid)["deliverables"][0]["verified"])

    def design_stage_fixture(self,rounds=2):
        import hashlib
        from test_adapters import png
        server.execute("update projects set environment=? where id=?",(json.dumps({"profile":"design"}),self.pid))
        server.execute("update agents set name='Image Artist',role='Generative artist',tools=? where id=?",(json.dumps(["read","write","image_generation"]),self.ids["Developer"]))
        planner=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Concept","Art direction","local:latest","",json.dumps(["read"])))
        root=server.DATA/"repos"/str(self.pid);root.mkdir()
        server.execute("update projects set repo=? where id=?",(str(root),self.pid))
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":rounds})
        plan={"requires_files":True,"outputs":["art.png"],"steps":[
            {"id":"concept","agent_id":planner,"title":"Concept","task":"Describe concept","criteria":"Clear art direction","output_kind":"text","outputs":[],"depends_on":[]},
            {"id":"art","agent_id":self.ids["Developer"],"title":"Generate art","task":"Render artwork","criteria":"Real art.png","output_kind":"image","outputs":["art.png"],"depends_on":["concept"]},
            {"id":"report","agent_id":planner,"title":"Report","task":"Summarize","criteria":"Concise report","output_kind":"text","outputs":[],"depends_on":["art"]}]}
        tid=self.create()
        def record(agent=None):
            data=png(32,32);(root/"art.png").write_bytes(data)
            server.artifact(tid,"export:"+str(server.time.time_ns()),"manifest.json","export",json.dumps([{"path":"art.png","size":len(data),"sha256":hashlib.sha256(data).hexdigest(),"adapter":"image_generation"}]),agent or self.ids["Developer"])
            return "Generated real art.png"
        return tid,plan,record,root

    def test_direct_design_excludes_legacy_layout_and_reviews_finished_art(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        state=self.state(tid)
        state["environment"]["design_mode"]="direct"
        server.execute("update projects set environment=? where id=?",(json.dumps(state["environment"]),self.pid))
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Layout Designer","Typography and composition","local:latest","",json.dumps(["read","write","layout"])))
        state["agents"][str(aid)]=server.one("select * from agents where id=?",(aid,))
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,record,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertIn("DIRECT DESIGN MODE",self.requests[0]["messages"][-1]["content"])
        self.assertNotIn('"name": "Layout Designer"',self.requests[0]["messages"][-1]["content"])
        self.assertIn("DIRECT MODE",self.requests[3]["messages"][0]["content"])
        self.assertIn("legibility",self.requests[4]["messages"][-1]["content"])
        self.assertNotIn("Background artwork only",self.requests[4]["messages"][-1]["content"])
        self.assertIn("Final visual QA",self.state(tid)["steps"][1]["attempts"][0]["review"]["feedback"])

    def test_performance_mode_persists_and_explicit_large_image_is_not_resized(self):
        import runtime_policy
        import image_adapter
        self.assertEqual(runtime_policy.get(server)["mode"],"balanced")
        policy=runtime_policy.save(server,{"mode":"background"})
        self.assertEqual(runtime_policy.get(server),policy)
        self.assertEqual(image_adapter.parameters("model",{"prompt":"Poster"},performance=policy)["width"],768)
        with self.assertRaises(ValueError):
            image_adapter.parameters("model",{"prompt":"Poster","width":1024,"height":1024},performance=policy)
        with self.assertRaises(ValueError):
            runtime_policy.save(server,{"mode":"unknown"})

    def test_flux_klein_public_index_uses_explicit_allowlist(self):
        import hf_import
        index={"_class_name":"Flux2KleinPipeline","is_distilled":True,
               "scheduler":["diffusers","FlowMatchEulerDiscreteScheduler"],
               "text_encoder":["transformers","Qwen3ForCausalLM"],
               "tokenizer":["transformers","Qwen2TokenizerFast"],
               "transformer":["diffusers","Flux2Transformer2DModel"],
               "vae":["diffusers","AutoencoderKLFlux2"]}
        self.assertEqual(hf_import.validate_index(index),"Flux2KleinPipeline")
        index["transformer"]=["custom_module","Flux2Transformer2DModel"]
        with self.assertRaises(ValueError):
            hf_import.validate_index(index)

    def test_design_no_qa_before_actual_image_and_auto_retry(self):
        tid,plan,record,_=self.design_stage_fixture()
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,"I promise art.png",record,good,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        state=self.state(tid);art=state["steps"][1]
        self.assertEqual(art["attempts"][0]["review"]["code"],"missing_outputs")
        self.assertEqual(art["attempts"][1]["verified_outputs"],["art.png"])
        self.assertEqual(state["metrics"][str(self.ids["QA"])]["calls"],4)
        handoffs=server.rows("select * from workspace_events where task_id=? and kind='handoff'",(tid,))
        self.assertEqual(len([x for x in handoffs if x["source_id"]==self.ids["Developer"] and x["target_id"]==self.ids["QA"]]),1)
        self.assertIn("concept/text-only",self.requests[2]["messages"][-1]["content"])
        self.assertIn("images",self.requests[5]["messages"][-1])
        self.assertNotIn("images",self.requests[-1]["messages"][-1])

    def test_hybrid_layout_text_verified_after_background(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        # Install the real layout role in this task's saved team snapshot.
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Layout Designer","Typography and composition","local:latest","",json.dumps(["read","write","layout"])))
        state=self.state(tid);state["agents"][str(aid)]=server.one("select * from agents where id=?",(aid,))
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        plan["steps"][-1].update(agent_id=aid,title="Layout",task="Add exact title",criteria="Exact editable text",output_kind="files",outputs=["poster.svg"])
        plan["outputs"].append("poster.svg")
        good='{"verdict":"PASS","feedback":"checked"}'
        def compose():
            result=json.loads(server.execute_code(state["agents"][str(aid)],tid,"compose_layout",{"source":"art.png","output":"poster.svg","layers":[{"text":"Привет!","x":16,"y":16,"size":8,"anchor":"middle"}]},["read","write","layout"],None))
            self.assertEqual(result["status"],"completed",result)
            return "Saved poster.svg"
        with self.fake_model([json.dumps(plan),"concept",good,record,good,compose,good]),patch.object(server.attachments,"vision",return_value=True),patch.object(server.game,"managed",return_value=root):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertIn("Background artwork only",self.requests[4]["messages"][-1]["content"])
        self.assertIn("Привет!",self.requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.state(tid)["steps"][-1]["attempts"][-1]["verified_outputs"],["poster.svg"])

    def test_background_defers_typography_even_with_vector_layout_and_bad_planner_criteria(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Vector Designer","Editable graphics","local:latest","",json.dumps(["read","write","inkscape"])))
        state=self.state(tid);state["agents"][str(aid)]=server.one("select * from agents where id=?",(aid,))
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        plan["steps"][1]["criteria"]="Final exact typography, readable headline"
        # Deliberately omit the dependency and use a Vector Designer, as some models do.
        plan["steps"][-1].update(agent_id=aid,title="Compose Layout with Typography",task="Add actual text",criteria="Exact editable text",output_kind="files",outputs=["poster.svg"],depends_on=["concept"])
        plan["outputs"].append("poster.svg")
        good='{"verdict":"PASS","feedback":"checked"}'
        premature=json.dumps({"verdict":"FAIL","feedback":"No headline","issues":[{"category":"typography","feedback":"No headline"}]})
        def compose():
            server.artifact(tid,"saved:poster","poster.svg","deliverable",'<svg xmlns="http://www.w3.org/2000/svg"><text>Headline</text></svg>',aid)
            return "Saved poster.svg"
        with self.fake_model([json.dumps(plan),"concept",good,record,premature,compose,good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        art=self.state(tid)["steps"][1]
        self.assertEqual(len(art["attempts"]),1)
        self.assertIn("deferred",art["attempts"][0]["review"]["feedback"])
        self.assertIn("art",self.state(tid)["steps"][-1]["depends_on"])
        self.assertIn("MANDATORY STAGE SCOPE",self.requests[4]["messages"][0]["content"])
        self.assertNotIn("Background artwork only",self.requests[-1]["messages"][-1]["content"])

    def test_invalid_visual_qa_retries_and_resume_preserves_image(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,record,'{"verdict":"maybe"}','not JSON']),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        state=self.state(tid);art=state["steps"][1]
        self.assertEqual(state["attention"],"qa_response_invalid")
        self.assertEqual(len(art["attempts"]),1)
        self.assertNotIn("revision_after",art)
        self.assertTrue((root/"art.png").exists())
        workflow.control(server,self.pid,tid,"resume")
        before=len(self.requests)
        with self.fake_model([good,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertEqual(len(self.state(tid)["steps"][1]["attempts"]),1)
        self.assertIn("images",self.requests[before]["messages"][-1])

    def test_old_invalid_visual_qa_restores_review_without_regeneration(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,record,'bad','bad']),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        state=self.state(tid);art=state["steps"][1];current=art["attempts"][0]
        # Simulate the previous release, which interpreted malformed JSON as a defect.
        current["review"]={"verdict":"FAIL","feedback":"Visual QA: art.png: Invalid visual QA response: bad response"}
        current["visual_review"]=current["review"].copy()
        current["visual_parts"]=[{"image":"art.png","verdict":"FAIL","feedback":"Invalid visual QA response: bad response"}]
        art["status"]="fail"
        art["revision_after"]=server.one("select max(id) as last from artifacts where task_id=?",(tid,))["last"]
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        workflow.control(server,self.pid,tid,"resume")
        before=len(self.requests)
        with self.fake_model([good,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertEqual(len(self.state(tid)["steps"][1]["attempts"]),1)
        self.assertIn("images",self.requests[before]["messages"][-1])

    def test_background_actual_visual_defect_is_not_deferred(self):
        verdict=workflow.visual_review_validate(json.dumps({"verdict":"FAIL","feedback":"Two issues","issues":[{"category":"typography","feedback":"Missing title"},{"category":"image_defect","feedback":"Corrupt subject"}]}),True)
        self.assertEqual(verdict,{"verdict":"FAIL","feedback":"Corrupt subject"})
        with self.assertRaises(ValueError):
            workflow.visual_review_validate('{"verdict":"FAIL","feedback":"Missing title"}',True)

    def test_design_partial_images_survive_retry(self):
        import hashlib
        from test_adapters import png
        tid,plan,record,root=self.design_stage_fixture(rounds=3)
        plan["steps"][1]["outputs"].append("second.png");plan["outputs"].append("second.png")
        good='{"verdict":"PASS","feedback":"checked"}'
        def second():
            data=png(48,48);(root/"second.png").write_bytes(data)
            server.artifact(tid,"export:second","manifest.json","export",json.dumps([{"path":"second.png","size":len(data),"sha256":hashlib.sha256(data).hexdigest(),"adapter":"image_generation"}]),self.ids["Developer"])
            return "Generated second.png only"
        with self.fake_model([json.dumps(plan),"concept",good,record,second,good,good,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        art=self.state(tid)["steps"][1]
        self.assertEqual(art["attempts"][0]["verified_outputs"],["art.png"])
        self.assertEqual(set(art["attempts"][1]["verified_outputs"]),{"art.png","second.png"})
        self.assertIn("Still missing: second.png",self.requests[4]["messages"][-1]["content"])
        handoffs=server.rows("select * from workspace_events where task_id=? and kind='handoff' and target_id=?",(tid,self.ids["Developer"]))
        self.assertEqual(len(handoffs),1)
        self.assertEqual(len(server.rows("select * from workspace_events where task_id=? and kind='output_retry'",(tid,))),1)

    def test_design_repeated_identical_missing_files_stops_early(self):
        tid,plan,_,_=self.design_stage_fixture(rounds=5)
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,"no file","still no file"]):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        state=self.state(tid)
        self.assertEqual(len(state["steps"][1]["attempts"]),2)
        self.assertIn("No progress",state["steps"][1]["attempts"][-1]["review"]["feedback"])

    def test_design_foreign_file_preserved_and_canonical_tool_path(self):
        import hashlib
        from test_adapters import png
        tid,plan,_,root=self.design_stage_fixture()
        foreign=png(16,16);(root/"art.png").write_bytes(foreign)
        good='{"verdict":"PASS","feedback":"checked"}'
        canonical=f"deliverables/task-{tid}/art.png"
        def saved():
            agent=self.state(tid)["agents"][str(self.ids["Developer"])]
            args=workflow.tool_arguments(server,agent,tid,"generate_image",{"output":"arbitrary.png","prompt":"art"})
            self.assertEqual(args["output"],canonical)
            data=png(32,32);dest=root/canonical;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
            server.artifact(tid,"export:canonical","manifest.json","export",json.dumps([{"path":canonical,"size":len(data),"sha256":hashlib.sha256(data).hexdigest(),"adapter":"image_generation"}]),self.ids["Developer"])
            return "Saved "+canonical
        with self.fake_model([json.dumps(plan),"concept",good,saved,good,good,"summary",good]),patch.object(server.attachments,"vision",return_value=True):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertEqual((root/"art.png").read_bytes(),foreign)
        self.assertEqual(self.state(tid)["expected_outputs"],[canonical])

    def test_hybrid_final_png_assigned_to_layout_not_artist(self):
        tid,plan,_,_=self.design_stage_fixture()
        art=plan["steps"][1];art["outputs"]=["deliverables/ad_bg.png","ad_image.png"]
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(self.pid,"Layout Designer","Typography and composition","local:latest","",json.dumps(["read","write","layout","inkscape"])))
        plan["steps"][-1].update(agent_id=aid,output_kind="files",outputs=["deliverables/ad.svg"])
        state=self.state(tid);state["agents"][str(aid)]=server.one("select * from agents where id=?",(aid,))
        state["steps"]=workflow.plan_validate(json.dumps(plan),{int(k):v for k,v in state["agents"].items()})
        state["expected_outputs"]=["deliverables/ad_bg.png","deliverables/ad_image.png","deliverables/ad.svg"]
        workflow.step_contracts(state,state["environment"])
        self.assertEqual(state["steps"][1]["outputs"],["deliverables/ad_bg.png"])
        self.assertEqual(set(state["steps"][2]["outputs"]),{"deliverables/ad_image.png","deliverables/ad.svg"})
        self.assertEqual(state["steps"][2]["output_kind"],"image")

    def test_design_stale_or_other_agent_file_does_not_unlock_qa(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        record() # recorded earlier, before the actual producing attempt
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,"art.png exists"]):
            workflow.run(server,tid)
        self.assertEqual(self.state(tid)["attention"],"missing_outputs")
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["QA"])]["calls"],1)
        workflow.control(server,self.pid,tid,"resume")
        def wrong_agent():return record(self.ids["QA"])
        with self.fake_model([wrong_agent,"still no new file"]):
            workflow.run(server,tid)
        self.assertEqual(self.state(tid)["attention"],"missing_outputs")
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["QA"])]["calls"],1)
        self.assertTrue((root/"art.png").is_file())

    def test_design_old_pass_reopens_missing_image_on_continue(self):
        tid,plan,record,root=self.design_stage_fixture(rounds=1)
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([json.dumps(plan),"concept",good,"claim only"]):
            workflow.run(server,tid)
        state=self.state(tid)
        art=state["steps"][1]
        art["status"]="pass"
        art["attempts"][-1]["review"]={"verdict":"PASS","feedback":"legacy QA believed claim"}
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        workflow.control(server,self.pid,tid,"resume")
        workflow.run(server,tid)
        self.assertEqual(self.state(tid)["steps"][1]["status"],"fail")
        self.assertEqual(self.state(tid)["steps"][1]["attempts"][-1]["review"]["code"],"missing_outputs")
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["QA"])]["calls"],1)

    def test_follow_up_context_title_and_scope(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        with self.fake_model([self.plan(),"previous report secret",'{"verdict":"PASS","feedback":"ok"}']):
            workflow.run(server,tid)
        server.artifact(tid,"saved:1","brief.md","deliverable","Old brief",self.ids["Developer"])
        with server.db() as c:
            c.execute("insert into task_attachments(task_id,name,mime,width,height,data) values(?,?,?,?,?,?)",(tid,"ref.png","image/png",1,1,b"reference"))
        # This fixture has non-image bytes; test inheritance without model vision.
        new=workflow.create(server,self.pid,{"prompt":"Change the color","parent_task_id":tid})["id"]
        self.assertEqual(self.task(new)["parent_task_id"],tid)
        self.assertIn("previous report secret",self.task(new)["context_snapshot"])
        self.assertIn("brief.md",self.task(new)["context_snapshot"])
        self.assertEqual(server.one("select data from task_attachments where task_id=?",(new,))["data"],b"reference")
        server.workspace.rename(server,self.pid,new,"Manual rename")
        plan=json.loads(self.plan());plan["title"]="Color correction"
        # Skip actual vision request in this test, while retaining the attachment.
        with self.fake_model([json.dumps(plan),"changed",'{"verdict":"PASS","feedback":"ok"}']), patch.object(server.attachments,"model_messages",side_effect=lambda a,b,c,m,**kw:m):
            workflow.run(server,new)
        self.assertEqual(self.task(new)["title"],"Manual rename")
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertTrue(any("previous report secret" in json.dumps(r) for r in self.requests))
        with self.assertRaises(ValueError):server.workspace.follow_context(server,self.other,tid)

    def test_required_tests_no_execution_cannot_pass(self):
        server.execute("update agents set tools=? where id=?",(json.dumps(["execute"]),self.ids["QA"]))
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1,"require_tests":True})
        tid=self.create()
        with self.fake_model([self.plan(),"implementation","I claim tests passed"]):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        self.assertIn("did not execute any tests",self.task(tid)["result"])

    def test_required_tests_execution_record_allows_semantic_review(self):
        server.execute("update agents set tools=? where id=?",(json.dumps(["execute"]),self.ids["QA"]))
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1,"require_tests":True})
        tid=self.create()
        real=server.run_agent
        def fake_agent(agent,prompt,task_id,**kwargs):
            if agent["id"]==self.ids["QA"]:
                self.assertEqual(json.loads(agent["tools"]),["execute"])
                server.execute_code(agent,task_id,"run_python_tests",{"code":"x=1","tests":"# mock"},["execute"],None)
                return "Tests completed"
            return real(agent,prompt,task_id,**kwargs)
        result={"status":"passed","test_count":2,"exit_code":0,"output":"Ran 2 tests","duration":0.1}
        with self.fake_model([self.plan(),"implementation",'{"verdict":"PASS","feedback":"criteria reviewed"}']), patch.object(server,"run_agent",side_effect=fake_agent), patch.object(server.runner,"execute",return_value=result):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertEqual(server.executions(tid)[0]["test_count"],2)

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

    def test_extend_failed_step_keeps_passed_dependencies(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        with self.fake_model([self.plan(2),"first done",'{"verdict":"PASS","feedback":"ok"}',"second draft",'{"verdict":"FAIL","feedback":"missing case"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        workflow.control(server,self.pid,tid,"extend",{"rounds":1,"calls":12,"minutes":10,"note":"human clarification"})
        with self.fake_model(["second fixed",'{"verdict":"PASS","feedback":"ok now"}']):
            workflow.run(server,tid)
        result=self.state(tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(len(result["steps"][0]["attempts"]),1)
        self.assertEqual(len(result["steps"][1]["attempts"]),2)
        self.assertEqual(result["calls"],7)
        self.assertIn("human clarification",json.dumps(self.requests[-2]))
        self.assertIn("missing case",json.dumps(self.requests[-2]))

    def test_long_artifact_reviewed_in_parts_and_global_review(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        work=("A"*11000+"\n"+"B"*11000+"\n"+"C"*11000)
        good='{"verdict":"PASS","feedback":"evidence checked"}'
        with self.fake_model([self.plan(),work,good,good,good,good]):
            workflow.run(server,tid)
        result=self.state(tid)["steps"][0]["attempts"][0]
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"][:300])
        self.assertEqual(result["work"],work)
        self.assertEqual(result["review_total"],3)
        self.assertEqual(len(result["review_parts"]),3)
        self.assertEqual(result["review"]["verdict"],"PASS")
        self.assertIn("cross-part consistency",json.dumps(self.requests[-1]))
        self.assertEqual("".join(workflow.split_review(work,20000)),work)
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["Developer"])]["calls"],1)

    def test_context_failure_resume_uses_new_context_without_reexecuting(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        def overflow():raise ValueError("Ollama HTTP 400: the prompt is longer than the context length currently available to the model")
        with self.fake_model([self.plan(),"completed art",overflow]),patch.object(server,"larger_context",return_value=None):
            workflow.run(server,tid)
        self.assertEqual(self.state(tid)["attention"],"context_limit")
        self.assertEqual(self.state(tid)["steps"][0]["attempts"][0]["work"],"completed art")
        server.execute("update agents set context=32768 where id=?",(self.ids["QA"],))
        workflow.control(server,self.pid,tid,"resume")
        with self.fake_model(['{"verdict":"PASS","feedback":"verified"}']):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(self.requests[-1]["options"]["num_ctx"],32768)
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["Developer"])]["calls"],1)

    def test_visual_review_one_output_with_references_and_text_without_pixels(self):
        import base64
        from test_adapters import png
        server.execute("update projects set environment=? where id=?",(json.dumps({"profile":"design"}),self.pid))
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False})
        tid=self.create()
        ref=base64.b64encode(png(16,16)).decode()
        with server.db() as c:server.attachments.store(c,tid,[("ref.png","image/png",16,16,png(16,16))])
        outputs=[("first.png",base64.b64encode(png(32,32)).decode()),("second.png",base64.b64encode(png(48,48)).decode())]
        good='{"verdict":"PASS","feedback":"checked"}'
        with self.fake_model([self.plan(),"completed",good,good,good]),patch.object(server.attachments,"vision",return_value=True),patch.object(workflow.image_adapter,"visual_outputs",return_value=outputs):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"])
        self.assertEqual(self.requests[-3]["messages"][-1]["images"],[outputs[0][1],ref])
        self.assertEqual(self.requests[-2]["messages"][-1]["images"],[outputs[1][1],ref])
        self.assertNotIn("images",self.requests[-1]["messages"][-1])
        self.assertEqual(len(self.state(tid)["steps"][0]["attempts"][0]["visual_parts"]),2)

    def test_legacy_long_result_retry_qa_not_developer(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        with self.fake_model([self.plan(),"draft",'{"verdict":"FAIL","feedback":"Result is too long to review safely in this step. Provide a shorter complete deliverable."}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        workflow.control(server,self.pid,tid,"extend",{"rounds":1,"calls":12,"minutes":10})
        with self.fake_model(['{"verdict":"PASS","feedback":"reviewed existing result"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        state=self.state(tid)
        self.assertEqual(len(state["steps"][0]["attempts"]),1)
        self.assertEqual(state["metrics"][str(self.ids["Developer"])]["calls"],1)
        self.assertEqual(len(state["steps"][0]["attempts"][0]["review_history"]),1)

    def test_extend_keeps_revoked_permissions_and_enforces_caps(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        with self.fake_model([self.plan(),"draft",'{"verdict":"FAIL","feedback":"fix"}']):
            workflow.run(server,tid)
        server.execute("update agents set tools=? where id=?",("[]",self.ids["Developer"]))
        with self.assertRaises(ValueError):
            workflow.control(server,self.pid,tid,"extend",{"rounds":99,"calls":12,"minutes":10})
        workflow.control(server,self.pid,tid,"extend",{"rounds":1,"calls":12,"minutes":10})
        with self.fake_model(["fixed",'{"verdict":"PASS","feedback":"ok"}']):
            workflow.run(server,tid)
        self.assertNotIn("tools",self.requests[-2])
        self.assertEqual(self.task(tid)["status"],"done")

    def test_resume_at_lifetime_caps_and_restart_keeps_references(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":12,"max_calls":120,"max_minutes":180})
        tid=self.create()
        with self.fake_model([self.plan(),"draft",'{"verdict":"FAIL","feedback":"fix"}']):
            # Force exhaustion immediately after planning.
            state=self.state(tid)
            state["config"]["max_calls"]=1
            server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"failed")
        state=self.state(tid);state["config"]["max_calls"]=120;state["calls"]=120
        state["active_seconds"]=10800
        state["steps"][0]["attempts"]=[{"work":"draft","review":{"verdict":"FAIL","feedback":"fix"}} for _ in range(12)]
        state["steps"][0]["status"]="fail"
        server.execute("update team_runs set state=? where task_id=?",(json.dumps(state),tid))
        workflow.control(server,self.pid,tid,"resume")
        resumed=self.state(tid)
        self.assertEqual(resumed["calls"],120)
        self.assertEqual(resumed["config"]["max_calls"],144)
        self.assertEqual(resumed["config"]["max_rounds"],14)
        self.assertEqual(resumed["config"]["max_minutes"],200)
        with self.fake_model(["corrected",'{"verdict":"PASS","feedback":"good"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(self.state(tid)["calls"],122)
        with server.db() as c:
            c.execute("insert into task_attachments(task_id,name,mime,width,height,data) values(?,?,?,?,?,?)",(tid,"ref.png","image/png",1,1,b"reference"))
        new=workflow.control(server,self.pid,tid,"restart")["id"]
        self.assertNotEqual(new,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertEqual(self.task(new)["prompt"],self.task(tid)["prompt"])
        self.assertEqual(self.state(new)["calls"],0)
        self.assertEqual(self.state(new)["config"]["max_calls"],120)
        self.assertEqual(self.state(new)["restarted_from"],tid)
        self.assertEqual(server.one("select data from task_attachments where task_id=?",(new,))["data"],b"reference")

    def test_qa_can_request_user_action_instead_of_spending_retries(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":3})
        tid=self.create()
        with self.fake_model([self.plan(),"draft",'{"verdict":"NEEDS_USER","feedback":"Provide final dimensions"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"needs_review")
        self.assertEqual(self.state(tid)["attention"],"user_action")
        self.assertEqual(self.state(tid)["calls"],3)
        workflow.control(server,self.pid,tid,"resume",{"note":"1920 x 1080"})
        with self.fake_model(["corrected",'{"verdict":"PASS","feedback":"correct size"}']):
            workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done")
        self.assertIn("1920 x 1080",json.dumps(self.requests[-2]))

    def test_extend_above_original_cap(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":12,"max_calls":120,"max_minutes":180})
        tid=self.create()
        server.execute("update tasks set status='failed' where id=?",(tid,))
        workflow.control(server,self.pid,tid,"extend",{"rounds":2,"calls":24,"minutes":20})
        cfg=self.state(tid)["config"]
        self.assertEqual((cfg["max_rounds"],cfg["max_calls"],cfg["max_minutes"]),(14,144,200))

    def test_chunk_review_resumes_at_next_part_after_pause(self):
        workflow.save_team(server,self.pid,{**self.cfg,"approval":False,"max_rounds":1})
        tid=self.create()
        work="X"*32000
        good='{"verdict":"PASS","feedback":"part evidence"}'
        def paused():
            workflow.control(server,self.pid,tid,"pause")
            return good
        with self.fake_model([self.plan(),work,paused]):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"paused")
        self.assertEqual(len(self.state(tid)["steps"][0]["attempts"][0]["review_parts"]),1)
        workflow.control(server,self.pid,tid,"resume")
        with self.fake_model([good,good]):workflow.run(server,tid)
        self.assertEqual(self.task(tid)["status"],"done",self.task(tid)["result"][:300])
        self.assertEqual(self.state(tid)["metrics"][str(self.ids["Developer"])]["calls"],1)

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
