import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import psycopg
import pytest


def request(url, data=None, expected=200, token="one", headers=None, gate=None):
    with httpx.Client(timeout=8, trust_env=False) as client:
        req = client.build_request("GET" if data is None else "POST", url, content=data,
                                   headers={"Authorization": "Bearer " + token,
                                            "Content-Type": "application/json", **(headers or {})})
        if gate:
            gate.wait(timeout=4)
        response = client.send(req)
        if isinstance(expected, tuple):
            assert response.status_code in expected, (url, response.status_code, response.text)
            return response.status_code, response.json()
        if expected is None:
            return response.status_code, response.json()["code"]
        assert response.status_code == expected, (url, response.status_code, response.text)
        return response.json()


def race(left, right, observe=None):
    gate = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(left, gate)
        second = pool.submit(right, gate)
        if observe:
            observe()
        return first.result(timeout=12), second.result(timeout=12)


class Wallet:
    def __init__(self, db, urls, restart):
        self.db = db
        self.urls = urls
        self.restart = restart
        self.topups = {}
        self.orders = {101: "CREATED", 102: "CREATED", 103: "CREATED"}

    def get(self, path="wallet"):
        return request(self.urls["api"] + "/" + path)

    def pending(self, amount=10000):
        item = request(self.urls["api"] + "/topups", json.dumps({"amount_cents": amount}),
                       headers={"Idempotency-Key": str(uuid.uuid4())})
        assert item["status"] == "PENDING" and item["amount_cents"] == amount
        self.topups[item["id"]] = (amount, "PENDING", item["provider_session_id"])
        return item["id"]

    def resolve(self, uid, action="success", event=None):
        amount, _, sid = self.topups[uid]
        result = request(f"{self.urls['mock']}/operator/{sid}/{action}",
                         json.dumps({"event_id": event} if event else {}), token="operator")
        assert result["webhook_status"] == 200, result
        self.topups[uid] = (amount, "FAILED" if action == "failure" else "SUCCEEDED", sid)
        return result["event"]["id"]

    def fund(self, amount=10000):
        self.resolve(self.pending(amount))

    def action(self, number, verb, gate=None, expected=200, token="one", backend="api"):
        result = request(f"{self.urls[backend]}/orders/{number}/{verb}", b"{}",
                         expected, token, gate=gate)
        if expected is None:
            return result
        return result["code"]

    def pay(self, number=101):
        assert self.action(number, "pay") == "PAID"
        self.orders[number] = "PAID"

    def cancel(self):
        assert self.action(101, "cancel") == "CANCELED"
        self.orders[101] = "CANCELED"

    def webhook(self, uid, gate=None, invalid=False, **patch):
        amount, _, sid = self.topups[uid]
        obj = dict(id=sid, currency="usd", amount_total=amount, payment_status="paid")
        obj.update(patch)
        raw = json.dumps(dict(id="evt_" + uid, type="checkout.session.completed",
                              data=dict(object=obj))).encode()
        ts = str(int(time.time()))
        digest = hmac.new(b"test_secret", ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
        return request(self.urls["api"] + "/webhooks/stripe", raw + (b" " if invalid else b""),
                       400 if invalid or patch else 200,
                       headers={"Stripe-Signature": f"t={ts},v1={digest}"}, gate=gate)["code"]

    def check_api(self, balance, backend):
        api = request(self.urls[backend] + "/wallet")
        assert api["balance_cents"] == balance
        assert {o["id"]: o["status"] for o in api["orders"]} == self.orders
        assert {t["id"]: t["status"] for t in api["topups"]} == {
            uid: status for uid, (_, status, _) in self.topups.items()}

    def check(self, balance):
        self.check_api(balance, "api")
        sql = self.db.execute
        assert sql("""
            SELECT w.user_id, balance_cents, coalesce(sum(delta_cents),0), currency
            FROM wallets w LEFT JOIN ledger_entries USING(user_id)
            GROUP BY w.user_id ORDER BY w.user_id
        """).fetchall() == [(1, balance, balance, "USD"), (2, 0, 0, "USD")]
        assert balance >= 0
        assert dict(sql("SELECT id,status FROM orders WHERE user_id=1").fetchall()) == self.orders
        assert sql("SELECT id::text,amount_cents,status,provider_session_id FROM topups ORDER BY id").fetchall() == sorted(
            (uid, *values) for uid, values in self.topups.items())
        effects = [("TOPUP", uid, amount) for uid, (amount, status, _) in self.topups.items()
                   if status == "SUCCEEDED"]
        for number, status in self.orders.items():
            if status in ("PAID", "ISSUED", "CANCELED"):
                effects.append(("PURCHASE", str(number), -8000))
            if status == "CANCELED":
                effects.append(("REFUND", str(number), 8000))
        assert sorted(sql("""
            SELECT user_id,kind,coalesce(order_id::text,topup_id::text),delta_cents FROM ledger_entries
        """).fetchall()) == sorted((1, *effect) for effect in effects)


@pytest.fixture
def wallet(stack):
    options, urls, restart, _ = stack
    db = psycopg.connect(**options)
    assert db.info.dbname == "wallet_e2e"
    db.execute("TRUNCATE wallets CASCADE")
    db.execute("INSERT INTO wallets(user_id) VALUES (1),(2)")
    db.execute("INSERT INTO orders(id,user_id,amount_cents) VALUES (101,1,8000),(102,1,8000),(103,1,2000)")
    instance = Wallet(db, urls, restart)
    try:
        yield instance
    finally:
        instance.db.close()


def test_two_topups(wallet):
    wallet.fund()
    wallet.fund(5000)
    wallet.pay()
    wallet.check(7000)


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_checkout_after_leaving(wallet, outcome):
    uid = wallet.pending()
    path = "topups/" + uid
    assert wallet.get(path)["status"] == "PENDING"
    wallet.check(0)
    wallet.resolve(uid, outcome)
    assert wallet.get(path)["status"] == wallet.topups[uid][1]
    wallet.check(10000 if outcome == "success" else 0)


def test_redelivery(wallet):
    uid = wallet.pending()
    event = wallet.resolve(uid)
    wallet.check(10000)
    assert wallet.resolve(uid, "redeliver", event) == event
    wallet.check(10000)
    assert wallet.resolve(uid, "duplicate", event) != event
    wallet.check(10000)


def test_ignored_response(wallet):
    wallet.fund()
    wallet.pay()
    wallet.check(2000)
    assert wallet.action(101, "pay") == "ALREADY_PAID"
    wallet.check(2000)


def test_reuse_refund(wallet):
    wallet.fund()
    wallet.pay()
    wallet.cancel()
    wallet.check(10000)
    assert wallet.action(101, "cancel") == "ALREADY_CANCELED"
    wallet.check(10000)
    wallet.pay(102)
    wallet.check(2000)


def test_cancel_before_pay(wallet):
    wallet.fund()
    assert wallet.action(101, "cancel", expected=409) == "ORDER_NOT_PAID"
    wallet.check(10000)
    wallet.pay()
    wallet.check(2000)


def test_pay_before_cancel(wallet):
    wallet.fund()
    wallet.pay()
    wallet.check(2000)
    wallet.cancel()
    wallet.check(10000)


def test_issued(wallet):
    wallet.fund()
    wallet.pay()
    wallet.db.execute("UPDATE orders SET status='ISSUED' WHERE id=101 AND status='PAID'")
    wallet.orders[101] = "ISSUED"
    assert wallet.action(101, "cancel", expected=409) == "ORDER_ALREADY_ISSUED"
    wallet.check(2000)


def test_invalid(wallet):
    wallet.fund()
    uid = wallet.pending()
    for patch, code in [({"invalid": True}, "INVALID_SIGNATURE"),
                        ({"amount_total": 9999}, "AMOUNT_MISMATCH"),
                        ({"currency": "eur"}, "INVALID_EVENT")]:
        assert wallet.webhook(uid, **patch) == code
        wallet.check(10000)
    assert wallet.action(101, "pay", expected=404, token="two") == "ORDER_NOT_FOUND"
    wallet.check(10000)


def test_restart(wallet):
    wallet.fund()
    wallet.pay()
    uid = wallet.pending()
    wallet.check(2000)
    wallet.restart()
    wallet.check(2000)
    wallet.resolve(uid)
    wallet.check(12000)


def test_parallel_connections(wallet, observer):
    db = wallet.db
    blocked = set()

    def observe():
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                # Each poll needs a fresh activity snapshot while db holds the row lock.
                rows = observer.execute("""
                    SELECT DISTINCT pid FROM pg_stat_activity
                    WHERE datname=current_database() AND state='active' AND application_name='wallet-worker'
                      AND wait_event_type='Lock' AND query ILIKE '%wallets%FOR UPDATE%'
                """).fetchall()
                if len(rows) >= 2:
                    blocked.update(row[0] for row in rows)
                    return
                time.sleep(0.02)
            pytest.fail(f"Only {len(rows)} backend connections waiting")
        finally:
            db.execute("COMMIT")

    db.execute("BEGIN")
    db.execute("SELECT * FROM wallets WHERE user_id=1 FOR UPDATE")
    results = race(lambda g: wallet.action(101, "pay", g, 409),
                   lambda g: wallet.action(102, "pay", g, 409), observe)
    assert results == ("INSUFFICIENT_FUNDS", "INSUFFICIENT_FUNDS")
    wallet.check(0)

    # Pay and snapshot use different operation types on the same worker threads.
    # Force more tasks than workers and verify the original sessions survived.
    for _ in range(8):
        wallet.check_api(0, "api")
    sessions = observer.execute("""
        SELECT pid,state FROM pg_stat_activity
        WHERE datname=current_database() AND application_name='wallet-worker'
          AND client_addr IN (SELECT client_addr FROM pg_stat_activity WHERE pid=ANY(%s))
    """, (list(blocked),)).fetchall()
    assert blocked <= {pid for pid, _ in sessions}
    assert 2 <= len(sessions) <= 4
    assert all(state == "idle" for _, state in sessions)


repeat = pytest.mark.parametrize("iteration", range(20))

# Ordered cases run even when all randomized starts produce the same result.
schedules = pytest.mark.parametrize("iteration", [*range(20), "left-first", "right-first"])


@pytest.fixture
def compete(iteration, outcomes):
    def run(left, right, scenario, labels, left_won):
        if iteration == "left-first":
            results = left(None), right(None)
        elif iteration == "right-first":
            second = right(None)
            results = left(None), second
        else:
            results = race(left, right)

        winner = left_won(*results) if len(labels) > 1 else None
        if isinstance(iteration, str):
            if winner is not None:
                assert winner == (iteration == "left-first"), (scenario, iteration, results)
        else:
            totals = outcomes.setdefault(scenario, dict.fromkeys(labels, 0))
            totals[labels[1] if winner is False else labels[0]] += 1
        return results

    return run


@schedules
def test_competing_orders(wallet, compete):
    wallet.fund()
    results = compete(
        lambda g: wallet.action(101, "pay", g, None),
        lambda g: wallet.action(102, "pay", g, None),
        "competing orders", ('order 101 paid', 'order 102 paid'),
        lambda left, right: left == (200, "PAID"),
    )
    assert sorted(results) == [(200, "PAID"), (409, "INSUFFICIENT_FUNDS")]
    wallet.orders[101 + results.index((200, "PAID"))] = "PAID"
    wallet.check(2000)


@schedules
@pytest.mark.parametrize("funds", [10000, 5000])
def test_pay_cancel(wallet, compete, funds):
    wallet.fund(funds)
    pay, cancel = compete(
        lambda g: wallet.action(101, "pay", g, None),
        lambda g: wallet.action(101, "cancel", g, None),
        f"pay + cancel funds={funds}",
        ("both rejected",) if funds < 8000 else ("refunded", "paid"),
        lambda left, right: right == (200, "CANCELED"),
    )
    if funds < 8000:
        assert pay == (409, "INSUFFICIENT_FUNDS")
        assert cancel == (409, "ORDER_NOT_PAID")
        wallet.check(funds)
    else:
        assert pay == (200, "PAID")
        if cancel == (409, "ORDER_NOT_PAID"):
            wallet.orders[101] = "PAID"
            wallet.check(2000)
        else:
            assert cancel == (200, "CANCELED")
            wallet.orders[101] = "CANCELED"
            wallet.check(10000)


@schedules
@pytest.mark.parametrize("verb,status,balance", [("pay", "PAID", 2000), ("cancel", "CANCELED", 10000)])
def test_retry(wallet, compete, verb, status, balance):
    wallet.fund()
    if verb == "cancel":
        wallet.pay()

    def attempt(gate):
        return wallet.action(101, verb, gate)

    results = compete(
        attempt, attempt,
        f"retry {verb}", ('left applied', 'right applied'),
        lambda left, right: left == status,
    )
    assert sorted(results) == ["ALREADY_" + status, status]
    wallet.orders[101] = status
    wallet.check(balance)


@repeat
def test_duplicate_webhooks(wallet, iteration, outcomes):
    uid = wallet.pending()

    def send(gate):
        return wallet.webhook(uid, gate)

    assert race(send, send) == ("ACCEPTED", "ACCEPTED")
    outcomes.setdefault("duplicate webhooks", {"both accepted": 0})["both accepted"] += 1
    amount, _, sid = wallet.topups[uid]
    wallet.topups[uid] = (amount, "SUCCEEDED", sid)
    wallet.check(10000)


@schedules
def test_cross_backend_double_spend(wallet, compete):
    wallet.fund()
    wallet.check(10000)
    wallet.check_api(10000, "second")
    results = compete(
        lambda g: wallet.action(101, "pay", g, None),
        lambda g: wallet.action(102, "pay", g, None, backend="second"),
        "two backends competing orders", ('order 101 paid', 'order 102 paid'),
        lambda left, right: left == (200, "PAID"),
    )
    assert sorted(results) == [(200, "PAID"), (409, "INSUFFICIENT_FUNDS")]
    wallet.orders[101 + results.index((200, "PAID"))] = "PAID"
    wallet.check(2000)
    wallet.check_api(2000, "second")


@schedules
def test_cross_backend_duplicate_cancel(wallet, compete):
    wallet.fund()
    wallet.pay()
    wallet.check(2000)
    wallet.check_api(2000, "second")
    results = compete(
        lambda g: wallet.action(101, "cancel", g),
        lambda g: wallet.action(101, "cancel", g, backend="second"),
        "two backends duplicate cancel", ('first backend canceled', 'second backend canceled'),
        lambda left, right: left == "CANCELED",
    )
    assert sorted(results) == ["ALREADY_CANCELED", "CANCELED"]
    wallet.orders[101] = "CANCELED"
    wallet.check(10000)
    wallet.check_api(10000, "second")


def drop_success_response(url, path):
    class DropResponse(BaseHTTPRequestHandler):
        def do_POST(self):
            self.connection.settimeout(4)
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {key: self.headers[key] for key in ("Authorization", "Content-Type")}
            # Read the complete backend response, then close without writing to the client.
            with httpx.Client(timeout=8, trust_env=False) as upstream:
                self.server.received = upstream.post(url + self.path, content=body, headers=headers)
            self.close_connection = True

    with HTTPServer(("127.0.0.1", 0), DropResponse) as proxy, ThreadPoolExecutor(1) as pool:
        proxy.timeout = 4
        handled = pool.submit(proxy.handle_request)
        with pytest.raises(httpx.RemoteProtocolError):
            request(f"http://127.0.0.1:{proxy.server_port}{path}", b"{}")
        handled.result(timeout=10)
        assert proxy.received.status_code == 200, proxy.received.text
        return proxy.received.json()


@pytest.mark.parametrize("verb,status,balance", [("pay", "PAID", 2000), ("cancel", "CANCELED", 10000)])
def test_lost_http_response(wallet, verb, status, balance):
    wallet.fund()
    if verb == "cancel":
        wallet.pay()
    wallet.check(10000 if verb == "pay" else 2000)
    upstream = drop_success_response(wallet.urls["api"], f"/orders/101/{verb}")
    assert upstream["code"] == status
    wallet.orders[101] = status
    wallet.check(balance)
    assert wallet.action(101, verb, backend="second") == "ALREADY_" + status
    wallet.check(balance)


def test_webhook_database_outage(wallet, stack):
    options, _, _, outage = stack
    uid = wallet.pending()
    wallet.check(0)
    sid = wallet.topups[uid][2]
    wallet.db.close()
    with outage("db"):
        delivery = request(f"{wallet.urls['mock']}/operator/{sid}/success", b"{}", token="operator")
        assert delivery["webhook_status"] == 503, delivery
        assert delivery["last_delivery"]["code"] == "DB_UNAVAILABLE_RECHECK_WALLET"
        event = delivery["event"]["id"]

    wallet.db = psycopg.connect(**options)
    wallet.check(0)
    events = "SELECT provider_event_id,provider_session_id,processed_status FROM webhook_events"
    assert wallet.db.execute(events).fetchall() == []
    for _ in range(2):
        assert wallet.resolve(uid, "redeliver", event) == event
        wallet.check(10000)
        assert wallet.db.execute(events).fetchall() == [(event, sid, "SUCCEEDED")]


def test_checkout_provider_outage(wallet, stack):
    outage = stack[3]
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    body = json.dumps({"amount_cents": 10000})
    url = wallet.urls["api"] + "/topups"
    with outage("mock-stripe"):
        failure = request(url, body, expected=502, headers=headers)
        assert failure["code"] == "RETRY_WITH_SAME_KEY"
        rows = wallet.db.execute("""
            SELECT id::text,provider_session_id,checkout_url FROM topups
            WHERE user_id=1 AND request_key=%s
        """, (headers["Idempotency-Key"],)).fetchall()
        assert len(rows) == 1
        uid, sid, checkout = rows[0]
        assert sid is None and checkout is None
        wallet.topups[uid] = (10000, "PENDING", None)
        wallet.check(0)

    linked = request(url, body, headers=headers)
    assert linked["id"] == uid and linked["status"] == "PENDING"
    sid = linked["provider_session_id"]
    assert sid and linked["checkout_url"].endswith("/checkout/" + sid)
    wallet.topups[uid] = (10000, "PENDING", sid)
    wallet.check(0)
    assert request(url, body, headers=headers) == linked
    sessions = request(wallet.urls["mock"] + "/operator/sessions", token="operator")
    assert [s["id"] for s in sessions if s["topup_id"] == uid] == [sid]
    event = wallet.resolve(uid)
    wallet.check(10000)
    assert request(url, body, headers=headers)["id"] == uid
    assert wallet.resolve(uid, "redeliver", event) == event
    wallet.check(10000)


def check_mixed(wallet, balance):
    wallet.check(balance)
    wallet.check_api(balance, "second")
    for backend in ("api", "second"):
        other = request(wallet.urls[backend] + "/wallet", token="two")
        assert other["balance_cents"] == 0
        assert other["orders"] == other["topups"] == other["ledger"] == []


@schedules
def test_cross_backend_webhook_pay(wallet, compete):
    uid = wallet.pending()
    accepted, pay = compete(
        lambda g: wallet.webhook(uid, g),
        lambda g: wallet.action(101, "pay", g, None, backend="second"),
        "webhook + pay", ('paid', 'insufficient funds'),
        lambda left, right: right == (200, "PAID"),
    )
    assert accepted == "ACCEPTED"
    amount, _, sid = wallet.topups[uid]
    wallet.topups[uid] = (amount, "SUCCEEDED", sid)
    assert wallet.db.execute("""
        SELECT provider_event_id,provider_session_id,processed_status FROM webhook_events
    """).fetchall() == [("evt_" + uid, sid, "SUCCEEDED")]
    if pay == (200, "PAID"):
        wallet.orders[101] = "PAID"
        check_mixed(wallet, 2000)
    else:
        assert pay == (409, "INSUFFICIENT_FUNDS")
        check_mixed(wallet, 10000)


@schedules
def test_cross_backend_cancel_then_spend(wallet, compete):
    wallet.fund()
    wallet.pay(101)
    check_mixed(wallet, 2000)
    cancel, pay = compete(
        lambda g: wallet.action(101, "cancel", g, None),
        lambda g: wallet.action(102, "pay", g, None, backend="second"),
        "cancel + other pay", ('paid', 'insufficient funds'),
        lambda left, right: right == (200, "PAID"),
    )
    assert cancel == (200, "CANCELED")
    wallet.orders[101] = "CANCELED"
    if pay == (200, "PAID"):
        wallet.orders[102] = "PAID"
        check_mixed(wallet, 2000)
    else:
        assert pay == (409, "INSUFFICIENT_FUNDS")
        check_mixed(wallet, 10000)


@schedules
@pytest.mark.parametrize("funds", [10000, 5000])
def test_cross_backend_same_order(wallet, compete, funds):
    wallet.fund(funds)
    pay, cancel = compete(
        lambda g: wallet.action(101, "pay", g, None),
        lambda g: wallet.action(101, "cancel", g, None, backend="second"),
        f"two backends pay + cancel funds={funds}",
        ("both rejected",) if funds < 8000 else ("refunded", "paid"),
        lambda left, right: right == (200, "CANCELED"),
    )
    if funds < 8000:
        assert pay == (409, "INSUFFICIENT_FUNDS")
        assert cancel == (409, "ORDER_NOT_PAID")
        check_mixed(wallet, funds)
        return
    assert pay == (200, "PAID")
    if cancel == (409, "ORDER_NOT_PAID"):
        wallet.orders[101] = "PAID"
        check_mixed(wallet, 2000)
    else:
        assert cancel == (200, "CANCELED")
        wallet.orders[101] = "CANCELED"
        check_mixed(wallet, 10000)


@repeat
def test_cross_backend_shared_key(wallet, iteration, outcomes):
    key = str(uuid.uuid4())
    headers = {"Idempotency-Key": key}

    def topup(backend, token, gate):
        return request(wallet.urls[backend] + "/topups", b'{"amount_cents":10000}',
                       token=token, headers=headers, gate=gate)

    def order(backend, token, gate, expected):
        return request(wallet.urls[backend] + "/orders", b'{"product_id":"standard"}',
                       expected=expected, token=token, headers=headers, gate=gate)

    def shared_race(left, right, operation):
        result = race(left, right)
        totals = outcomes.setdefault("shared key topup + order", {"created": 0, "replayed": 0})
        totals[operation] += 1
        return result

    # Same key in both namespaces, then concurrent replays on the opposite instances.
    first, created = shared_race(lambda g: topup("api", "one", g),
                          lambda g: order("second", "one", g, 201), "created")
    assert created == {"id": created["id"], "amount_cents": 8000, "status": "CREATED"}
    assert first["status"] == "PENDING" and first["amount_cents"] == 10000
    assert first["provider_session_id"]
    wallet.orders[created["id"]] = "CREATED"
    wallet.topups[first["id"]] = (10000, "PENDING", first["provider_session_id"])
    check_mixed(wallet, 0)
    assert shared_race(lambda g: topup("second", "one", g),
                lambda g: order("api", "one", g, 200), "replayed") == (first, created)
    check_mixed(wallet, 0)

    # The same key belongs independently to each authenticated user.
    second, other = shared_race(lambda g: topup("second", "two", g),
                         lambda g: order("api", "two", g, 201), "created")
    assert second["id"] != first["id"]
    assert second["provider_session_id"] != first["provider_session_id"]
    assert second["status"] == "PENDING" and second["amount_cents"] == 10000
    assert other["id"] != created["id"]
    assert other["amount_cents"] == 8000 and other["status"] == "CREATED"
    assert shared_race(lambda g: topup("api", "two", g),
                lambda g: order("second", "two", g, 200), "replayed") == (second, other)


    for token, foreign, foreign_order in [("one", second, other), ("two", first, created)]:
        request(wallet.urls["second"] + "/topups/" + foreign["id"], expected=404, token=token)
        assert wallet.action(foreign_order["id"], "pay", expected=404, token=token) == "ORDER_NOT_FOUND"

    for backend in ("api", "second"):
        wallet.check_api(0, backend)
        view = request(wallet.urls[backend] + "/wallet", token="two")
        assert view["balance_cents"] == 0 and view["ledger"] == []
        assert [o["id"] for o in view["orders"]] == [other["id"]]
        assert [t["id"] for t in view["topups"]] == [second["id"]]

    sql = wallet.db.execute
    assert sql("""
        SELECT user_id,id,amount_cents,status,request_key FROM orders ORDER BY user_id,id
    """).fetchall() == [(1, 101, 8000, "CREATED", None), (1, 102, 8000, "CREATED", None),
                       (1, 103, 2000, "CREATED", None), (1, created["id"], 8000, "CREATED", key),
                       (2, other["id"], 8000, "CREATED", key)]
    assert sql("""
        SELECT user_id,id::text,amount_cents,status,request_key,provider_session_id
        FROM topups ORDER BY user_id
    """).fetchall() == [(user, item["id"], 10000, "PENDING", key, item["provider_session_id"])
                       for user, item in enumerate((first, second), 1)]
    assert sql("SELECT * FROM ledger_entries").fetchall() == []
    assert sql("SELECT user_id,balance_cents FROM wallets ORDER BY user_id").fetchall() == [(1, 0), (2, 0)]


@schedules
def test_cross_backend_duplicate_creation(wallet, compete):
    key = str(uuid.uuid4())
    headers = {"Idempotency-Key": key}

    def create(backend, path, body, expected, gate):
        return request(wallet.urls[backend] + path, body, expected, headers=headers, gate=gate)

    def checkout(backend, gate):
        return create(backend, "/topups", b'{"amount_cents":10000}', 200, gate)

    def order(backend, gate):
        return create(backend, "/orders", b'{"product_id":"standard"}', (200, 201), gate)

    first, second = compete(
        lambda g: checkout("api", g), lambda g: checkout("second", g),
        "duplicate topup creation", ("same session",), None,
    )
    assert first == second
    assert first["amount_cents"] == 10000 and first["status"] == "PENDING"
    sid = first["provider_session_id"]
    assert sid
    wallet.topups[first["id"]] = (10000, "PENDING", sid)
    check_mixed(wallet, 0)
    sessions = request(wallet.urls["mock"] + "/operator/sessions", token="operator")
    assert [s["id"] for s in sessions if s["topup_id"] == first["id"]] == [sid]
    results = compete(
        lambda g: order("api", g), lambda g: order("second", g),
        "duplicate order creation", ('first backend created', 'second backend created'),
        lambda left, right: left[0] == 201,
    )
    assert sorted(status for status, _ in results) == [200, 201]
    item = results[0][1]
    assert item == results[1][1]
    assert item["status"] == "CREATED" and item["amount_cents"] == 8000
    wallet.orders[item["id"]] = "CREATED"
    check_mixed(wallet, 0)
    assert wallet.db.execute("SELECT id FROM orders WHERE request_key=%s", (key,)).fetchall() == [(item["id"],)]
    assert wallet.db.execute("SELECT id::text FROM topups WHERE request_key=%s", (key,)).fetchall() == [(first["id"],)]
