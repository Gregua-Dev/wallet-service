"""Run on a seeded demo stack with default tokens."""
import json
import os
import urllib.request
import uuid

wallet = os.getenv("TEST_URL", "http://localhost:8080") + "/api"
mock = os.getenv("MOCK_URL", "http://localhost:8090")
key = str(uuid.uuid4())


def call(path, data=None, token="demo-wallet-one", expected=200, idem=key):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Idempotency-Key": idem}
    req = urllib.request.Request(path, json.dumps(data).encode() if data is not None else None, headers)
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        assert response.status == expected, (path, response.status, response.read())
        return json.load(response)


url = wallet + "/topups"
amount = {"amount_cents": 1250}
for invalid in [0, -1, 10000001, 1.5, True, "100"]:
    call(url, {"amount_cents": invalid}, expected=400)
before = call(wallet + "/wallet")["balance_cents"]
topup = call(url, amount)
assert topup["status"] == "PENDING" and call(url, amount) == topup
call(url, {"amount_cents": 1}, expected=409)
read = url + "/" + topup["id"]
assert call(read)["created_at"] == topup["created_at"]
history = call(wallet + "/wallet")["topups"]
assert history[0]["id"] == topup["id"] and history[0]["created_at"]
times = [item["created_at"] for item in history if item["created_at"]]
assert times == sorted(times, reverse=True)
call(read, token="demo-wallet-two", expected=404)
provider = mock + "/v1/checkout/sessions"
params = {"currency": "usd", "amount_total": 1250}
sid = topup["provider_session_id"]
assert call(provider, params, idem=topup["id"])["id"] == sid
call(provider, dict(params, amount_total=1), expected=409, idem=topup["id"])
operator = mock + "/operator/" + sid + "/"
call(operator + "success", {}, expected=403)
call(mock + "/operator/sessions", expected=403)


def session():
    sessions = call(mock + "/operator/sessions", token="demo-operator")
    return next(item for item in sessions if item["id"] == sid)


assert session()["topup_id"] == topup["id"] and session()["outcome"] == "pending"


def send(action, data=None):
    result = call(operator + action, data or {}, "demo-operator")
    assert result["webhook_status"] == 200, result
    return result


assert send("unpaid")["outcome"] == "pending"
assert call(read)["status"] == "PENDING"
assert call(wallet + "/wallet")["balance_cents"] == before
paid = send("async-success")["event"]
event = {"event_id": paid["id"]}
assert session()["outcome"] == "success"
events = session()["events"]
assert events[0]["id"] == paid["id"]
assert send("redeliver", event)["event"] == paid
refreshed = session()["events"]
assert [item["id"] for item in refreshed] == [item["id"] for item in events]
assert refreshed[0]["last_delivery"]["status"] == 200
assert refreshed[0]["last_delivery"]["at"] >= events[0]["last_delivery"]["at"]
assert refreshed[1:] == events[1:]
assert send("duplicate", event)["event"]["id"] != paid["id"]
assert send("contradiction")["contradiction"]
call(operator + "failure", {}, "demo-operator", 409)
assert call(read)["status"] == "SUCCEEDED"
assert call(wallet + "/wallet")["balance_cents"] == before + 1250
print(topup)
