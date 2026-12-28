import base64
import io
import json
import pathlib
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
import zlib
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import server, project_env, attachments, adapter_registry as registry, vector_adapter, workspace, workflow, game

SVG='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="80" viewBox="0 0 160 80"><rect x="10" y="10" width="140" height="60" rx="8" fill="#287c67"/></svg>'
def png(w=2,h=1):
    def chunk(tag,data):
        return struct.pack(">I",len(data))+tag+data+struct.pack(">I",zlib.crc32(tag+data))
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",zlib.compress((b"\x00"+b"\x22\x88\x55"*w)*h))+chunk(b"IEND",b"")

class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        p=patch.object(server,"DATA",pathlib.Path(tmp.name));p.start();self.addCleanup(p.stop)
        server.init()
        self.pid=server.execute("insert into projects(name,environment) values(?,?)",("Design",json.dumps({"profile":"design","capabilities":["design"]})))
        self.other=server.execute("insert into projects(name,environment) values(?,?)",("General",json.dumps({"profile":"general","capabilities":[]})))
        self.root=pathlib.Path(project_env.init_workspace(server,self.pid)["path"])
        (self.root/"assets"/"sample.svg").write_text(SVG)
    def agent(self,pid,tools):
        return server.execute("insert into agents(project_id,name,role,model,prompt,tools) values(?,?,?,?,?,?)",(pid,"Designer","design","local:latest","",json.dumps(tools)))
    def task(self,pid,aid,status="running"):
        return server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)",(pid,aid,"Create asset",status,time.time()))
    def test_registry_and_permissions(self):
        self.assertEqual(set(registry.REGISTRY),{"python","godot","inkscape","image_generation","layout"})
        env=project_env.get(server,self.pid)
        def names(p):return {t["function"]["name"] for t in registry.exposed(env,p)}
        self.assertEqual(names(["inkscape","read"]),{"inkscape_inspect"})
        self.assertEqual(names(["inkscape","read","write"]),{"inkscape_inspect","inkscape_export"})
        self.assertEqual(names(["read","write"]),set())
        self.assertEqual(names(["layout","read"]),{"inspect_layout"})
        self.assertEqual(names(["layout","read","write"]),{"inspect_layout","compose_layout"})
        self.assertEqual(project_env.allowed(project_env.get(server,self.other),["read","inkscape"]),["read"])
        a=self.agent(self.pid,["read","inkscape"]);tid=self.task(self.pid,a)
        with self.assertRaises(ValueError):registry.run(server,self.pid,tid,"inkscape_export",{"source":"assets/sample.svg","output":"out.png","format":"png"},["read","inkscape"],None)
        with self.assertRaises(ValueError):registry.run(server,self.other,tid,"inkscape_inspect",{"source":"assets/sample.svg"},["read","inkscape"],None)
        with self.assertRaises(ValueError):registry.run(server,self.pid,tid,"arbitrary_shell",{},["write"],None)
    def test_svg_validation_and_options(self):
        f=self.root/"assets"/"sample.svg";_,meta=vector_adapter.svg_data(f)
        self.assertEqual(meta["viewBox"],"0 0 160 80")
        for value in ('<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>'+SVG,SVG.replace("<rect","<image href=\"https://example.com/a.png\"/><rect"),SVG.replace("<rect","<script>alert(1)</script><rect")):
            f.write_text(value)
            with self.assertRaises(ValueError):vector_adapter.svg_data(f)
        f.write_text(SVG)
        with self.assertRaises(ValueError):vector_adapter.export_options({"width":9000},"png")
        with self.assertRaises(ValueError):vector_adapter.export_options({"width":100},"pdf")
        with self.assertRaises(ValueError):vector_adapter.export_options({"background":"; rm -rf /"},"png")
        self.assertIn("--export-width=320",vector_adapter.export_options({"width":320,"height":160},"png"))
    def test_no_host_fallback_and_command(self):
        out=self.root/"deliverables"/"image.png"
        with patch.object(vector_adapter,"selected",return_value={"path":"/usr/bin/inkscape"}),patch.object(vector_adapter.shutil,"which",return_value=None),patch.object(vector_adapter.subprocess,"Popen") as run:
            result=vector_adapter.execute(server,self.pid,"inkscape_export",{"source":"assets/sample.svg","output":"deliverables/image.png","format":"png"},[],None,lambda:False)
        self.assertEqual(result["status"],"error");self.assertFalse(out.exists());run.assert_not_called()
        cmd=vector_adapter.command("/usr/bin/bwrap","/usr/bin/inkscape","/tmp/input","/tmp/output",["/workspace/source.svg"])
        self.assertIn("--unshare-all",cmd);self.assertNotIn("--share-net",cmd);self.assertEqual(cmd.count("--bind"),1)
    def test_export_result_saved_without_overwrite(self):
        a=self.agent(self.pid,["read","write","inkscape"]);tid=self.task(self.pid,a)
        class Proc:
            def __init__(self,cmd,**kwargs):
                bind=cmd.index("--bind")
                pathlib.Path(cmd[bind+1],"result.png").write_bytes(png())
            def wait(self,timeout=None):return 0
            def poll(self):return 0
        args={"source":"assets/sample.svg","output":"deliverables/image.png","format":"png","width":2,"height":1}
        with patch.object(vector_adapter,"selected",return_value={"path":"/usr/bin/inkscape"}),patch.object(vector_adapter.shutil,"which",return_value="/usr/bin/bwrap"),patch.object(vector_adapter.runner,"uid_threads",return_value=10),patch.object(vector_adapter.subprocess,"Popen",Proc):
            result=json.loads(server.execute_code(server.one("select * from agents where id=?",(a,)),tid,"inkscape_export",args,["read","write","inkscape"],None))
            self.assertEqual(result["status"],"completed")
            self.assertEqual((self.root/"deliverables/image.png").read_bytes(),png())
            self.assertEqual(workspace.detail(server,self.pid,tid)["outputs"][0]["width"],2)
            result=json.loads(server.execute_code(server.one("select * from agents where id=?",(a,)),tid,"inkscape_export",args,["read","write","inkscape"],None))
            self.assertEqual(result["status"],"error")
    def test_real_native_fixture_exports(self):
        engine=vector_adapter.discover()
        if not engine:self.skipTest("Native Inkscape unavailable")
        # Only the trusted, fixed test fixture is rendered on the host. The app always sandboxes agent/user SVG.
        for fmt in ("png","pdf","eps"):
            args={"width":320,"height":160} if fmt=="png" else {"text_to_path":True}
            target=self.root/"deliverables"/("fixture."+fmt)
            p=subprocess.run([engine[0]["path"],str(self.root/"assets/sample.svg"),*vector_adapter.export_options(args,fmt),"--export-type="+fmt,"--export-filename="+str(target)],capture_output=True,timeout=25)
            self.assertEqual(p.returncode,0,p.stderr.decode(errors="replace"))
            info=vector_adapter.validate_output(target,fmt,args)
            self.assertEqual(info["format"],fmt)
    def test_vision_preview_keeps_original(self):
        try:import PIL
        except ImportError:self.skipTest("Optional Pillow unavailable")
        raw=png(1024,768);encoded=base64.b64encode(raw).decode()
        messages=[{"role":"user","content":"evidence","images":[encoded]}]
        actual=attachments.preview_messages(server,messages,512)
        preview=base64.b64decode(actual[0]["images"][0])
        self.assertEqual(attachments.dimensions(preview)[1:],(512,384))
        self.assertEqual(messages[0]["images"],[encoded])
        self.assertEqual(actual[0]["content"],"evidence")

    def test_attachment_vision_scope_and_purge(self):
        aid=self.agent(self.pid,[]);tid=self.task(self.pid,aid,"done")
        refs=attachments.prepare({"attachments":[{"name":"reference.png","data":base64.b64encode(png()).decode()}]})
        with server.db() as c:attachments.store(c,tid,refs)
        meta=workspace.detail(server,self.pid,tid)["attachments"][0]
        self.assertEqual(meta["width"],2)
        with self.assertRaises(ValueError):attachments.get(server,self.other,tid,meta["id"])
        agent=server.one("select * from agents where id=?",(aid,))
        messages=[{"role":"user","content":"old history"},{"role":"assistant","content":"old"},{"role":"user","content":"current"}]
        with patch.object(attachments,"vision",return_value=True):
            actual=attachments.model_messages(server,agent,tid,messages)
        self.assertEqual(actual[-1]["images"],[base64.b64encode(png()).decode()])
        self.assertNotIn("images",messages[-1]);self.assertNotIn("images",actual[0])
        with patch.object(attachments,"vision",return_value=False):
            actual=attachments.model_messages(server,agent,tid,messages)
        self.assertNotIn("images",actual[-1]);self.assertIn("NOT supplied",actual[-1]["content"])
        with self.assertRaises(ValueError):attachments.prepare({"attachments":[{"name":"evil.svg","data":base64.b64encode(b"<svg/>").decode()}]})
        workspace.trash(server,self.pid,True);workspace.purge(server,self.pid,"Design",True)
        self.assertEqual(attachments.metadata(server,tid),[])
    def test_http_workflow_direct_and_manual(self):
        lead=self.agent(self.pid,[]);dev=self.agent(self.pid,["read","write","inkscape"]);qa=self.agent(self.pid,["read","inkscape"])
        workflow.save_team(server,self.pid,{"leader_id":lead,"reviewer_id":qa})
        http=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        base=f"/api/projects/{self.pid}"
        ref=[{"name":"ref.png","data":base64.b64encode(png()).decode()}]
        with patch.object(server,"PORT",http.server_port),patch.object(server.POOL,"submit"):
            def req(path,data=None):
                r=urllib.request.Request(f"http://127.0.0.1:{http.server_port}"+path,data=json.dumps(data).encode() if data is not None else None,headers={"Content-Type":"application/json"})
                return urllib.request.urlopen(r,timeout=10)
            with req("/api/adapters") as r:self.assertIn("inkscape",[a["id"] for a in json.load(r)])
            for endpoint,data in (("/tasks",{"agent_id":dev,"prompt":"Design","attachments":ref}),("/chat",{"prompt":"Design team","attachments":ref,"mode":"workflow"})):
                with req(base+endpoint,data) as r:tid=json.load(r)["id"]
                with req(base+f"/tasks/{tid}") as r:obj=json.load(r)
                aid=obj["attachments"][0]["id"]
                with req(base+f"/tasks/{tid}/attachments/{aid}") as r:self.assertEqual(r.read(),png())
                with self.assertRaises(urllib.error.HTTPError):req(f"/api/projects/{self.other}/tasks/{tid}/attachments/{aid}")
                server.execute("update tasks set status='done' where id=?",(tid,))
            with req(base+"/adapters/inkscape/run",{"tool":"inkscape_inspect","args":{"source":"assets/sample.svg"}}) as r:tid=json.load(r)["id"]
            self.assertEqual(server.one("select mode from tasks where id=?",(tid,))["mode"],"adapter")
