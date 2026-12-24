import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import urllib.request
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATH = "/data/checkout.db"
TOKEN = os.environ["OPERATOR_TOKEN"]
SECRET = os.environ["WEBHOOK_SECRET"].encode()
PUBLIC_URL = os.environ["MOCK_PUBLIC_URL"].rstrip("/")
TARGET = os.environ["WEBHOOK_URL"]
assert TOKEN and SECRET
with closing(sqlite3.connect(PATH)) as db:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(
            id TEXT PRIMARY KEY, key TEXT UNIQUE, amount INTEGER, outcome TEXT);
        CREATE TABLE IF NOT EXISTS events(
            id TEXT PRIMARY KEY, session TEXT, body TEXT, diagnostic INTEGER);
    """)
    if "created_at" not in {row[1] for row in db.execute("PRAGMA table_info(sessions)")}:
        db.execute("ALTER TABLE sessions ADD COLUMN created_at TEXT")

    if "last_delivery" not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
        db.execute("ALTER TABLE events ADD COLUMN last_delivery TEXT")

COMPLETED = "checkout.session.completed"
ASYNC = "checkout.session.async_payment_"


def deliver(body):
    raw = body.encode()
    timestamp = str(int(time.time()))
    digest = hmac.new(SECRET, timestamp.encode() + b"." + raw, "sha256").hexdigest()
    request = urllib.request.Request(TARGET, raw, {
        "Content-Type": "application/json",
        "Stripe-Signature": f"t={timestamp},v1={digest}",
    })
    try:
        response = urllib.request.urlopen(request, timeout=4)
    except urllib.error.HTTPError as error:
        response = error
    except OSError:
        return "unreachable", None

    with response:
        try:
            result = json.loads(response.read(4096))
            code = result.get("code") if isinstance(result, dict) else None
        except (ValueError, OSError):
            code = None
        return response.status, code if isinstance(code, str) else None


class Checkout(BaseHTTPRequestHandler):
    def respond(self, status, value, mime="application/json"):
        raw = (json.dumps(value) if mime == "application/json" else value).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                   ("Bearer " + TOKEN).encode())

    def do_GET(self):
        if self.path == "/operator":
            return self.respond(200, Path("/operator.html").read_text(), "text/html")
        if self.path == "/operator/sessions":
            if not self.authorized():
                return self.respond(403, "operator only")
            with closing(sqlite3.connect(PATH)) as db:
                db.row_factory = sqlite3.Row
                sessions = {}
                for row in db.execute("""
                    SELECT s.id,s.key AS topup_id,s.amount,s.outcome,s.created_at,
                           e.id AS event_id,e.body,e.diagnostic,e.last_delivery
                    FROM sessions s LEFT JOIN events e ON e.session=s.id
                    ORDER BY s.created_at DESC,s.rowid DESC,e.rowid DESC
                """):
                    if row["id"] not in sessions:
                        sessions[row["id"]] = dict(id=row["id"], topup_id=row["topup_id"],
                            amount=row["amount"], outcome=row["outcome"],
                            created_at=row["created_at"], events=[])
                    if row["event_id"]:
                        event = json.loads(row["body"])
                        sessions[row["id"]]["events"].append(dict(id=row["event_id"],
                            type=event["type"], payment_status=event["data"]["object"]["payment_status"],
                            diagnostic=bool(row["diagnostic"]),
                            last_delivery=json.loads(row["last_delivery"]) if row["last_delivery"] else None))
            return self.respond(200, list(sessions.values()))

        with closing(sqlite3.connect(PATH)) as db:
            row = db.execute("SELECT amount,outcome FROM sessions WHERE id=?",
                             (self.path.removeprefix("/checkout/"),)).fetchone()
        if not row:
            return self.respond(404, "unknown session")
        amount, state = row
        self.respond(200, f"""<!doctype html><meta charset=utf-8>
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <style>body{{font:16px system-ui;color:#142639;margin:12vh auto;padding:20px;max-width:420px}}button{{padding:12px;background:#006a59;color:white;border:0;border-radius:8px}}</style>
            <title>Demo Checkout</title><h1>Demo Checkout</h1>
            <p>USD {amount // 100}.{amount % 100:02d} · {state}</p>
            <p>Demo only. Operator confirms payment independently.</p>
            <button onclick="location.reload()">Refresh status</button> <button onclick="history.back()">Вернуться в кошелёк</button>""", "text/html")

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 4096:
                raise ValueError
            data = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.respond(400, "invalid body")
        with closing(sqlite3.connect(PATH)) as db:
            db.execute("BEGIN IMMEDIATE")
            if self.path == "/v1/checkout/sessions":
                key = self.headers.get("Idempotency-Key", "").strip()
                amount = data.get("amount_total")
                if (not key or type(amount) is not int or not 1 <= amount <= 10000000
                        or data.get("currency") != "usd"):
                    return self.respond(400, "invalid session")
                db.execute("""INSERT OR IGNORE INTO sessions(id,key,amount,outcome,created_at)
                              VALUES (?,?,?,'pending',strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
                           ("cs_" + uuid.uuid4().hex, key, amount))
                sid, saved, outcome = db.execute(
                    "SELECT id,amount,outcome FROM sessions WHERE key=?", (key,)).fetchone()
                db.commit()
                if saved != amount:
                    return self.respond(409, "amount conflict")
                return self.respond(200, dict(id=sid, amount_total=amount, currency="usd",
                    url=PUBLIC_URL + "/checkout/" + sid,
                    payment_status="paid" if outcome == "success" else "unpaid"))

            if not self.authorized():
                return self.respond(403, "operator only")
            match = re.fullmatch("/operator/(cs_[a-f0-9]{32})/([a-z-]+)", self.path)
            if not match:
                return self.respond(404, "unknown route")
            sid, action = match.groups()
            row = db.execute("SELECT amount,outcome FROM sessions WHERE id=?", (sid,)).fetchone()
            if not row:
                return self.respond(404, "unknown session")
            amount, state = row
            diagnostic = action == "contradiction"
            if action in ("redeliver", "duplicate"):
                event = db.execute("SELECT body,diagnostic FROM events WHERE session=? AND id=?",
                                   (sid, data.get("event_id"))).fetchone()
                if not event:
                    return self.respond(404, "unknown event")
                body, diagnostic = event
                payload = json.loads(body)
            else:
                if diagnostic:
                    if state == "pending":
                        return self.respond(409, "terminal session required")
                    action = "failure" if state == "success" else "async-success"
                elif state != "pending":
                    return self.respond(409, dict(outcome=state))
                if action not in ("success", "failure", "async-success", "unpaid"):
                    return self.respond(400, "invalid action")
                paid = action in ("success", "async-success")
                if not diagnostic and action != "unpaid":
                    state = "success" if paid else "failure"
                    db.execute("UPDATE sessions SET outcome=? WHERE id=?", (state, sid))
                kind = {"failure": ASYNC + "failed", "async-success": ASYNC + "succeeded"}
                obj = dict(id=sid, amount_total=amount, currency="usd",
                           payment_status="paid" if paid else "unpaid")
                payload = dict(type=kind.get(action, COMPLETED), data=dict(object=obj))
            if action != "redeliver":
                payload["id"] = "evt_" + uuid.uuid4().hex
                body = json.dumps(payload, separators=(",", ":"))
                db.execute("INSERT INTO events(id,session,body,diagnostic) VALUES (?,?,?,?)",
                           (payload["id"], sid, body, diagnostic))
            db.commit()
        # Commit the event before HTTP and record the result only once the attempt finishes.
        status, code = deliver(body)
        delivery = dict(status=status, code=code, at=time.time_ns() // 1000000)
        with closing(sqlite3.connect(PATH)) as db:
            db.execute("UPDATE events SET last_delivery=? WHERE id=?",
                       (json.dumps(delivery), payload["id"]))
            db.commit()
        self.respond(200, dict(event=payload, outcome=state, contradiction=bool(diagnostic),
                               webhook_status=status, last_delivery=delivery))


ThreadingHTTPServer(("0.0.0.0", 8090), Checkout).serve_forever()
