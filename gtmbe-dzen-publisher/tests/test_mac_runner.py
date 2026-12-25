import json
from pathlib import Path
import plistlib
import tempfile
import unittest
import sys
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mac_runner import DEFAULT, choose_action, run_tick, probe
from prepare_mac import LABEL, prepare
from publisher import load_article


class MacRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.local=Path(self.temp.name)
        self.plist=prepare(self.local)
        article={"content_id":"test","origin":"owner","title":"Title","body_html":"<p>Body.</p>"}
        self.source=self.local/"inbox"/"a.json"
        self.source.write_text(json.dumps(article))
        self.digest=load_article(self.source)["sha256"]

    def tearDown(self):
        self.temp.cleanup()

    def settings(self,**kwargs):
        (self.local/"runner.json").write_text(json.dumps({**DEFAULT,**kwargs}))

    def test_default_plist_monitor_and_interval(self):
        value=plistlib.loads(self.plist.read_bytes())
        self.assertEqual(value["Label"],LABEL)
        self.assertTrue(value["RunAtLoad"])
        self.assertEqual(value["StartInterval"],300)
        self.assertEqual(json.loads((self.local/"runner.json").read_text())["mode"],"monitor")
        self.assertIn("--local",value["ProgramArguments"])

    def test_prepare_preserves_virtualenv_interpreter_path(self):
        bin_dir=self.local/'fake-venv'/'bin'
        bin_dir.mkdir(parents=True)
        virtual=bin_dir/'python'
        virtual.symlink_to(sys.executable)
        plist=prepare(self.local,python=str(virtual))
        self.assertEqual(plistlib.loads(plist.read_bytes())['ProgramArguments'][0],str(virtual.absolute()))

    def test_prepare_preserves_existing_settings(self):
        self.settings(mode="draft",draft_calibrated=True)
        prepare(self.local)
        self.assertEqual(json.loads((self.local/"runner.json").read_text())["mode"],"draft")

    def test_monitor_never_launches_browser(self):
        runner=Mock()
        status=run_tick(self.local,probe_func=lambda host,path:{"host":host,"reachable":True},runner=runner)
        self.assertEqual(status["status"],"MONITOR_ONLY")
        self.assertEqual(status["planned_actions"][0]["action"],"DRAFT_REQUIRED")
        runner.assert_not_called()

    def test_network_defer_does_not_mutate_ledger(self):
        self.settings(mode="draft",draft_calibrated=True)
        runner=Mock()
        status=run_tick(self.local,probe_func=lambda host,path:{"host":host,"reachable":False},runner=runner)
        self.assertEqual(status["status"],"DEFERRED_NETWORK")
        self.assertFalse((self.local/"ledger.json").exists())
        runner.assert_not_called()

    def test_live_without_verification_is_disabled(self):
        self.settings(mode="live",draft_calibrated=True,live_enabled=True)
        runner=Mock()
        status=run_tick(self.local,probe_func=lambda host,path:{"host":host,"reachable":True},runner=runner)
        self.assertEqual(status["status"],"NO_ELIGIBLE_ACTION_OR_LIVE_NOT_ENABLED")
        runner.assert_not_called()

    def test_vk_outage_does_not_block_reachable_dzen(self):
        self.settings(mode="draft",draft_calibrated=True)
        runner=Mock()
        runner.return_value.returncode=0
        status=run_tick(self.local,probe_func=lambda host,path:{"host":host,"reachable":host=="dzen.ru"},runner=runner)
        self.assertEqual(status["status"],"ACTION_FINISHED")
        self.assertIn("--mode",runner.call_args.args[0])
        self.assertNotIn("GTMBE_DZEN_AUTOPUBLISH",runner.call_args.kwargs["env"])

    def test_verify_prioritized_without_resubmission(self):
        plan=[{"action":"DRAFT_REQUIRED","content_id":"d"},{"action":"PUBLISH_READY","content_id":"p"},
              {"action":"VERIFY_REQUIRED","content_id":"v"}]
        self.assertEqual(choose_action(plan,{**DEFAULT,"mode":"live","draft_calibrated":True,
                                          "live_enabled":True,"live_e2e_verified":True}),("verify","v"))

    def test_probe_status_403_not_reachable(self):
        conn=Mock()
        conn.getresponse.return_value.status=403
        factory=Mock(return_value=conn)
        result=probe("dzen.ru","/studio",connection_factory=factory)
        self.assertFalse(result["reachable"])
        conn.close.assert_called_once()
