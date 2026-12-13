#!/usr/bin/env python3
"""Read-only monitor regression tests. Uses only isolated local Python fixtures."""
import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from bridge import Bridge, SCHEMA
from monitor import MonitorError, MonitorServer, ReadOnlyStore, running_state

TEMP_ROOT = tempfile.gettempdir()
SCRIPT = Path(__file__).resolve().with_name("monitor.py")


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="monitor-test-", dir=TEMP_ROOT)
        self.root = Path(self.tmp.name).resolve()
        assert self.root.is_relative_to(Path(TEMP_ROOT).resolve())
        self.home = self.root / "data"
        self.bridge = Bridge(self.home)
        self.a = self.bridge.register("发起者", "codex-loopback", "private-session-a")["agent"]
        self.b = self.bridge.register("合作者", "peer-loopback", "private-session-b")["agent"]
        self.g = self.bridge.create(self.a, "测试协商", workspace=str(self.root))["id"]
        self.bridge.join(self.b, self.g)
        self.store = ReadOnlyStore(self.home)

    def tearDown(self):
        self.bridge.close()
        self.tmp.cleanup()

    def send(self, text, **args):
        return self.bridge.send(self.a, self.g, text, **args)["message"]["id"]

    def snapshot(self, **params):
        return self.store.snapshot({"group": str(self.g), **{k: str(v) for k, v in params.items()}})

    def test_reads_do_not_change_collaboration_or_schema(self):
        mid = self.send("请审阅", to=self.b, kind="question", expect_reply=True)
        task = self.bridge.task_create(self.a, self.g, "隔离任务")["id"]
        self.bridge.task_claim(self.b, task)
        self.bridge.lock(self.b, self.g, [str(self.root / "sample.py")])
        before = "\n".join(self.bridge.db.iterdump())
        for _ in range(3):
            self.snapshot(watch=mid)
            self.store.history({"group": str(self.g)})
        self.assertEqual(before, "\n".join(self.bridge.db.iterdump()))
        with self.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("UPDATE deliveries SET acked_at='changed'")

    def test_tokens_and_session_keys_are_not_exposed(self):
        task = self.bridge.task_create(self.a, self.g, "私有租约")["id"]
        task_token = self.bridge.task_claim(self.b, task)["token"]
        lock_token = self.bridge.lock(self.b, self.g, [str(self.root / "private.py")])["token"]
        data = json.dumps(self.snapshot())
        for secret in [task_token, lock_token, "private-session-a", "private-session-b", '"lease_token"', '"token"', '"session"']:
            self.assertNotIn(secret, data)

    def test_history_paging_covers_all_messages_once(self):
        expected = [self.send(f"batch {i}") for i in range(231)]
        first = self.snapshot(q="batch")
        newest = first["messages"]
        self.assertEqual([m["id"] for m in newest["items"]], expected[-100:])
        self.assertTrue(newest["has_older"])
        older = self.store.history({"group": str(self.g), "q": "batch", "before": str(newest["oldest_id"]), "limit": "200"})
        self.assertEqual([m["id"] for m in older["items"]], expected[:-100])
        seen, cursor = [], 0
        while True:
            page = self.snapshot(q="batch", after=cursor, limit=17)["messages"]
            seen.extend(m["id"] for m in page["items"])
            cursor = page["cursor"]
            if not page["has_more_new"]:
                break
        self.assertEqual(seen, expected)
        self.assertEqual(cursor, expected[-1])

    def test_filters_and_new_matches_advance_correctly(self):
        yes = self.send("架构 SEARCH 中文", kind="proposal")
        self.send("SEARCH 已决定", kind="decision")
        self.send("其他消息")
        result = self.snapshot(q="search", kind="proposal")["messages"]
        self.assertEqual([m["id"] for m in result["items"]], [yes])
        new = self.send("新的 Search 提案", kind="proposal")
        result = self.snapshot(q="search", kind="proposal", after=result["cursor"])["messages"]
        self.assertEqual([m["id"] for m in result["items"]], [new])
        self.assertEqual(len(self.snapshot(q="中文")["messages"]["items"]), 1)
        self.assertEqual(self.snapshot(q="' OR 1=1 --")["messages"]["items"], [])

    def test_group_isolation_and_latest_active_selection(self):
        first = self.send("first group")
        other = self.bridge.create(self.a, "另一个组")["id"]
        second = self.bridge.send(self.a, other, "second group")["message"]["id"]
        snapshot = self.store.snapshot({})
        self.assertEqual(snapshot["selected"]["group"]["id"], other)
        result = self.snapshot(watch=f"{first},{second}")
        self.assertTrue(all(m["group_id"] == self.g for m in result["messages"]["items"]))
        self.assertEqual(result["receipt_updates"][str(second)], [])
        self.bridge.archive(self.a, other)
        self.assertEqual(self.store.snapshot({})["selected"]["group"]["id"], self.g)

    def test_ack_and_response_updates_without_new_messages(self):
        mid = self.send("方案确认？", to=self.b, kind="question", expect_reply=True)
        self.assertIsNone(self.snapshot(watch=mid)["receipt_updates"][str(mid)][0]["acked_at"])
        self.bridge.ack(self.b, [mid])
        response = self.bridge.send(self.b, self.g, "同意方案", to=self.a, reply_to=mid)["message"]["id"]
        current = self.snapshot(after=response, watch=mid)
        self.assertEqual(current["messages"]["items"], [])
        self.assertTrue(current["receipt_updates"][str(mid)][0]["acked_at"])
        self.assertEqual(current["request_updates"][0]["state"], "responded")
        self.bridge.request_close(self.a, mid, "已确认")
        self.assertEqual(self.snapshot()["request_updates"][0]["state"], "resolved")
        self.assertEqual(self.snapshot()["selected"]["requests"], [])

    def test_project_brief_and_final_report(self):
        project = self.bridge.create(self.a, "项目", mode="project", roles=["peer"])["id"]
        self.bridge.join(self.b, project, role="peer")
        self.bridge.brief_set(self.a, project, source="existing_context", goal="观察协商")
        report = {"summary": "发起者最终交付", "verification": "验证通过"}
        self.bridge.db.execute("UPDATE projects SET phase='completed',final_report=? WHERE group_id=?", (json.dumps(report), project))
        data = self.store.snapshot({"group": str(project)})["selected"]
        self.assertEqual(data["project"]["brief"]["goal"]["value"], "观察协商")
        self.assertEqual(data["project"]["final_report"], report)
        self.assertEqual(len(data["roster"]), 2)

    def test_legacy_private_consultation_is_pending_in_all_monitor_views(self):
        peer = self.bridge.register("合作者", "peer-loopback", "other-chat")["agent"]
        self.bridge.join(peer, self.g)
        mid = self.send("需要复核", to=self.b, expect_reply=True)
        private = self.bridge.send(self.b, self.g, "请协助复核", to=peer, reply_to=mid)["message"]["id"]

        def check_old_record(expected_state, expected_answer):
            self.bridge.db.execute("UPDATE requests SET state='responded',response_id=? WHERE message_id=?", (private, mid))
            snapshot = self.snapshot(watch=mid)
            original = next(m for m in snapshot["messages"]["items"] if m["id"] == mid)
            for request in (original["request"], snapshot["selected"]["requests"][0], snapshot["request_updates"][0]):
                self.assertEqual((request["state"], request["response_id"]), (expected_state, expected_answer))
            self.assertEqual(self.bridge.one("SELECT response_id FROM requests WHERE message_id=?", (mid,))["response_id"], private)

        check_old_record("pending", None)
        answer = self.bridge.send(self.b, self.g, "已复核", to=self.a, reply_to=mid)["message"]["id"]
        check_old_record("responded", answer)

    def test_schema_one_remains_schema_one_and_missing_store_is_not_created(self):
        legacy = self.root / "legacy"
        legacy.mkdir()
        with closing(sqlite3.connect(legacy / "bridge.sqlite3")) as db:
            db.executescript(SCHEMA)
        data = ReadOnlyStore(legacy).snapshot({})
        self.assertEqual(data["schema_version"], 1)
        self.assertIsNone(data["selected"])
        with closing(sqlite3.connect(legacy / "bridge.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='projects'").fetchone())
        with self.assertRaises(MonitorError):
            ReadOnlyStore(self.root / "missing")
        self.assertFalse((self.root / "missing").exists())

    def test_invalid_queries_are_rejected(self):
        for params in [{"limit": "201"}, {"after": "-1"}, {"group": "1 OR 1=1"}, {"after": "0", "before": "2"}, {"q": "x" * 201}, {"kind": "wrong"}, {"watch": ",".join(["1"] * 501)}]:
            with self.assertRaises(MonitorError):
                self.snapshot(**params)

    def test_concurrent_writer_and_readers(self):
        entered, release = threading.Event(), threading.Event()
        def held_reader():
            with self.store.connect() as db:
                db.execute("SELECT count(*) FROM messages").fetchone()
                entered.set()
                self.assertTrue(release.wait(5))
        def write():
            bridge = Bridge(self.home)
            try:
                return [bridge.send(self.a, self.g, f"concurrent {i}")["message"]["id"] for i in range(100)]
            finally:
                bridge.close()
        with ThreadPoolExecutor(max_workers=3) as pool:
            reader = pool.submit(held_reader)
            self.assertTrue(entered.wait(5))
            try:
                writer = pool.submit(write)
                for _ in range(10):
                    self.snapshot()
                ids = writer.result(timeout=5)  # WAL writer succeeds while read snapshot remains open.
            finally:
                release.set()
            reader.result(timeout=5)
        self.assertEqual([m["id"] for m in self.snapshot(q="concurrent")["messages"]["items"]], ids)

    def test_http_readonly_origin_and_asset_boundaries(self):
        server = MonitorServer(("127.0.0.1", 0), self.store)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        before = "\n".join(self.bridge.db.iterdump())
        def request(path, method="GET", headers=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                client.request(method, path, headers=headers or {})
                response = client.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                client.close()
        try:
            status, headers, _ = request("/")
            self.assertEqual(status, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            self.assertEqual(request("/api/snapshot")[0], 200)
            self.assertEqual(request("/api/messages?group=1&limit=999")[0], 400)
            self.assertEqual(request("/api/health", headers={"Host": "evil.example"})[0], 403)
            self.assertEqual(request("/api/snapshot", headers={"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(request("/api/snapshot", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
            for path in ["/../local.json", "/%2e%2e/bridge.sqlite3", "/monitor-state.json"]:
                self.assertEqual(request(path)[0], 404)
            for path in ["/api/send", "/api/ack", "/api/shutdown"]:
                self.assertEqual(request(path, "POST")[0], 405)
            self.assertEqual(before, "\n".join(self.bridge.db.iterdump()))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_launcher_start_is_idempotent_and_stop_is_scoped(self):
        def cli(action):
            result = subprocess.run([sys.executable, str(SCRIPT), "--home", str(self.home), "--port", "0", action], capture_output=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            value = json.loads(result.stdout)
            self.assertNotIn("token", value)
            return value
        try:
            first = cli("start")
            second = cli("start")
            self.assertTrue(second["already_running"])
            self.assertEqual(first["pid"], second["pid"])
            self.assertTrue(cli("status")["running"])
        finally:
            cli("stop")
            deadline = time.monotonic() + 5
            while running_state(self.home) and time.monotonic() < deadline:
                time.sleep(0.1)
        self.assertFalse(cli("status")["running"])
        self.assertTrue(cli("stop")["already_stopped"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-root", required=True)
    args, remaining = parser.parse_known_args()
    TEMP_ROOT = str(Path(args.temp_root).resolve())
    Path(TEMP_ROOT).mkdir(parents=True, exist_ok=True)
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)
