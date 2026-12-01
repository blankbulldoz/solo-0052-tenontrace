import logging
import queue
from threading import Thread

from . import rehearsal
from .bounds import QUEUE, WORKERS


class Scheduler:
    """Bounded FIFO worker pool for rehearsal jobs.

    Jobs are persisted in the control library before workers see them, so a
    restart can tell unfinished work apart from concluded rehearsals. The
    queue is first-come-first-served: a small rehearsal waits at most for the
    jobs accepted before it, never indefinitely behind later big ones.
    """

    def __init__(self, store, *, workers=WORKERS, limit=QUEUE):
        self.store = store
        self.limit = limit
        self.jobs = queue.Queue()
        self.closed = False
        recovered = store.interrupt_unfinished()
        if recovered:
            logging.info("榫谱：%s 个未完成的演练已标记为中断。", recovered)
        self.threads = [Thread(target=self._work, daemon=True, name=f"rehearsal-{index + 1}")
                        for index in range(workers)]
        for thread in self.threads:
            thread.start()

    def submit(self, blueprint):
        record = rehearsal.enqueue(self.store, blueprint, self.limit)
        self.jobs.put(record["id"])
        return record

    def cancel(self, identity):
        return self.store.cancel_rehearsal(identity)

    def _work(self):
        while True:
            identity = self.jobs.get()
            try:
                if identity is None:
                    return
                if not self.closed:
                    try:
                        rehearsal.perform(self.store, identity)
                    except Exception:
                        logging.exception("演练 %s 执行失败", identity)
            finally:
                self.jobs.task_done()

    def close(self):
        self.closed = True
        for _ in self.threads:
            self.jobs.put(None)
