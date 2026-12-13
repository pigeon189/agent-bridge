#!/usr/bin/env python3
"""Local agent mailboxes and cooperation leases. Python 3.10+, stdlib only."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import uuid
from coordination import CoordinationMixin, COORD_SCHEMA, REQUESTS_VIEW

VERSION = "2.0.0"
KINDS = ["chat", "question", "proposal", "decision", "status", "result", "task"]


class BridgeError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.data = {"code": code, "message": message, **details}


def fail(code, message, **details):
    raise BridgeError(code, message, **details)


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def local_config():
    path = Path(__file__).resolve().parent.parent / "local.json"
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def data_home(value=None):
    root = value or os.environ.get("AGENT_BRIDGE_HOME") or local_config().get("home")
    return Path(root or (Path.home() / ".agent-bridge")).expanduser().resolve()


def group_number(value):
    value = str(value).upper()
    if value.startswith("G"):
        value = value[1:]
    if not value.isascii() or not value.isdigit() or not 0 < int(value) <= 2**63 - 1:
        fail("invalid_group", "Use a positive group number, e.g. 1 or G000001.")
    return int(value)


def canonical_path(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        fail("absolute_path_required", "Resource and workspace paths must be absolute.")
    return os.path.normcase(str(path.resolve()))


def paths_overlap(a, b):
    try:
        return os.path.commonpath([a, b]) in (a, b)
    except ValueError:
        return False


SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, harness TEXT NOT NULL, session TEXT NOT NULL,
 created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS groups (
 id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, workspace TEXT,
 created_by TEXT NOT NULL REFERENCES agents(id), status TEXT NOT NULL DEFAULT 'active',
 created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members (
 group_id INTEGER NOT NULL REFERENCES groups(id), agent_id TEXT NOT NULL REFERENCES agents(id),
 joined_at TEXT NOT NULL, PRIMARY KEY(group_id, agent_id));
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL REFERENCES groups(id),
 sender TEXT NOT NULL REFERENCES agents(id), recipient TEXT REFERENCES agents(id),
 kind TEXT NOT NULL, text TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id),
 dedupe_key TEXT, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(group_id, sender, dedupe_key));
CREATE INDEX IF NOT EXISTS messages_group ON messages(group_id, id);
CREATE TABLE IF NOT EXISTS deliveries (
 message_id INTEGER NOT NULL REFERENCES messages(id), agent_id TEXT NOT NULL REFERENCES agents(id),
 acked_at TEXT, PRIMARY KEY(message_id, agent_id));
CREATE INDEX IF NOT EXISTS deliveries_pending ON deliveries(agent_id, acked_at, message_id);
CREATE TABLE IF NOT EXISTS tasks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL REFERENCES groups(id),
 title TEXT NOT NULL, detail TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES agents(id),
 state TEXT NOT NULL DEFAULT 'open', owner TEXT REFERENCES agents(id), lease_token TEXT,
 expires_at REAL, result TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS locks (
 path TEXT PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
 owner TEXT NOT NULL REFERENCES agents(id), token TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS lock_token ON locks(token);
PRAGMA user_version=1;
"""


class Bridge(CoordinationMixin):
    fail = staticmethod(fail)
    stamp = staticmethod(stamp)

    def __init__(self, home=None, cancel=None):
        self.home = data_home(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.home / "bridge.sqlite3", timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.cancel = cancel or threading.Event()
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            self.db.close()
            fail("schema_version", f"Unsupported database version {version}; use a matching skill.")
        if version < 2:
            # Concurrent first starts are serialized by SQLite, never by lock files.
            for attempt in range(5):
                try:
                    self.db.execute("PRAGMA journal_mode=WAL")
                    self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + COORD_SCHEMA + "\nCOMMIT;")
                    break
                except sqlite3.OperationalError as exc:
                    if self.db.in_transaction:
                        self.db.rollback()
                    if "locked" not in str(exc).lower() or attempt == 4:
                        self.db.close()
                        raise
                    time.sleep(0.05 * (attempt + 1))

    def close(self):
        self.db.close()

    @contextlib.contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def one(self, sql, params=()):
        row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def rows(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql, params)]

    def agent(self, agent):
        row = self.one("SELECT * FROM agents WHERE id=?", (agent,))
        if not row:
            fail("unknown_agent", "Register an agent first; reuse its returned ID within this session.")
        return row

    def group(self, group, agent=None, active=False):
        gid = group_number(group)
        row = self.one("SELECT * FROM groups WHERE id=?", (gid,))
        if not row:
            fail("unknown_group", f"Group G{gid:06d} does not exist.")
        if agent:
            self.agent(agent)
            if not self.one("SELECT 1 FROM members WHERE group_id=? AND agent_id=?", (gid, agent)):
                fail("not_member", "Join this group before using it.")
        if active and row["status"] != "active":
            fail("archived_group", "Reopen the group before changing it.")
        row["code"] = f"G{gid:06d}"
        return row

    def touch(self, agent):
        self.db.execute("UPDATE agents SET last_seen_at=? WHERE id=?", (stamp(), agent))

    def register(self, name, harness, session=""):
        aid, at = "a_" + uuid.uuid4().hex, stamp()
        with self.tx():
            if session:
                previous = self.rows("SELECT * FROM agents WHERE harness=? AND session=?", (harness, session))
                if len(previous) > 1:
                    fail("ambiguous_session", "Multiple legacy IDs use this session; resume with the known agent ID.")
                if previous:
                    self.touch(previous[0]["id"])
                    return {"agent": previous[0]["id"], "name": previous[0]["name"], "harness": harness,
                            "home": str(self.home), "resumed": True}
            self.db.execute("INSERT INTO agents VALUES (?,?,?,?,?,?)", (aid, name, harness, session, at, at))
        return {"agent": aid, "name": name, "harness": harness, "home": str(self.home), "resumed": False}

    def create(self, agent, title, workspace=None, mode="chat", roles=None):
        if mode == "project":
            self.validate_roles(roles)
        elif roles:
            fail("invalid_mode", "Use mode=project when specifying a required team roster.")
        if workspace:
            workspace = canonical_path(workspace)
            if not Path(workspace).is_dir():
                fail("invalid_workspace", "Workspace must be an existing local directory.")
        with self.tx():
            self.agent(agent)
            gid = self.db.execute("INSERT INTO groups(title,workspace,created_by,created_at) VALUES (?,?,?,?)",
                                  (title, workspace, agent, stamp())).lastrowid
            self.db.execute("INSERT INTO members VALUES (?,?,?)", (gid, agent, stamp()))
            self.ensure_runtime(gid, agent)
            if mode == "project":
                self.configure_team(gid, agent, roles)
            self.touch(agent)
        return {**self.group(gid, agent), "coordination": self.coordination(gid, agent)}

    def groups(self, agent=None, status="active"):
        if agent:
            self.agent(agent)
        rows = self.rows("SELECT g.* FROM groups g WHERE (?='all' OR status=?) AND "
                         "(? IS NULL OR EXISTS(SELECT 1 FROM members m WHERE m.group_id=g.id AND m.agent_id=?)) "
                         "ORDER BY g.id", (status, status, agent, agent))
        for row in rows:
            row["code"] = f"G{row['id']:06d}"
        return {"home": str(self.home), "groups": rows}

    def join(self, agent, group, role=None):
        with self.tx():
            g = self.group(group, active=True)
            self.agent(agent)
            inserted = self.db.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (g["id"], agent, stamp())).rowcount
            self.ensure_runtime(g["id"], agent)
            if role:
                self.claim_role(g["id"], agent, role)
            self.touch(agent)
            if inserted:
                self.post(g["id"], agent, f"{self.agent(agent)['name']} joined {g['code']}", kind="status")
        return {"group": g["code"], "agent": agent, "joined": bool(inserted), "coordination": self.coordination(g["id"], agent),
                "history_hint": "Use history for earlier broadcasts; inbox receives messages sent after joining."}

    def public_task(self, row):
        row = dict(row)
        row.pop("lease_token", None)
        row["claimable"] = row["state"] in ("open", "blocked") or (
            row["state"] == "claimed" and (row["expires_at"] or 0) <= time.time())
        row["lease_expired"] = row["state"] == "claimed" and (row["expires_at"] or 0) <= time.time()
        return row

    def status(self, agent, group):
        g = self.group(group, agent)
        members = self.rows("SELECT a.*,m.joined_at FROM members m JOIN agents a ON a.id=m.agent_id "
                            "WHERE m.group_id=? ORDER BY m.joined_at", (g["id"],))
        tasks = [self.public_task(x) for x in self.rows("SELECT * FROM tasks WHERE group_id=? ORDER BY id", (g["id"],))]
        locks = self.rows("SELECT path,group_id,owner,expires_at FROM locks WHERE group_id=? AND expires_at>?",
                         (g["id"], time.time()))
        pending = self.unread_count(agent, g["id"])
        return {"group": g, "members": members, "tasks": tasks, "locks": locks, "unacked": pending,
                "coordination": self.coordination(g["id"], agent)}

    def post(self, gid, agent, text, to=None, kind="chat", reply_to=None, key=None, expect_reply=False, reply_seconds=300):
        # Caller holds the write transaction and has checked membership.
        if expect_reply and (not to or to == agent):
            fail("recipient_required", "Tracked requests require one different, explicit recipient.")
        if to and not self.one("SELECT 1 FROM members WHERE group_id=? AND agent_id=?", (gid, to)):
            fail("unknown_recipient", "The recipient must join this group first.")
        if reply_to:
            reply = self.one("SELECT * FROM messages WHERE id=? AND group_id=?", (reply_to, gid))
            if not reply or (reply["recipient"] and agent not in (reply["sender"], reply["recipient"])):
                fail("invalid_reply", "Reply target must be a visible message in the same group.")
        fields = [text, to, kind, reply_to]
        if expect_reply:
            fields.extend([True, reply_seconds])
        fingerprint = hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()
        if key:
            existing = self.one("SELECT * FROM messages WHERE group_id=? AND sender=? AND dedupe_key=?", (gid, agent, key))
            if existing:
                if existing["fingerprint"] != fingerprint:
                    fail("idempotency_conflict", "The same key was already used with different message content.")
                existing["duplicate"] = True
                return existing
        mid = self.db.execute("INSERT INTO messages(group_id,sender,recipient,kind,text,reply_to,dedupe_key,fingerprint,created_at) "
                              "VALUES (?,?,?,?,?,?,?,?,?)", (gid, agent, to, kind, text, reply_to, key, fingerprint, stamp())).lastrowid
        recipients = [to] if to else [x["agent_id"] for x in self.rows(
            "SELECT agent_id FROM members WHERE group_id=? AND agent_id!=?", (gid, agent))]
        self.db.executemany("INSERT INTO deliveries(message_id,agent_id) VALUES (?,?)", [(mid, x) for x in recipients])
        if expect_reply:
            self.db.execute("INSERT INTO requests(message_id,group_id,requester,recipient,due_at) VALUES (?,?,?,?,?)",
                            (mid, gid, agent, to, time.time() + reply_seconds))
        if reply_to and (to is None or to == reply["sender"]):
            self.db.execute(f"UPDATE requests SET state='responded',response_id=COALESCE("
                            f"(SELECT response_id FROM {REQUESTS_VIEW} WHERE message_id=?),?) "
                            "WHERE message_id=? AND recipient=? AND state IN ('pending','responded')",
                            (reply_to, mid, reply_to, agent))
        if kind in ("question", "proposal", "task") or expect_reply:
            self.db.executemany("UPDATE member_runtime SET state='working' WHERE group_id=? AND agent_id=? AND state='ready_to_finish'",
                                [(gid, r) for r in recipients])
        msg = self.one("SELECT * FROM messages WHERE id=?", (mid,))
        msg["duplicate"] = False
        return msg

    def send(self, agent, group, text, to=None, kind="chat", reply_to=None, key=None, expect_reply=False,
             reply_seconds=300, compact=False, ack_ids=None):
        with self.tx():
            g = self.group(group, agent, active=True)
            acked = self.ack_deliveries(agent, ack_ids, g["id"]) if ack_ids else []
            msg = self.post(g["id"], agent, text, to, kind, reply_to, key, expect_reply, reply_seconds)
            self.touch(agent)
        if compact:
            receipt = self.one("SELECT count(*) AS delivered,count(acked_at) AS acked FROM deliveries WHERE message_id=?",
                               (msg["id"],))
            result = {"message": {"id": msg["id"], "duplicate": msg["duplicate"]}, "receipt": receipt}
        else:
            result = {"message": msg, "receipt": self.receipt(agent, msg["id"])}
        if acked:
            result["acked"] = acked
        return result

    def recv(self, agent, group=None, wait=0, limit=50):
        self.agent(agent)
        gid = self.group(group, agent)["id"] if group is not None else None
        self.touch(agent)
        self.db.execute("UPDATE member_runtime SET last_poll_at=? WHERE agent_id=? AND (? IS NULL OR group_id=?)",
                        (time.time(), agent, gid, gid))
        deadline = time.monotonic() + wait
        while True:
            rows = self.rows("SELECT m.*,d.acked_at FROM deliveries d JOIN messages m ON m.id=d.message_id "
                             "WHERE d.agent_id=? AND d.acked_at IS NULL AND (? IS NULL OR m.group_id=?) "
                             "ORDER BY m.id LIMIT ?", (agent, gid, gid, limit))
            if rows or time.monotonic() >= deadline:
                return {"messages": rows, "timed_out": not bool(rows), "ack_required": True}
            if self.cancel.wait(min(0.2, max(0, deadline - time.monotonic()))):
                fail("cancelled", "Receive cancelled; no messages were acknowledged.")

    def ack_deliveries(self, agent, ids, gid=None):
        # Called inside the caller's write transaction. Validate the whole batch before changing any row.
        ids = sorted(set(ids))
        slots = ",".join("?" for _ in ids)
        rows = self.rows(f"SELECT d.message_id FROM deliveries d JOIN messages m ON m.id=d.message_id "
                         f"WHERE d.agent_id=? AND d.message_id IN ({slots}) AND (? IS NULL OR m.group_id=?)",
                         (agent, *ids, gid, gid))
        missing = set(ids).difference(r["message_id"] for r in rows)
        if missing:
            fail("not_delivered", f"Message {min(missing)} is outside this delivery scope; nothing acknowledged.")
        self.db.execute(f"UPDATE deliveries SET acked_at=? WHERE agent_id=? AND message_id IN ({slots}) AND acked_at IS NULL",
                        (stamp(), agent, *ids))
        return ids

    def ack(self, agent, ids):
        with self.tx():
            self.agent(agent)
            acked = self.ack_deliveries(agent, ids)
            self.touch(agent)
        return {"acked": acked, "agent": agent}

    def history(self, agent, group, after=0, limit=100):
        g = self.group(group, agent)
        rows = self.rows("SELECT * FROM messages WHERE group_id=? AND id>? AND "
                         "(recipient IS NULL OR recipient=? OR sender=?) ORDER BY id LIMIT ?",
                         (g["id"], after, agent, agent, limit))
        return {"group": g["code"], "messages": rows, "next_after": rows[-1]["id"] if rows else after}

    def receipt(self, agent, message):
        self.agent(agent)
        msg = self.one("SELECT * FROM messages WHERE id=? AND sender=?", (message, agent))
        if not msg:
            fail("not_sender", "Only the sender can query this message's delivery receipts.")
        recipients = self.rows("SELECT agent_id,acked_at FROM deliveries WHERE message_id=? ORDER BY agent_id", (message,))
        return {"message": message, "recipients": recipients, "delivered": len(recipients),
                "acked": sum(bool(x["acked_at"]) for x in recipients),
                "meaning": "ack = processed/recorded, not agreement or completed work"}

    def archive(self, agent, group, state="archived"):
        with self.tx():
            g = self.group(group, agent)
            if g["created_by"] != agent:
                fail("not_creator", "Only the group creator can archive or reopen it.")
            project = self.project(g["id"])
            if state == "archived" and project and project["phase"] != "completed":
                fail("project_incomplete", "Use finish after checking the project, or save a paused checkpoint; archiving cannot bypass completion.")
            self.db.execute("UPDATE groups SET status=? WHERE id=?", (state, g["id"]))
        return self.group(g["id"], agent)

    def task_create(self, agent, group, title, detail=""):
        with self.tx():
            g = self.group(group, agent, active=True)
            self.require_working(g["id"])
            self.invalidate_completion(g["id"])
            at = stamp()
            tid = self.db.execute("INSERT INTO tasks(group_id,title,detail,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                                  (g["id"], title, detail, agent, at, at)).lastrowid
            self.post(g["id"], agent, json.dumps({"event": "task_created", "task": tid, "title": title}, ensure_ascii=False), kind="task")
        return self.public_task(self.one("SELECT * FROM tasks WHERE id=?", (tid,)))

    def task_row(self, agent, task):
        row = self.one("SELECT * FROM tasks WHERE id=?", (task,))
        if not row:
            fail("unknown_task", f"Task {task} does not exist.")
        self.group(row["group_id"], agent, active=True)
        return row

    def owned_task(self, agent, task, token):
        row = self.task_row(agent, task)
        if row["owner"] != agent or row["lease_token"] != token or row["state"] != "claimed" or row["expires_at"] <= time.time():
            fail("lost_lease", "Task lease is absent, expired or replaced. Stop edits and negotiate/reclaim before continuing.")
        return row

    def task_claim(self, agent, task, ttl=900):
        with self.tx():
            row = self.task_row(agent, task)
            self.require_working(row["group_id"], agent)
            if not self.public_task(row)["claimable"]:
                fail("task_unavailable", "Task is complete or has a live owner.", task=self.public_task(row))
            token, expires = uuid.uuid4().hex, time.time() + ttl
            self.db.execute("UPDATE tasks SET state='claimed',owner=?,lease_token=?,expires_at=?,updated_at=? WHERE id=?",
                            (agent, token, expires, stamp(), task))
            self.post(row["group_id"], agent, json.dumps({"event": "task_claimed", "task": task, "owner": agent}), kind="task")
        return {"task": task, "owner": agent, "token": token, "expires_at": expires}

    def task_renew(self, agent, task, token, ttl=900):
        with self.tx():
            self.owned_task(agent, task, token)
            expires = time.time() + ttl
            self.db.execute("UPDATE tasks SET expires_at=?,updated_at=? WHERE id=?", (expires, stamp(), task))
            self.touch(agent)
        return {"task": task, "token": token, "expires_at": expires}

    def task_finish(self, agent, task, token, result):
        return self.task_end(agent, task, token, "done", result)

    def task_release(self, agent, task, token, note, state="open"):
        return self.task_end(agent, task, token, state, note)

    def task_end(self, agent, task, token, state, note):
        with self.tx():
            row = self.owned_task(agent, task, token)
            if state == "done":
                self.require_working(row["group_id"], agent)
            self.db.execute("UPDATE tasks SET state=?,lease_token=NULL,expires_at=NULL,result=?,updated_at=? WHERE id=?",
                            (state, note, stamp(), task))
            self.post(row["group_id"], agent, json.dumps({"event": "task_" + state, "task": task, "note": note}, ensure_ascii=False), kind="task")
        return self.public_task(self.one("SELECT * FROM tasks WHERE id=?", (task,)))

    def lock(self, agent, group, paths, ttl=900):
        if any(any(c in p for c in "*?[]") for p in paths):
            fail("literal_paths_required", "Use literal paths, not wildcards.")
        resources = sorted(set(canonical_path(x) for x in paths))
        with self.tx():
            g = self.group(group, agent, active=True)
            self.require_working(g["id"], agent)
            now = time.time()
            self.db.execute("DELETE FROM locks WHERE expires_at<=?", (now,))
            existing = self.rows("SELECT path,group_id,owner,expires_at FROM locks")
            conflicts = [r for r in existing if any(paths_overlap(r["path"], p) for p in resources)]
            if conflicts:
                fail("resource_busy", "Overlapping resources are already leased (possibly in another group).", conflicts=conflicts)
            token, expires = uuid.uuid4().hex, now + ttl
            self.db.executemany("INSERT INTO locks VALUES (?,?,?,?,?)", [(p, g["id"], agent, token, expires) for p in resources])
            self.post(g["id"], agent, json.dumps({"event": "resources_locked", "paths": resources, "expires_at": expires}), kind="status")
        return {"paths": resources, "token": token, "expires_at": expires, "advisory": True}

    def lock_rows(self, agent, token, require_live=True):
        self.agent(agent)
        rows = self.rows("SELECT * FROM locks WHERE token=?", (token,))
        if not rows or any(r["owner"] != agent or (require_live and r["expires_at"] <= time.time()) for r in rows):
            fail("lost_lease", "Resource lease is absent, expired or belongs to another agent.")
        return rows

    def lock_renew(self, agent, token, ttl=900):
        with self.tx():
            rows = self.lock_rows(agent, token)
            self.group(rows[0]["group_id"], agent, active=True)
            expires = time.time() + ttl
            self.db.execute("UPDATE locks SET expires_at=? WHERE token=?", (expires, token))
            self.touch(agent)
        return {"token": token, "paths": [r["path"] for r in rows], "expires_at": expires}

    def unlock(self, agent, token):
        with self.tx():
            rows = self.lock_rows(agent, token, require_live=False)
            self.db.execute("DELETE FROM locks WHERE token=?", (token,))
        return {"released": [r["path"] for r in rows]}

    def doctor(self):
        return {"version": VERSION, "python": sys.executable, "home": str(self.home),
                "database": str(self.home / "bridge.sqlite3"),
                "integrity": self.db.execute("PRAGMA quick_check").fetchone()[0],
                "journal": self.db.execute("PRAGMA journal_mode").fetchone()[0],
                "schema_version": self.db.execute("PRAGMA user_version").fetchone()[0],
                "transport": "local SQLite; CLI or MCP stdio; no network listener",
                "wake": "optional local scheduler: scripts/wake.py status"}


def field(typ, description, **kwargs):
    return {"type": typ, "description": description, **kwargs}


A = field("string", "Agent ID from register; one identity per running agent/session.", minLength=1, maxLength=100)
G = field(["integer", "string"], "Group number, e.g. 1 or G000001.")
S = lambda text, maximum=200000: field("string", text, minLength=1, maxLength=maximum)
I = lambda text, minimum=1, maximum=2**63-1: field("integer", text, minimum=minimum, maximum=maximum)
TTL = I("Lease seconds; renew before expiration. Default 900.", 1, 86400)
TOKEN = S("Lease token returned by claim/lock; do not invent or reuse an expired token.", 100)
ACK_IDS = field("array", "Exact IDs already processed by you in this group; safe to repeat.", items=I("Message ID."), minItems=1, maxItems=500)


def spec(description, required, **properties):
    return {"description": description, "inputSchema": {"type": "object", "properties": properties,
                                                         "required": required.split(), "additionalProperties": False}}


SPECS = {
    "register": spec("Register a unique local agent identity. A stable nonempty harness+session resumes the original identity after interruption.", "name harness",
                     name=S("Display name.", 200), harness=S("Harness name, e.g. codex, zcode, dsh, antigravity.", 100), session=field("string", "Stable key UNIQUE to this actual agent conversation; never share across agents.", maxLength=500)),
    "create": spec("Create an automatically numbered communication group and join its creator.", "agent title", agent=A,
                   title=S("Group purpose.", 500), workspace=S("Optional absolute workspace directory.", 4000),
                   mode=field("string", "Default chat; choose project for sustained work with kickoff and delivery checks.", enum=["chat", "project"]),
                   roles=field("array", "Required collaborator roles for project mode; initiator is added automatically.", items=S("Role name.", 80), minItems=1, maxItems=16)),
    "groups": spec("Discover numbered groups. An agent filter lists only its memberships.", "", agent=A,
                   status=field("string", "Default active.", enum=["active", "archived", "all"])),
    "join": spec("Join a numbered group and optionally claim one expected project role. Read history and declare ready.", "agent group", agent=A, group=G, role=S("Required role from the roster; omit for observer.", 80)),
    "status": spec("Read participants, task board, live resource leases and inbox count.", "agent group", agent=A, group=G),
    "send": spec("Send a broadcast or directed message. Persistence is not an acknowledgement. Use a stable key for retry deduplication.",
                 "agent group text", agent=A, group=G, text=S("Message body; no shell execution."), to=A,
                 kind=field("string", "Default chat.", enum=KINDS), reply_to=I("Message ID being replied to."), key=S("Unique idempotency key per sender/group.", 200),
                 expect_reply=field("boolean", "Track a pending reply from --to; ack alone does not resolve it. Default false."),
                 reply_seconds=I("Seconds until an unanswered request is flagged overdue; default 300. Does not cancel it.", 1, 86400),
                 compact=field("boolean", "Return only message ID, delivery counts and actionable alerts."),
                 ack_ids=ACK_IDS),
    "recv": spec("Read unacknowledged inbox messages, optionally waiting up to 30 seconds. Does not acknowledge; repeated reads redeliver.",
                 "agent", agent=A, group=G, wait=I("Wait seconds; default 0.", 0, 30), limit=I("Maximum returned messages; default 50.", 1, 500)),
    "ack": spec("Acknowledge these exact delivered messages after recording/processing them. Ack does not mean agreement.", "agent ids",
                agent=A, ids=field("array", "Delivered message IDs.", items=I("Message ID."), minItems=1, maxItems=500)),
    "history": spec("Read paginated group broadcasts plus your directed messages. Does not acknowledge messages.", "agent group",
                    agent=A, group=G, after=I("Exclusive message cursor; default 0.", 0), limit=I("Page size; default 100.", 1, 500)),
    "receipt": spec("Sender checks delivery and acknowledgement receipts for one message.", "agent message", agent=A, message=I("Message ID.")),
    "archive": spec("Creator archives or reopens a group. History and acknowledgements remain available.", "agent group",
                    agent=A, group=G, state=field("string", "Default archived.", enum=["archived", "active"])),
    "task_create": spec("Create a shared task; detail should state scope and acceptance criteria. Does not execute work.", "agent group title",
                        agent=A, group=G, title=S("Task title.", 500), detail=field("string", "Scope, paths, dependencies, acceptance criteria.", maxLength=200000)),
    "task_claim": spec("Atomically claim an open, blocked or expired task. Exactly one live lease wins.", "agent task", agent=A, task=I("Task ID."), ttl=TTL),
    "task_renew": spec("Renew your still-live task lease using its exact token.", "agent task token", agent=A, task=I("Task ID."), token=TOKEN, ttl=TTL),
    "task_finish": spec("Complete your task with evidence; requires its still-live token. File leases must be released separately.",
                        "agent task token result", agent=A, task=I("Task ID."), token=TOKEN, result=S("Changed files, results and validation evidence.")),
    "task_release": spec("Release your live task lease, reopening or marking it blocked with an explanation.", "agent task token note",
                         agent=A, task=I("Task ID."), token=TOKEN, note=S("Handoff or blocker explanation."), state=field("string", "Default open.", enum=["open", "blocked"])),
    "lock": spec("Acquire advisory leases for all absolute file/directory paths atomically, across ALL groups. Parent/child overlap conflicts.",
                 "agent group paths", agent=A, group=G, paths=field("array", "Absolute paths; no wildcards.", items=S("Absolute path.", 4000), minItems=1, maxItems=100), ttl=TTL),
    "lock_renew": spec("Renew all paths for your still-live resource lease token.", "agent token", agent=A, token=TOKEN, ttl=TTL),
    "unlock": spec("Release the resources held by your exact token. Does not remove a newer owner's lease.", "agent token", agent=A, token=TOKEN),
    "doctor": spec("Show effective shared data path, runtime and database health.", ""),
    "team_set": spec("Initiator sets required collaborator roles before kickoff, or upgrades a chat group to project mode.", "agent group roles",
                     agent=A, group=G, roles=field("array", "Other required roles; initiator is automatic.", items=S("Role.", 80), minItems=1, maxItems=16)),
    "role_assign": spec("Initiator explicitly replaces a collaborator role. Task/file leases do not transfer. Initiator ownership cannot be transferred.",
                        "agent group role to note", agent=A, group=G, role=S("Existing non-initiator role.", 80), to=A, note=S("Reason and handoff instructions.")),
    "ready": spec("A rostered agent declares participation readiness after reading context. All expected roles must be ready for intake.",
                  "agent group summary", agent=A, group=G, summary=S("Role understanding and current availability.")),
    "brief_set": spec("Initiator records known/user-provided requirements and autonomy boundaries; no invented answers or redundant approvals.",
                      "agent group", agent=A, group=G, source=field("string", "Default existing_context.", enum=["existing_context", "user_reply"]),
                      goal=S("Desired result."), scope=S("Allowed workspace, files and exclusions."), acceptance=S("Acceptance criteria and deliverable."),
                      constraints=S("Material constraints."), autonomy=S("Decisions agents may negotiate independently."), escalation=S("Changes requiring the initiator to ask the user.")),
    "intake": spec("After the team is ready, only the initiator collects missing key questions to ask the user in their own UI. Does not itself contact the user.",
                   "agent group", agent=A, group=G),
    "kickoff": spec("Initiator starts project work when team, requirements and kickoff requests are settled.", "agent group", agent=A, group=G),
    "sync": spec("Use compact on entry or recovery, then pass its cursor for changed sections and unacked messages. Omit both for the legacy full board.",
                 "agent group", agent=A, group=G, wait=I("Idle wait in seconds, up to 60 with compact/cursor and 30 with full sync.", 0, 60),
                 limit=I("Inbox page size, default 50.", 1, 500), compact=field("boolean", "Get the compact working snapshot."),
                 cursor=S("Last compact cursor for this agent/group. Implies compact.", 256), ack_ids=ACK_IDS),
    "checkpoint": spec("Before ending a turn, save progress and next action, then honor can_end_turn. ready_to_finish keeps a collaborator available until initiator finalization.",
                       "agent group state summary next_action", agent=A, group=G,
                       state=field("string", "paused only for explicit pause/forced interruption; waiting_user only for initiator after asking user.",
                                   enum=["working", "waiting_peer", "waiting_user", "paused", "ready_to_finish"]),
                       summary=S("Durable progress, evidence and blockers."), next_action=S("Concrete action for resumption, or final delivery after completion.")),
    "finish": spec("ONLY the initiator finalizes the project after all required peers, tasks, requests and file leases are settled, then delivers the actual result to the user.",
                   "agent group summary verification", agent=A, group=G, summary=S("Final deliverable and remaining limitations."), verification=S("Acceptance evidence actually checked by the initiator.")),
    "request_close": spec("Request sender resolves an actual reply, or cancels with a reason. Reading/acknowledging does not close a tracked request.",
                          "agent message note", agent=A, message=I("Original tracked request message ID."), note=S("Resolution or cancellation reason."),
                          state=field("string", "Default resolved; resolved requires a reply.", enum=["resolved", "cancelled"])),
    "task_cancel": spec("Task creator or group initiator cancels open/blocked/expired work with a reason; a live owner must release it first.",
                        "agent task note", agent=A, task=I("Task ID."), note=S("Reason for cancellation; this is not successful completion.")),
}


def validate_value(value, schema, key):
    types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    actual = "boolean" if isinstance(value, bool) else ("integer" if isinstance(value, int) else
             "string" if isinstance(value, str) else "array" if isinstance(value, list) else "other")
    if actual not in types:
        fail("invalid_argument", f"{key} must have type {types}.")
    if "enum" in schema and value not in schema["enum"]:
        fail("invalid_argument", f"{key} must be one of {schema['enum']}.")
    if actual == "string" and not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 200000):
        fail("invalid_argument", f"{key} has an invalid length.")
    if actual == "integer" and not schema.get("minimum", -(2**63)) <= value <= schema.get("maximum", 2**63-1):
        fail("invalid_argument", f"{key} is outside the permitted range.")
    if actual == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 1000):
            fail("invalid_argument", f"{key} has an invalid number of items.")
        for item in value:
            validate_value(item, schema["items"], key + "[]")


def invoke(home, action, arguments, cancel=None):
    if cancel is not None and cancel.is_set():
        fail("cancelled", "Call cancelled before execution.")
    if action not in SPECS:
        fail("unknown_action", f"Unknown action {action!r}.")
    schema = SPECS[action]["inputSchema"]
    if not isinstance(arguments, dict):
        fail("invalid_argument", "Arguments must be a JSON object.")
    missing = set(schema["required"]) - arguments.keys()
    extra = arguments.keys() - schema["properties"].keys()
    if missing or extra:
        fail("invalid_argument", "Invalid argument names.", missing=sorted(missing), extra=sorted(extra))
    for key, value in arguments.items():
        validate_value(value, schema["properties"][key], key)
    bridge = Bridge(home, cancel)
    try:
        if arguments.get("agent"):
            bridge.agent(arguments["agent"])
            bridge.touch(arguments["agent"])
            bridge.db.execute("UPDATE member_runtime SET heartbeat_at=? WHERE agent_id=?", (time.time(), arguments["agent"]))
        result = getattr(bridge, action)(**arguments)
        actor = arguments.get("agent") or (result.get("agent") if action == "register" else None)
        if actor:
            bridge.touch(actor)
            bridge.db.execute("UPDATE member_runtime SET heartbeat_at=? WHERE agent_id=?", (time.time(), actor))
            if action == "sync" and "cursor" in result:
                alerts = bridge.attention(actor, compact=True, exclude_group=group_number(arguments["group"]))
                if alerts:
                    result["attention"] = alerts
            elif action == "send" and arguments.get("compact"):
                alerts = bridge.attention(actor, compact=True)
                if alerts:
                    result["attention"] = alerts
            else:
                result["attention"] = bridge.attention(actor)
        return result
    finally:
        bridge.close()


def json_error(exc):
    if isinstance(exc, BridgeError):
        return exc.data
    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower():
        return {"code": "database_busy", "message": "Database busy; retry later (send: reuse the same key)."}
    return {"code": "local_error", "message": str(exc)}


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", help="Shared data directory; overrides AGENT_BRIDGE_HOME and local.json.")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="action", required=True)
    server = sub.add_parser("serve", help="Run the optional MCP stdio server.")
    server.add_argument("--profile", choices=("full", "lean"), default="full",
                        help="Lean advertises register, send, sync and on-demand access to every other action.")
    call = sub.add_parser("call", help="Load {action, arguments} from a UTF-8 JSON file.")
    call.add_argument("--file", required=True)
    for action, info in SPECS.items():
        cmd = sub.add_parser(action.replace("_", "-"), help=info["description"], description=info["description"])
        for key, fs in info["inputSchema"]["properties"].items():
            options = {"default": argparse.SUPPRESS, "help": fs["description"]}
            if fs["type"] == "integer":
                options["type"] = int
            elif fs["type"] == "boolean":
                options["action"] = "store_true"
            elif fs["type"] == "array":
                options.update(nargs="+", type=int if fs["items"]["type"] == "integer" else str)
            if "enum" in fs:
                options["choices"] = fs["enum"]
            cmd.add_argument("--" + key.replace("_", "-"), **options)
        if action == "send":
            cmd.add_argument("--text-file", help="Read the body from a UTF-8 file instead of --text.", default=argparse.SUPPRESS)
    args = vars(parser.parse_args())
    home, action = args.pop("home"), args.pop("action").replace("-", "_")
    try:
        if action == "serve":
            from mcp_server import serve
            serve(home, profile=args["profile"])
            return 0
        if action == "call":
            request = json.loads(Path(args["file"]).read_text(encoding="utf-8-sig"))
            if not isinstance(request, dict) or set(request) != {"action", "arguments"} or not isinstance(request["action"], str):
                fail("invalid_request", "Expected exactly {action: string, arguments: object}.")
            action, args = request["action"].replace("-", "_"), request["arguments"]
            if not isinstance(args, dict):
                fail("invalid_request", "arguments must be a JSON object.")
        if "text_file" in args:
            if "text" in args:
                fail("invalid_argument", "Choose either --text or --text-file.")
            args["text"] = Path(args.pop("text_file")).read_text(encoding="utf-8-sig")
        result = invoke(home, action, args)
        print(json.dumps({"ok": True, **result}, ensure_ascii=False))
        return 0
    except (BridgeError, OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "error": json_error(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
