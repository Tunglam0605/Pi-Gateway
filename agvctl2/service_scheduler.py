"""Single CH8 transaction owner; control precedes queued observations."""
import concurrent.futures
import heapq
import itertools
import threading


class ServiceScheduler:
    def __init__(self, transport):
        self.transport = transport
        self._condition = threading.Condition()
        self._queue = []
        self._counter = itertools.count()
        self._closed = False
        self._worker = threading.Thread(target=self._run, name="b300-service", daemon=True)
        self._worker.start()

    def request(self, kind, payload=b"", *, cancel=None, guard=None, coalesce=None):
        future = concurrent.futures.Future()
        with self._condition:
            if self._closed:
                raise ConnectionError("Service scheduler closed")
            if coalesce is not None:
                for item in self._queue:
                    if item[7] == coalesce and not item[2].done():
                        item[2].set_exception(ConnectionError("Queued intent superseded"))
            heapq.heappush(self._queue, (0 if kind == 18 else 1, next(self._counter),
                                         future, kind, bytes(payload), cancel, guard, coalesce))
            self._condition.notify()
        return future.result()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._queue or self._closed)
                if self._closed:
                    return
                _, _, future, kind, payload, cancel, guard, _ = heapq.heappop(self._queue)
                if future.done():
                    continue
            try:
                if cancel is not None and cancel.is_set():
                    raise ConnectionError("Motion cancelled before transmission")
                if guard is not None and not guard():
                    raise ConnectionError("Original Controller session disconnected")
                result = self.transport.request(kind, payload)
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)

    def close(self):
        with self._condition:
            self._closed = True
            for _, _, future, *_ in self._queue:
                if not future.done():
                    future.set_exception(ConnectionError("Service scheduler closed before transmission"))
            self._queue.clear()
            self._condition.notify_all()
        self._worker.join()
