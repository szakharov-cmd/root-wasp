import hashlib
import json
import pathlib
import struct
import tempfile
import unittest
from unittest.mock import patch
import model_catalog as catalog
import server, project_env, workspace, managed_cleanup, image_runtime

class ModelCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=pathlib.Path(tmp.name)
        for k,v in (("ROOT",root),("DATA",root/"data")):
            p=patch.object(server,k,v);p.start();self.addCleanup(p.stop)
        server.init()
        self.addCleanup(lambda:catalog.CACHE.clear())

    def project(self,name):
        return server.execute("insert into projects(name,environment) values(?,?)",(name,json.dumps(project_env.normalize({"profile":"design"}))))

    def checkpoint(self):
        header=json.dumps({"model.diffusion_model.test":{},"first_stage_model.test":{},"conditioner.embedders.test":{}}).encode()
        raw=struct.pack("<Q",len(header))+header
        sha=hashlib.sha256(raw).hexdigest()
        with patch.object(catalog,"hf_metadata",return_value=("a"*40,sha,len(raw))),patch.object(image_runtime,"check"),patch.object(image_runtime,"download",side_effect=lambda api,url,dest,*a:dest.write_bytes(raw)):
            mid=catalog.image_import(server,"owner/model","image.safetensors")
        return mid

    def test_import_assignment_and_cleanup(self):
        mid=self.checkpoint()
        rec=catalog.resolve_image(server,mid)
        self.assertEqual(rec["family"],"SDXL")
        self.assertEqual(rec["sha256"],hashlib.sha256(catalog.model_path(server,rec).read_bytes()).hexdigest())
        pid=self.project("Design")
        d={"name":"Artist","model":"qwen:9b","tools":["image_generation","write"],"image_model":mid}
        args=server.agent_data(d,pid)
        aid=server.execute("insert into agents(project_id,name,role,model,prompt,tools,context,image_model) values(?,?,?,?,?,?,?,?)",(pid,*args))
        self.assertEqual(server.one("select image_model from agents where id=?",(aid,))["image_model"],mid)
        self.assertEqual(catalog.references(server,mid),["Design"])
        with self.assertRaisesRegex(ValueError,"Model used"):
            catalog.action(server,{"action":"remove","id":mid,"confirm":True})
        with self.assertRaisesRegex(ValueError,"permissions"):
            server.agent_data({**d,"tools":[]},pid)
        other=self.project("Other")
        server.execute("insert into agents(project_id,name,role,model,prompt,tools,context,image_model) values(?,?,?,?,?,?,?,?)",(other,*args))
        workspace.trash(server,pid,True)
        cleanup_id="image-model:"+mid
        plan={x["id"]:x for x in managed_cleanup.plan(server,pid)["shared"]}
        self.assertFalse(plan[cleanup_id]["eligible"])
        server.execute("update agents set image_model='' where project_id=?",(other,))
        plan={x["id"]:x for x in managed_cleanup.plan(server,pid)["shared"]}
        self.assertTrue(plan[cleanup_id]["eligible"])
        workspace.purge(server,pid,"Design",False,[cleanup_id])
        self.assertFalse(catalog.image_installed(server,rec))

    def test_catalog_tags(self):
        with patch.object(server,"ollama",return_value={"capabilities":["completion","vision","thinking","tools"]}):
            hw={"gpus":[{"total":16*1024**3,"free":15*1024**3}],"ram_available":32*1024**3,"platform":"Linux"}
            c=catalog.catalog(server,{"models":[{"name":"qwen-coder","size":5*1024**3}]},hw)
        self.assertEqual(set(c["models"][0]["tags"]),{"llm","vision","visual","thinking","coding","tools"})
        self.assertIn("image-generation",c["models"][1]["tags"])

    def test_hf_url_pipeline_inspection_and_download(self):
        import hf_import, time
        index={"_class_name":"ZImagePipeline","transformer":["diffusers","ZImageTransformer2DModel"],"vae":["diffusers","AutoencoderKL"],"text_encoder":["transformers","Qwen3Model"]}
        payloads={"model_index.json":json.dumps(index).encode(),"transformer/diffusion_pytorch_model.safetensors":b"transformer","vae/diffusion_pytorch_model.safetensors":b"vae","text_encoder/model.safetensors":b"encoder"}
        siblings=[{"rfilename":name,"size":len(raw),**({"lfs":{"sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw)}} if name.endswith(".safetensors") else {})} for name,raw in payloads.items()]
        obj={"sha":"a"*40,"siblings":siblings,"pipeline_tag":"text-to-image"}
        hw={"gpus":[{"total":16*1024**3}],"ram_available":27*1024**3}
        def fetch(url,*a):return obj if "/api/models/" in url else index
        def receive(api,url,dest,limit,stage,sha):
            name=url.split("/resolve/"+obj["sha"]+"/")[1];dest.write_bytes(payloads[name])
        with patch.object(hf_import,"json_get",side_effect=fetch),patch.object(server,"hardware",return_value=hw),patch.object(image_runtime,"supported",return_value=(True,16*1024**3)),patch.object(image_runtime,"install_runtime"),patch.object(image_runtime,"ensure_modern"),patch.object(image_runtime,"download",side_effect=receive),patch.object(image_runtime.shutil,"disk_usage",return_value=type("Disk",(),{"free":100*1024**3})()):
            plan=catalog.action(server,{"action":"inspect_hf","repo":"https://huggingface.co/test/z-image"})
            self.assertTrue(plan["supported"],plan)
            self.assertEqual(plan["pipeline"],"ZImagePipeline")
            catalog.action(server,{"action":"hf_auto","repo":"test/z-image","confirm":True})
            until=time.monotonic()+3
            while catalog.busy(server) and time.monotonic()<until:time.sleep(.02)
            self.assertEqual(catalog.job(server)["status"],"ready",catalog.job(server))
        rec=catalog.image_records(server)[1]
        self.assertEqual(rec["family"],"pipeline:ZImagePipeline")
        self.assertTrue(catalog.image_installed(server,rec))
        self.assertEqual((catalog.model_path(server,rec)/"model_index.json").read_bytes(),payloads["model_index.json"])
        catalog.action(server,{"action":"remove","id":rec["id"],"confirm":True})
        self.assertFalse(catalog.image_installed(server,rec))

    def test_flux_manifest_includes_verified_chat_template(self):
        import hf_import
        g=1024**3
        repo="black-forest-labs/FLUX.2-klein-4B"
        index={"_class_name":"Flux2KleinPipeline","is_distilled":True,
               "transformer":["diffusers","Flux2Transformer2DModel"],"vae":["diffusers","AutoencoderKLFlux2"],
               "text_encoder":["transformers","Qwen3ForCausalLM"],"tokenizer":["transformers","Qwen2TokenizerFast"]}
        sizes={"model_index.json":400,"transformer/diffusion_pytorch_model.safetensors":7_750_000_000,
               "vae/diffusion_pytorch_model.safetensors":300_000_000,
               "text_encoder/model-00001-of-00002.safetensors":4_970_000_000,
               "text_encoder/model-00002-of-00002.safetensors":3_080_000_000,"tokenizer/chat_template.jinja":4170,
               "tokenizer/untrusted.py":200}
        siblings=[{"rfilename":name,"size":size,"blobId":"b"*40,**({"lfs":{"sha256":"a"*64,"size":size}} if name.endswith(".safetensors") else {})} for name,size in sizes.items()]
        obj={"sha":"a"*40,"siblings":siblings}
        def fetch(url,*a):return obj if "/api/models/" in url else index
        with patch.object(hf_import,"json_get",side_effect=fetch),patch.object(server,"hardware",return_value={"gpus":[{"total":16*g}],"ram_available":25*g}):
            plan=hf_import.inspect(server,repo)
            self.assertTrue(plan["supported"],plan)
            paths={f["name"] for f in plan["files"]}
            self.assertIn("tokenizer/chat_template.jinja",paths)
            self.assertNotIn("tokenizer/untrusted.py",paths)
            self.assertFalse(hf_import.inspect(server,"other/flux")["supported"])
            obj["siblings"]=[x for x in siblings if x["rfilename"]!="tokenizer/chat_template.jinja"]
            self.assertFalse(hf_import.inspect(server,repo)["supported"])

    def test_zimage_fp32_download_vs_bf16_runtime_memory(self):
        import hf_import
        g=1024**3
        sizes={"transformer/diffusion_pytorch_model-00001-of-00003.safetensors":9_970_000_000,
               "transformer/diffusion_pytorch_model-00002-of-00003.safetensors":9_970_000_000,
               "transformer/diffusion_pytorch_model-00003-of-00003.safetensors":4_670_000_000,
               "text_encoder/model.safetensors":8_050_000_000,
               "vae/diffusion_pytorch_model.safetensors":168_000_000,"model_index.json":400}
        obj={"sha":"a"*40,"siblings":[{"rfilename":name,"size":size,**({"lfs":{"sha256":"a"*64,"size":size}} if name.endswith(".safetensors") else {})} for name,size in sizes.items()]}
        ix={"_class_name":"ZImagePipeline","transformer":["diffusers","ZImageTransformer2DModel"],"vae":["diffusers","AutoencoderKL"],"text_encoder":["transformers","Qwen3Model"]}
        hw={"gpus":[{"total":int(15.93*g)}],"ram_available":int(25.2*g)}
        def fetch(url,*a):return obj if "/api/models/" in url else ix
        with patch.object(hf_import,"json_get",side_effect=fetch),patch.object(server,"hardware",return_value=hw):
            plan=hf_import.inspect(server,"Tongyi-MAI/Z-Image-Turbo")
            self.assertTrue(plan["supported"],plan)
            self.assertGreater(plan["size"],30*g)
            self.assertLess(plan["estimate"],15*g)
            self.assertLess(plan["ram_estimate"],25.2*g)
            self.assertEqual(plan["memory_mode"],"bf16_cpu_offload")
            self.assertFalse(hf_import.inspect(server,"other/Z-Image-Turbo")["supported"])
            self.assertFalse(hf_import.hardware_ok(plan,{"gpus":[{"total":8*g}],"ram_available":25*g}))
            self.assertFalse(hf_import.hardware_ok(plan,{"gpus":[{"total":16*g}],"ram_available":18*g}))
            # A pre-converted BF16 copy needs no special model identity rule.
            bf=[{"name":name,"size":size//2 if name.startswith("transformer/") else size} for name,size in sizes.items()]
            self.assertTrue(hf_import.hardware_ok(hf_import.memory_profile("community/z-bf16","ZImagePipeline",bf),hw))

    def test_gated_and_unsafe_pipeline_not_downloaded(self):
        import hf_import
        with patch.object(hf_import,"json_get",return_value={"sha":"a"*40,"gated":"auto","pipeline_tag":"text-to-image"}):
            plan=catalog.action(server,{"action":"inspect_hf","repo":"krea/Krea-2-Turbo"})
            self.assertTrue(plan["gated"]);self.assertFalse(plan["supported"])
            with self.assertRaisesRegex(ValueError,"license"):catalog.action(server,{"action":"hf_auto","repo":"krea/Krea-2-Turbo","confirm":True})
        with self.assertRaisesRegex(ValueError,"Unsupported pipeline component"):hf_import.validate_index({"_class_name":"ZImagePipeline","transformer":["os","system"]})
    def test_source_validation(self):
        self.assertEqual(catalog.hf_language("https://huggingface.co/owner/repo","Q4_K_M"),"hf.co/owner/repo:Q4_K_M")
        for bad in ("https://example.com/owner/repo","https://huggingface.co/owner/repo?token=secret","owner/../repo","owner/repo/resolve/main"):
            with self.assertRaises(ValueError):catalog.hf_repo(bad)
        for bad in ("../model.safetensors","model.ckpt","https://other.com/model.safetensors"):
            with self.assertRaises(ValueError):catalog.file_name(bad)
        p=server.DATA/"lora.safetensors";h=b'{"lora.test":{}}';p.write_bytes(struct.pack("<Q",len(h))+h)
        with self.assertRaisesRegex(ValueError,"complete SD"):catalog.checkpoint_family(p)
