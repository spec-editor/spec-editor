"""Read native stand process counters on macOS and Linux.

@implements REQ-225
@implements REQ-226
"""

import json
import sys

import psutil


def main() -> None:
    """Report native threads and CPU; only an exited PID yields status 3."""
    try:
        process = psutil.Process(int(sys.argv[1]))
        cpu = process.cpu_percent(interval=0.05)
        print(json.dumps({"threads": process.num_threads(), "cpu": cpu}))
    except psutil.NoSuchProcess:
        sys.exit(3)


if __name__ == "__main__":
    main()
