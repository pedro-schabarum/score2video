"""Job worker: `python -m app.worker [queue ...]` (default: the fast queue).

On Linux and macOS each job runs in its own forked process (RQ's Worker), so a crash or a
memory spike in Verovio/OpenCV never takes the worker down. Windows has no fork: there (or
with --simple) jobs run in the worker's own process, with a timer for the time limit.

Jobs must run on the main thread of their process: Verovio (6.5) cannot load its fonts from
any other thread ("Leipzig runtime font could not be loaded"). So the core is never called
from a thread pool, in the worker or in the API."""

import argparse
import logging
import os

from rq import Queue, SimpleWorker, Worker
from rq.timeouts import TimerDeathPenalty

from app.config import get_settings
from app.queue import FAST, make_redis


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument("queues", nargs="*", default=[FAST])
    parser.add_argument("--simple", action="store_true", help="no fork (default on Windows)")
    parser.add_argument("--burst", action="store_true", help="stop when the queues are empty")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    conn = make_redis(get_settings().redis_url)
    simple = args.simple or os.name == "nt"
    cls = SimpleWorker if simple else Worker
    if simple:
        cls.death_penalty_class = TimerDeathPenalty
    worker = cls([Queue(q, connection=conn) for q in args.queues], connection=conn)
    worker.work(burst=args.burst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
