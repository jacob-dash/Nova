"""The cluster and hostlink checks (app/cluster.py), with schtasks and kubectl faked."""
import asyncio
import json
import unittest
from unittest.mock import patch

from app import cluster

PODS = {"items": [
    {"metadata": {"namespace": "sphere", "name": "gateway-0"},
     "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                "containerStatuses": [{"restartCount": 1}]}},
    {"metadata": {"namespace": "kube-system", "name": "helm-install-x"}, "status": {"phase": "Succeeded"}},
    {"metadata": {"namespace": "sphere-data", "name": "pg-1"},
     "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "False"}],
                "containerStatuses": [{"restartCount": 4, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]}},
]}


def fake_cmd(tasks, pods=PODS, kubectl_code=0):
    calls = []

    async def run(args, timeout):
        calls.append(args)
        if args[0] == "schtasks":
            name = args[3]
            state = tasks.get(name)
            if state is None:
                return 1, b"", b"ERROR: not found"
            return 0, f'"\\{name}","N/A","{state}"\r\n'.encode(), b""
        return kubectl_code, json.dumps(pods).encode(), b"connection refused" if kubectl_code else b""
    return run, calls


class ClusterTests(unittest.TestCase):
    def setUp(self):
        cluster._cache.clear()
        db = patch.object(cluster, "_db_state", lambda: {"state": "up", "ready": True, "spooled": 0})
        db.start()
        self.addCleanup(db.stop)

    def check(self, run, kind="cluster"):
        with patch.object(cluster, "_cmd", run):
            fn = cluster.cluster_check if kind == "cluster" else cluster.hostlink_check
            return asyncio.run(fn({"id": kind, "name": kind.title()}))

    def test_summary_skips_finished_jobs_and_names_the_bad_pod(self):
        s = cluster.summarize_pods(PODS)
        self.assertEqual((s["pods"], s["ready"], s["restarts"]), (2, 1, 5))
        self.assertEqual(s["bad"], ["sphere-data/pg-1: CrashLoopBackOff"])

    def test_a_pod_not_ready_is_degraded(self):
        run, _ = fake_cmd({"SphereCluster": "Running"})
        r = self.check(run)
        self.assertEqual(r["status"], "degraded")
        self.assertIn("pg-1", r["detail"])

    def test_without_the_holder_task_wsl_is_never_started(self):
        run, calls = fake_cmd({"SphereCluster": "Ready"})
        r = self.check(run)
        self.assertEqual(r["status"], "down")
        self.assertIn("SphereCluster", r["detail"])
        self.assertFalse([c for c in calls if c[0] == "wsl.exe"])

    def test_kubectl_failing_is_down(self):
        run, _ = fake_cmd({"SphereCluster": "Running"}, kubectl_code=1)
        r = self.check(run)
        self.assertEqual(r["status"], "down")
        self.assertIn("kubectl", r["detail"])

    def test_all_ready_but_postgres_unreachable_is_degraded(self):
        healthy = {"items": PODS["items"][:2]}
        run, _ = fake_cmd({"SphereCluster": "Running"}, pods=healthy)
        with patch.object(cluster, "_db_state", lambda: {"state": "down", "ready": True, "spooled": 3}):
            r = self.check(run)
        self.assertEqual(r["status"], "degraded")
        self.assertIn("PostgreSQL", r["detail"])

    def test_pod_list_is_reused_within_a_minute(self):
        run, calls = fake_cmd({"SphereCluster": "Running"}, pods={"items": PODS["items"][:1]})
        self.assertEqual(self.check(run)["status"], "up")
        self.check(run)
        self.assertEqual(len([c for c in calls if c[0] == "wsl.exe"]), 1)

    def test_hostlink_follows_its_task(self):
        run, _ = fake_cmd({"SphereHostlink": "Running"})
        self.assertEqual(self.check(run, "hostlink")["status"], "up")
        cluster._cache.clear()
        run, _ = fake_cmd({})
        self.assertEqual(self.check(run, "hostlink")["status"], "down")


if __name__ == "__main__":
    unittest.main()
