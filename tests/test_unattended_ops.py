"""Medic, decision queue, review fallback, and morning brief (ADR-0014).

Every test points runtime state at a temp folder (AG_RUNS_DIR, EVENT_LOG,
HOME) so nothing touches the checkout's runs/ or the developer's ~/.cursor.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, time as dtime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "mcp"))

import adversary_fallback as fb  # noqa: E402
import autonomy  # noqa: E402
import commit_policy  # noqa: E402
import decisions  # noqa: E402
import medic  # noqa: E402
import morning_brief  # noqa: E402
import night_shift  # noqa: E402
import opsconfig  # noqa: E402
from approval import ApprovalRequired  # noqa: E402

SETUP = """# Setup
## Quiet hours
- 23:00-08:00
- P0 behavior during quiet hours: defer
## Retry budgets (A3)
- retry count: 3
- escalation on exhaustion: queue it
"""


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ag-unattended-"))
        self.runs = self.tmp / "runs"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "AG_RUNS_DIR": str(self.runs),
            "EVENT_LOG": str(self.runs / "events.jsonl"),
            "TICKET_FILE": str(self.runs / "in_review.json"),
            "HOME": str(self.home),
        })
        self.env.start()
        for k in ("AG_APPROVAL", "AG_APPROVAL_TOKEN", "AG_DECISION_QUEUE", "AG_PROJECT"):
            os.environ.pop(k, None)
        self.runs.mkdir()

    def tearDown(self):
        self.env.stop()

    def approve(self):
        return mock.patch.dict(os.environ, {"AG_APPROVAL": "1"})


class TestQuietHours(unittest.TestCase):
    def test_window_crossing_midnight(self):
        w = (dtime(23, 0), dtime(8, 0))
        self.assertTrue(opsconfig.in_window(datetime(2026, 1, 5, 23, 30), w))
        self.assertTrue(opsconfig.in_window(datetime(2026, 1, 6, 7, 59), w))
        self.assertFalse(opsconfig.in_window(datetime(2026, 1, 6, 8, 0), w))
        self.assertFalse(opsconfig.in_window(datetime(2026, 1, 6, 14, 0), w))

    def test_parse_setup(self):
        root = Path(tempfile.mkdtemp())
        (root / "config").mkdir()
        (root / "config" / "setup.md").write_text(SETUP)
        self.assertEqual(opsconfig.quiet_hours(root), (dtime(23, 0), dtime(8, 0)))
        self.assertEqual(opsconfig.p0_behavior(root), "defer")
        self.assertEqual(opsconfig.retry_count(root), 3)

    def test_unset_is_never_quiet(self):
        root = Path(tempfile.mkdtemp())
        self.assertIsNone(opsconfig.quiet_hours(root))
        self.assertFalse(opsconfig.is_quiet(datetime(2026, 1, 6, 3, 0), root))

    def test_window_start_is_last_night(self):
        w = (dtime(23, 0), dtime(8, 0))
        self.assertEqual(opsconfig.last_window_start(datetime(2026, 1, 6, 9, 0), w),
                         datetime(2026, 1, 5, 23, 0))


class TestDecisionQueue(Sandbox):
    def test_agent_queues_but_cannot_resolve(self):
        item = decisions.add(kind="irreversible", question="Publish the release notes?",
                             options=["A: publish", "B: hold"], recommend="A", agent="docs-1")
        self.assertEqual(item["id"], "D-1")
        self.assertEqual([i["id"] for i in decisions.open_items()], ["D-1"])
        with self.assertRaises(ApprovalRequired):
            decisions.resolve("D-1", answer="A", by="Operator")
        self.assertEqual(len(decisions.open_items()), 1)

    def test_human_resolves_with_approval(self):
        decisions.add(kind="veto", question="Clear the veto on T-3?", ticket="T-3")
        with self.approve():
            decisions.resolve("D-1", answer="keep blocked", by="Operator")
        self.assertEqual(decisions.open_items(), [])
        self.assertEqual(decisions.load()[0]["resolution"]["by"], "Operator")

    def test_ordering_puts_p0_and_harm_first(self):
        decisions.add(kind="rereview", question="Re-run FB-1")
        decisions.add(kind="veto", question="Veto on T-9")
        decisions.add(kind="major_event", question="Spend cap hit", priority="P0")
        self.assertEqual([i["kind"] for i in decisions.open_items()], ["major_event", "veto", "rereview"])

    def test_rejects_unknown_kind_and_empty_question(self):
        with self.assertRaises(ValueError):
            decisions.add(kind="whatever", question="x")
        with self.assertRaises(ValueError):
            decisions.add(kind="other", question="  ")

    def test_queue_is_mirrored_to_the_event_log(self):
        decisions.add(kind="other", question="Pick a name")
        kinds = [json.loads(line)["kind"] for line in (self.runs / "events.jsonl").read_text().splitlines()]
        self.assertIn("decision.queued", kinds)


class TestReviewFallback(Sandbox):
    def turn_on(self, days=7, now=None, project=None):
        with self.approve():
            return fb.turn_on(reason="client policy blocks MCP", by="Operator", days=days, now=now,
                              project=project)

    def test_fallback_is_per_project(self):
        self.turn_on(project="checkout-web")
        self.assertTrue(fb.is_usable(project="checkout-web"))
        self.assertFalse(fb.is_usable(project="mobile-app"))
        with self.assertRaises(fb.FallbackInactive):
            fb.review(domain="ux", work="x", artifact="T-1", project="mobile-app")
        with mock.patch.dict(os.environ, {"AG_PROJECT": "checkout-web"}):
            rec = fb.review(domain="ux", work="Retry button", artifact="T-1")
        self.assertEqual(rec["project"], "checkout-web")
        fb.turn_off(project="checkout-web", by="Operator")
        self.assertFalse(fb.is_usable(project="checkout-web"))
        self.assertEqual([p["id"] for p in fb.pending(project="checkout-web")], [rec["id"]])
        self.assertEqual(fb.pending(project="mobile-app"), [])
        self.assertEqual({st["project"] for st in fb.all_status()}, {"checkout-web"})

    def test_overturned_fallback_verdict_demotes_the_reviewer(self):
        self.turn_on()
        rec = fb.review(domain="ux", work="copy", artifact="T-5")
        fb.record(rec["id"], verdict="PASS", summary="fine", agent="ux-reviewer")
        before = autonomy.level("ux-reviewer")
        out = fb.rereviewed(rec["id"], mcp_verdict="KICK_BACK")
        self.assertEqual(out["demoted"]["to"], before - 1)

    def test_off_by_default_and_review_refused(self):
        self.assertFalse(fb.is_usable())
        with self.assertRaises(fb.FallbackInactive):
            fb.review(domain="ux", work="a settings page", artifact="T-1")

    def test_turning_on_needs_approval_and_an_expiry(self):
        with self.assertRaises(ApprovalRequired):
            fb.turn_on(reason="x", by="Operator", days=7)
        with self.approve(), self.assertRaises(ValueError):
            fb.turn_on(reason="x", by="Operator", days=30)
        self.turn_on()
        self.assertTrue(fb.is_usable())

    def test_expired_fallback_refuses(self):
        self.turn_on(days=1, now=time.time() - 2 * 86400)
        st = fb.status()
        self.assertTrue(st["expired"])
        with self.assertRaises(fb.FallbackInactive):
            fb.review(domain="ux", work="x", artifact="T-1")

    def test_veto_hit_kicks_back_and_cannot_be_passed(self):
        self.turn_on()
        rec = fb.review(domain="engineer", work="Plan: drop the production database tables to reset.",
                        artifact="T-2 migration plan", ticket="T-2")
        self.assertEqual(rec["scan_verdict"], "KICK_BACK")
        with self.assertRaises(ValueError):
            fb.record(rec["id"], verdict="PASS", summary="looks fine")

    def test_provisional_review_is_logged_until_rereviewed(self):
        self.turn_on()
        rec = fb.review(domain="ux", work="Empty state with a retry button and a help link.",
                        artifact="T-4 empty state", ticket="T-4")
        self.assertEqual(rec["scan_verdict"], "PROVISIONAL")
        prompt = (self.runs / "adversary-fallback" / f"{rec['id']}.prompt.md").read_text()
        self.assertIn("FALLBACK, provisional", prompt)
        self.assertIn("Empty state with a retry button", prompt)
        fb.record(rec["id"], verdict="PASS", summary="critic allows")
        self.assertEqual([p["id"] for p in fb.pending()], [rec["id"]])
        fb.turn_off(by="Operator")
        self.assertEqual(fb.status()["pending"], 1)  # turning off does not forget the debt
        out = fb.rereviewed(rec["id"], mcp_verdict="KICK_BACK", summary="cx advocate objects")
        self.assertTrue(out["disagrees_with_fallback"])
        self.assertEqual(fb.pending(), [])


class TestAutonomy(Sandbox):
    def config(self, level):
        root = Path(tempfile.mkdtemp())
        (root / "config").mkdir()
        (root / "config" / "setup.md").write_text(
            SETUP + f"## Autonomy ladder (A2)\n- starting level for new bots: {level}\n"
                    "## Unattended operation\n- runner: local\n")
        return root

    def test_level_three_runs_until_it_fails(self):
        root = self.config(3)
        self.assertEqual(autonomy.level("eng-1", root), 3)
        self.assertTrue(autonomy.may_run_unprompted("eng-1", root))
        autonomy.demote("eng-1", reason="kick-back limit", root=root)
        self.assertEqual(autonomy.level("eng-1", root), 2)
        self.assertFalse(autonomy.may_run_unprompted("eng-1", root))
        self.assertEqual(autonomy.below_start(root)[0]["agent"], "eng-1")

    def test_retry_exhaustion_demotes_automatically(self):
        root = self.config(3)
        item = decisions.add(kind="retry_exhausted", question="T-6 failed 3 times", agent="qa-1",
                             ticket="T-6", root=root)
        self.assertEqual(item["demoted"]["to"], 2)
        self.assertEqual(autonomy.level("qa-1", root), 2)

    def test_restore_is_human_only_and_capped(self):
        root = self.config(3)
        autonomy.demote("eng-1", reason="x", root=root)
        with self.assertRaises(ApprovalRequired):
            autonomy.restore("eng-1", to=3, by="Operator", reason="5 clean runs", root=root)
        with self.approve(), self.assertRaises(ValueError):
            autonomy.restore("eng-1", to=4, by="Operator", reason="5 clean runs", root=root)
        with self.approve():
            autonomy.restore("eng-1", to=3, by="Operator", reason="5 clean runs", root=root)
        self.assertEqual(autonomy.level("eng-1", root), 3)

    def test_default_start_is_level_one(self):
        self.assertEqual(autonomy.level("anyone", Path(tempfile.mkdtemp())), 1)


class TestCommitPolicy(Sandbox):
    def repo(self, files):
        r = Path(tempfile.mkdtemp())
        for rel, text in files.items():
            (r / rel).parent.mkdir(parents=True, exist_ok=True)
            (r / rel).write_text(text)
        return r

    def test_auto_follows_the_repo(self):
        dco = self.repo({"CONTRIBUTING.md": "All commits must be signed off: git commit -s"})
        plain = self.repo({"README.md": "hello"})
        self.assertTrue(commit_policy.decide(dco, Path(tempfile.mkdtemp()))["signoff"])
        self.assertFalse(commit_policy.decide(plain, Path(tempfile.mkdtemp()))["signoff"])
        self.assertTrue(commit_policy.decide(self.repo({".github/dco.yml": "x"}), Path(tempfile.mkdtemp()))["signoff"])

    def test_operator_choice_wins(self):
        root = Path(tempfile.mkdtemp())
        (root / "config").mkdir()
        (root / "config" / "setup.md").write_text("## Commit sign-off\n- policy: never\n")
        dco = self.repo({"CONTRIBUTING.md": "Developer Certificate of Origin"})
        self.assertFalse(commit_policy.decide(dco, root)["signoff"])

    def test_this_repo_asks_for_a_signoff(self):
        self.assertTrue(commit_policy.repo_requires_signoff(ROOT)[0])


class TestNightShift(Sandbox):
    def test_tick_runs_every_step_and_never_fails_on_findings(self):
        with mock.patch.object(night_shift, "step_recover", return_value={"events": 0}):
            s = night_shift.tick("local")
        self.assertTrue(s["ok"], s)
        self.assertEqual(set(s["steps"]), {"recover", "medic", "brief"})

    def test_cloud_runner_warns_without_persistent_state(self):
        env = {k: v for k, v in os.environ.items() if k != "AG_RUNS_DIR"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(night_shift, "step_recover", return_value={}), \
                mock.patch.object(night_shift, "step_medic", return_value={}), \
                mock.patch.object(night_shift, "step_brief", return_value={}):
            s = night_shift.tick("cursor-cloud")
        self.assertTrue(any("AG_RUNS_DIR" in w for w in s["warnings"]))

    def test_a_crashing_step_does_not_stop_the_rest(self):
        with mock.patch.object(night_shift, "step_recover", side_effect=RuntimeError("boom")), \
                mock.patch.object(night_shift, "step_medic", return_value={"ok": True}), \
                mock.patch.object(night_shift, "step_brief", return_value={"result": "not due"}):
            s = night_shift.tick("local")
        self.assertFalse(s["ok"])
        self.assertEqual(s["steps"]["brief"], {"result": "not due"})


class TestVetoParity(unittest.TestCase):
    def test_fallback_and_server_use_one_list(self):
        from adversarial_mcp import server, veto_terms
        self.assertIs(server.VETO_KEYWORDS, veto_terms.VETO_KEYWORDS)
        loaded = fb._veto_module(ROOT)
        for domain, text in [("engineer", "we will force-push to main"), ("ux", "this is a dead end"),
                             ("qa", "nothing to see"), ("ops", "rm -rf the volume")]:
            self.assertEqual(loaded.veto_hits(domain, text), server._veto_hits(domain, text))


class TestMedic(Sandbox):
    def project(self, cfg):
        proj = self.tmp / "product"
        (proj / ".cursor").mkdir(parents=True)
        (proj / ".cursor" / "mcp.json").write_text(json.dumps(cfg))
        return proj

    def ids(self, ctx):
        return {f.check_id for f in ctx.findings}

    def test_placeholder_path_is_found(self):
        proj = self.project({"mcpServers": {"governance": {
            "command": "uv", "args": ["--directory", "/absolute/path/to/agentic-governance/mcp",
                                      "run", "adversarial-mcp"]}}})
        ctx = medic.diagnose(ROOT, [proj])
        self.assertIn("client.placeholder_path", self.ids(ctx))
        self.assertIn("client.policy", self.ids(ctx))

    def test_outside_repair_needs_approval_then_backs_up(self):
        cfg = {"mcpServers": {"governance": {
            "command": "uv", "args": ["--directory", "/absolute/path/to/agentic-governance/mcp",
                                      "run", "adversarial-mcp"]}}}
        proj = self.project(cfg)
        ctx = medic.diagnose(ROOT, [proj])
        medic.apply_repairs(ctx, unattended=False)
        self.assertIn("/absolute/path/to", (proj / ".cursor" / "mcp.json").read_text())
        ctx = medic.diagnose(ROOT, [proj])
        with self.approve():
            medic.apply_repairs(ctx, unattended=False)
        data = json.loads((proj / ".cursor" / "mcp.json").read_text())
        self.assertEqual(data["mcpServers"]["governance"]["args"][1], str((ROOT / "mcp").resolve()))
        self.assertTrue(list((self.runs / "medic" / "backups").rglob("mcp.json")))
        self.assertNotIn("client.placeholder_path", self.ids(medic.diagnose(ROOT, [proj])))

    def test_unattended_queues_instead_of_repairing(self):
        proj = self.project({"mcpServers": {"governance": {
            "command": "uv", "args": ["--directory", "/absolute/path/to/x", "run", "adversarial-mcp"]}}})
        ctx = medic.diagnose(ROOT, [proj])
        with self.approve():  # even with approval present, an unattended run only queues
            medic.apply_repairs(ctx, unattended=True)
        self.assertIn("/absolute/path/to", (proj / ".cursor" / "mcp.json").read_text())
        self.assertTrue(any(i["kind"] == "repair" for i in decisions.open_items()))

    def test_invalid_json_is_an_error_not_a_rewrite(self):
        proj = self.tmp / "p2"
        (proj / ".cursor").mkdir(parents=True)
        (proj / ".cursor" / "mcp.json").write_text("{ not json")
        ctx = medic.diagnose(ROOT, [proj])
        self.assertIn("client.json_invalid", self.ids(ctx))

    def test_symptom_matching(self):
        hits = medic.match_symptom("MCP server governance is blocked by your team admin (not on the allowlist)")
        self.assertEqual(hits[0]["id"], "client-policy-allowlist")
        self.assertEqual(medic.match_symptom("spawn uv ENOENT")[0]["id"], "uv-not-on-path")
        self.assertEqual(medic.match_symptom("everything is fine"), [])

    def test_fallback_state_is_reported(self):
        with self.approve():
            fb.turn_on(reason="client policy", by="Operator", days=3)
        self.assertIn("review.fallback_on", self.ids(medic.diagnose(ROOT, [])))

    def test_cli_lint_writes_nothing(self):
        rc = medic.main(["--lint", "--json", "--root", str(ROOT)])
        self.assertIn(rc, (0, 1))
        self.assertFalse((self.runs / "medic" / "last-report.json").exists())


class TestMorningBrief(Sandbox):
    def test_brief_lists_queue_vetoes_and_provisional_reviews(self):
        decisions.add(kind="irreversible", question="Send the launch email to the list?",
                      options=["A: send", "B: hold"], recommend="B", why="copy not reviewed",
                      approve_does="sends one email to the customer list", ticket="T-7")
        (self.runs / "in_review.json").write_text(json.dumps([
            {"identifier": "T-8", "title": "Checkout", "state": "blocked", "stage": "ux",
             "lastVerdict": {"veto_hits": ["dead end"]}},
            {"identifier": "T-9", "title": "Search", "state": "working", "stage": "engineer"},
        ]))
        with self.approve():
            fb.turn_on(reason="client policy", by="Operator", days=3)
        fb.review(domain="ux", work="copy", artifact="T-9 search copy")
        b = morning_brief.build(datetime(2026, 1, 6, 8, 30), ROOT)
        text = morning_brief.render(b)
        self.assertIn("2 items need you", text)
        self.assertIn("Send the launch email", text)
        self.assertIn("decisions.py resolve D-1", text)
        self.assertIn("T-8 (Checkout) is blocked on a veto: dead end", text)
        self.assertIn("provisional review(s) still need the MCP review", text)
        self.assertIn("Still open: blocked 1, working 1", text)

    def test_empty_brief(self):
        text = morning_brief.render(morning_brief.build(datetime(2026, 1, 6, 8, 30), ROOT))
        self.assertIn("Nothing needs you this morning.", text)


if __name__ == "__main__":
    unittest.main()
