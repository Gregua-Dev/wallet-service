import hmac
import json
import os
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
TARGET = os.environ["WEBHOOK_URL"]
assert TOKEN and SECRET
with closing(sqlite3.connect(PATH)) as db:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(
            id TEXT PRIMARY KEY, key TEXT UNIQUE, amount INTEGER, outcome TEXT);
        CREATE TABLE IF NOT EXISTS events(
            id TEXT PRIMARY KEY, session TEXT, body TEXT, diagnostic INTEGER);
    """)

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
        with urllib.request.urlopen(request, timeout=4) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return "unreachable"


class Checkout(BaseHTTPRequestHandler):
    def respond(self, status, value, mime="application/json"):
        raw = (json.dumps(value) if mime == "application/json" else value).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        with closing(sqlite3.connect(PATH)) as db:
            row = db.execute("SELECT amount,outcome FROM sessions WHERE id=?",
                             (self.path.removeprefix("/checkout/"),)).fetchone()
        if not row:
            return self.respond(404, "unknown session")
        amount, state = row
        self.respond(200, f"""<!doctype html><meta charset=utf-8>
            <title>Demo Checkout</title><h1>Demo Checkout</h1>
            <p>USD {amount / 100:.2f} · {state}</p>
            <p>Demo only. Operator confirms payment independently.</p>
            <button onclick="location.reload()">Refresh status</button>""", "text/html")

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
                db.execute("INSERT OR IGNORE INTO sessions VALUES (?,?,?,'pending')",
                           ("cs_" + uuid.uuid4().hex, key, amount))
                sid, saved, outcome = db.execute(
                    "SELECT id,amount,outcome FROM sessions WHERE key=?", (key,)).fetchone()
                db.commit()
                if saved != amount:
                    return self.respond(409, "amount conflict")
                return self.respond(200, dict(id=sid, amount_total=amount, currency="usd",
                    url="http://localhost:8090/checkout/" + sid,
                    payment_status="paid" if outcome == "success" else "unpaid"))

            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                       ("Bearer " + TOKEN).encode()):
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
                db.execute("INSERT INTO events VALUES (?,?,?,?)",
                           (payload["id"], sid, body, diagnostic))
            db.commit()
        self.respond(200, dict(event=payload, outcome=state, contradiction=bool(diagnostic),
                               webhook_status=deliver(body)))


ThreadingHTTPServer(("0.0.0.0", 8090), Checkout).serve_forever()
