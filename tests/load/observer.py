"""Measure sampled concurrency separately from cumulative session starts."""
from concurrent.futures import ThreadPoolExecutor
import time

import psycopg


def activity(db):
    assert db.autocommit
    return db.execute("""
        SELECT count(*), count(*) FILTER (WHERE state='active')
        FROM pg_stat_activity WHERE datname=current_database()
          AND pid<>pg_backend_pid() AND backend_type='client backend'
    """).fetchone()


def sessions(db):
    # Short-lived clients flush statistics on disconnect. Allow the last backend
    # to exit and read a fresh snapshot in each autocommit statement.
    deadline = time.monotonic() + 5
    while activity(db)[1]:
        if time.monotonic() >= deadline:
            raise TimeoutError("Database clients still active after drain")
        time.sleep(.025)
    time.sleep(.15)
    return db.execute("""
        SELECT sessions FROM pg_stat_database WHERE datname=current_database()
    """).fetchone()[0]


def calibrate(options):
    # Run before starting the API, with no readiness probes on the measured DB.
    with psycopg.connect(**options) as observer:
        initial = sessions(observer)
        assert activity(observer) == (0, 0)
        with ThreadPoolExecutor(3) as pool:
            clients = []
            try:
                for _ in range(3):
                    clients.append(psycopg.connect(**options))
                tasks = [pool.submit(c.execute, "SELECT pg_sleep(1)") for c in clients]
                deadline = time.monotonic() + 2
                while activity(observer) != (3, 3):
                    if time.monotonic() > deadline:
                        raise AssertionError("Expected three active pg_sleep sessions")
                    time.sleep(.01)
                held = [activity(observer) for _ in range(3)]
                assert held == [(3, 3)] * 3, held
                for task in tasks:
                    task.result(timeout=3)
                idle = activity(observer)
                assert idle == (3, 0), idle
            finally:
                for client in clients:
                    client.close()
        after = sessions(observer)
        assert after - initial == 3, (initial, after)
        # Two samples exactly one interval apart, with the work between them.
        before = activity(observer)
        start = time.monotonic()
        for _ in range(5):
            with psycopg.connect(**options) as client:
                assert client.execute("SELECT 1").fetchone() == (1,)
        elapsed = time.monotonic() - start
        assert elapsed < .25, elapsed
        time.sleep(.25 - elapsed)
        last = activity(observer)
        assert before == last == (0, 0), (before, last)
        short = sessions(observer) - after
        assert short == 5, short
        return dict(held=held, idle=idle, held_sessions=after-initial, short_samples=[before, last],
                    short_sessions=short, short_ms=round(elapsed*1000, 2))
