"""Drive the real workbench UI in two tabs against a live server.

The browser-side modules are imported by Node through a minimal DOM shim, so the
actual route/apply/refresh/catalog wiring runs against the real HTTP API: review
a frozen plan, register a genuine mirror, and draft a second plan from it.
"""
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.walkthrough import workbench  # noqa: E402  (namespace package)


def main():
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        with workbench(Path(tmp) / "control.sqlite") as base:
            env = dict(os.environ, TENON_BASE=base)
            result = subprocess.run(
                ["node", str(Path(__file__).with_suffix(".mjs"))],
                env=env, capture_output=True, text=True, timeout=120,
            )
    if result.returncode != 0:
        print(result.stdout, file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(result.returncode)
    print(result.stdout.strip())


if __name__ == "__main__":
    main()
