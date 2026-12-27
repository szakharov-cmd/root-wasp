import pathlib
import tempfile
import unittest
from unittest.mock import patch
import runner

class RunnerTests(unittest.TestCase):
    def test_missing_sandbox_fails_closed(self):
        with patch.object(runner.shutil,"which",return_value=None), patch.object(runner.subprocess,"Popen") as start:
            result=runner.execute("run_python",{"code":"print(42)"})
            self.assertEqual(result["status"],"error")
            start.assert_not_called()

    def test_snapshot_filters_links_and_secrets(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t,"src"); root.mkdir()
            dest=pathlib.Path(t,"dst"); dest.mkdir()
            (root/"main.py").write_text("print(1)")
            (root/".env").write_text("secret")
            (root/"link").symlink_to("/etc/passwd")
            (root/".git").mkdir()
            (root/".git"/"config").write_text("secret")
            runner.snapshot(root,dest)
            self.assertEqual([x.name for x in dest.iterdir()],["main.py"])

    def test_process_limit_busy_desktop(self):
        self.assertEqual(runner.process_limit(1200, 4096), 1264)
        self.assertEqual(runner.process_limit(1200, 1220), 1220)
        self.assertEqual(runner.process_limit(1200, runner.resource.RLIM_INFINITY), 1264)

    def test_uid_threads_counts_threads_not_processes(self):
        with tempfile.TemporaryDirectory() as t:
            proc=pathlib.Path(t)
            for pid,uid,count in ((1,1000,600),(2,1000,350),(3,1001,500)):
                d=proc/str(pid); d.mkdir()
                (d/"status").write_text(f"Uid:\t{uid} {uid} {uid} {uid}\nThreads:\t{count}\n")
            self.assertEqual(runner.uid_threads(proc,1000),950)

    def test_eagain_includes_diagnostics_without_fallback(self):
        class FakeProcess:
            def wait(self,timeout=None): return 1
        def fake(*args,**kw):
            kw["stdout"].write(b"bwrap: Creating new namespace failed: Resource temporarily unavailable\n")
            return FakeProcess()
        with patch.object(runner.shutil,"which",return_value="/usr/bin/bwrap"), patch.object(runner,"uid_threads",return_value=1200), patch.object(runner.resource,"getrlimit",return_value=(4096,4096)), patch.object(runner.subprocess,"Popen",side_effect=fake) as start:
            result=runner.execute("run_python",{"code":"print(42)"})
            self.assertEqual(result["status"],"error")
            self.assertIn("UID threads before launch: 1200; runner NPROC ceiling: 1264",result["output"])
            self.assertIn("no host fallback",result["output"])
            start.assert_called_once()

    def test_command_isolates(self):
        cmd=runner.command("/usr/bin/bwrap","/snapshot","/scripts",["/runner/main.py"])
        for flag in ("--unshare-all","--unshare-user","--disable-userns","--clearenv","--die-with-parent","--cap-drop"):
            self.assertIn(flag,cmd)
        self.assertNotIn("--share-net",cmd)
        self.assertNotIn("--bind",cmd)
        self.assertEqual(cmd[-3:],["/usr/bin/python3","-B","/runner/main.py"])

    def test_positive_count_required(self):
        class FakeProcess:
            def wait(self,timeout=None): return 0
        def fake(*args,**kw):
            kw["stdout"].write(self.output)
            return FakeProcess()
        with patch.object(runner.shutil,"which",return_value="/usr/bin/bwrap"), patch.object(runner.subprocess,"Popen",side_effect=fake):
            self.output=b"Ran 0 tests in 0.000s\nOK\n"
            self.assertEqual(runner.execute("run_python_tests",{"code":"x=1","tests":"# empty"})["status"],"failed")
            self.output=b"Ran 2 tests in 0.000s\nOK\n"
            result=runner.execute("run_python_tests",{"code":"x=1","tests":"# mock"})
            self.assertEqual((result["status"],result["test_count"]),("passed",2))

    def test_real_bubblewrap_when_supported(self):
        result=runner.execute("run_python",{"code":"print(42)"})
        if result["status"]=="error": self.skipTest(result["output"])
        self.assertEqual(result["status"],"completed",result)
        self.assertIn("42",result["output"])
        tests="import unittest, solution\nclass T(unittest.TestCase):\n def test_value(self): self.assertEqual(solution.x, 3)\n"
        self.assertEqual(runner.execute("run_python_tests",{"code":"x=3","tests":tests})["status"],"passed")
        self.assertEqual(runner.execute("run_python_tests",{"code":"x=4","tests":tests})["status"],"failed")
        safe=runner.execute("run_python",{"code":"import pathlib; assert not pathlib.Path('/etc/passwd').exists(); assert not pathlib.Path('/home/sergey').exists(); print('isolated')"})
        self.assertEqual(safe["status"],"completed",safe)

if __name__=="__main__": unittest.main()
