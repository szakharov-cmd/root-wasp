"""Git update behavior against temporary local repositories, no network."""
import pathlib
import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
import server
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import updater

class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        (self.data / "projects.db").write_text("keep")
        self.git("init", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("remote", "add", "origin", updater.URL)
        (self.root / ".gitignore").write_text("data/\n.rootwasp/\n")
        (self.root / "app.txt").write_text("old")
        self.git("add", ".")
        self.git("commit", "-m", "old")
        self.old = self.git("rev-parse", "HEAD")
        self.git("checkout", "-b", "upstream")
        (self.root / "app.txt").write_text("new")
        self.git("commit", "-am", "new")
        self.new = self.git("rev-parse", "HEAD")
        self.git("checkout", "main")
        for key, value in (("ROOT", self.root), ("DATA", self.data)):
            p = patch.object(updater, key, value)
            p.start()
            self.addCleanup(p.stop)
        for key, kwargs in (("installed", {}), ("fetch_latest", {"return_value": self.new})):
            p = patch.object(updater, key, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args],
                                       text=True, stderr=subprocess.DEVNULL).strip()

    def test_check_and_apply_fast_forward(self):
        info = updater.check()
        self.assertEqual(info["current"], self.old)
        self.assertEqual(info["latest"], self.new)
        self.assertTrue(info["available"])
        real_run = updater.run
        def fake_run(args, **kw):
            if args[0] == "bash":
                self.assertIn("--non-interactive", args)
                self.assertIn("--no-model", args)
                return ""
            return real_run(args, **kw)
        with patch.object(updater, "run", side_effect=fake_run):
            updater.apply(self.new)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.new)
        self.assertEqual((self.root / "app.txt").read_text(), "new")
        self.assertEqual((self.data / "projects.db").read_text(), "keep")
        self.assertEqual(updater.read_status()["state"], "done")
        self.assertFalse(updater.check()["available"])

    def test_untracked_snapshot_does_not_block_update(self):
        snapshot = self.root / "watch_20261227-160754"
        snapshot.write_text("GPU snapshot")
        self.assertTrue(updater.check()["available"])
        real_run = updater.run
        def fake_run(args, **kw):
            if args[0] == "bash":
                return ""
            return real_run(args, **kw)
        with patch.object(updater, "run", side_effect=fake_run):
            updater.apply(self.new)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.new)
        self.assertEqual(snapshot.read_text(), "GPU snapshot")
        self.assertEqual(self.git("status", "--short"), "?? watch_20261227-160754")

    def test_untracked_conflict_refused_and_file_preserved(self):
        self.git("checkout", "upstream")
        (self.root / "new.txt").write_text("upstream content")
        self.git("add", "new.txt")
        self.git("commit", "-m", "add file")
        target = self.git("rev-parse", "HEAD")
        self.git("checkout", "main")
        (self.root / "new.txt").write_text("user content")
        with patch.object(updater, "fetch_latest", return_value=target):
            with self.assertRaisesRegex(ValueError, "new.txt"):
                updater.apply(target)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.old)
        self.assertEqual((self.root / "new.txt").read_text(), "user content")
        self.assertEqual(updater.read_status()["state"], "failed")

    def test_ignored_conflict_refused_and_file_preserved(self):
        self.git("checkout", "upstream")
        (self.root / "new.txt").write_text("upstream content")
        self.git("add", "new.txt")
        self.git("commit", "-m", "add file")
        target = self.git("rev-parse", "HEAD")
        self.git("checkout", "main")
        # A local ignore rule must not authorize overwriting this file.
        with (self.root / ".git/info/exclude").open("a") as f:
            f.write("\nnew.txt\n")
        (self.root / "new.txt").write_text("ignored user content")
        with patch.object(updater, "fetch_latest", return_value=target):
            with self.assertRaisesRegex(ValueError, "new.txt"):
                updater.apply(target)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.old)
        self.assertEqual((self.root / "new.txt").read_text(), "ignored user content")

    def test_dirty_and_wrong_remote_refused(self):
        (self.root / "app.txt").write_text("local edits")
        with self.assertRaisesRegex(ValueError, r"Local changes[\s\S]*app.txt"):
            updater.check()
        self.assertEqual((self.root / "app.txt").read_text(), "local edits")
        self.git("checkout", "--", "app.txt")
        self.git("remote", "set-url", "origin", "https://github.com/other/project.git")
        with self.assertRaisesRegex(ValueError, "official"):
            updater.check()

    def test_divergence_and_private_paths_refused(self):
        self.git("checkout", "upstream")
        self.git("add", "-f", "data/projects.db")
        self.git("commit", "-m", "unsafe data")
        private = self.git("rev-parse", "HEAD")
        self.git("checkout", "main")
        self.data.mkdir(exist_ok=True)
        (self.data / "projects.db").write_text("keep")
        with self.assertRaisesRegex(ValueError, "private data"):
            updater.validate_target(self.old, private)
        (self.root / "app.txt").write_text("diverged")
        self.git("commit", "-am", "local commit")
        with self.assertRaisesRegex(ValueError, "diverged"):
            updater.check()

    def test_approval_is_specific_to_fetched_revision(self):
        with self.assertRaisesRegex(ValueError, "Version changed"):
            updater.schedule(self.old)
        self.assertEqual(updater.read_status()["state"], "idle")

class UpdateHTTPTests(unittest.TestCase):
    def test_update_http_guard(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "DATA", pathlib.Path(tmp)), patch.object(updater, "DATA", pathlib.Path(tmp)):
            server.init()
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            port = httpd.server_address[1]
            def request(path, data=None):
                req = urllib.request.Request(f"http://127.0.0.1:{port}"+path,
                    data=None if data is None else json.dumps(data).encode(),
                    headers={"Content-Type": "application/json"})
                return urllib.request.urlopen(req, timeout=5).read()
            try:
                with patch.object(server, "PORT", port):
                    self.assertIn(b"Check updates", request("/"))
                    self.assertEqual(json.loads(request("/api/update/status"))["state"], "idle")
                    with patch.object(updater, "check", return_value={"available": True}):
                        self.assertTrue(json.loads(request("/api/update/check", {}))["available"])
                    server.execute("insert into tasks(project_id,agent_id,prompt,status,created) values(?,?,?,?,?)", (1,1,"test","running",0))
                    with patch.object(updater, "schedule") as schedule:
                        with self.assertRaises(urllib.error.HTTPError) as err:
                            request("/api/update/apply", {"target": "a"*40})
                        self.assertEqual(err.exception.code, 400)
                        schedule.assert_not_called()
                    server.execute("delete from tasks")
                    updater.write_status("pending", target="a"*40)
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        request("/api/projects", {"name":"New"})
                    self.assertEqual(err.exception.code, 409)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
