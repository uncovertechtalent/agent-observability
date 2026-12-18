"""How deploy-exporter judges the newest run on main. Job shapes as the GitHub API returns them (18 December 2026).

    cd deploy-exporter && python3 -m unittest test_exporter_main
"""
import unittest
from unittest import mock

import exporter

DEPLOY = ["Deploy to Pages"]
OPTIONAL = ["Deploy to S3 and CloudFront"]


def job(name, conclusion, gate=None):
    steps = [{"name": "Gate", "conclusion": gate}] if gate else []
    return {"name": name, "conclusion": conclusion, "steps": steps}


def run(i, conclusion="success", branch="main", event="push", minute=0):
    return {"id": i, "run_number": i, "head_branch": branch, "event": event, "conclusion": conclusion,
            "status": "completed", "updated_at": "2026-12-18T10:%02d:00Z" % minute}


class Judge(unittest.TestCase):
    def judge(self, *jobs):
        return exporter.judge_main(list(jobs), DEPLOY, OPTIONAL)

    def test_red_advisory_job_still_deployed(self):
        self.assertEqual(self.judge(job("Conformity checks", "success", "success"), job("Script tests", "failure"),
                                    job("Deploy to Pages", "success"), job("Deploy to S3 and CloudFront", "success")),
                         "deployed")

    def test_gate_failed_is_blocked(self):
        self.assertEqual(self.judge(job("Conformity checks", "failure", "failure"), job("Deploy to Pages", "skipped"),
                                    job("Deploy to S3 and CloudFront", "skipped")), "blocked")

    def test_one_deploy_job_failed(self):
        self.assertEqual(self.judge(job("Conformity checks", "success", "success"), job("Deploy to Pages", "success"),
                                    job("Deploy to S3 and CloudFront", "failure")), "failed")

    def test_skipped_after_a_failed_build_and_missing_job_are_failed(self):
        self.assertEqual(self.judge(job("build", "failure"), job("Deploy to Pages", "skipped"),
                                    job("Deploy to S3 and CloudFront", "skipped")), "failed")
        self.assertEqual(self.judge(job("Build", "success")), "failed")

    def test_optional_job_switched_off_or_absent_still_deployed(self):
        self.assertEqual(self.judge(job("Deploy to Pages", "success"), job("Deploy to S3 and CloudFront", "skipped")),
                         "deployed")
        self.assertEqual(self.judge(job("Deploy to Pages", "success")), "deployed")

    def test_run_cancelled_after_the_deploy_still_deployed(self):
        self.assertEqual(exporter.judge_main([job("Deploy to Pages", "success"), job("Script tests", "cancelled")],
                                             DEPLOY, OPTIONAL, "cancelled"), "deployed")
        self.assertEqual(exporter.judge_main([job("Deploy to Pages", "skipped")], DEPLOY, OPTIONAL, "cancelled"), "cancelled")

    def test_cancelled(self):
        self.assertEqual(self.judge(job("Deploy to Pages", "cancelled"), job("Deploy to S3 and CloudFront", "success")),
                         "cancelled")


class PollMain(unittest.TestCase):
    def setUp(self):
        self.state = {"main": {}}
        self.patch = mock.patch.dict(exporter.state, self.state, clear=False)
        self.patch.start()
        exporter.state["main"] = {}
        self.cfg = {"site": "s", "repo": "o/r", "deploy_jobs": ["Deploy to Pages"]}
        self.calls = []

    def tearDown(self):
        self.patch.stop()

    def gh(self, jobs):
        def fake(path, raw=False):
            self.calls.append(path)
            return {"jobs": jobs}
        return mock.patch.object(exporter, "gh", side_effect=fake)

    def test_pull_requests_and_other_branches_are_ignored(self):
        runs = [run(1, minute=1), run(2, "failure", event="pull_request", minute=5), run(3, "failure", branch="x", minute=6)]
        with self.gh([job("Deploy to Pages", "success")]):
            exporter.poll_main(self.cfg, runs)
        self.assertEqual(exporter.state["main"]["s"]["run_id"], 1)
        self.assertEqual(exporter.state["main"]["s"]["result"], "deployed")

    def test_each_run_is_judged_once_and_a_new_one_replaces_it(self):
        with self.gh([job("Deploy to Pages", "failure")]):
            exporter.poll_main(self.cfg, [run(1, "failure")])
            exporter.poll_main(self.cfg, [run(1, "failure")])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(exporter.state["main"]["s"]["result"], "failed")
        with self.gh([job("Deploy to Pages", "success")]):
            exporter.poll_main(self.cfg, [run(1, "failure"), run(2, minute=3)])
        self.assertEqual(exporter.state["main"]["s"], {"run_id": 2, "finished": "2026-12-18T10:03:00Z", "result": "deployed"})

    def test_cancelled_run(self):
        with self.gh([job("Deploy to Pages", "skipped")]):
            exporter.poll_main(self.cfg, [run(1, "cancelled")])
        self.assertEqual(exporter.state["main"]["s"]["result"], "cancelled")

    def test_a_failed_read_leaves_the_state_and_the_poll_alone(self):
        with mock.patch.object(exporter, "gh", side_effect=OSError("timeout")):
            exporter.poll_main(self.cfg, [run(1)])
        self.assertEqual(exporter.state["main"], {})

    def test_metric_has_every_result_per_site(self):
        exporter.state["main"]["s"] = {"run_id": 1, "finished": "2026-12-18T10:00:00Z", "result": "blocked"}
        text = exporter.metrics()
        self.assertIn('site_deploy_main_last{site="s",result="blocked"} 1', text)
        for res in ("deployed", "failed", "cancelled"):
            self.assertIn('site_deploy_main_last{site="s",result="%s"} 0' % res, text)
        self.assertIn('site_deploy_main_last_timestamp_seconds{site="s"} 1797588000.0', text)


if __name__ == "__main__":
    unittest.main()
