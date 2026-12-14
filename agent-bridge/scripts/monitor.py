#!/usr/bin/env python3
"""Agent Bridge local read-only monitor. No Bridge import, migration, ack or heartbeat."""
from __future__ import annotations
import argparse
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from coordination import REQUESTS_VIEW

VERSION = "1.0.1"
SERVICE = "agent-bridge-monitor"
ASSETS = Path(__file__).resolve().parent.parent / "assets" / "monitor"
KINDS = {"chat", "question", "proposal", "decision", "status", "result", "task"}


class MonitorError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def home_path(value=None):
    config_file = Path(__file__).resolve().parent.parent / "local.json"
    config = json.loads(config_file.read_text(encoding="utf-8-sig")) if config_file.exists() else {}
    return Path(value or os.environ.get("AGENT_BRIDGE_HOME") or config.get("home") or Path.home() / ".agent-bridge").expanduser().resolve()


def number(value, default=0, low=0, high=2**63-1):
    if value is None:
        return default
    if not str(value).isascii() or not str(value).isdigit() or not low <= int(value) <= high:
        raise MonitorError("Invalid numeric parameter")
    return int(value)


def parse_json(value, fallback):
    try:
        return json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


class ReadOnlyStore:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.database = self.home / "bridge.sqlite3"
        if not self.database.is_file():
            raise MonitorError("Message database does not exist. Start Agent Bridge first, or check --home.", 503)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=1, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA busy_timeout=1000")
            db.execute("BEGIN")  # Short, consistent WAL snapshot; never BEGIN IMMEDIATE.
            yield db
        finally:
            if db.in_transaction:
                db.rollback()
            db.close()

    def tables(self, db):
        return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def groups(self, db, tables):
        groups = rows(db, "SELECT g.*,(SELECT count(*) FROM members z WHERE z.group_id=g.id) AS member_count,"
                      "(SELECT count(*) FROM messages z WHERE z.group_id=g.id) AS message_count,"
                      "(SELECT max(id) FROM messages z WHERE z.group_id=g.id) AS last_message_id,"
                      "(SELECT count(*) FROM tasks z WHERE z.group_id=g.id AND z.state NOT IN ('done','cancelled')) AS open_tasks "
                      "FROM groups g ORDER BY g.id DESC")
        projects = {r["group_id"]: r for r in rows(db, "SELECT group_id,phase FROM projects")} if "projects" in tables else {}
        for g in groups:
            g["code"] = f"G{g['id']:06d}"
            g["mode"] = "project" if g["id"] in projects else "chat"
            g["phase"] = projects.get(g["id"], {}).get("phase", "chat")
            last = rows(db, "SELECT m.created_at,substr(m.text,1,180) AS text,a.name FROM messages m "
                        "JOIN agents a ON a.id=m.sender WHERE m.id=?", (g["last_message_id"],))
            g["last_message"] = last[0] if last else None
        groups.sort(key=lambda g: (g["status"] == "active", g["last_message_id"] or 0, g["id"]), reverse=True)
        return groups

    def detail(self, db, tables, g):
        gid = g["id"]
        members = rows(db, "SELECT a.id,a.name,a.harness,a.last_seen_at,m.joined_at FROM members m "
                       "JOIN agents a ON a.id=m.agent_id WHERE m.group_id=? ORDER BY m.joined_at", (gid,))
        runtimes = {r["agent_id"]: r for r in rows(db, "SELECT * FROM member_runtime WHERE group_id=?", (gid,))} if "member_runtime" in tables else {}
        roster = rows(db, "SELECT role,agent_id,ready_at FROM roster WHERE group_id=?", (gid,)) if "roster" in tables else []
        for member in members:
            member["runtime"] = runtimes.get(member["id"])
            member["role"] = next((r["role"] for r in roster if r["agent_id"] == member["id"]), None)
            member["unacked"] = db.execute("SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id "
                                            "WHERE d.agent_id=? AND m.group_id=? AND d.acked_at IS NULL", (member["id"], gid)).fetchone()[0]
        tasks = rows(db, "SELECT id,group_id,title,detail,created_by,state,owner,expires_at,result,created_at,updated_at FROM tasks WHERE group_id=? ORDER BY id", (gid,))
        locks = rows(db, "SELECT path,group_id,owner,expires_at FROM locks WHERE group_id=? AND expires_at>? ORDER BY path", (gid, time.time()))
        requests = rows(db, f"SELECT r.*,substr(m.text,1,1600) AS text FROM {REQUESTS_VIEW} r JOIN messages m ON m.id=r.message_id "
                        "WHERE r.group_id=? AND r.state IN ('pending','responded') ORDER BY r.message_id", (gid,)) if "requests" in tables else []
        project_rows = rows(db, "SELECT * FROM projects WHERE group_id=?", (gid,)) if "projects" in tables else []
        project = project_rows[0] if project_rows else None
        if project:
            for key in ("brief", "intake", "final_report"):
                project[key] = parse_json(project.get(key), {})
        return {"group": g, "members": members, "roster": roster, "tasks": tasks, "locks": locks,
                "requests": requests, "project": project}

    def receipts(self, db, gid, ids):
        if not ids:
            return {}
        result = {str(i): [] for i in ids}
        placeholders = ",".join("?" for _ in ids)
        records = rows(db, f"SELECT d.message_id,d.agent_id,d.acked_at,a.name FROM deliveries d JOIN agents a ON a.id=d.agent_id "
                       f"JOIN messages m ON m.id=d.message_id WHERE m.group_id=? AND d.message_id IN ({placeholders}) ORDER BY d.agent_id", (gid, *ids))
        for record in records:
            result[str(record.pop("message_id"))].append(record)
        return result

    def messages(self, db, tables, gid, params):
        limit = number(params.get("limit"), 100, 1, 200)
        after = number(params.get("after"), None)
        before = number(params.get("before"), None)
        if after is not None and before is not None:
            raise MonitorError("Choose after or before")
        query = params.get("q", "").strip()
        kind = params.get("kind", "")
        if len(query) > 200 or (kind and kind not in KINDS):
            raise MonitorError("Invalid search filter")
        where, args = ["m.group_id=?"], [gid]
        if query:
            where.append("instr(lower(m.text),lower(?))>0")
            args.append(query)
        if kind:
            where.append("m.kind=?")
            args.append(kind)
        base_where, base_args = list(where), list(args)
        if after is not None:
            where.append("m.id>?")
            args.append(after)
        if before is not None:
            where.append("m.id<?")
            args.append(before)
        direction = "ASC" if after is not None else "DESC"
        sql = "SELECT m.id,m.group_id,m.sender,m.recipient,m.kind,m.text,m.reply_to,m.created_at,a.name AS sender_name,a.harness AS sender_harness," \
              "b.name AS recipient_name,substr(p.text,1,220) AS reply_text,c.name AS reply_sender " \
              "FROM messages m JOIN agents a ON a.id=m.sender LEFT JOIN agents b ON b.id=m.recipient " \
              "LEFT JOIN messages p ON p.id=m.reply_to LEFT JOIN agents c ON c.id=p.sender WHERE " + " AND ".join(where) + f" ORDER BY m.id {direction} LIMIT ?"
        items = rows(db, sql, (*args, limit + 1))
        has_extra = len(items) > limit
        items = items[:limit]
        if after is None:
            items.reverse()
        receipt_map = self.receipts(db, gid, [m["id"] for m in items])
        tracked = {r["message_id"]: r for r in rows(db, f"SELECT message_id,state,due_at,response_id FROM {REQUESTS_VIEW} WHERE group_id=?", (gid,))} if "requests" in tables else {}
        for item in items:
            item["receipts"] = receipt_map.get(str(item["id"]), [])
            item["request"] = tracked.get(item["id"])
        max_id = db.execute("SELECT COALESCE(max(id),0) FROM messages WHERE group_id=?", (gid,)).fetchone()[0]
        cursor = items[-1]["id"] if after is not None and has_extra else max_id
        oldest = items[0]["id"] if items else None
        has_older = bool(db.execute("SELECT 1 FROM messages m WHERE " + " AND ".join(base_where) + " AND m.id<? LIMIT 1",
                                    (*base_args, oldest)).fetchone()) if oldest else False
        return {"items": items, "cursor": cursor, "has_more_new": has_extra if after is not None else False,
                "has_older": has_older, "oldest_id": oldest}

    def snapshot(self, params):
        with self.connect() as db:
            tables = self.tables(db)
            if not {"groups", "agents", "members", "messages", "deliveries", "tasks", "locks"}.issubset(tables):
                raise MonitorError("This database is not an initialized Agent Bridge store.", 503)
            groups = self.groups(db, tables)
            selected = number(params.get("group"), groups[0]["id"] if groups else 0)
            g = next((x for x in groups if x["id"] == selected), None)
            if selected and not g:
                raise MonitorError("Group not found", 404)
            watch_parts = params.get("watch", "").split(",") if params.get("watch") else []
            if len(watch_parts) > 500:
                raise MonitorError("Too many watched messages")
            watched = list(dict.fromkeys(number(x, low=1) for x in watch_parts))
            if g and {"wake_rules","wake_control","wake_log"}.issubset(tables):
                g["wake"] = dict(db.execute("""SELECT paused,
                    (SELECT coalesce(sum(remaining),0) FROM wake_rules WHERE gid=? AND expires>?) AS remaining,
                    (SELECT count(DISTINCT batch) FROM wake_log WHERE gid=? AND result='running') AS busy
                    FROM wake_control""",(selected,time.time(),selected)).fetchone())
            if g and "wake_modes" in tables and "wake" in g:
                g["wake"]["modes"] = [r[0] for r in db.execute(
                    "SELECT DISTINCT mode FROM wake_modes JOIN wake_rules USING(gid,target,sender) "
                    "WHERE gid=? AND expires>? AND remaining>0 ORDER BY mode",(selected,time.time()))]
            return {"groups": groups, "selected": self.detail(db, tables, g) if g else None,
                    "messages": self.messages(db, tables, selected, params) if g else {"items": [], "cursor": 0, "has_older": False},
                    "receipt_updates": self.receipts(db, selected, watched) if g else {},
                    "request_updates": rows(db, f"SELECT message_id,state,due_at,response_id FROM {REQUESTS_VIEW} WHERE group_id=?", (selected,)) if g and "requests" in tables else [],
                    "server_time": time.time(), "readonly": True, "schema_version": db.execute("PRAGMA user_version").fetchone()[0]}

    def history(self, params):
        gid = number(params.get("group"), low=1)
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
                raise MonitorError("Group not found", 404)
            return self.messages(db, self.tables(db), gid, params)


class MonitorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, store, token=None, instance=None):
        self.store = store
        self.token = token or secrets.token_urlsafe(32)
        self.instance = instance or secrets.token_hex(12)
        super().__init__(address, MonitorHandler)


class MonitorHandler(BaseHTTPRequestHandler):
    server_version = "AgentBridgeMonitor/1.0"

    def log_message(self, format, *args):
        pass  # Do not log message queries or content.

    def allowed_request(self):
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        return host in allowed and (not origin or origin in {"http://" + h for h in allowed}) and self.headers.get("Sec-Fetch-Site") != "cross-site"

    def send_bytes(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, status, value):
        self.send_bytes(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        if not self.allowed_request():
            self.json(403, {"error": "Local same-origin access only"})
            return
        try:
            parsed = urlsplit(self.path)
            params = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            if parsed.path == "/api/health":
                self.json(200, {"service": SERVICE, "version": VERSION, "instance": self.server.instance, "readonly": True})
            elif parsed.path == "/api/snapshot":
                self.json(200, self.server.store.snapshot(params))
            elif parsed.path == "/api/messages":
                self.json(200, self.server.store.history(params))
            elif parsed.path in ("/", "/index.html", "/app.js", "/app.css", "/favicon.svg"):
                path = ASSETS / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
                if not path.is_file():
                    raise MonitorError("Asset not found", 404)
                content_type = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}[path.suffix]
                self.send_bytes(200, path.read_bytes(), content_type + "; charset=utf-8")
            else:
                self.json(404, {"error": "Not found"})
        except MonitorError as exc:
            self.json(exc.status, {"error": str(exc)})
        except sqlite3.DatabaseError:
            self.json(503, {"error": "Message store is temporarily busy or unavailable; reconnecting will retry."})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError):
            self.json(500, {"error": "Unable to read monitor data"})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        # Local launcher only. This control never writes the message database.
        if not self.allowed_request() or self.path != "/api/shutdown" or not secrets.compare_digest(self.headers.get("X-Monitor-Token", ""), self.server.token):
            self.json(405, {"error": "The monitor does not provide message or collaboration write operations"})
            return
        self.json(200, {"stopping": True})
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def state_path(home):
    return home / "monitor-state.json"


def running_state(home):
    try:
        state = json.loads(state_path(home).read_text(encoding="utf-8"))
        url = urlsplit(state["url"])
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
            return None
        with urlopen(state["url"] + "/api/health", timeout=1) as response:
            health = json.load(response)
        return state if health.get("service") == SERVICE and health.get("instance") == state.get("instance") else None
    except (OSError, ValueError, KeyError, URLError):
        return None


@contextlib.contextmanager
def instance_lock(home):
    handle = (home / ".monitor.lock").open("a+b")
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise MonitorError("A monitor for this data directory is already running") from None
        yield
    finally:
        handle.close()


def serve(home, port):
    store = ReadOnlyStore(home)
    with instance_lock(home):
        try:
            server = MonitorServer(("127.0.0.1", port), store)
        except OSError:
            if port == 0:
                raise
            server = MonitorServer(("127.0.0.1", 0), store)
        state = {"url": f"http://127.0.0.1:{server.server_address[1]}", "pid": os.getpid(),
                 "instance": server.instance, "token": server.token, "started_at": time.time(), "home": str(home)}
        temporary = home / (".monitor-state-" + server.instance + ".json")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        if os.name != "nt":
            temporary.chmod(0o600)
        os.replace(temporary, state_path(home))
        print(json.dumps({"ok": True, "url": state["url"], "readonly": True}), flush=True)
        try:
            server.serve_forever(poll_interval=0.25)
        finally:
            server.server_close()
            try:
                current = json.loads(state_path(home).read_text(encoding="utf-8"))
                if current.get("instance") == server.instance:
                    state_path(home).unlink()
            except (OSError, ValueError):
                pass


def start(home, port):
    ReadOnlyStore(home)  # Validate without creating/migrating a database.
    current = running_state(home)
    if current:
        return {"ok": True, "url": current["url"], "pid": current["pid"], "already_running": True, "readonly": True}
    command = [sys.executable, str(Path(__file__).resolve()), "--home", str(home), "--port", str(port), "serve"]
    options = {"stdin": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    with (home / "monitor.log").open("ab") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log, **options)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        state = running_state(home)
        if state:
            return {"ok": True, "url": state["url"], "pid": state["pid"], "readonly": True}
        if process.poll() is not None:
            raise MonitorError("Monitor did not start; inspect monitor.log in the data directory", 503)
        time.sleep(0.15)
    raise MonitorError("Monitor startup timed out; inspect monitor.log", 503)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", help="Shared Agent Bridge data directory")
    parser.add_argument("--port", type=int, default=8765, help="Preferred loopback port; if occupied, use a free port")
    parser.add_argument("action", nargs="?", choices=["open", "start", "serve", "status", "stop"], default="start")
    args = parser.parse_args()
    try:
        if not 0 <= args.port <= 65535:
            raise MonitorError("Invalid port")
        home = home_path(args.home)
        if args.action == "serve":
            serve(home, args.port)
            return 0
        if args.action in ("start", "open"):
            result = start(home, args.port)
            if args.action == "open":
                result["browser_opened"] = webbrowser.open(result["url"])
        else:
            state = running_state(home)
            if args.action == "status":
                result = {"ok": True, "running": bool(state), "url": state["url"] if state else None, "readonly": True}
            elif not state:
                result = {"ok": True, "stopped": True, "already_stopped": True}
            else:
                req = Request(state["url"] + "/api/shutdown", data=b"", headers={"X-Monitor-Token": state["token"]}, method="POST")
                with urlopen(req, timeout=3) as response:
                    result = {"ok": True, **json.load(response)}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (MonitorError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
