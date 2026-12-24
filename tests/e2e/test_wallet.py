import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest


def request(url, data=None, expected=200, token="one", headers=None, gate=None):
    with httpx.Client(timeout=8, trust_env=False) as client:
        req = client.build_request("GET" if data is None else "POST", url, content=data,
                                   headers={"Authorization": "Bearer " + token,
                                            "Content-Type": "application/json", **(headers or {})})
        if gate:
            gate.wait(timeout=4)
        response = client.send(req)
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
            SELECT kind,coalesce(order_id::text,topup_id::text),delta_cents FROM ledger_entries
        """).fetchall()) == sorted(effects)


@pytest.fixture
def wallet(stack):
    db, urls, restart, _ = stack
    assert db.info.dbname == "wallet_e2e"
    db.execute("TRUNCATE wallets CASCADE")
    db.execute("INSERT INTO wallets(user_id) VALUES (1),(2)")
    db.execute("INSERT INTO orders(id,user_id,amount_cents) VALUES (101,1,8000),(102,1,8000),(103,1,2000)")
    return Wallet(db, urls, restart)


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

    def observe():
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                # Each poll needs a fresh activity snapshot while db holds the row lock.
                count = observer.execute("""
                    SELECT count(DISTINCT pid) FROM pg_stat_activity
                    WHERE datname=current_database() AND state='active'
                      AND wait_event_type='Lock' AND query ILIKE '%wallets%FOR UPDATE%'
                """).fetchone()[0]
                if count >= 2:
                    return
                time.sleep(0.02)
            pytest.fail(f"Only {count} backend connections waiting")
        finally:
            db.execute("COMMIT")

    db.execute("BEGIN")
    db.execute("SELECT * FROM wallets WHERE user_id=1 FOR UPDATE")
    results = race(lambda g: wallet.action(101, "pay", g, 409),
                   lambda g: wallet.action(102, "pay", g, 409), observe)
    assert results == ("INSUFFICIENT_FUNDS", "INSUFFICIENT_FUNDS")
    wallet.check(0)


repeat = pytest.mark.parametrize("iteration", range(20))


@repeat
def test_competing_orders(wallet, iteration):
    wallet.fund()
    results = race(lambda g: wallet.action(101, "pay", g, None),
                   lambda g: wallet.action(102, "pay", g, None))
    assert sorted(results) == [(200, "PAID"), (409, "INSUFFICIENT_FUNDS")]
    wallet.orders[101 + results.index((200, "PAID"))] = "PAID"
    wallet.check(2000)


@repeat
@pytest.mark.parametrize("funds", [10000, 5000])
def test_pay_cancel(wallet, iteration, funds):
    wallet.fund(funds)
    pay, cancel = race(lambda g: wallet.action(101, "pay", g, None),
                       lambda g: wallet.action(101, "cancel", g, None))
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


@repeat
@pytest.mark.parametrize("verb,status,balance", [("pay", "PAID", 2000), ("cancel", "CANCELED", 10000)])
def test_retry(wallet, iteration, verb, status, balance):
    wallet.fund()
    if verb == "cancel":
        wallet.pay()

    def attempt(gate):
        return wallet.action(101, verb, gate)

    assert sorted(race(attempt, attempt)) == ["ALREADY_" + status, status]
    wallet.orders[101] = status
    wallet.check(balance)


@repeat
def test_duplicate_webhooks(wallet, iteration):
    uid = wallet.pending()

    def send(gate):
        return wallet.webhook(uid, gate)

    assert race(send, send) == ("ACCEPTED", "ACCEPTED")
    amount, _, sid = wallet.topups[uid]
    wallet.topups[uid] = (amount, "SUCCEEDED", sid)
    wallet.check(10000)


@repeat
def test_cross_backend_double_spend(wallet, iteration):
    wallet.fund()
    wallet.check(10000)
    wallet.check_api(10000, "second")
    results = race(lambda g: wallet.action(101, "pay", g, None),
                   lambda g: wallet.action(102, "pay", g, None, backend="second"))
    assert sorted(results) == [(200, "PAID"), (409, "INSUFFICIENT_FUNDS")]
    wallet.orders[101 + results.index((200, "PAID"))] = "PAID"
    wallet.check(2000)
    wallet.check_api(2000, "second")


@repeat
def test_cross_backend_duplicate_cancel(wallet, iteration):
    wallet.fund()
    wallet.pay()
    wallet.check(2000)
    wallet.check_api(2000, "second")
    results = race(lambda g: wallet.action(101, "cancel", g),
                   lambda g: wallet.action(101, "cancel", g, backend="second"))
    assert sorted(results) == ["ALREADY_CANCELED", "CANCELED"]
    wallet.orders[101] = "CANCELED"
    wallet.check(10000)
    wallet.check_api(10000, "second")
