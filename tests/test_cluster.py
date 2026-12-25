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

    def test_a_replaced_pod_left_failed_is_not_counted(self):
        # After the node restarts, a Deployment's old pods stay listed as Failed (Error) beside the ones
        # their ReplicaSet made to replace them; they are history, not a pod that is down.
        leftover = {"metadata": {"namespace": "sphere-system", "name": "cloudflared-a-x-old",
                                 "ownerReferences": [{"kind": "ReplicaSet", "name": "cloudflared-a-x"}]},
                    "status": {"phase": "Failed", "containerStatuses": [{"restartCount": 0}]}}
        s = cluster.summarize_pods({"items": [PODS["items"][0], leftover]})
        self.assertEqual((s["pods"], s["ready"], s["bad"]), (1, 1, []))
        # one that nothing replaces (a bare pod, a StatefulSet's) still counts
        bare = {"metadata": {"namespace": "sphere", "name": "music-0",
                             "ownerReferences": [{"kind": "StatefulSet", "name": "music"}]},
                "status": {"phase": "Failed"}}
        self.assertEqual(cluster.summarize_pods({"items": [bare]})["bad"], ["sphere/music-0: Failed"])

    # 2026-12-24: a finished CVE proof (exit 2, nobody deleted its pod) kept the cluster "degraded" for 9 hours.
    def test_sandbox_runs_are_not_the_clusters_health(self):
        run_pod = {"metadata": {"namespace": "sandbox", "name": "cve-1"}, "status": {"phase": "Failed"}}
        starting = {"metadata": {"namespace": "sandbox", "name": "run-2"}, "status": {"phase": "Pending"}}
        run, _ = fake_cmd({"SphereCluster": "Running"}, pods={"items": [PODS["items"][0], run_pod, starting]})
        r = self.check(run)
        self.assertEqual((r["status"], r["detail"]), ("up", "All 1 pods ready"))

    def looks(self, pod, *times, ready=PODS["items"][0]):
        """The cluster's (status, detail) and the two-pod part's, for looks at `times` with `pod` beside a ready one."""
        run, _ = fake_cmd({"SphereCluster": "Running"}, pods={"items": [ready, pod]})
        part = {"id": "x", "name": "X", "pods": ["sphere/gateway-"]}
        out = []
        for at in times:
            with patch.object(cluster, "_cmd", run), patch.object(cluster.time, "monotonic", lambda: 1000.0 + at):
                got = [asyncio.run(f(s)) for f, s in ((cluster.cluster_check, {"id": "cluster", "name": "k3s"}),
                                                      (cluster.pods_check, part))]
            out.append([(r["status"], r["detail"]) for r in got])
        return out

    def test_a_pod_that_is_only_starting_is_not_degraded_until_it_stays_so(self):
        pod = {"metadata": {"namespace": "sphere", "name": "gateway-1"},
               "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "False"}]}}
        first, later = self.looks(pod, 0, cluster.SETTLE + 1)
        self.assertEqual(first, [("up", "1 of 2 pods ready, the rest starting"), ("up", "A pod is starting")])
        self.assertEqual([s for s, _ in later], ["degraded", "degraded"])
        self.assertIn("sphere/gateway-1", later[0][1])

    def test_a_failing_pod_is_degraded_at_once(self):
        for reason in ("CrashLoopBackOff", "ImagePullBackOff"):
            cluster._cache.clear()
            pod = {"metadata": {"namespace": "sphere", "name": "gateway-1"},
                   "status": {"phase": "Pending", "containerStatuses": [{"state": {"waiting": {"reason": reason}}}]}}
            self.assertEqual([s for s, _ in self.looks(pod, 0)[0]], ["degraded", "degraded"])

    def test_a_part_with_no_ready_pod_is_down_even_while_it_starts(self):
        pod = {"metadata": {"namespace": "sphere", "name": "gateway-1"}, "status": {"phase": "Pending"}}
        other = {**PODS["items"][0], "metadata": {"namespace": "sphere", "name": "west-1"}}
        self.assertEqual(self.looks(pod, 0, ready=other)[0][1], ("down", "No pod ready"))

    def test_the_status_page_shows_the_starting_details(self):
        from app import statuspage
        for text in ("A pod is starting", "36 of 37 pods ready, the rest starting"):
            self.assertEqual(statuspage._detail(text), text)

    def test_a_component_is_judged_by_its_own_pods(self):
        pods = {"items": [
            {"metadata": {"namespace": "sphere-data", "name": "valkey-1"},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
            {"metadata": {"namespace": "sphere-system", "name": "cloudflared-a-1"},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
            {"metadata": {"namespace": "sphere-system", "name": "cloudflared-b-1"},
             "status": {"phase": "Pending", "containerStatuses": [{"state": {"waiting": {"reason": "ImagePullBackOff"}}}]}},
        ]}
        run, _ = fake_cmd({"SphereCluster": "Running"}, pods=pods)
        with patch.object(cluster, "_cmd", run):
            valkey = asyncio.run(cluster.pods_check({"id": "valkey", "name": "Valkey", "pods": ["sphere-data/valkey-"]}))
            tunnel = asyncio.run(cluster.pods_check({"id": "tunnel", "name": "Tunnel", "pods": ["sphere-system/cloudflared-"]}))
            gone = asyncio.run(cluster.pods_check({"id": "registry", "name": "Registry", "pods": ["sphere-system/registry-"]}))
        self.assertEqual((valkey["status"], valkey["detail"]), ("up", "All pods ready"))
        self.assertEqual((tunnel["status"], tunnel["detail"]), ("degraded", "Some pods not ready"))
        self.assertEqual((gone["status"], gone["detail"]), ("down", "No pod ready"))
        self.assertEqual(tunnel["metrics"], {"pods": 2, "ready": 1})

    def test_components_are_down_without_the_holder_task(self):
        run, calls = fake_cmd({"SphereCluster": "Ready"})
        with patch.object(cluster, "_cmd", run):
            r = asyncio.run(cluster.pods_check({"id": "valkey", "name": "Valkey", "pods": ["sphere-data/valkey-"]}))
        self.assertEqual((r["status"], r["detail"]), ("down", "Not running"))
        self.assertFalse([c for c in calls if c[0] == "wsl.exe"])

    # 2026-12-23: Rust builds had the PC at 100 % CPU, schtasks took over 10 s, and the status page showed the
    # cluster, PostgreSQL, Valkey, tunnel, registry and bot check as down while every pod was ready.
    def after_a_good_look(self, later, elapsed):
        """The statuses of all three checks: a good look, then `later` answers `elapsed` seconds on."""
        healthy = {"items": PODS["items"][:1]}
        good, _ = fake_cmd({"SphereCluster": "Running", "SphereHostlink": "Running"}, pods=healthy)
        valkey = {"id": "valkey", "name": "Valkey", "pods": ["sphere/gateway-"]}
        clock = [1000.0]

        def look(run):
            with patch.object(cluster, "_cmd", run), patch.object(cluster.time, "monotonic", lambda: clock[0]):
                return [asyncio.run(f(s))["status"] for f, s in (
                    (cluster.cluster_check, {"id": "cluster", "name": "k3s"}),
                    (cluster.hostlink_check, {"id": "hostlink", "name": "Hostlink"}),
                    (cluster.pods_check, valkey))]
        self.assertEqual(look(good), ["up"] * 3)
        clock[0] += elapsed
        return look(later)

    def slow(self, *programs):
        good, _ = fake_cmd({"SphereCluster": "Running", "SphereHostlink": "Running"}, pods={"items": PODS["items"][:1]})

        async def run(args, timeout):
            if args[0] in programs:
                raise TimeoutError(f"{args[0]} took over {timeout} s")
            return await good(args, timeout)
        return run

    def test_a_slow_pc_keeps_the_last_answer(self):
        for programs in (("schtasks",), ("wsl.exe",), ("schtasks", "wsl.exe")):
            with self.subTest(programs):
                cluster._cache.clear()
                self.assertEqual(self.after_a_good_look(self.slow(*programs), 90), ["up"] * 3)

    def test_the_last_answer_is_not_kept_for_good(self):
        self.assertEqual(self.after_a_good_look(self.slow("schtasks", "wsl.exe"), cluster.KEEP_LAST + 1), ["down"] * 3)

    def test_a_real_failure_after_a_good_look_shows_at_once(self):
        stopped, _ = fake_cmd({"SphereCluster": "Ready", "SphereHostlink": "Ready"})
        self.assertEqual(self.after_a_good_look(stopped, 90), ["down"] * 3)
        cluster._cache.clear()
        refused, _ = fake_cmd({"SphereCluster": "Running", "SphereHostlink": "Running"}, kubectl_code=1)
        self.assertEqual(self.after_a_good_look(refused, 90), ["down", "up", "down"])

    def test_hostlink_follows_its_task(self):
        run, _ = fake_cmd({"SphereHostlink": "Running"})
        self.assertEqual(self.check(run, "hostlink")["status"], "up")
        cluster._cache.clear()
        run, _ = fake_cmd({})
        self.assertEqual(self.check(run, "hostlink")["status"], "down")


# Board card "Review 16": the tunnel connectors' and CNPG's own metrics, read with the pod list.
CF_A = b"# TYPE cloudflared_tunnel_ha_connections gauge\ncloudflared_tunnel_ha_connections 4\ncloudflared_tunnel_request_errors 7\n"
CF_B = b"cloudflared_tunnel_ha_connections 0\ncloudflared_tunnel_request_errors 2\n"
CNPG = "\n".join([
    'cnpg_collector_up{cluster="pg"} 1',
    'cnpg_backends_total{application_name="",datname="anime",state="idle",usename="anime"} 1',
    'cnpg_backends_total{application_name="nova",datname="nova",state="active",usename="nova"} 2',
    'cnpg_pg_settings_setting{name="max_connections"} 300',
    'cnpg_collector_pg_wal{value="count"} 38',
    'cnpg_collector_pg_wal{value="size"} 6.37534208e+08',
    'cnpg_collector_pg_wal{value="slots_max"} NaN',
    'cnpg_pg_database_size_bytes{datname="anime"} 1.5e+07',
    'cnpg_pg_database_size_bytes{datname="nova"} 5e+06',
    'cnpg_pg_stat_archiver_failed_count 0',
    'cnpg_pg_stat_archiver_last_archived_time 1.79788e+09',
    'cnpg_pg_stat_archiver_last_failed_time 0',
]).encode()
READY_PODS = {"items": [
    {"metadata": {"namespace": ns, "name": name},
     "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": []}}
    for ns, name in (("sphere-system", "cloudflared-a-1"), ("sphere-system", "cloudflared-b-1"), ("sphere-data", "pg-1"))]}
TUNNEL = {"id": "tunnel", "name": "Tunnel", "pods": ["sphere-system/cloudflared-"], "scrape": "cloudflared"}
POSTGRES = {"id": "postgres", "name": "PostgreSQL", "pods": ["sphere-data/pg-"], "scrape": "cnpg"}


def fake_scrape(tasks, pods, cnpg=CNPG, cnpg_code=0, local=None):
    """_cmd answers schtasks, the pod list and `get --raw .../pg-1:9187/proxy/metrics`; _get_local the connectors."""
    base, calls = fake_cmd(tasks, pods)
    local = {20251: CF_A, 20252: CF_B} if local is None else local

    async def run(args, timeout):
        if args[0] == "wsl.exe" and "--raw" in args:
            calls.append(args)
            return cnpg_code, cnpg if not cnpg_code else b"", b"" if not cnpg_code else b"service unavailable"
        return await base(args, timeout)

    async def get_local(port, path):
        calls.append(("local", port, path))
        if port not in local:
            raise ConnectionRefusedError(port)
        return local[port]
    return run, get_local, calls


class ScrapeTests(unittest.TestCase):
    def setUp(self):
        cluster._cache.clear()

    def run_check(self, service, **kw):
        run, get_local, calls = fake_scrape({"SphereCluster": "Running"}, READY_PODS, **kw)
        with patch.object(cluster, "_cmd", run), patch.object(cluster, "_get_local", get_local):
            return asyncio.run(cluster.pods_check(service)), calls

    def test_parse_reads_labels_values_and_nan(self):
        rows = cluster.parse_metrics(CNPG.decode())
        self.assertIn(("cnpg_collector_pg_wal", {"value": "count"}, 38.0), rows)
        self.assertTrue(any(n == "cnpg_collector_pg_wal" and v != v for n, _, v in rows))   # NaN kept as NaN
        self.assertIn(("cnpg_pg_settings_setting", {"name": "max_connections"}, 300.0), rows)

    def test_tunnel_counts_each_connectors_edge_connections(self):
        r, calls = self.run_check(TUNNEL, local={20251: CF_A, 20252: CF_A})
        self.assertEqual(r["status"], "up")
        self.assertEqual(r["metrics"]["edge_connections"], 8)
        self.assertEqual(r["metrics"]["request_errors"], 14)
        self.assertEqual({c[1] for c in calls if c[0] == "local"}, {20251, 20252})

    def test_metrics_that_arrive_in_pieces_are_read_whole(self):
        async def go():
            async def serve(reader, writer):
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.0 200 OK\r\n\r\nfirst 1\n")
                await writer.drain()
                await asyncio.sleep(0.05)          # the rest comes later: one read() would miss it
                writer.write(CF_A)
                await writer.drain()
                writer.close()
            server = await asyncio.start_server(serve, "127.0.0.1", 0)
            try:
                return await cluster._get_local(server.sockets[0].getsockname()[1], "/metrics")
            finally:
                server.close()
        self.assertEqual(asyncio.run(go()), b"first 1\n" + CF_A)

    def test_a_connector_without_edge_connections_is_degraded(self):
        r, _ = self.run_check(TUNNEL)                     # b reports 0 connections
        self.assertEqual((r["status"], r["detail"]), ("degraded", "Connector without edge connections"))
        self.assertEqual(r["data"]["connectors"], {"a": 4, "b": 0})

    def test_an_unreachable_connector_metrics_port_is_degraded(self):
        r, _ = self.run_check(TUNNEL, local={20251: CF_A})
        self.assertEqual(r["status"], "degraded")
        self.assertIsNone(r["data"]["connectors"]["b"])

    def test_postgres_reports_connections_wal_and_size(self):
        r, calls = self.run_check(POSTGRES)
        self.assertEqual(r["status"], "up")
        self.assertEqual(r["metrics"]["connections"], 3)
        self.assertEqual(r["metrics"]["max_connections"], 300)
        self.assertEqual(r["metrics"]["wal_files"], 38)
        self.assertEqual(r["metrics"]["db_bytes"], 20_000_000)
        raw = [c for c in calls if c[0] == "wsl.exe" and "--raw" in c]
        self.assertEqual(len(raw), 1)
        self.assertIn("/api/v1/namespaces/sphere-data/pods/pg-1:9187/proxy/metrics", raw[0])

    def test_connections_near_the_limit_are_degraded(self):
        near = CNPG.replace(b'usename="nova"} 2', b'usename="nova"} 260')
        r, _ = self.run_check(POSTGRES, cnpg=near)
        self.assertEqual((r["status"], r["detail"]), ("degraded", "Connections near the limit"))

    def test_failing_wal_archiving_is_degraded(self):
        failing = CNPG.replace(b"last_failed_time 0", b"last_failed_time 1.79789e+09").replace(
            b"failed_count 0", b"failed_count 3")
        r, _ = self.run_check(POSTGRES, cnpg=failing)
        self.assertEqual((r["status"], r["detail"]), ("degraded", "WAL archiving failing"))

    def test_metrics_failing_leaves_the_pod_verdict_alone(self):
        r, _ = self.run_check(POSTGRES, cnpg_code=1)
        self.assertEqual((r["status"], r["detail"]), ("up", "All pods ready"))
        self.assertIn("metrics_error", r["data"])

    def test_cnpg_metrics_are_read_at_most_every_five_minutes(self):
        run, get_local, calls = fake_scrape({"SphereCluster": "Running"}, READY_PODS)
        with patch.object(cluster, "_cmd", run), patch.object(cluster, "_get_local", get_local):
            asyncio.run(cluster.pods_check(POSTGRES))
            asyncio.run(cluster.pods_check(POSTGRES))
        self.assertEqual(len([c for c in calls if c[0] == "wsl.exe" and "--raw" in c]), 1)

    def test_services_without_scrape_never_fetch_metrics(self):
        r, calls = self.run_check({"id": "valkey", "name": "Valkey", "pods": ["sphere-data/pg-"]})
        self.assertFalse([c for c in calls if c[0] == "local" or "--raw" in c])
        self.assertEqual(r["metrics"], {"pods": 1, "ready": 1})

    def test_no_scrape_when_no_pod_is_ready(self):
        down = {"items": []}
        run, get_local, calls = fake_scrape({"SphereCluster": "Running"}, down)
        with patch.object(cluster, "_cmd", run), patch.object(cluster, "_get_local", get_local):
            r = asyncio.run(cluster.pods_check(POSTGRES))
        self.assertEqual(r["status"], "down")
        self.assertFalse([c for c in calls if c[0] == "local" or "--raw" in c])


if __name__ == "__main__":
    unittest.main()
