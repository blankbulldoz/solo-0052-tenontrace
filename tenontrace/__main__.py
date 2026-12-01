import argparse
from pathlib import Path

from .bounds import QUEUE, WORKERS
from .control import Control
from .engine import check_engine
from .http import make_server
from .store import Store


def main():
    parser = argparse.ArgumentParser(description="榫谱 SQLite 模式迁移演练台")
    parser.add_argument("--port", type=int, default=8736)
    parser.add_argument("--state", type=Path, default=Path(".tenon-state/control.sqlite"))
    parser.add_argument("--workers", type=int, default=WORKERS, help="并行执行的演练工作数")
    parser.add_argument("--queue", type=int, default=QUEUE, help="排队中与执行中演练的总数上限")
    args = parser.parse_args()
    if args.workers < 1 or args.queue < 1:
        parser.error("演练工作数与队列上限须为正整数。")
    check_engine()
    store = Store(Control(args.state))
    with make_server("127.0.0.1", args.port, store, workers=args.workers, queue_limit=args.queue) as server:
        print(f"榫谱已启动 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
