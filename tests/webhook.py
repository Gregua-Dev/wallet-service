"""HTTP scenarios and database assertions for the isolated tests/webhook.sh stack."""
import concurrent.futures
import hashlib
import hmac
import json
import os
import subprocess
import time
import urllib.request
import uuid

api = os.environ["TEST_URL"] + "/api"
mock = os.environ["MOCK_URL"]


def sql(statement):
    return subprocess.check_output([
        "docker", "compose", "exec", "-T", "db", "sh", "-c",
        'psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    ], input=statement, text=True).strip()


def request(url, data=None, key="", token="demo-wallet-one", expected=200):
    headers = {"Authorization": "Bearer " + token, "Idempotency-Key": key,
               "Content-Type": "application/json"}
    raw = None if data is None else json.dumps(data).encode()
    try:
        response = urllib.request.urlopen(urllib.request.Request(url, raw, headers), timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        assert response.status == expected, (url, response.status, response.read())
        return json.load(response)


def create(key=None):
    return request(api + "/topups", {"amount_cents": 750}, key or str(uuid.uuid4()))


def resolve(session, action, event=None, status=200):
    result = request(mock + "/operator/" + session + "/" + action,
                     {"event_id": event} if event else {}, token="demo-operator")
    assert result["webhook_status"] == status, result
    return result["event"]


def signed(payload, expected=200, offset=0, tamper=False):
    raw = json.dumps(payload, indent=2).encode()
    ts = str(int(time.time()) + offset)
    digest = hmac.new(os.environ["MOCK_WEBHOOK_SECRET"].encode(),
                      ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    headers = {"Stripe-Signature": f"t={ts},v1={digest}", "Content-Type": "application/json"}
    req = urllib.request.Request(api + "/webhooks/stripe", raw + (b" " if tamper else b""), headers)
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        assert response.status == expected, (response.status, response.read())
        return json.load(response)["code"]


def check(topup, status, balance):
    assert request(api + "/topups/" + topup["id"])["status"] == status
    assert request(api + "/wallet")["balance_cents"] == balance
    print(status, "balance", balance)


pending = create()
sid = pending["provider_session_id"]
check(pending, "PENDING", 1250)
obj = dict(id=sid, currency="usd", amount_total=750, payment_status="paid", user_id=2)
payload = dict(id="evt_test", type="checkout.session.completed", data=dict(object=obj))
for offset in [-600, 600]:
    assert signed(payload, 400, offset) == "INVALID_SIGNATURE"
assert signed(payload, 400, tamper=True) == "INVALID_SIGNATURE"
for patch in [dict(currency="eur"), dict(amount_total=749), dict(amount_total=True),
              dict(payment_status="unknown")]:
    signed(dict(payload, data=dict(object=dict(obj, **patch))), 400)
signed(dict(payload, type="other"), 400)
signed([], 400)
assert sql("SELECT count(*) FROM webhook_events WHERE provider_event_id='evt_test'") == "0"
check(pending, "PENDING", 1250)
print("signature, timestamp, payload and mismatch checks passed")

with concurrent.futures.ThreadPoolExecutor(8) as pool:
    results = list(pool.map(lambda i: signed(dict(payload, id=f"evt_parallel_{i % 4}")), range(12)))
assert results == ["ACCEPTED"] * 12
check(pending, "SUCCEEDED", 2000)
resolve(sid, "success")
assert signed(resolve(sid, "contradiction")) == "TERMINAL_CONFLICT"
check(pending, "SUCCEEDED", 2000)

failed = create()
failure = resolve(failed["provider_session_id"], "failure")
check(failed, "FAILED", 2000)
assert signed(resolve(failed["provider_session_id"], "contradiction")) == "TERMINAL_CONFLICT"
check(failed, "FAILED", 2000)
assert signed(dict(payload, id=failure["id"]), 409) == "EVENT_ID_CONFLICT"

# Pause between the two wallet commits by preparing the first commit as a fixture.
key = str(uuid.uuid4())
uid = sql(f"INSERT INTO topups(user_id,request_key,amount_cents) VALUES(1,'{key}',750) RETURNING id")
session = request(mock + "/v1/checkout/sessions", {"amount_total": 750, "currency": "usd"}, uid)
def last_delivery():
    sessions = request(mock + "/operator/sessions", token="demo-operator")
    current = next(item for item in sessions if item["id"] == session["id"])
    assert current["outcome"] == "success"
    return next(event["last_delivery"] for event in current["events"] if event["id"] == early["id"])


early = resolve(session["id"], "success", status=503)
assert last_delivery()["status"] == 503
assert sql(f"SELECT count(*) FROM webhook_events WHERE provider_event_id='{early['id']}'") == "0"
linked = create(key)
assert linked["id"] == uid and linked["provider_session_id"] == session["id"]
check(linked, "PENDING", 2000)
assert resolve(session["id"], "redeliver", early["id"]) == early
assert last_delivery()["status"] == 200
check(linked, "SUCCEEDED", 2750)

subprocess.run(["docker", "compose", "restart", "wallet-service", "mock-stripe", "db"], check=True)
subprocess.run(["docker", "compose", "up", "-d", "--wait"], check=True)
# Docker can assign new ephemeral host ports on restart.
def address(service, port):
    host = subprocess.check_output(["docker", "compose", "port", service, port], text=True)
    return "http://" + host.strip()


mock = address("mock-stripe", "8090")
api = address("wallet-service", "8080") + "/api"
assert last_delivery()["status"] == 200  # survived restart
assert resolve(session["id"], "redeliver", early["id"]) == early
resolve(session["id"], "duplicate", early["id"])
check(linked, "SUCCEEDED", 2750)
check(failed, "FAILED", 2750)
print(sql(open("tests/webhook.sql").read()))
