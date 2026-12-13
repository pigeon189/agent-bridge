#!/usr/bin/env python3
"""Concurrent, independent local MCP processes with a separate CLI observer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest

import test_bridge

WORKERS = 8


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sessions-", dir=test_bridge.TEMP_ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "data"
        self.owner = self.cli("register", name="组发起者", harness="local-test")["agent"]
        self.clients = []
        for _ in range(WORKERS):
            client = test_bridge.MCP(self.home)
            self.addCleanup(client.close)
            client.init()
            self.clients.append(client)

    def cli(self, action, **fields):
        return test_bridge.run_process(self.home, action, **fields)

    def together(self, action, arguments, clients=None, expect_ok=True):
        clients = self.clients if clients is None else clients
        self.assertEqual(len(arguments), len(clients))
        ready = threading.Barrier(len(clients), timeout=10)

        def call(client, args):
            ready.wait()
            return client.tool(action, **args)

        with ThreadPoolExecutor(max_workers=len(clients)) as pool:
            results = list(pool.map(call, clients, arguments))
        if expect_ok:
            for result in results:
                self.assertTrue(result["ok"], result)
        return results

    def test_distinct_sessions_in_same_harness(self):
        all_ids = set()
        for harness in ("codex", "dsh", "zcode", "antigravity"):
            with self.subTest(harness=harness):
                args = [dict(name="同一显示名", harness=harness, session=f"chat-{i}") for i in range(WORKERS)]
                registered = self.together("register", args)
                ids = [row["agent"] for row in registered]
                self.assertFalse(any(row["resumed"] for row in registered))
                self.assertEqual(len(set(ids)), WORKERS)
                self.assertTrue(all_ids.isdisjoint(ids))
                all_ids.update(ids)
                roles = [f"peer-{i}" for i in range(WORKERS)]
                group = self.cli("create", agent=self.owner, title="独立并发会话", mode="project", roles=roles)["code"]
                members = [dict(agent=agent, group=group) for agent in ids]
                joined = self.together("join", [dict(m, role=role) for m, role in zip(members, roles)])
                self.assertTrue(all(row["joined"] for row in joined))
                status = self.cli("status", agent=self.owner, group=group)
                self.assertEqual({r["id"] for r in status["members"]}, {*ids, self.owner})
                self.assertEqual({r["role"]: r["agent_id"] for r in status["coordination"]["roster"]},
                                 dict(zip(["initiator", *roles], [self.owner, *ids])))
                resumed = self.together("register", args)
                self.assertTrue(all(row["resumed"] for row in resumed))
                self.assertEqual([r["agent"] for r in resumed], ids)

                # Every sender deliberately uses the same retry key, in its own namespace.
                outgoing = [dict(m, text=f"ring-{i}", to=ids[(i + 1) % WORKERS], key="ring", compact=True)
                            for i, m in enumerate(members)]
                sent = self.together("send", outgoing)
                message_ids = [r["message"]["id"] for r in sent]
                self.assertEqual(len(set(message_ids)), WORKERS)
                retries = self.together("send", outgoing)
                self.assertEqual([r["message"]["id"] for r in retries], message_ids)
                self.assertTrue(all(r["message"]["duplicate"] for r in retries))
                inboxes = self.together("sync", [dict(m, compact=True) for m in members])
                for i, inbox in enumerate(inboxes):
                    previous = (i - 1) % WORKERS
                    routed = [(m["id"], m["sender"], m["recipient"], m["text"]) for m in inbox["messages"] if m["kind"] == "chat"]
                    self.assertEqual(routed, [(message_ids[previous], ids[previous], ids[i], f"ring-{previous}")])
                self.assertEqual(self.cli("ack", success=False, agent=ids[0], ids=[message_ids[0]])["error"]["code"], "not_delivered")
                self.together("ack", [dict(agent=ids[i], ids=[message_ids[i-1]]) for i in range(WORKERS)])

                broadcast = self.cli("send", agent=self.owner, group=group, text="broadcast", compact=True)
                mid = broadcast["message"]["id"]
                self.assertEqual(broadcast["receipt"]["delivered"], WORKERS)
                received = self.together("recv", members)
                self.assertTrue(all(sum(m["id"] == mid for m in row["messages"]) == 1 for row in received))
                for indices in (range(0, WORKERS, 2), range(1, WORKERS, 2)):
                    self.together("ack", [dict(agent=ids[i], ids=[mid]) for i in indices], [self.clients[i] for i in indices])
                    receipt = self.cli("receipt", agent=self.owner, message=mid)
                    expected = set(ids[::2]) if indices.start == 0 else set(ids)
                    self.assertEqual({r["agent_id"] for r in receipt["recipients"] if r["acked_at"]}, expected)
        self.assertEqual(len(all_ids), 4 * WORKERS)

    def test_shared_session_resumes_one_mailbox_and_checkpoint(self):
        group = self.cli("create", agent=self.owner, title="同一恢复标识")["code"]
        registrations = self.together("register", [dict(harness="codex", name="同名", session="one-chat")] * WORKERS)
        self.assertEqual(sum(not r["resumed"] for r in registrations), 1)
        ids = {r["agent"] for r in registrations}
        self.assertEqual(len(ids), 1)
        agent = ids.pop()
        member = dict(group=group, agent=agent)
        self.assertEqual(sum(r["joined"] for r in self.together("join", [member] * WORKERS)), 1)
        history = self.cli("history", group=group, agent=self.owner)["messages"]
        self.assertEqual(sum(r["sender"] == agent and r["kind"] == "status" for r in history), 1)
        mid = self.cli("send", agent=self.owner, group=group, to=agent, text="shared inbox")["message"]["id"]
        all_reads = self.together("recv", [member] * WORKERS)
        self.assertTrue(all([m["id"] for m in r["messages"]] == [mid] for r in all_reads))
        self.assertTrue(self.clients[-1].tool("ack", agent=agent, ids=[mid])["ok"])
        self.assertTrue(all(not r["messages"] for r in self.together("recv", [member] * WORKERS)))
        self.together("checkpoint", [dict(member, state="working", summary=f"worker-{i}", next_action=f"next-{i}")
                                    for i in range(WORKERS)])
        snapshots = self.together("sync", [dict(member, compact=True)] * WORKERS)
        checkpoints = [r["changes"]["checkpoint"] for r in snapshots]
        self.assertTrue(all(cp == checkpoints[0] for cp in checkpoints))
        self.assertIn((checkpoints[0]["summary"], checkpoints[0]["next_action"]),
                      [(f"worker-{i}", f"next-{i}") for i in range(WORKERS)])
        new = self.together("register", [dict(harness="codex", name="同名")] * WORKERS)
        self.assertEqual(len({r["agent"] for r in new} | {agent}), WORKERS + 1)

    def test_competing_roles_tasks_and_file_leases(self):
        regs = self.together("register", [dict(harness="dsh", name="相同助手", session=f"independent-{i}") for i in range(WORKERS)])
        ids = [r["agent"] for r in regs]
        project = self.cli("create", agent=self.owner, title="角色竞争", mode="project", roles=["builder", "review"])["id"]
        joins = self.together("join", [dict(agent=a, group=project, role="builder") for a in ids], expect_ok=False)
        self.assertEqual(sum(r["ok"] for r in joins), 1)
        self.assertEqual({r["error"]["code"] for r in joins if not r["ok"]}, {"role_taken"})
        winner = next(a for a, r in zip(ids, joins) if r["ok"])
        self.assertEqual({r["id"] for r in self.cli("status", agent=self.owner, group=project)["members"]}, {self.owner, winner})
        self.assertEqual(self.cli("join", success=False, agent=winner, group=project, role="review")["error"]["code"], "already_assigned")
        reviewer = next(a for a in ids if a != winner)
        self.assertTrue(self.cli("join", agent=reviewer, group=project, role="review")["joined"])

        # Chat mode isolates lease arbitration from the project's separate inbox-freshness gate.
        group = self.cli("create", agent=self.owner, title="租约竞争")["id"]
        self.together("join", [dict(agent=a, group=group) for a in ids])
        task = self.cli("task_create", agent=self.owner, group=group, title="same task")["id"]
        claims = self.together("task_claim", [dict(agent=a, task=task) for a in ids], expect_ok=False)
        path = str(self.root / "shared.py")
        locks = self.together("lock", [dict(agent=a, group=group, paths=[path]) for a in ids], expect_ok=False)
        for results, error in ((claims, "task_unavailable"), (locks, "resource_busy")):
            self.assertEqual(sum(r["ok"] for r in results), 1)
            self.assertEqual({r["error"]["code"] for r in results if not r["ok"]}, {error})
        task_owner = next(i for i, r in enumerate(claims) if r["ok"])
        lock_owner = next(i for i, r in enumerate(locks) if r["ok"])
        task_token, file_token = claims[task_owner]["token"], locks[lock_owner]["token"]
        self.assertEqual(self.cli("task_renew", success=False, agent=ids[(task_owner + 1) % WORKERS],
                                  task=task, token=task_token)["error"]["code"], "lost_lease")
        self.assertEqual(self.cli("unlock", success=False, agent=ids[(lock_owner + 1) % WORKERS],
                                  token=file_token)["error"]["code"], "lost_lease")
        self.assertEqual(self.cli("task_finish", agent=ids[task_owner], task=task, token=task_token, result="verified")["state"], "done")
        self.assertTrue(self.cli("unlock", agent=ids[lock_owner], token=file_token)["released"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-root", required=True)
    parser.add_argument("--report")
    args = parser.parse_args()
    temp_root = Path(args.temp_root).resolve()
    temp_root.mkdir(parents=True, exist_ok=True)
    test_bridge.TEMP_ROOT = str(temp_root)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SessionTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if args.report:
        report = {"passed": result.wasSuccessful(), "tests": result.testsRun, "workers_per_wave": WORKERS,
                  "harness_labels": ["codex", "dsh", "zcode", "antigravity"], "transport": "independent local MCP stdio processes plus CLI",
                  "errors": len(result.errors), "failures": len(result.failures)}
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if result.wasSuccessful() else 1)
