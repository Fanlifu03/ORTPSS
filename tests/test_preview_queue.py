from concurrent.futures import Future
from threading import Event

from core.contracts.model_messages import PreviewStatus
from service.execution.one_shot_compute.preview_queue import PreviewQueue


class ManualExecutor:
    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args):
        future = Future()
        self.jobs.append((fn, args, future))
        return future

    def run_next(self):
        fn, args, future = self.jobs.pop(0)
        try:
            future.set_result(fn(*args))
        except BaseException as error:
            future.set_exception(error)


def _job(request_id):
    return lambda cancelled: (PreviewStatus(request_id, "READY"), object())


def test_queue_replaces_waiting_and_terminalizes_each_request_once():
    executor = ManualExecutor()
    queue = PreviewQueue(executor)
    delivered = {}
    sink = lambda key: lambda status, mesh: delivered.setdefault(key, []).append(status.display_state)

    queue.submit("a", _job("a"), sink("a"))
    queue.submit("b", _job("b"), sink("b"))
    queue.submit("c", _job("c"), sink("c"))
    assert delivered == {"b": ["REPLACED"]}
    executor.run_next()
    assert delivered["a"] == ["READY"]
    assert len(executor.jobs) == 1
    executor.run_next()
    assert delivered["c"] == ["READY"]


def test_cancelled_native_request_keeps_slot_pinned_until_worker_returns():
    executor = ManualExecutor()
    queue = PreviewQueue(executor)
    delivered = {}
    gate = Event()
    queue.submit("active", _job("active"), lambda status, mesh: delivered.setdefault("active", []).append(status.display_state))
    queue.submit("waiting", _job("waiting"), lambda status, mesh: delivered.setdefault("waiting", []).append(status.display_state))

    assert queue.cancel("active")
    assert delivered["active"] == ["CANCELLED"]
    # The running native operation has not returned, so waiting work is not submitted.
    assert len(executor.jobs) == 1
    executor.run_next()
    assert len(executor.jobs) == 1
    executor.run_next()
    assert delivered["waiting"] == ["READY"]


def test_full_queue_rejects_new_consumer_without_displacing_waiting_request():
    executor = ManualExecutor()
    queue = PreviewQueue(executor)
    delivered = {}

    def submit(request, consumer):
        queue.submit(request, _job(request), lambda status, _: delivered.update({request: status.display_state}),
                     consumer=consumer)

    submit("a", "first")
    submit("b", "second")
    submit("c", "third")
    assert delivered == {"c": "BUSY"}
    executor.run_next()
    executor.run_next()
    assert delivered == {"c": "BUSY", "a": "READY", "b": "READY"}
