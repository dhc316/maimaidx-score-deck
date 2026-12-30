from contextlib import contextmanager
from threading import RLock
_guard = RLock()
_locks = {}

@contextmanager
def player_operation(user_id):
    with _guard:
        lock = _locks.setdefault(int(user_id), RLock())
    with lock:
        yield
