"""Time whole-history Hermes hooks on a disposable native profile.

PYTHONPATH=src:tests python bench/hermes_turn.py 100 50000 500000
"""
import sqlite3
import statistics
import sys
import time
from contextlib import closing

from teresis.hermes_capture import current_turn
from test_capture_completeness import CaptureTests, DETAIL, REPLY


def measure(size):
    fixture = CaptureTests()
    try:
        fixture.setUp()
        roles = ("user", "assistant", "tool", "assistant")
        messages = [
            {"role": roles[i % 4], "message_uid": f"msg-{i + 1}",
             "content": f"Check staging release number {i} for regressions. " +
                        "details " * (100 if i % 4 == 2 else 10)}
            for i in range(size)
        ]
        path = fixture.native_messages((m["role"], m["content"]) for m in messages)
        capture, selection = [], []
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE INDEX by_session ON messages(session_id, timestamp);"
                             "CREATE INDEX by_uid ON messages(message_uid);")
            for i in range(35):
                user, reply = DETAIL + f" Ticket {i}.", REPLY + f" Ticket {i}."
                for role, body in (("user", user), ("assistant", reply)):
                    uid = f"msg-{len(messages) + 1}"
                    messages.append({"role": role, "content": body, "message_uid": uid})
                    db.execute("INSERT INTO messages(session_id,role,content,timestamp,message_uid)"
                               " VALUES('release',?,?,?,?)", (role, body, 1700000000 + len(messages), uid))
                db.commit()
                start = time.perf_counter()
                fixture.p.sync_turn(user, reply, messages=messages)
                capture.append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                current_turn(messages, user)
                selection.append((time.perf_counter() - start) * 1000)
        assert len(list(fixture.p._store.export())) == 70
        print(f"{size} messages, median of 30 after 5 warmups: "
              f"sync_turn {statistics.median(capture[5:]):.3f} ms, "
              f"current_turn {statistics.median(selection[5:]):.3f} ms", flush=True)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    for count in sys.argv[1:]:
        measure(int(count))
