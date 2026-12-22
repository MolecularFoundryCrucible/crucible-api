"""Two transactions that meet on a lock, for the order in which requests take their locks."""
import threading
import time

from sqlalchemy import text

WAITING = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")


def run_while_held(engine, held, request, *, free=None):
    """Run `request` while another transaction holds the `held` statements uncommitted, and return its
    response. The request must wait for that transaction, without holding what `free` locks."""
    responses = []
    thread = threading.Thread(target=lambda: responses.append(request()))
    with engine.connect() as other, engine.connect() as monitor:
        for statement, values in held:
            other.execute(text(statement), values)
        thread.start()
        deadline = time.monotonic() + 10
        while not monitor.execute(WAITING).scalar() and time.monotonic() < deadline:
            monitor.rollback()
            time.sleep(0.02)
        assert monitor.execute(WAITING).scalar() == 1
        if free is not None:
            other.execute(text(f"{free[0]} NOWAIT"), free[1])
        other.commit()
        thread.join(10)
    return responses[0]
