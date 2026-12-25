"""Run against a fresh seeded test database after api_fixture.sql only."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = os.environ["TEST_URL"]
one = os.environ["DEMO_TOKEN_1"]
two = os.environ["DEMO_TOKEN_2"]


def request(path, token=one, body=None, key=None):
    req = Request(base + "/api/" + path, data=body,
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    if key:
        req.add_header("Idempotency-Key", key)
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def snapshot(token=one):
    status, data = request("wallet", token)
    assert status == 200 and data["code"] == "OK", data
    assert data["balance_cents"] == sum(row["delta_cents"] for row in data["ledger"])
    return data


def order(number, action, token=one):
    return request(f"orders/{number}/{action}", token, b'{"user_id":2,"amount_cents":1}')


def check(number, action, http, code, state, cents, token=one):
    status, result = order(number, action, token)
    print(number, action, status, result)
    assert (status, result["code"], result["status"], result["balance_cents"]) == (
        http, code, state, cents)
    current = snapshot(token)
    assert current["balance_cents"] == cents
    assert next(o for o in current["orders"] if o["id"] == number)["status"] == state


initial = snapshot()
assert initial["balance_cents"] == 10000
status, exact = request("wallet?money=string")
assert status == 200 and exact["balance_cents"] == "10000"
for group, field in [("ledger", "delta_cents"), ("orders", "amount_cents"), ("topups", "amount_cents")]:
    assert [entry[field] for entry in exact[group]] == [str(entry[field]) for entry in initial[group]]
assert [o["id"] for o in initial["orders"]] == [101, 102, 103]
assert len(initial["topups"]) == 1
assert request("wallet", "invalid")[0] == 401
assert order(201, "pay")[0] == order(999, "pay")[0] == 404
assert order(101, "cancel", two)[0] == 404
check(101, "cancel", 409, "ORDER_NOT_PAID", "CREATED", 10000)
assert snapshot() == initial
check(101, "pay", 200, "PAID", "PAID", 2000)
paid = snapshot()
for query in ["wallet", "wallet?money=string", "wallet?ids=string", "wallet?money=string&ids=string"]:
    status, data = request(query)
    assert status == 200
    assert type(data["balance_cents"]) is (str if "money=string" in query else int)
    for group, field in [("orders", "id"), ("ledger", "id"), ("ledger", "order_id")]:
        expected = [entry[field] for entry in paid[group]]
        if "ids=string" in query:
            expected = [str(value) if value is not None else None for value in expected]
        assert [entry[field] for entry in data[group]] == expected
    assert data["topups"][0]["id"] == paid["topups"][0]["id"]
check(101, "pay", 200, "ALREADY_PAID", "PAID", 2000)
check(102, "pay", 409, "INSUFFICIENT_FUNDS", "CREATED", 2000)
assert snapshot() == paid
check(101, "cancel", 200, "CANCELED", "CANCELED", 10000)
canceled = snapshot()
check(101, "cancel", 200, "ALREADY_CANCELED", "CANCELED", 10000)
check(101, "pay", 409, "ORDER_CANCELED", "CANCELED", 10000)
assert snapshot() == canceled
assert [(e["kind"], e["delta_cents"]) for e in canceled["ledger"]] == [
    ("REFUND", 8000), ("PURCHASE", -8000), ("TOPUP", 10000)]
check(102, "pay", 200, "PAID", "PAID", 2000)

with ThreadPoolExecutor(2) as pool:
    results = list(pool.map(lambda n: order(n, "pay", two), [201, 202]))
print("parallel", results)
assert sorted((s, data["code"]) for s, data in results) == [
    (200, "PAID"), (409, "INSUFFICIENT_FUNDS")]
assert snapshot(two)["balance_cents"] == 2000
assert len(snapshot(two)["ledger"]) == 2

# The runner supplies a psql command bound to the isolated test database.
def sql(statement):
    subprocess.run(sys.argv[1:], input=statement, text=True, check=True)


sql("UPDATE orders SET status='ISSUED' WHERE id=102 AND user_id=1 AND status='PAID';")
issued = snapshot()
check(102, "pay", 200, "ALREADY_PAID", "ISSUED", 2000)
check(102, "cancel", 409, "ORDER_ALREADY_ISSUED", "ISSUED", 2000)
assert snapshot() == issued

sql("""
CREATE FUNCTION fail_entry() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'test rollback';
END;
$$;
CREATE TRIGGER fail_entry BEFORE INSERT ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION fail_entry();
""")
try:
    assert order(103, "pay")[0] == 500
    assert snapshot() == issued
    print("ledger insert failure: rollback verified")
finally:
    sql("DROP TRIGGER fail_entry ON ledger_entries; DROP FUNCTION fail_entry();")

with ThreadPoolExecutor(2) as pool:
    race = list(pool.map(lambda action: order(103, action), ["pay", "cancel"]))
print("pay/cancel", race)
assert race[0][0] == 200 and race[0][1]["code"] == "PAID"
final = snapshot()
effects = [e["delta_cents"] for e in final["ledger"] if e["order_id"] == 103]
state = next(o["status"] for o in final["orders"] if o["id"] == 103)
assert (race[1][0], race[1][1]["code"], state, final["balance_cents"], effects) in [
    (409, "ORDER_NOT_PAID", "PAID", 0, [-2000]),
    (200, "CANCELED", "CANCELED", 2000, [2000, -2000])]


# Catalog creation reserves no funds and shares the normal order lifecycle.
before = snapshot()
product = b'{"product_id":"standard"}'
assert request("orders", "invalid", product)[0] == 401
for invalid in [b'{}', b'{"product_id":"other"}', b'{"product_id":"mini","amount_cents":1}']:
    assert request("orders", body=invalid)[0] == 400
with ThreadPoolExecutor(2) as pool:
    created = list(pool.map(lambda data: request("orders", body=data), [product, b'{"product_id":"mini"}']))
assert all(http == 201 and item["status"] == "CREATED" for http, item in created)
assert [item["amount_cents"] for _, item in created] == [8000, 2000]
assert len({item["id"] for _, item in created if item["id"] > 203}) == 2
after = snapshot()
assert after["balance_cents"] == before["balance_cents"] and after["ledger"] == before["ledger"]
assert len(after["orders"]) == len(before["orders"]) + 2
assert order(created[0][1]["id"], "pay", two)[0] == 404
key = "retry-order"
status, item = request("orders", body=product, key=key)
assert status == 201
assert request("orders", body=product, key=key) == (200, item)
assert request("orders", body=b'{"product_id":"mini"}', key=key)[0] == 409
assert request("orders", two, product, key)[0] == 201
assert len(snapshot()["orders"]) == len(after["orders"]) + 1
assert snapshot()["ledger"] == before["ledger"]
print("catalog: concurrent creation, owner, prices, retry and ledger verified")
