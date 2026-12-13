#!/usr/bin/env python3
"""Subprocess loopback tests; no model API or external harness is invoked."""
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SCRIPT = Path(__file__).resolve().with_name("bridge.py")
TEMP_ROOT = tempfile.gettempdir()


def run_process(home, action, *, script=SCRIPT, success=True, **args):
    request = json.dumps({"action": action, "arguments": args}, ensure_ascii=False)
    # Different CLI processes read distinct request files; no interpolated shell commands.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json", dir=TEMP_ROOT, delete=False) as f:
        f.write(request)
        filename = f.name
    try:
        command = [sys.executable, str(script), "--home", str(home), "call", "--file", filename]
        p = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=20)
    finally:
        Path(filename).unlink(missing_ok=True)
    output = json.loads(p.stdout if p.returncode == 0 else p.stderr)
    if success and p.returncode:
        raise AssertionError(output)
    if not success and p.returncode == 0:
        raise AssertionError("Unexpected success: " + str(output))
    return output


class MCP:
    def __init__(self, home, *serve_args):
        self.p = subprocess.Popen([sys.executable, str(SCRIPT), "--home", str(home), "serve", *serve_args],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8", bufsize=1)
        self.queue = queue.Queue()
        self.thread = threading.Thread(target=lambda: [self.queue.put(json.loads(line)) for line in self.p.stdout], daemon=True)
        self.thread.start()
        self.n = 0

    def send(self, method, params=None, notify=False):
        self.n += 1
        request = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            request["id"] = self.n
        self.p.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        return self.n

    def read(self, timeout=8):
        return self.queue.get(timeout=timeout)

    def init(self, protocol="2025-06-18"):
        self.send("initialize", {"protocolVersion": protocol, "capabilities": {}, "clientInfo": {"name": "loopback", "version": "1"}})
        result = self.read()["result"]
        self.send("notifications/initialized", notify=True)
        return result

    def tool(self, tool_name, **args):
        self.send("tools/call", {"name": "agent_bridge_" + tool_name, "arguments": args})
        result = self.read()["result"]
        value = json.loads(result["content"][0]["text"])
        return value

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait(timeout=3)
            raise
        self.thread.join(timeout=2)
        errors = self.p.stderr.read()
        self.p.stdout.close()
        self.p.stderr.close()
        if self.p.returncode or errors:
            raise AssertionError(f"MCP stderr={errors}, exit={self.p.returncode}")


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bridge-test-", dir=TEMP_ROOT)
        self.root = Path(self.tmp.name).resolve()
        assert self.root.is_relative_to(Path(TEMP_ROOT).resolve())
        self.home = self.root / "data"
        self.a = self.run("register", name="协调员", harness="codex-loopback")["agent"]
        self.b = self.run("register", name="实现者", harness="dsh-loopback")["agent"]
        self.c = self.run("register", name="复核者", harness="other-loopback")["agent"]
        self.g = self.run("create", agent=self.a, title="回环协作", workspace=str(self.root))["id"]
        self.run("join", agent=self.b, group=self.g)
        self.run("join", agent=self.c, group=self.g)
        self.drain(self.a)
        self.drain(self.b)

    def tearDown(self):
        self.tmp.cleanup()

    def run(self, action=None, success=True, **args):
        if action is None or not isinstance(action, str):
            return super().run(action)
        return run_process(self.home, action, success=success, **args)

    def drain(self, agent):
        messages = self.run("recv", agent=agent)["messages"]
        if messages:
            self.run("ack", agent=agent, ids=[m["id"] for m in messages])

    def test_chat_routing_ack_and_restart(self):
        body = "中文消息\n`code` $() & quotes ' \" 🚀"
        mid = self.run("send", agent=self.a, group=f"G{self.g:06d}", text=body, to=self.b)["message"]["id"]
        first = self.run("recv", agent=self.b)["messages"]
        self.assertEqual([m["id"] for m in first], [mid])
        self.assertEqual(first[0]["text"], body)
        self.assertEqual(self.run("recv", agent=self.b)["messages"], first)  # separate process, redelivery
        self.assertEqual(self.run("recv", agent=self.c)["messages"], [])
        self.assertEqual(self.run("receipt", agent=self.a, message=mid)["acked"], 0)
        reply = self.run("send", agent=self.b, group=self.g, text="同意，开始做。", to=self.a, reply_to=mid)["message"]
        self.assertEqual(reply["reply_to"], mid)
        self.run("ack", agent=self.b, ids=[mid])
        self.run("ack", agent=self.b, ids=[mid])  # safe duplicate ack
        self.assertEqual(self.run("recv", agent=self.b)["messages"], [])
        self.assertEqual(self.run("receipt", agent=self.a, message=mid)["acked"], 1)
        self.assertNotIn(mid, [m["id"] for m in self.run("history", agent=self.c, group=self.g)["messages"]])

    def test_compact_messages_redeliver_pagination_and_atomic_reply(self):
        peer = {"agent": self.b, "group": self.g}
        actor = {"agent": self.a, "group": self.g}
        cursor = self.run("sync", compact=True, **peer)["cursor"]
        text = "回环正文🌱\n" * 600
        q = self.run("send", compact=True, to=self.b, text=text, expect_reply=True, key="q", **actor)
        mid = q["message"]["id"]
        self.assertNotIn("text", q["message"])
        self.assertEqual(q["receipt"], {"delivered": 1, "acked": 0})
        later = self.run("send", text="second", to=self.b, **actor)["message"]["id"]
        inbox = self.run("sync", cursor=cursor, limit=1, **peer)
        self.assertEqual(inbox["messages"][0]["text"], text)
        self.assertEqual(inbox["changes"]["requests"][0]["message_id"], mid)
        self.assertNotIn("text", inbox["changes"]["requests"][0])
        self.assertTrue(inbox["more_messages"])
        again = self.run("sync", cursor=inbox["cursor"], limit=1, **peer)
        self.assertEqual(again["messages"], inbox["messages"])
        self.assertNotIn("changes", again)

        other = self.run("create", agent=self.a, title="another")["id"]
        self.run("join", agent=self.b, group=other)
        foreign = self.run("send", agent=self.a, group=other, to=self.b, text="other group")["message"]["id"]
        reply = dict(to=self.a, reply_to=mid, text="已处理", compact=True, key="r", **peer)
        self.assertEqual(self.run("send", success=False, ack_ids=[mid, foreign], **reply)["error"]["code"], "not_delivered")
        self.assertEqual(self.run("send", success=False, ack_ids=[mid], **{**reply, "reply_to": foreign})["error"]["code"], "invalid_reply")
        self.assertEqual(self.run("sync", success=False, ack_ids=[mid, foreign], **peer)["error"]["code"], "not_delivered")
        self.assertEqual(self.run("receipt", agent=self.a, message=mid)["acked"], 0)
        self.assertEqual(self.run("recv", agent=self.a, group=self.g)["messages"], [])
        done = self.run("send", ack_ids=[mid], **reply)
        repeated = self.run("send", ack_ids=[mid], **reply)
        self.assertEqual(repeated["message"], {"id": done["message"]["id"], "duplicate": True})
        self.assertEqual(self.run("receipt", agent=self.a, message=mid)["acked"], 1)
        self.assertEqual(self.run("receipt", agent=self.a, message=foreign)["acked"], 0)
        page2 = self.run("sync", cursor=again["cursor"], **peer)
        self.assertEqual([m["id"] for m in page2["messages"]], [later])
        self.assertEqual(page2["attention"]["inboxes"][0]["group_id"], other)
        empty = self.run("sync", ack_ids=[later, later], cursor=page2["cursor"], **peer)
        self.assertEqual((empty["messages"], empty["acked"]), ([], [later]))
        self.assertEqual(self.run("request_close", agent=self.a, message=mid, note="已核验")["request"]["state"], "resolved")
        self.assertEqual(self.run("history", after=mid - 1, limit=1, **peer)["messages"][0]["text"], text)

    def test_compact_project_cursor_scope_and_recovery(self):
        gid = self.project_started()
        peer = dict(agent=self.b, group=gid)
        actor = dict(agent=self.a, group=gid)
        full = self.run("sync", compact=True, **peer)
        sections = set(full["changes"])
        self.assertFalse(full["can_end_turn"])
        self.assertNotIn("changes", self.run("sync", cursor=full["cursor"], **peer))
        for wrong in ("obsolete", self.run("sync", compact=True, **actor)["cursor"],
                      self.run("sync", agent=self.b, group=self.g, compact=True)["cursor"]):
            self.assertEqual(set(self.run("sync", cursor=wrong, **peer)["changes"]), sections)
        self.run("brief_set", constraints="Keep compatibility", **actor)
        changed = self.run("sync", cursor=full["cursor"], **peer)
        self.assertEqual(set(changed["changes"]), {"brief"})
        self.assertEqual(changed["changes"]["brief"]["fields"]["constraints"]["value"], "Keep compatibility")
        self.run("sync", cursor=changed["cursor"], ack_ids=[m["id"] for m in changed["messages"]], **peer)
        tid = self.run("task_create", title="Implement", detail="full scope", **actor)["id"]
        board = self.run("sync", cursor=changed["cursor"], **peer)
        self.assertEqual(board["changes"]["tasks"][0]["detail"], "full scope")
        self.assertNotIn("brief", board["changes"])
        self.run("task_claim", success=False, agent=self.b, task=tid)
        self.run("sync", cursor=board["cursor"], ack_ids=[m["id"] for m in board["messages"]], **peer)
        task = self.run("task_claim", agent=self.b, task=tid, ttl=60)
        lock = self.run("lock", paths=[str(self.root / "code.py")], ttl=60, **peer)
        self.run("checkpoint", state="working", summary="Implementing", next_action="run test", **peer)
        recovered = self.run("sync", compact=True, **peer)["changes"]
        self.assertEqual(recovered["checkpoint"]["next_action"], "run test")
        self.assertEqual(recovered["leases"]["tasks"][0]["token"], task["token"])
        self.assertTrue(recovered["leases"]["tasks"][0]["renew_soon"])
        self.assertEqual(recovered["leases"]["files"][0]["token"], lock["token"])
        observer = self.run("sync", compact=True, **actor)["changes"]["leases"]
        self.assertTrue(all("token" not in r for rows in observer.values() for r in rows))
        self.run("task_finish", agent=self.b, task=tid, token=task["token"], result="checked")
        self.run("unlock", agent=self.b, token=lock["token"])
        self.drain(self.a)
        self.assertFalse(self.run("checkpoint", state="ready_to_finish", summary="checked", next_action="wait for delivery", **peer)["can_end_turn"])
        self.assertEqual(self.run("finish", success=False, summary="done", verification="checked", **peer)["error"]["code"], "not_initiator")
        self.assertTrue(self.run("finish", summary="done", verification="checked", **actor)["deliver_to_user_now"])
        finalized = self.run("sync", cursor=board["cursor"], **peer)
        self.assertEqual(finalized["changes"]["team"]["final_report"]["prepared_by"], self.a)
        self.assertTrue(finalized["project_complete"])
        self.assertFalse(finalized["can_end_turn"])
        final = self.run("sync", cursor=finalized["cursor"], ack_ids=[m["id"] for m in finalized["messages"]], **peer)
        self.assertTrue(final["can_end_turn"])

    def test_compact_wait_wakes_for_checkpoint_and_suppresses_heartbeats(self):
        gid = self.project_started()
        peer = dict(agent=self.b, group=gid)
        actor = dict(agent=self.a, group=gid)
        cursor = self.run("sync", compact=True, **actor)["cursor"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(self.run, "sync", cursor=cursor, wait=10, **actor)
            self.run("sync", compact=True, **peer)
            time.sleep(0.5)
            self.assertFalse(waiting.done())
            self.run("checkpoint", state="ready_to_finish", summary="Reviewed", next_action="await delivery", **peer)
            value = waiting.result(timeout=5)
        self.assertEqual(value["messages"], [])
        self.assertEqual(set(value["changes"]), {"team"})
        self.assertNotIn("timed_out", value)
        idle = self.run("sync", cursor=value["cursor"], wait=1, **actor)
        self.assertTrue(idle["timed_out"])
        self.assertNotIn("changes", idle)
        self.assertFalse(idle["can_end_turn"])
        self.assertEqual(self.run("sync", success=False, wait=31, **actor)["error"]["code"], "invalid_argument")

    def test_compact_wait_deadlines_without_peer_writes(self):
        peer = dict(agent=self.b, group=self.g)
        mid = self.run("send", agent=self.a, group=self.g, to=self.b, text="Reply?", expect_reply=True, reply_seconds=2)["message"]["id"]
        first = self.run("sync", compact=True, **peer)
        self.assertFalse(first["changes"]["requests"][0]["overdue"])
        overdue = self.run("sync", cursor=first["cursor"], ack_ids=[mid], wait=5, **peer)
        self.assertTrue(overdue["changes"]["requests"][0]["overdue"])
        self.assertFalse(overdue["can_end_turn"])
        lock = self.run("lock", paths=[str(self.root / "lease")], ttl=2, **peer)
        with_lock = self.run("sync", cursor=overdue["cursor"], **peer)
        self.assertEqual(with_lock["changes"]["leases"]["files"][0]["token"], lock["token"])
        expired = self.run("sync", cursor=with_lock["cursor"], wait=5, **peer)
        self.assertEqual(expired["changes"]["leases"]["files"], [])
        self.assertNotIn("timed_out", expired)

    def test_lean_mcp_catalog_validates_and_mixes_with_cli(self):
        server = MCP(self.home, "--profile", "lean")
        peer = dict(agent=self.b, group=self.g)
        try:
            server.init()
            server.send("tools/list")
            names = [r["name"] for r in server.read()["result"]["tools"]]
            self.assertEqual(set(names), {"agent_bridge_" + name for name in ("register", "send", "sync", "call", "schema")})
            self.assertIn("verification", server.tool("schema", action="finish")["inputSchema"]["required"])
            self.assertEqual(server.tool("call", action="finish", arguments={})["error"]["code"], "invalid_argument")
            value = server.tool("sync", **peer)
            self.assertIn("board", server.tool("sync", compact=False, **peer))
            self.assertNotIn("changes", self.run("sync", cursor=value["cursor"], **peer))
            mid = server.tool("send", agent=self.a, group=self.g, to=self.b, text="interop")["message"]["id"]
            incoming = self.run("sync", cursor=value["cursor"], **peer)
            self.assertEqual(incoming["messages"][0]["id"], mid)
            rid = server.send("tools/call", {"name": "agent_bridge_sync", "arguments": {
                **peer, "cursor": incoming["cursor"], "ack_ids": [mid], "wait": 60}})
            for _ in range(20):
                if self.run("receipt", agent=self.a, message=mid)["acked"]:
                    break
                time.sleep(0.05)
            else:
                self.fail("explicit ack did not commit before the wait")
            server.send("notifications/cancelled", {"requestId": rid}, notify=True)
            self.assertEqual(json.loads(server.read()["result"]["content"][0]["text"])["error"]["code"], "cancelled")
            self.assertEqual(server.tool("sync", ack_ids=[mid], **peer)["messages"], [])
            self.assertEqual(server.tool("call", action="history", arguments=peer)["messages"][-1]["text"], "interop")
        finally:
            server.close()

    def test_broadcast_late_join_pagination_and_atomic_ack(self):
        sent = [self.run("send", agent=self.a, group=self.g, text=f"msg {i}")["message"]["id"] for i in range(3)]
        self.assertEqual([x["id"] for x in self.run("recv", agent=self.b, limit=2)["messages"]], sent[:2])
        self.run("ack", success=False, agent=self.b, ids=[sent[0], 999999])
        self.assertEqual(self.run("receipt", agent=self.a, message=sent[0])["acked"], 0)
        self.run("ack", agent=self.b, ids=sent[:2])
        self.assertEqual([x["id"] for x in self.run("recv", agent=self.b)["messages"]], sent[2:])
        self.assertEqual(len(self.run("recv", agent=self.c)["messages"]), 3)
        new = self.run("register", name="late", harness="loop")["agent"]
        self.run("join", agent=new, group=self.g)
        self.assertEqual(self.run("recv", agent=new)["messages"], [])
        history = self.run("history", agent=new, group=self.g, after=sent[0], limit=1)
        self.assertEqual(history["next_after"], sent[1])

    def test_send_idempotency_and_group_isolation(self):
        args = dict(agent=self.a, group=self.g, text="only once", key="same")
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(lambda _: self.run("send", **args), range(8)))
        self.assertEqual(len({r["message"]["id"] for r in result}), 1)
        self.assertEqual(sum(not r["message"]["duplicate"] for r in result), 1)
        bad = self.run("send", success=False, **{**args, "text": "different"})
        self.assertEqual(bad["error"]["code"], "idempotency_conflict")
        other = self.run("create", agent=self.a, title="separate")["id"]
        self.run("join", agent=self.b, group=other)
        self.run("send", agent=self.a, group=other, text="other group")
        self.assertEqual([m["text"] for m in self.run("recv", agent=self.b, group=other)["messages"]], ["other group"])

    def test_wait_wakes_on_message_and_timeout(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            start = time.monotonic()
            future = pool.submit(self.run, "recv", agent=self.b, group=self.g, wait=5)
            time.sleep(0.3)
            mid = self.run("send", agent=self.a, group=self.g, text="wake", to=self.b)["message"]["id"]
            self.assertEqual(future.result()["messages"][0]["id"], mid)
            self.assertLess(time.monotonic() - start, 4)
        start = time.monotonic()
        self.assertTrue(self.run("recv", agent=self.c, wait=1)["timed_out"])
        self.assertGreaterEqual(time.monotonic() - start, 0.9)

    def test_concurrent_first_start_and_number_allocation(self):
        fresh = self.root / "fresh"
        with ThreadPoolExecutor(max_workers=8) as pool:
            agents = list(pool.map(lambda i: run_process(fresh, "register", name=str(i), harness="loop")["agent"], range(12)))
            groups = list(pool.map(lambda a: run_process(fresh, "create", agent=a, title="parallel")["id"], agents))
        self.assertEqual(len(set(agents)), 12)
        self.assertEqual(sorted(groups), list(range(1, 13)))
        self.assertEqual(run_process(fresh, "doctor")["integrity"], "ok")

    def test_atomic_task_claim_expiry_and_stale_owner(self):
        tid = self.run("task_create", agent=self.a, group=self.g, title="implement")["id"]
        def claim(a):
            try:
                return self.run("task_claim", agent=a, task=tid)
            except AssertionError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, [self.a, self.b]))
        winners = [r for r in results if r]
        self.assertEqual(len(winners), 1)
        win = winners[0]
        self.run("task_renew", agent=win["owner"], task=tid, token=win["token"], ttl=30)
        self.run("task_finish", success=False, agent=self.c, task=tid, token=win["token"], result="cannot")
        # Deterministically expire, avoiding timing-sensitive minute-long sleeps.
        with sqlite3.connect(self.home / "bridge.sqlite3") as db:
            db.execute("UPDATE tasks SET expires_at=? WHERE id=?", (time.time() - 1, tid))
        db.close()
        new = self.run("task_claim", agent=self.c, task=tid)
        self.run("task_finish", success=False, agent=win["owner"], task=tid, token=win["token"], result="stale")
        self.assertEqual(self.run("task_finish", agent=self.c, task=tid, token=new["token"], result="verified")["state"], "done")
        self.run("task_claim", success=False, agent=self.a, task=tid)

    def test_resource_locks_global_parent_overlap_and_atomic_batch(self):
        repo = self.root / "repo"
        repo.mkdir()
        first = self.run("lock", agent=self.a, group=self.g, paths=[str(repo / "src")])
        other = self.run("create", agent=self.b, title="other work")["id"]
        bad = self.run("lock", success=False, agent=self.b, group=other, paths=[str(repo / "free.py"), str(repo / "src" / "x.py")])
        self.assertEqual(bad["error"]["code"], "resource_busy")
        free = self.run("lock", agent=self.c, group=self.g, paths=[str(repo / "free.py")])
        self.run("lock", success=False, agent=self.b, group=other, paths=[str(repo)])
        self.run("unlock", success=False, agent=self.b, token=first["token"])
        self.run("lock_renew", agent=self.a, token=first["token"], ttl=60)
        self.run("unlock", agent=self.a, token=first["token"])
        second = self.run("lock", agent=self.b, group=other, paths=[str(repo / "src" / "x.py")])
        self.run("unlock", success=False, agent=self.a, token=first["token"])
        self.run("unlock", agent=self.b, token=second["token"])
        self.run("unlock", agent=self.c, token=free["token"])
        self.run("lock", success=False, agent=self.a, group=self.g, paths=["relative.py"])

    def test_task_release_and_archive_reopen(self):
        tid = self.run("task_create", agent=self.a, group=self.g, title="test")["id"]
        lease = self.run("task_claim", agent=self.b, task=tid)
        self.assertEqual(self.run("task_release", agent=self.b, task=tid, token=lease["token"], state="blocked", note="needs decision")["state"], "blocked")
        self.run("archive", success=False, agent=self.b, group=self.g)
        self.run("archive", agent=self.a, group=self.g)
        self.run("send", success=False, agent=self.b, group=self.g, text="blocked")
        self.assertTrue(self.run("history", agent=self.b, group=self.g)["messages"])
        self.run("archive", agent=self.a, group=self.g, state="active")
        self.run("task_claim", agent=self.c, task=tid)

    def test_schema_validation_no_unexpected_mutation(self):
        for args in [dict(agent=self.a, group=self.g, text="x", invented=True),
                     dict(agent=self.a, group=True, text="x"), dict(agent=self.a, group=self.g, text=[]),
                     dict(agent=self.a, group="-1", text="x"), dict(agent=self.a, group=self.g, text="")]:
            self.run("send", success=False, **args)
        self.run("recv", success=False, agent=self.a, wait=31)
        self.assertEqual(self.run("recv", agent=self.b)["messages"], [])

    def test_mcp_cli_interop_protocol_and_cancellation(self):
        mcp = MCP(self.home)
        try:
            self.assertEqual(mcp.init()["protocolVersion"], "2025-06-18")
            mcp.send("tools/list")
            tool_names = {t["name"] for t in mcp.read()["result"]["tools"]}
            self.assertTrue({"agent_bridge_sync", "agent_bridge_checkpoint", "agent_bridge_finish"}.issubset(tool_names))
            m = mcp.tool("send", agent=self.a, group=self.g, to=self.b, text="MCP → CLI")["message"]
            self.assertEqual(self.run("recv", agent=self.b)["messages"][0]["id"], m["id"])
            self.run("send", agent=self.b, group=self.g, to=self.a, text="CLI → MCP")
            self.assertEqual(mcp.tool("recv", agent=self.a)["messages"][0]["text"], "CLI → MCP")
            request = mcp.send("tools/call", {"name": "agent_bridge_recv", "arguments": {"agent": self.c, "wait": 30}})
            ping = mcp.send("ping")
            self.assertEqual(mcp.read()["id"], ping)
            mcp.send("notifications/cancelled", {"requestId": request}, notify=True)
            cancelled = mcp.read()
            self.assertEqual(cancelled["id"], request)
            self.assertTrue(cancelled["result"]["isError"])
            self.assertEqual(mcp.tool("send", agent=self.a)["error"]["code"], "invalid_argument")
        finally:
            mcp.close()

    def test_two_mcp_clients_and_older_protocol(self):
        one, two = MCP(self.home), MCP(self.home)
        try:
            one.init()
            self.assertEqual(two.init("2024-11-05")["protocolVersion"], "2024-11-05")
            sent = one.tool("send", agent=self.a, group=self.g, to=self.b, text="two independent clients")["message"]["id"]
            self.assertEqual(two.tool("recv", agent=self.b)["messages"][0]["id"], sent)
            two.tool("ack", agent=self.b, ids=[sent])
            self.assertEqual(one.tool("receipt", agent=self.a, message=sent)["acked"], 1)
        finally:
            one.close()
            two.close()

    def test_installer_copies_share_data_and_preserves_local_edits(self):
        from install import install
        source = SCRIPT.parent.parent
        copies = [self.root / x / "agent-bridge" for x in ("skill-a", "skill-b")]
        result = install(source, copies, self.home)
        self.assertEqual(len(result["installed"]), 2)
        env = dict(os.environ)
        env.pop("AGENT_BRIDGE_HOME", None)
        for copy in copies:
            p = subprocess.run([sys.executable, str(copy / "scripts" / "bridge.py"), "doctor"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=10)
            self.assertEqual(json.loads(p.stdout)["home"], str(self.home))
        send = [sys.executable, str(copies[0] / "scripts" / "bridge.py"), "send", "--agent", self.a,
                "--group", str(self.g), "--to", self.b, "--text", "separate skill copies"]
        subprocess.run(send, capture_output=True, text=True, encoding="utf-8", env=env, check=True, timeout=10)
        received = subprocess.run([sys.executable, str(copies[1] / "scripts" / "bridge.py"), "recv", "--agent", self.b],
                                  capture_output=True, text=True, encoding="utf-8", env=env, check=True, timeout=10)
        self.assertEqual(json.loads(received.stdout)["messages"][0]["text"], "separate skill copies")
        install(source, copies, self.home)  # repeat safe install
        changed = copies[0] / "SKILL.md"
        changed.write_text("local change", encoding="utf-8")
        with self.assertRaises(ValueError):
            install(source, copies, self.home)
        self.assertEqual(changed.read_text(encoding="utf-8"), "local change")

    def test_negotiated_code_handoff_with_review(self):
        path = self.root / "tiny_math.py"
        proposal = self.run("send", agent=self.a, group=self.g, to=self.b, kind="proposal",
                            text=f"Implement add(a, b) in {path}; reviewer checks add(20,22)==42.")["message"]["id"]
        self.assertEqual(self.run("recv", agent=self.b)["messages"][0]["id"], proposal)
        self.run("send", agent=self.b, group=self.g, to=self.a, kind="decision", reply_to=proposal, text="Accepted this scope.")
        self.run("ack", agent=self.b, ids=[proposal])
        tid = self.run("task_create", agent=self.a, group=self.g, title="Implement add", detail=str(path))["id"]
        task = self.run("task_claim", agent=self.b, task=tid)
        lock = self.run("lock", agent=self.b, group=self.g, paths=[str(path)])
        path.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        self.run("send", agent=self.b, group=self.g, to=self.c, kind="result", text=f"Review {path}")
        reviewed = subprocess.run([sys.executable, "-c", "from tiny_math import add; assert add(20,22)==42; print('PASS')"],
                                  cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(reviewed.returncode, 0)
        self.run("send", agent=self.c, group=self.g, to=self.b, kind="result", text="PASS: add(20,22)==42")
        self.run("task_finish", agent=self.b, task=tid, token=task["token"], result=f"{path}: add implemented; reviewer subprocess PASS")
        self.run("unlock", agent=self.b, token=lock["token"])
        board = self.run("status", agent=self.a, group=self.g)
        self.assertEqual(board["tasks"][0]["state"], "done")
        self.assertEqual(board["locks"], [])

    def project_started(self):
        gid = self.run("create", agent=self.a, title="Sustained project", mode="project", roles=["implementer"])["id"]
        self.run("join", agent=self.b, group=gid, role="implementer")
        self.run("ready", agent=self.a, group=gid, summary="Coordinate requirements and final delivery")
        self.run("ready", agent=self.b, group=gid, summary="Implement and stay available for review")
        self.run("brief_set", agent=self.a, group=gid, goal="Implement one tested function", scope=str(self.root),
                 acceptance="Reviewer checks the function and initiator delivers the result")
        self.run("kickoff", agent=self.a, group=gid)
        self.drain(self.a)
        self.drain(self.b)
        self.run("sync", agent=self.a, group=gid)
        self.run("sync", agent=self.b, group=gid)
        return gid

    def test_roster_intake_autonomy_and_initiator_ownership(self):
        gid = self.run("create", agent=self.a, title="Team", mode="project", roles=["builder", "reviewer"])["id"]
        self.run("intake", success=False, agent=self.a, group=gid)
        self.run("task_create", success=False, agent=self.a, group=gid, title="too early")
        self.run("join", agent=self.b, group=gid, role="builder")
        self.run("join", success=False, agent=self.c, group=gid, role="builder")
        self.run("join", agent=self.c, group=gid, role="reviewer")
        for actor in (self.a, self.b, self.c):
            self.run("ready", agent=actor, group=gid, summary="I understand my role")
        self.run("intake", success=False, agent=self.b, group=gid)
        intake = self.run("intake", agent=self.a, group=gid)
        self.assertEqual({q["field"] for q in intake["questions"]}, {"goal", "scope", "acceptance"})
        self.run("kickoff", success=False, agent=self.a, group=gid)
        brief = self.run("brief_set", agent=self.a, group=gid, source="user_reply", goal="Build feature", scope=str(self.root),
                         acceptance="Tests pass", autonomy="Choose implementation and tests within scope", escalation="Ask before changing scope")
        self.assertEqual(brief["brief"]["autonomy"]["source"], "user_reply")
        self.assertEqual(self.run("intake", agent=self.a, group=gid)["questions"], [])
        self.run("kickoff", agent=self.a, group=gid)
        self.run("brief_set", success=False, agent=self.b, group=gid, goal="hijack")
        self.run("finish", success=False, agent=self.b, group=gid, summary="wrong owner", verification="none")
        self.run("checkpoint", success=False, agent=self.b, group=gid, state="waiting_user", summary="ask", next_action="wait")

    def test_attention_tracked_replies_and_ack_not_resolution(self):
        sent = self.run("send", agent=self.a, group=self.g, to=self.b, text="Choose API shape", kind="question", expect_reply=True,
                        key="request-1", reply_seconds=60)["message"]["id"]
        again = self.run("send", agent=self.a, group=self.g, to=self.b, text="Choose API shape", kind="question", expect_reply=True,
                         key="request-1", reply_seconds=60)
        self.assertEqual(again["message"]["id"], sent)
        attention = self.run("groups", agent=self.b)["attention"]
        self.assertIn(sent, attention["requests_waiting_on_you"])
        self.assertGreater(attention["unacked"], 0)
        self.run("ack", agent=self.b, ids=[sent])
        self.assertIn(sent, self.run("sync", agent=self.b, group=self.g)["end_check"]["obligations"]["open_requests"])
        self.run("request_close", success=False, agent=self.a, message=sent, note="ack isn't a reply")
        self.run("send", agent=self.b, group=self.g, to=self.a, text="Use a named object", reply_to=sent, kind="decision")
        self.run("request_close", success=False, agent=self.b, message=sent, note="wrong side")
        self.assertEqual(self.run("request_close", agent=self.a, message=sent, note="Accepted object shape")["request"]["state"], "resolved")
        no_reply = self.run("send", agent=self.a, group=self.g, to=self.b, text="obsolete question", expect_reply=True)["message"]["id"]
        self.assertEqual(self.run("request_close", agent=self.a, message=no_reply, state="cancelled", note="User removed this requirement")["request"]["state"], "cancelled")

    def test_private_consultation_keeps_request_open_until_answer_reaches_requester(self):
        for destination in ({"to": self.a}, {}):
            with self.subTest(destination=destination):
                mid = self.run("send", agent=self.a, group=self.g, to=self.b, text="Review this?", expect_reply=True)["message"]["id"]
                side = self.run("send", agent=self.b, group=self.g, to=self.c, reply_to=mid,
                                ack_ids=[mid], text="Can you check a detail?")["message"]["id"]
                pending = self.run("sync", agent=self.a, group=self.g, compact=True)
                self.assertNotIn(side, [m["id"] for m in pending["messages"]])
                self.assertEqual([(r["state"], r["response_id"]) for r in pending["changes"]["requests"]], [("pending", None)])
                self.assertIn(mid, self.run("groups", agent=self.b)["attention"]["requests_waiting_on_you"])
                self.assertEqual(self.run("request_close", success=False, agent=self.a, message=mid, note="early")["error"]["code"], "no_response")
                first = self.run("send", agent=self.b, group=self.g, reply_to=mid, text="Reviewed", **destination)["message"]["id"]
                self.run("send", agent=self.b, group=self.g, reply_to=mid, text="Follow-up", **destination)
                self.assertIn(first, [m["id"] for m in self.run("recv", agent=self.a, group=self.g)["messages"]])
                closed = self.run("request_close", agent=self.a, message=mid, note="checked")["request"]
                self.assertEqual((closed["state"], closed["response_id"]), ("resolved", first))

    def test_legacy_misdirected_response_recovers_first_delivered_answer(self):
        mid = self.run("send", agent=self.a, group=self.g, to=self.b, text="Choose a format", expect_reply=True)["message"]["id"]
        side = self.run("send", agent=self.b, group=self.g, to=self.c, reply_to=mid, text="Check format?")["message"]["id"]
        # 1.2.0 kept the first reply_to even when only a third participant received it.
        def record_old_pointer():
            db = sqlite3.connect(self.home / "bridge.sqlite3", isolation_level=None)
            try:
                db.execute("UPDATE requests SET state='responded',response_id=? WHERE message_id=?", (side, mid))
            finally:
                db.close()
        record_old_pointer()
        request = self.run("sync", agent=self.b, group=self.g)["requests"][0]
        self.assertEqual((request["state"], request["response_id"]), ("pending", None))
        self.assertEqual(self.run("request_close", success=False, agent=self.a, message=mid, note="check")["error"]["code"], "no_response")
        first = self.run("send", agent=self.b, group=self.g, to=self.a, reply_to=mid, text="Use CSV")["message"]["id"]
        record_old_pointer()
        request = self.run("sync", agent=self.a, group=self.g, compact=True)["changes"]["requests"][0]
        self.assertEqual((request["state"], request["response_id"]), ("responded", first))
        self.run("send", agent=self.b, group=self.g, to=self.a, reply_to=mid, text="CSV confirmed")
        self.assertEqual(self.run("request_close", agent=self.a, message=mid, note="accepted")["request"]["response_id"], first)

    def test_checkpoint_finish_gate_and_final_delivery_by_initiator(self):
        gid = self.project_started()
        tid = self.run("task_create", agent=self.a, group=gid, title="Implement")["id"]
        self.run("task_claim", success=False, agent=self.b, task=tid)
        self.drain(self.b)
        claim = self.run("task_claim", agent=self.b, task=tid)
        lease = self.run("lock", agent=self.b, group=gid, paths=[str(self.root / "feature.py")])
        self.run("checkpoint", success=False, agent=self.b, group=gid, state="ready_to_finish", summary="premature", next_action="stop")
        waiting = self.run("checkpoint", agent=self.b, group=gid, state="waiting_peer", summary="Implementation underway", next_action="Run tests and deliver result")
        self.assertFalse(waiting["can_end_turn"])
        self.run("archive", success=False, agent=self.a, group=gid)
        self.run("finish", success=False, agent=self.a, group=gid, summary="premature", verification="not checked")
        self.run("task_finish", agent=self.b, task=tid, token=claim["token"], result="Implemented; test evidence available")
        self.run("unlock", agent=self.b, token=lease["token"])
        self.drain(self.a)
        self.drain(self.b)
        ready = self.run("checkpoint", agent=self.b, group=gid, state="ready_to_finish", summary="My part is complete", next_action="Stay available for integration review")
        self.assertFalse(ready["can_end_turn"])
        self.run("finish", success=False, agent=self.b, group=gid, summary="my part", verification="worker check")
        result = self.run("finish", agent=self.a, group=gid, summary="Final integrated deliverable", verification="Initiator reviewed the diff and checked acceptance")
        self.assertEqual(result["delivery_owner"], self.a)
        self.assertTrue(result["deliver_to_user_now"])
        self.assertEqual(self.run("sync", agent=self.b, group=gid)["board"]["coordination"]["final_report"]["prepared_by"], self.a)
        self.drain(self.b)
        self.assertTrue(self.run("checkpoint", agent=self.b, group=gid, state="ready_to_finish", summary="Initiator finalized", next_action="No work remains")["can_end_turn"])
        self.run("archive", agent=self.a, group=gid)

    def test_stable_identity_checkpoint_and_token_recovery(self):
        gid = self.project_started()
        resumed = self.run("register", name="Restartable", harness="restart-test", session="unique-conversation-key")["agent"]
        self.run("join", agent=resumed, group=gid)
        tid = self.run("task_create", agent=self.a, group=gid, title="Recover work")["id"]
        self.run("sync", agent=resumed, group=gid)
        self.drain(resumed)
        task = self.run("task_claim", agent=resumed, task=tid)
        lease = self.run("lock", agent=resumed, group=gid, paths=[str(self.root / "resume.py")])
        self.run("checkpoint", agent=resumed, group=gid, state="working", summary="Parsing implemented, tests pending", next_action="Run focused parser tests")
        same = self.run("register", name="Restarted", harness="restart-test", session="unique-conversation-key")
        self.assertTrue(same["resumed"])
        self.assertEqual(same["agent"], resumed)
        snapshot = self.run("sync", agent=resumed, group=gid)
        self.assertEqual(snapshot["resume"]["checkpoint"]["next_action"], "Run focused parser tests")
        self.assertEqual(snapshot["resume"]["my_task_leases"][0]["lease_token"], task["token"])
        self.assertEqual(snapshot["resume"]["my_file_leases"][0]["token"], lease["token"])
        self.assertFalse(snapshot["end_check"]["can_end_turn"])

    def test_waiting_user_checkpoint_stale_peer_and_replacement(self):
        gid = self.project_started()
        paused = self.run("checkpoint", agent=self.a, group=gid, state="waiting_user", summary="Asked user about a newly discovered scope conflict", next_action="Record user's answer and reconcile scope with team")
        self.assertTrue(paused["yield_only"])
        self.assertFalse(paused["project_complete"])
        db = sqlite3.connect(self.home / "bridge.sqlite3")
        try:
            db.execute("UPDATE member_runtime SET heartbeat_at=0,last_poll_at=0 WHERE group_id=? AND agent_id=?", (gid, self.b))
            db.commit()
        finally:
            db.close()
        roster = self.run("sync", agent=self.a, group=gid)["board"]["coordination"]["roster"]
        self.assertTrue(next(r for r in roster if r["agent_id"] == self.b)["stale"])
        self.run("join", agent=self.c, group=gid)
        self.run("role_assign", success=False, agent=self.b, group=gid, role="implementer", to=self.c, note="cannot replace myself without initiator")
        self.run("role_assign", success=False, agent=self.a, group=gid, role="initiator", to=self.c, note="cannot take final delivery ownership")
        self.run("role_assign", agent=self.a, group=gid, role="implementer", to=self.c, note="Original worker has stopped; retain its handoff record")
        self.assertFalse(self.run("status", agent=self.a, group=gid)["coordination"]["team_ready"])
        self.run("ready", agent=self.c, group=gid, summary="Read handoff and resumed worker role")

    def test_finish_blocks_unresolved_request_even_after_ack(self):
        gid = self.project_started()
        mid = self.run("send", agent=self.a, group=gid, to=self.b, kind="question", text="Final edge case?", expect_reply=True)["message"]["id"]
        self.drain(self.b)
        self.run("checkpoint", success=False, agent=self.b, group=gid, state="ready_to_finish", summary="not answered", next_action="stop")
        self.run("send", agent=self.b, group=gid, to=self.a, kind="result", text="Edge case verified", reply_to=mid)
        self.drain(self.a)
        self.run("checkpoint", agent=self.b, group=gid, state="ready_to_finish", summary="Ready", next_action="Await initiator")
        result = self.run("finish", success=False, agent=self.a, group=gid, summary="deliver", verification="checked")
        self.assertIn("open_requests", result["error"]["blockers"])
        self.run("request_close", agent=self.a, message=mid, note="Reviewed response")
        self.run("finish", agent=self.a, group=gid, summary="deliver", verification="checked")

    def test_cancelled_tasks_do_not_fake_completion_or_allow_live_takeover(self):
        gid = self.project_started()
        tid = self.run("task_create", agent=self.a, group=gid, title="Obsolete feature")["id"]
        self.drain(self.b)
        lease = self.run("task_claim", agent=self.b, task=tid)
        self.run("task_cancel", success=False, agent=self.a, task=tid, note="still live")
        self.run("task_release", agent=self.b, task=tid, token=lease["token"], note="User changed scope")
        result = self.run("task_cancel", agent=self.a, task=tid, note="Removed from user-approved scope")
        self.assertEqual(result["state"], "cancelled")
        self.assertFalse(result["claimable"])

    def test_v1_database_migration_preserves_history_and_dedupe(self):
        from bridge import SCHEMA
        legacy = self.root / "legacy-v1"
        legacy.mkdir()
        db = sqlite3.connect(legacy / "bridge.sqlite3")
        try:
            db.executescript(SCHEMA)
            for actor in ("legacy-a", "legacy-b"):
                db.execute("INSERT INTO agents VALUES (?,?,?,?,?,?)", (actor, actor, "legacy", "", "old", "old"))
            db.execute("INSERT INTO groups(id,title,created_by,created_at) VALUES (1,'Keep this group','legacy-a','old')")
            for actor in ("legacy-a", "legacy-b"):
                db.execute("INSERT INTO members VALUES (1,?,'old')", (actor,))
            fingerprint = hashlib.sha256(json.dumps(["keep history", None, "chat", None], ensure_ascii=False).encode()).hexdigest()
            db.execute("INSERT INTO messages(group_id,sender,kind,text,dedupe_key,fingerprint,created_at) VALUES (1,'legacy-a','chat','keep history','old-key',?,'old')", (fingerprint,))
            db.execute("INSERT INTO deliveries(message_id,agent_id) VALUES (1,'legacy-b')")
            db.commit()
        finally:
            db.close()
        self.assertEqual(run_process(legacy, "doctor")["schema_version"], 2)
        self.assertEqual(run_process(legacy, "recv", agent="legacy-b")["messages"][0]["text"], "keep history")
        sent = run_process(legacy, "send", agent="legacy-a", group=1, text="keep history", key="old-key")
        self.assertTrue(sent["message"]["duplicate"])
        self.assertEqual(run_process(legacy, "status", agent="legacy-a", group=1)["coordination"]["mode"], "chat")


def main():
    global TEMP_ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-root", required=True, help="Scratch directory for isolated test databases.")
    parser.add_argument("--report", help="Write a JSON test report.")
    args = parser.parse_args()
    TEMP_ROOT = str(Path(args.temp_root).resolve())
    Path(TEMP_ROOT).mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Tests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {"passed": result.wasSuccessful(), "tests": result.testsRun, "failures": len(result.failures),
              "errors": len(result.errors), "seconds": round(time.monotonic() - start, 2),
              "validation": "Local independent Python subprocess loopback; CLI + MCP; no harness/model invoked.",
              "python": sys.version, "details": [str(t) + "\n" + trace for t, trace in result.failures + result.errors]}
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
