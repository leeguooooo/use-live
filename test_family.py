import json, os, sys, tempfile, subprocess, unittest
from pathlib import Path
from unittest.mock import patch
import family as f


class FamilyTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        self.env = patch.dict(os.environ, dict(HOME=t.name, PATH=t.name))
        self.env.start()
        self.addCleanup(self.env.stop)

    def binary(self, name, source):
        p = self.home / name
        p.write_text("#!" + sys.executable + "\n" + source + "\n")
        p.chmod(0o700)
        return p

    def test_discover_never_runs_extensions(self):
        flag = self.home / "bad"
        self.binary("sample-use", f"open({str(flag)!r},'w').close()")
        rows = f.inventory()
        self.assertIn("sample-use", [r["name"] for r in rows])
        self.assertFalse(flag.exists())
        with self.assertRaises(ValueError):
            f.check("sample-use")
        self.assertNotIn(str(self.home), json.dumps(rows))

    def test_profile_script(self):
        root = self.home / ".agents/skills/profile-use/scripts"
        root.mkdir(parents=True)
        (root / "profile_use.py").write_text(
            'import sys\nassert sys.argv[1:]==["list-fields","--filled"]\nprint("contact.email\\naddress.zip\\nprivate.fixture")'
        )
        self.assertEqual(
            f.check("profile-use")["sections"],
            dict(identity=False, address=True, contact=True),
        )

    def test_no_payloads(self):
        for name, cmd, raw in [
            (
                "message-use",
                ["doctor", "--json"],
                '{"database":{"readable":true},"hint":"SENSITIVE"}',
            ),
            ("bitwarden-use", ["unlocked"], "SENSITIVE"),
            (
                "memory-use",
                ["recall", "--json", "--", "demo"],
                '{"found":true,"text":"SENSITIVE"}',
            ),
        ]:
            self.binary(
                name, f"import sys\nassert sys.argv[1:]=={cmd!r}\nprint({raw!r})"
            )
            data = f.check(name, "demo" if name == "memory-use" else None)
            self.assertNotIn("SENSITIVE", json.dumps(data))
            self.assertIn(data["state"], ("checked", "unlocked"))

    def test_errors(self):
        self.binary("message-use", 'print("PRIVATE")')
        self.assertEqual(f.check("message-use")["state"], "unavailable")
        self.assertEqual(f.check("memory-use", "demo")["state"], "missing")
        with self.assertRaises(ValueError):
            f.check("bitwarden-use", "x")

    def test_multi_intent(self):
        rows = f.inventory()

        def names(task):
            return [r["tool"] for r in f.route(task, rows)["steps"]]

        self.assertEqual(names("查询快递"), ["mail-use", "message-use", "chrome-use"])
        self.assertEqual(
            names("按上次资料填写网页表单"), ["memory-use", "profile-use", "chrome-use"]
        )
        self.assertEqual(
            names("Android and iPhone"), ["iphone-use", "android-use", "use-live"]
        )
        self.assertEqual(names("check memory pressure"), ["thermo-use"])
        self.assertEqual(names("unrelated"), [])

    def test_mcp_default(self):
        server = f.Family()
        with self.assertRaises(ValueError):
            server.invoke("tools/list", {})
        server.invoke("initialize", {})
        self.assertEqual(
            [t["name"] for t in server.invoke("tools/list", {})["tools"]],
            ["family_discover", "family_route"],
        )
        with patch.object(f, "check") as c:
            self.assertTrue(
                server.invoke(
                    "tools/call",
                    dict(name="family_check", arguments=dict(tool="bitwarden-use")),
                )["isError"]
            )
            c.assert_not_called()

    def test_preflight(self):
        server = f.Family(["profile-use", "memory-use"])
        with patch.object(f, "check", return_value={"state": "checked"}) as c:
            r = server.call("family_preflight", dict(task="按上次收货地址登录并查短信"))
            c.assert_called_once_with("profile-use")
            self.assertEqual(len(r["checks"]), 1)

    def test_real_stdio(self):
        msgs = [
            {"jsonrpc": "2.0", "id": i, "method": m, "params": p}
            for i, (m, p) in enumerate(
                [
                    ("initialize", {}),
                    ("tools/list", {}),
                    (
                        "tools/call",
                        dict(name="family_route", arguments=dict(task="parcel")),
                    ),
                ]
            )
        ]
        r = subprocess.run(
            [
                sys.executable,
                str(Path(f.__file__).with_name("use_live.py")),
                "family",
                "mcp",
            ],
            text=True,
            input="".join(json.dumps(x) + "\n" for x in msgs),
            capture_output=True,
            check=True,
        )
        result = list(map(json.loads, r.stdout.splitlines()))
        self.assertEqual(len(result), 3)
        self.assertFalse(result[2]["result"]["isError"])
        self.assertEqual(
            len(json.loads(result[2]["result"]["content"][0]["text"])["steps"]), 3
        )

    def test_release_advisory(self):
        s = f.Family()
        with patch.object(f, "local_hint", return_value="Check the build host") as h:
            for op in ["family_route", "family_preflight"]:
                result = s.call(op, {"task": "GitHub Actions 账单锁定，怎么发版"})
                self.assertEqual(result["steps"][0]["tool"], "memory-use")
                self.assertEqual(result["memory_hint"], "Check the build host")
                self.assertFalse(result["executed"])
            self.assertEqual(h.call_count, 2)

    def test_no_background_hook_by_default(self):
        with (
            patch("socket.socket") as opened,
            patch.dict(os.environ, {"MEMORY_USE_STATE_DIR": str(self.home)}),
        ):
            self.assertIsNone(f.local_hint("release", "demo"))
            opened.assert_not_called()
