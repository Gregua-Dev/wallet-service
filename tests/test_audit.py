"""Run the real psql audit in a disposable PostgreSQL-only Compose project."""
import os
from pathlib import Path
import subprocess
import uuid

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOPUP = "00000000-0000-0000-0000-000000000001"


@pytest.fixture(scope="module")
def audit_project():
    env = dict(os.environ, COMPOSE_PROJECT_NAME="wallet-audit-" + uuid.uuid4().hex,
               COMPOSE_FILE=str(ROOT / "compose.yaml"), POSTGRES_DB="wallet_audit",
               POSTGRES_USER="audit_test", POSTGRES_PASSWORD=uuid.uuid4().hex)

    def run(*args, sql=None, check=True):
        return subprocess.run(args, cwd=ROOT, env=env, input=sql, text=True,
                              capture_output=True, timeout=100, check=check)

    def psql(sql, check=True):
        return run("docker", "compose", "exec", "-T", "db", "psql", "-X",
                   "-v", "ON_ERROR_STOP=1", "-U", "audit_test", "-d", "wallet_audit",
                   "-f", "-", sql=sql, check=check)

    try:
        run("sh", "scripts/db_init.sh")
        yield run, psql
    finally:
        run("docker", "compose", "down", "-v")


@pytest.fixture
def postgres(audit_project):
    return audit_project[1]


@pytest.fixture
def audit(postgres):
    postgres(f"""
        TRUNCATE wallets CASCADE;
        INSERT INTO wallets(user_id) VALUES (1);
        INSERT INTO orders(id,user_id,amount_cents) VALUES (101,1,8000);
        INSERT INTO topups(id,user_id,amount_cents,request_key)
        VALUES ('{TOPUP}',1,10000,'audit');
    """)

    def check(setup, *diagnostics):
        postgres(setup)
        result = postgres((ROOT / "db/audit.sql").read_text(), check=False)
        if diagnostics:
            assert result.returncode == 3, result
            assert "Wallet audit failed:" in result.stderr
            for message in diagnostics:
                assert message in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr

    return check


credit = f"""
    UPDATE topups SET status='SUCCEEDED';
    INSERT INTO ledger_entries(user_id,kind,delta_cents,topup_id)
    VALUES (1,'TOPUP',10000,'{TOPUP}');
    UPDATE wallets SET balance_cents=10000;
"""
purchase = """
    INSERT INTO ledger_entries(user_id,kind,delta_cents,order_id) VALUES (1,'PURCHASE',-8000,101);
    UPDATE wallets SET balance_cents=balance_cents-8000;
"""
refund = """
    INSERT INTO ledger_entries(user_id,kind,delta_cents,order_id) VALUES (1,'REFUND',8000,101);
    UPDATE wallets SET balance_cents=balance_cents+8000;
"""


@pytest.mark.parametrize("status,effects", [
    ("CREATED", ""), ("PAID", purchase), ("ISSUED", purchase), ("CANCELED", purchase + refund),
])
def test_valid_order(audit, status, effects):
    audit(credit + effects + f"UPDATE orders SET status='{status}'")


@pytest.mark.parametrize("status", ["PENDING", "FAILED"])
def test_uncredited_topup(audit, status):
    audit(f"UPDATE topups SET status='{status}'")


@pytest.mark.parametrize("status,effects,counts", [
    ("CREATED", purchase, "PURCHASE=1 REFUND=0 expected=0/0"),
    ("CREATED", refund, "PURCHASE=0 REFUND=1 expected=0/0"),
    ("PAID", "", "PURCHASE=0 REFUND=0 expected=1/0"),
    ("PAID", purchase + refund, "PURCHASE=1 REFUND=1 expected=1/0"),
    ("ISSUED", "", "PURCHASE=0 REFUND=0 expected=1/0"),
    ("ISSUED", purchase + refund, "PURCHASE=1 REFUND=1 expected=1/0"),
    ("CANCELED", purchase, "PURCHASE=1 REFUND=0 expected=1/1"),
    ("CANCELED", refund, "PURCHASE=0 REFUND=1 expected=1/1"),
    ("CANCELED", "", "PURCHASE=0 REFUND=0 expected=1/1"),
])
def test_order_mismatch(audit, status, effects, counts):
    audit(credit + effects + f"UPDATE orders SET status='{status}'",
          f"order_id=101 status={status} {counts}")


@pytest.mark.parametrize("status", ["PENDING", "FAILED", "SUCCEEDED"])
def test_topup_mismatch(audit, status):
    credited = int(status != "SUCCEEDED")
    audit((credit if credited else "") + f"UPDATE topups SET status='{status}'",
          f"topup_id={TOPUP} status={status} TOPUP={credited} expected={1-credited}")


def test_balance_mismatch(audit):
    audit("UPDATE wallets SET balance_cents=1", "balance mismatch: user_id=1 balance_cents=1 ledger_cents=0")


def test_negative_balance(postgres, audit):
    # Simulate damaged historical data only inside this disposable project.
    try:
        audit("ALTER TABLE wallets DROP CONSTRAINT wallets_balance_cents_check; "
              "UPDATE wallets SET balance_cents=-1",
              "negative balance: user_id=1 balance_cents=-1", "balance mismatch: user_id=1")
    finally:
        postgres("UPDATE wallets SET balance_cents=0; "
                 "ALTER TABLE wallets ADD CONSTRAINT wallets_balance_cents_check CHECK (balance_cents>=0)")


def test_duplicate_credit(postgres, audit):
    try:
        audit("DROP INDEX one_topup_effect;" + credit + credit +
              "UPDATE wallets SET balance_cents=20000",
              f"duplicate effect: kind=TOPUP source_id={TOPUP} count=2",
              f"topup_id={TOPUP} status=SUCCEEDED TOPUP=2 expected=1")
    finally:
        postgres("TRUNCATE wallets CASCADE; CREATE UNIQUE INDEX one_topup_effect "
                 "ON ledger_entries(kind,topup_id) WHERE topup_id IS NOT NULL")


def test_audit_command(audit_project, audit):
    run, psql = audit_project
    run("sh", "scripts/db_init.sh", "--audit")
    psql("UPDATE orders SET status='PAID'")
    result = run("sh", "scripts/db_init.sh", "--audit", check=False)
    assert result.returncode == 3, result
    assert "order_id=101 status=PAID PURCHASE=0 REFUND=0" in result.stderr
