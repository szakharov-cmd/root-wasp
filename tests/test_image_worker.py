"""Exercise the trusted worker API without CUDA or installing model weights."""
import contextlib
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import image_worker
import runtime_policy

class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=pathlib.Path(tmp.name)
        self.spec=self.root/"request.json"
        self.pipe=Mock()
        self.pipe.transformer.parameters.return_value=[SimpleNamespace(numel=lambda:3*1024**3,element_size=lambda:2)]
        self.pipe.text_encoder.parameters.return_value=[SimpleNamespace(numel=lambda:4*1024**3,element_size=lambda:2)]
        self.pipe.unet=None
        self.pipe.text_encoder_2=None
        self.pipe.vae.parameters.return_value=[]
        self.image=Mock()
        self.image.save.side_effect=lambda path,**kw:path.write_bytes(b"fixture")
        self.pipe.return_value=SimpleNamespace(images=[self.image])
        self.cls=Mock()
        self.cls.from_pretrained.return_value=self.pipe
        self.cuda=Mock()
        self.cuda.is_available.return_value=True
        self.cuda.mem_get_info.return_value=(12*1024**3,16*1024**3)
        self.cuda.OutOfMemoryError=type("OOM",(RuntimeError,),{})
        self.torch=SimpleNamespace(cuda=self.cuda,bfloat16="BF16",float16="FP16",Generator=Mock(),inference_mode=contextlib.nullcontext)
        self.diffusers=SimpleNamespace(**{name:self.cls for name in ("Flux2KleinPipeline","StableDiffusionPipeline","StableDiffusionXLPipeline","StableDiffusionImg2ImgPipeline","StableDiffusionXLImg2ImgPipeline","EulerDiscreteScheduler")})
        self.reference=Mock()
        self.reference.__enter__=Mock(return_value=self.reference)
        self.reference.__exit__=Mock(return_value=False)
        self.reference.convert.return_value.copy.return_value="reference-image"
        self.pil=SimpleNamespace(Image=SimpleNamespace(open=Mock(return_value=self.reference)),ImageOps=Mock())
        p=patch.dict(sys.modules,{"torch":self.torch,"diffusers":self.diffusers,"PIL":self.pil})
        p.start();self.addCleanup(p.stop)

    def write_spec(self,mode="balanced",reference=None,reserve=3):
        self.spec.write_text(json.dumps({"family":"pipeline:Flux2KleinPipeline","checkpoint":"/local/weights",
            "reference":reference,"settings":{"width":768,"height":512,"steps":4,"cfg":1,"seed":7,"prompt":"Poster: HELLO","negative":"blur","denoise":None},
            "performance":{"mode":mode,"reserve_bytes":reserve*runtime_policy.GIB}}))

    def test_flux_generation_uses_local_bf16_and_distilled_signature(self):
        self.write_spec()
        image_worker.generate_once(self.spec)
        self.cls.from_pretrained.assert_called_once_with("/local/weights",local_files_only=True,torch_dtype="BF16",use_safetensors=True,low_cpu_mem_usage=True)
        args=self.pipe.call_args.kwargs
        self.assertEqual((args["width"],args["height"],args["num_inference_steps"],args["guidance_scale"]),(768,512,4,1))
        self.assertNotIn("negative_prompt",args)
        self.assertNotIn("strength",args)
        self.assertIn("Avoid: blur",args["prompt"])
        self.pipe.enable_model_cpu_offload.assert_called_once()
        self.assertTrue((self.root/"result.png").is_file())

    def test_flux_reference_and_background_mode(self):
        self.write_spec("background","/local/reference.png",4)
        image_worker.generate_once(self.spec)
        self.assertEqual(self.pipe.call_args.kwargs["image"],"reference-image")
        self.assertNotIn("strength",self.pipe.call_args.kwargs)
        self.pipe.enable_sequential_cpu_offload.assert_called_once()
        self.pipe.enable_model_cpu_offload.assert_not_called()

    def test_largest_component_including_encoder_controls_offload(self):
        self.write_spec("balanced")
        self.cuda.mem_get_info.return_value=(10*1024**3,16*1024**3)
        image_worker.generate_once(self.spec)
        self.pipe.enable_sequential_cpu_offload.assert_called_once()

    def test_cuda_oom_retries_once_with_sequential_offload(self):
        self.write_spec()
        with patch.object(image_worker,"generate_once",side_effect=[self.cuda.OutOfMemoryError(),None]) as fn:
            image_worker.generate(self.spec)
        self.assertEqual(fn.call_count,2)
        fn.assert_called_with(self.spec,force_sequential=True)
        self.cuda.empty_cache.assert_called_once()
