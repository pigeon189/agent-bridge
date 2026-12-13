"""Project lifecycle, persistent checkpoints and cooperation attention signals."""
import json
import time

COORD_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
 group_id INTEGER PRIMARY KEY REFERENCES groups(id), phase TEXT NOT NULL DEFAULT 'gathering',
 brief TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 1,
 intake TEXT NOT NULL DEFAULT '{}', final_report TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS roster (
 group_id INTEGER NOT NULL REFERENCES groups(id), role TEXT NOT NULL,
 agent_id TEXT REFERENCES agents(id), ready_at REAL,
 PRIMARY KEY(group_id,role), UNIQUE(group_id,agent_id));
CREATE TABLE IF NOT EXISTS member_runtime (
 group_id INTEGER NOT NULL REFERENCES groups(id), agent_id TEXT NOT NULL REFERENCES agents(id),
 state TEXT NOT NULL DEFAULT 'working', summary TEXT NOT NULL DEFAULT '',
 next_action TEXT NOT NULL DEFAULT '', heartbeat_at REAL NOT NULL DEFAULT 0,
 last_poll_at REAL NOT NULL DEFAULT 0, checkpoint_at REAL NOT NULL DEFAULT 0,
 seen_revision INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(group_id,agent_id));
CREATE TABLE IF NOT EXISTS requests (
 message_id INTEGER PRIMARY KEY REFERENCES messages(id), group_id INTEGER NOT NULL REFERENCES groups(id),
 requester TEXT NOT NULL REFERENCES agents(id), recipient TEXT NOT NULL REFERENCES agents(id),
 state TEXT NOT NULL DEFAULT 'pending', response_id INTEGER REFERENCES messages(id),
 due_at REAL NOT NULL, resolution TEXT, closed_at TEXT);
CREATE INDEX IF NOT EXISTS requests_open ON requests(group_id,state,requester,recipient);
INSERT OR IGNORE INTO member_runtime(group_id,agent_id) SELECT group_id,agent_id FROM members;
PRAGMA user_version=2;
"""

# Older senders could link a private consultation as an answer. Only search the
# message history when an open request's recorded answer never reached its requester.
REQUESTS_VIEW = """(
    SELECT message_id,group_id,requester,recipient,
           CASE WHEN state='responded' AND answer IS NULL THEN 'pending' ELSE state END AS state,
           answer AS response_id,due_at,resolution,closed_at
    FROM (
        SELECT r.*,CASE WHEN r.state='responded' AND NOT EXISTS (
            SELECT 1 FROM deliveries d WHERE d.message_id=r.response_id AND d.agent_id=r.requester)
        THEN (
            SELECT m.id FROM messages m JOIN deliveries d ON d.message_id=m.id AND d.agent_id=r.requester
            WHERE m.group_id=r.group_id AND m.reply_to=r.message_id AND m.sender=r.recipient ORDER BY m.id LIMIT 1)
        ELSE r.response_id END AS answer FROM requests r
    )
)"""

DEFAULT_BRIEF = {
    "autonomy": {"value": "在已授权范围内，组员可自行拆分任务、选择实现和测试方案，并在组内协商、记录决定。", "source": "default"},
    "escalation": {"value": "改变目标或验收、超出授权范围、引入未授权外部操作或无法解决的分歧，由发起者统一询问用户。", "source": "default"},
}
QUESTIONS = {
    "goal": "这次要达成什么结果，最优先解决什么问题？",
    "scope": "允许操作哪些项目或文件，有哪些明确不做的事项？",
    "acceptance": "用什么结果或测试判断完成，需要交付什么？",
}
POLL_SECONDS = 60
STALE_SECONDS = 180


class CoordinationMixin:
    def project(self, gid):
        return self.one("SELECT * FROM projects WHERE group_id=?", (gid,))

    def ensure_runtime(self, gid, agent):
        self.db.execute("INSERT OR IGNORE INTO member_runtime(group_id,agent_id,heartbeat_at) VALUES (?,?,?)",
                        (gid, agent, time.time()))

    def initiator(self, agent, group, project=True):
        g = self.group(group, agent, active=True)
        if g["created_by"] != agent:
            self.fail("not_initiator", "Only this group's initiator may ask the consolidated user questions or finalize delivery.")
        if project and not self.project(g["id"]):
            self.fail("not_project", "Use a project group with an explicit team roster.")
        return g

    def validate_roles(self, roles):
        if not roles or len(set(roles)) != len(roles) or any(not r.strip() or r != r.strip() or r == "initiator" for r in roles):
            self.fail("invalid_roster", "Provide distinct nonempty collaborator role names; initiator is added automatically.")

    def configure_team(self, gid, agent, roles):
        self.validate_roles(roles)
        old = self.project(gid)
        if old and old["phase"] not in ("gathering", "intake"):
            self.fail("team_started", "Use role-assign for a replacement after kickoff; do not silently change the required team.")
        self.db.execute("INSERT OR IGNORE INTO projects(group_id,brief) VALUES (?,?)", (gid, json.dumps(DEFAULT_BRIEF, ensure_ascii=False)))
        self.db.execute("INSERT OR IGNORE INTO roster(group_id,role,agent_id) VALUES (?,'initiator',?)", (gid, agent))
        for row in self.rows("SELECT role FROM roster WHERE group_id=? AND role!='initiator'", (gid,)):
            if row["role"] not in roles:
                self.db.execute("DELETE FROM roster WHERE group_id=? AND role=?", (gid, row["role"]))
        self.db.executemany("INSERT OR IGNORE INTO roster(group_id,role) VALUES (?,?)", [(gid, r) for r in roles])
        self.db.execute("UPDATE projects SET phase='gathering',intake='{}' WHERE group_id=?", (gid,))
        self.ensure_runtime(gid, agent)

    def team_set(self, agent, group, roles):
        with self.tx():
            g = self.initiator(agent, group, project=False)
            self.configure_team(g["id"], agent, roles)
            self.post(g["id"], agent, json.dumps({"event": "team_configured", "roles": roles}, ensure_ascii=False), kind="status")
        return self.coordination(g["id"], agent)

    def claim_role(self, gid, agent, role):
        row = self.one("SELECT * FROM roster WHERE group_id=? AND role=?", (gid, role))
        if not row:
            self.fail("unknown_role", "Choose a role from the expected roster, or join without a role as an observer.")
        if row["agent_id"] not in (None, agent):
            self.fail("role_taken", "This role is occupied. The initiator must explicitly assign a replacement.")
        other = self.one("SELECT role FROM roster WHERE group_id=? AND agent_id=?", (gid, agent))
        if other and other["role"] != role:
            self.fail("already_assigned", "One agent identity cannot satisfy multiple expected collaborators.")
        self.db.execute("UPDATE roster SET agent_id=? WHERE group_id=? AND role=?", (agent, gid, role))

    def role_assign(self, agent, group, role, to, note):
        with self.tx():
            g = self.initiator(agent, group)
            if role == "initiator":
                self.fail("fixed_initiator", "The original initiator retains user intake and final-delivery ownership.")
            self.group(g["id"], to)
            if not self.one("SELECT 1 FROM roster WHERE group_id=? AND role=?", (g["id"], role)):
                self.fail("unknown_role", "This role is not in the roster.")
            previous = self.one("SELECT agent_id FROM roster WHERE group_id=? AND role=?", (g["id"], role))["agent_id"]
            occupied = self.one("SELECT role FROM roster WHERE group_id=? AND agent_id=?", (g["id"], to))
            if occupied and occupied["role"] != role:
                self.fail("already_assigned", "Replacement must not already hold another role.")
            self.db.execute("UPDATE roster SET agent_id=?,ready_at=NULL WHERE group_id=? AND role=?", (to, g["id"], role))
            self.ensure_runtime(g["id"], to)
            self.invalidate_completion(g["id"])
            self.post(g["id"], agent, json.dumps({"event": "role_reassigned", "role": role, "previous": previous,
                      "to": to, "note": note, "leases_transferred": False}, ensure_ascii=False), kind="status")
        return self.coordination(g["id"], agent)

    def ready(self, agent, group, summary):
        with self.tx():
            g = self.group(group, agent, active=True)
            if not self.one("SELECT 1 FROM roster WHERE group_id=? AND agent_id=?", (g["id"], agent)):
                self.fail("not_rostered", "Join with a required role before declaring readiness.")
            self.ensure_runtime(g["id"], agent)
            self.db.execute("UPDATE roster SET ready_at=? WHERE group_id=? AND agent_id=?", (time.time(), g["id"], agent))
            self.db.execute("UPDATE member_runtime SET summary=?,heartbeat_at=? WHERE group_id=? AND agent_id=?",
                            (summary, time.time(), g["id"], agent))
            team = self.coordination(g["id"], agent)
            if team["team_ready"] and team["phase"] == "gathering":
                self.db.execute("UPDATE projects SET phase='intake' WHERE group_id=?", (g["id"],))
                self.post(g["id"], agent, "Required collaborators are ready. The initiator consolidates missing requirements and owns final user delivery.", kind="status")
        return self.coordination(g["id"], agent)

    def brief_set(self, agent, group, source="existing_context", **fields):
        if not fields or any(not x.strip() for x in fields.values()):
            self.fail("empty_brief", "Provide nonempty known requirements; do not invent user answers.")
        with self.tx():
            g = self.initiator(agent, group)
            project = self.project(g["id"])
            if project["phase"] == "completed":
                self.fail("project_complete", "Create a follow-up project for new scope.")
            brief = json.loads(project["brief"])
            for key, value in fields.items():
                brief[key] = {"value": value, "source": source}
            self.db.execute("UPDATE projects SET brief=?,revision=revision+1 WHERE group_id=?", (json.dumps(brief, ensure_ascii=False), g["id"]))
            self.invalidate_completion(g["id"])
            self.post(g["id"], agent, json.dumps({"event": "brief_updated", "fields": list(fields), "source": source}, ensure_ascii=False), kind="decision")
        return self.coordination(g["id"], agent)

    def intake(self, agent, group):
        with self.tx():
            g = self.initiator(agent, group)
            state = self.coordination(g["id"], agent)
            if not state["team_ready"]:
                self.fail("team_not_ready", "Wait for every expected role to join, declare ready and check in recently.", roster=state["roster"])
            if state["phase"] == "completed":
                self.fail("project_complete", "This project is already complete.")
            questions = [{"field": key, "question": QUESTIONS[key]} for key in state["missing_requirements"]]
            pending = self.related_requests(agent, g["id"])
            peer_questions = [r for r in pending if r["recipient"] == agent and r["state"] == "pending"]
            result = {"questions": questions, "team_questions": peer_questions, "prepared_at": self.stamp(),
                      "ask_user": bool(questions or peer_questions), "asked_by": agent,
                      "guidance": "Consolidate material gaps; answer routine implementation questions within the brief. "
                                  "Ask the user in the initiator's UI only. Existing context is sufficient; do not ask again for approval.",
                      "record_answer_with": "brief-set --source user_reply; or existing_context for facts already given",
                      "user_contact_and_final_delivery": "initiator only"}
            self.db.execute("UPDATE projects SET intake=? WHERE group_id=?", (json.dumps(result, ensure_ascii=False), g["id"]))
        return result

    def kickoff(self, agent, group):
        with self.tx():
            g = self.initiator(agent, group)
            state = self.coordination(g["id"], agent)
            if state["phase"] == "working":
                return {"started": True, "already_started": True, "coordination": state}
            if state["phase"] == "completed":
                self.fail("project_complete", "Create a follow-up project instead of restarting a completed one.")
            if not state["team_ready"] or state["missing_requirements"]:
                self.fail("kickoff_blocked", "The team or essential requirements are incomplete.",
                          missing_requirements=state["missing_requirements"], team_ready=state["team_ready"])
            if self.one("SELECT 1 FROM requests WHERE group_id=? AND state IN ('pending','responded')", (g["id"],)):
                self.fail("unresolved_requests", "Resolve or explicitly cancel outstanding kickoff questions first.")
            self.db.execute("UPDATE projects SET phase='working' WHERE group_id=?", (g["id"],))
            self.post(g["id"], agent, "Project started. Use sync at work boundaries; negotiate within the shared autonomy policy. Only the initiator delivers the final result to the user.", kind="decision")
        return {"started": True, "coordination": self.coordination(g["id"], agent)}

    def require_working(self, gid, agent=None):
        project = self.project(gid)
        if project and project["phase"] != "working":
            self.fail("kickoff_required", "The initiator must complete intake and kickoff before project task/file mutations.")
        if project and agent:
            runtime = self.one("SELECT * FROM member_runtime WHERE group_id=? AND agent_id=?", (gid, agent)) or {}
            if (time.time() - runtime.get("last_poll_at", 0) > POLL_SECONDS or
                    runtime.get("seen_revision", 0) < project["revision"] or self.unread_count(agent, gid)):
                self.fail("sync_required", "Sync this project, read the current brief and process/ack its inbox before claiming files/tasks or completing work.")

    def invalidate_completion(self, gid):
        self.db.execute("UPDATE member_runtime SET state='working' WHERE group_id=? AND state='ready_to_finish'", (gid,))

    def related_requests(self, agent, gid=None, include_text=True, now=None):
        select = (f"SELECT r.*,m.text,m.kind FROM {REQUESTS_VIEW} r JOIN messages m ON m.id=r.message_id " if include_text else
                  f"SELECT r.message_id,r.group_id,r.requester,r.recipient,r.state,r.response_id,r.due_at FROM {REQUESTS_VIEW} r ")
        where = "WHERE r.state IN ('pending','responded') AND (r.requester=? OR r.recipient=?)"
        params = [agent, agent]
        if gid is not None:
            where += " AND r.group_id=?"
            params.append(gid)
        rows = self.rows(select + where + " ORDER BY r.message_id", params)
        now = time.time() if now is None else now
        for row in rows:
            row["overdue"] = row["state"] == "pending" and row["due_at"] <= now
        return rows

    def request_close(self, agent, message, note, state="resolved"):
        with self.tx():
            self.agent(agent)
            request = self.one(f"SELECT * FROM {REQUESTS_VIEW} WHERE message_id=? AND requester=?", (message, agent))
            if not request:
                self.fail("not_requester", "Only the request's sender may resolve or cancel it.")
            if request["state"] in ("resolved", "cancelled"):
                return {"request": request, "already_closed": True}
            if state == "resolved" and request["state"] != "responded":
                self.fail("no_response", "Ack is not a reply. Wait for an actual reply, or explicitly cancel with a reason.")
            self.db.execute("UPDATE requests SET state=?,response_id=?,resolution=?,closed_at=? WHERE message_id=?",
                            (state, request["response_id"], note, self.stamp(), message))
        return {"request": self.one("SELECT * FROM requests WHERE message_id=?", (message,))}

    def task_cancel(self, agent, task, note):
        with self.tx():
            row = self.task_row(agent, task)
            g = self.group(row["group_id"], agent)
            if agent not in (row["created_by"], g["created_by"]):
                self.fail("not_task_creator", "Only the task creator or group initiator may cancel it.")
            if row["state"] == "done":
                self.fail("task_done", "Do not rewrite completed work as cancelled.")
            if row["state"] == "claimed" and row["expires_at"] > time.time():
                self.fail("live_owner", "Ask the current owner to release the task before cancelling it.")
            self.db.execute("UPDATE tasks SET state='cancelled',lease_token=NULL,expires_at=NULL,result=?,updated_at=? WHERE id=?",
                            (note, self.stamp(), task))
            self.post(row["group_id"], agent, json.dumps({"event": "task_cancelled", "task": task, "note": note}, ensure_ascii=False), kind="task")
        return self.public_task(self.one("SELECT * FROM tasks WHERE id=?", (task,)))

    def coordination(self, gid, agent, include_intake=True, now=None):
        project = self.project(gid) if include_intake else self.one(
            "SELECT phase,brief,revision,'{}' AS intake,final_report FROM projects WHERE group_id=?", (gid,))
        if not project:
            return {"mode": "chat", "phase": "chat", "delivery_owner": self.group(gid)["created_by"]}
        roster = self.rows("SELECT r.*,a.name,a.harness,x.state,x.heartbeat_at,x.last_poll_at,x.summary,x.next_action "
                           "FROM roster r LEFT JOIN agents a ON a.id=r.agent_id LEFT JOIN member_runtime x "
                           "ON x.group_id=r.group_id AND x.agent_id=r.agent_id WHERE r.group_id=? ORDER BY r.role", (gid,))
        now = time.time() if now is None else now
        for row in roster:
            row["stale"] = row["agent_id"] is not None and now - (row["heartbeat_at"] or 0) >= STALE_SECONDS
            row["inbox_poll_overdue"] = row["agent_id"] is not None and now - (row["last_poll_at"] or 0) >= POLL_SECONDS
        brief = json.loads(project["brief"])
        missing = [key for key in QUESTIONS if not brief.get(key, {}).get("value", "").strip()]
        creator = self.group(gid)["created_by"]
        return {"mode": "project", "phase": project["phase"], "initiator": creator, "delivery_owner": creator,
                "you_are_initiator": agent == creator, "roster": roster,
                "team_ready": bool(roster) and all(r["agent_id"] and r["ready_at"] and not r["stale"] for r in roster),
                "brief": brief, "brief_revision": project["revision"], "missing_requirements": missing,
                "intake": json.loads(project["intake"]), "final_report": json.loads(project["final_report"]),
                "presence_note": "stale means no recent bridge call; it does not prove the process has stopped"}

    def attention(self, agent, compact=False, exclude_group=None):
        inbox = self.rows("SELECT m.group_id,count(*) AS unacked,min(m.id) AS oldest_message FROM deliveries d "
                          "JOIN messages m ON m.id=d.message_id WHERE d.agent_id=? AND d.acked_at IS NULL GROUP BY m.group_id", (agent,))
        requests = self.related_requests(agent, include_text=False)
        ongoing = self.rows("SELECT p.group_id,p.phase,x.state,x.last_poll_at FROM projects p JOIN members m ON m.group_id=p.group_id "
                            "LEFT JOIN member_runtime x ON x.group_id=m.group_id AND x.agent_id=m.agent_id "
                            "WHERE m.agent_id=? AND p.phase!='completed'", (agent,))
        overdue = [r["group_id"] for r in ongoing if r["group_id"] != exclude_group and time.time() - (r["last_poll_at"] or 0) > POLL_SECONDS]
        if compact:
            alerts = {"inboxes": [r for r in inbox if r["group_id"] != exclude_group], "poll_overdue_groups": overdue,
                      "requests": [{"group_id": r["group_id"], "message_id": r["message_id"], "state": r["state"],
                                    "action": "reply" if r["recipient"] == agent else ("review" if r["state"] == "responded" else "await_reply")}
                                   for r in requests if r["group_id"] != exclude_group and
                                   (r["requester"] == agent or r["state"] == "pending")]}
            return {key: value for key, value in alerts.items() if value}
        own_leases = self.one("SELECT count(*) AS n FROM tasks WHERE owner=? AND state='claimed' AND expires_at>?", (agent, time.time()))["n"]
        return {"unacked": sum(r["unacked"] for r in inbox), "inboxes": inbox,
                "requests_waiting_on_you": [r["message_id"] for r in requests if r["recipient"] == agent and r["state"] == "pending"],
                "requests_you_must_close": [r["message_id"] for r in requests if r["requester"] == agent],
                "poll_overdue_groups": overdue, "ongoing_projects": ongoing, "owned_live_tasks": own_leases,
                "next": "sync the relevant group; ack is not a substantive response; checkpoint before ending a turn",
                "wake_capability": "opt-in via wake.py; check scheduler status"}

    def unread_count(self, agent, gid):
        return self.one("SELECT count(*) AS n FROM deliveries d JOIN messages m ON m.id=d.message_id "
                        "WHERE d.agent_id=? AND m.group_id=? AND d.acked_at IS NULL", (agent, gid))["n"]

    def obligations(self, agent, gid):
        unread = self.unread_count(agent, gid)
        requests = self.related_requests(agent, gid, include_text=False)
        blocking_requests = [r["message_id"] for r in requests if r["requester"] == agent or r["state"] == "pending"]
        tasks = self.rows("SELECT id,state,expires_at FROM tasks WHERE group_id=? AND owner=? AND state='claimed'", (gid, agent))
        locks = self.rows("SELECT path,expires_at FROM locks WHERE group_id=? AND owner=? AND expires_at>?", (gid, agent, time.time()))
        return {"unacked": unread, "open_requests": blocking_requests, "claimed_tasks": tasks, "live_locks": locks}

    def end_check(self, agent, gid):
        state = self.one("SELECT * FROM member_runtime WHERE group_id=? AND agent_id=?", (gid, agent)) or {}
        obligations = self.obligations(agent, gid)
        reasons = [key for key, value in obligations.items() if value]
        project = self.one("SELECT phase FROM projects WHERE group_id=?", (gid,))
        if project and project["phase"] != "completed":
            reasons.append("project_not_finalized_by_initiator")
        # These are durable yields, explicitly distinct from declaring work complete.
        yield_reason = state.get("state") in ("paused", "waiting_user")
        if yield_reason and state.get("summary") and state.get("next_action") and not obligations["claimed_tasks"] and not obligations["live_locks"]:
            return {"can_end_turn": True, "project_complete": False, "yield_only": True, "remaining": reasons,
                    "resume": "sync with the same agent ID; automatic wake requires an authorized local scheduler"}
        return {"can_end_turn": not reasons, "project_complete": bool(project and project["phase"] == "completed"),
                "yield_only": False, "remaining": reasons, "obligations": obligations,
                "next": "process inbox, respond/close requests, work or wait via sync; only initiator calls finish" if reasons else "initiator delivers to user; members may end"}

    def checkpoint(self, agent, group, state, summary, next_action):
        if not summary.strip() or not next_action.strip():
            self.fail("checkpoint_required", "Save meaningful progress and an executable next action before yielding.")
        with self.tx():
            g = self.group(group, agent)
            self.ensure_runtime(g["id"], agent)
            if state == "waiting_user" and g["created_by"] != agent:
                self.fail("not_initiator", "Send questions to the initiator. Collaborators wait via waiting_peer.")
            if state == "ready_to_finish" and any(self.obligations(agent, g["id"]).values()):
                self.fail("work_remaining", "Process unread mail and outstanding obligations before declaring your part ready.",
                          obligations=self.obligations(agent, g["id"]))
            self.db.execute("UPDATE member_runtime SET state=?,summary=?,next_action=?,checkpoint_at=?,heartbeat_at=? "
                            "WHERE group_id=? AND agent_id=?", (state, summary, next_action, time.time(), time.time(), g["id"], agent))
        return {"checkpoint_saved": True, **self.end_check(agent, g["id"])}

    def sync(self, agent, group, wait=0, limit=50, compact=False, cursor=None, ack_ids=None):
        if compact or cursor or ack_ids:
            from compact import compact_sync
            return compact_sync(self, agent, group, cursor, wait, limit, ack_ids)
        if wait > 30:
            self.fail("invalid_argument", "Full sync waits up to 30 seconds; compact sync supports up to 60.")
        g = self.group(group, agent)
        self.ensure_runtime(g["id"], agent)
        # Never hold a write transaction while waiting for peers.
        inbox = self.recv(agent, group, wait, limit)
        project = self.project(g["id"])
        self.db.execute("UPDATE member_runtime SET heartbeat_at=?,last_poll_at=?,seen_revision=? WHERE group_id=? AND agent_id=?",
                        (time.time(), time.time(), project["revision"] if project else 0, g["id"], agent))
        tasks = self.rows("SELECT * FROM tasks WHERE group_id=? AND owner=? AND state='claimed'", (g["id"], agent))
        locks = self.rows("SELECT * FROM locks WHERE group_id=? AND owner=? AND expires_at>?", (g["id"], agent, time.time()))
        for task in tasks:
            task["lease_expired"] = task["expires_at"] <= time.time()
            if task["lease_expired"]:
                task.pop("lease_token", None)
        active_expiry = [x["expires_at"] for x in tasks if not x["lease_expired"]] + [x["expires_at"] for x in locks]
        return {**inbox, "board": self.status(agent, group), "requests": self.related_requests(agent, g["id"]),
                "resume": {"checkpoint": self.one("SELECT * FROM member_runtime WHERE group_id=? AND agent_id=?", (g["id"], agent)),
                           "my_task_leases": tasks, "my_file_leases": locks},
                "renew_soon": any(expiry - time.time() < 120 for expiry in active_expiry),
                "end_check": self.end_check(agent, g["id"])}

    def finish(self, agent, group, summary, verification):
        if not summary.strip() or not verification.strip():
            self.fail("delivery_evidence_required", "Provide a real final summary and acceptance evidence.")
        with self.tx():
            g = self.initiator(agent, group)
            project = self.project(g["id"])
            if project["phase"] == "completed":
                return {"completed": True, "already_finalized": True, "delivery_owner": agent,
                        "report": json.loads(project["final_report"])}
            if project["phase"] != "working":
                self.fail("not_started", "Kick off the project before finalizing it.")
            reasons = {}
            tasks = self.rows("SELECT id,state FROM tasks WHERE group_id=? AND state NOT IN ('done','cancelled')", (g["id"],))
            requests = self.rows(f"SELECT message_id,state FROM {REQUESTS_VIEW} WHERE group_id=? AND state IN ('pending','responded')", (g["id"],))
            locks = self.rows("SELECT path,owner FROM locks WHERE group_id=? AND expires_at>?", (g["id"], time.time()))
            roster = self.coordination(g["id"], agent)["roster"]
            waiting = [r["role"] for r in roster if not r["agent_id"] or not r["ready_at"] or
                       (r["agent_id"] != agent and r["state"] != "ready_to_finish")]
            unread = [r["agent_id"] for r in roster if r["agent_id"] and self.obligations(r["agent_id"], g["id"])["unacked"]]
            for key, value in (("unfinished_tasks", tasks), ("open_requests", requests), ("live_locks", locks),
                               ("members_not_ready", waiting), ("unread_inboxes", unread)):
                if value:
                    reasons[key] = value
            if reasons:
                self.fail("finish_blocked", "The project still has obligations; nobody should report final completion yet.", blockers=reasons)
            report = {"summary": summary, "verification": verification, "prepared_by": agent, "prepared_at": self.stamp(),
                      "user_delivery": "The initiator must deliver this result in their user-facing conversation; the bridge does not send it to the user."}
            self.db.execute("UPDATE projects SET phase='completed',final_report=? WHERE group_id=?", (json.dumps(report, ensure_ascii=False), g["id"]))
            self.post(g["id"], agent, json.dumps({"event": "project_finalized", **report}, ensure_ascii=False), kind="result")
        return {"completed": True, "delivery_owner": agent, "deliver_to_user_now": True, "report": report}
