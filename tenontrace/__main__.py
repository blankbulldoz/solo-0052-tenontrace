import argparse
from pathlib import Path

from .control import Control
from .engine import check_engine
from .http import make_server
from .store import Store


def main():
    parser = argparse.ArgumentParser(description="榫谱 SQLite 模式迁移演练台")
    parser.add_argument("--port", type=int, default=8736)
    parser.add_argument("--state", type=Path, default=Path(".tenon-state/control.sqlite"))
    args = parser.parse_args()
    check_engine()
    with make_server("127.0.0.1", args.port, Store(Control(args.state))) as server:
        print(f"榫谱已启动 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
