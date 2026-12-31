"""Print a read-only snapshot of Popcorn job status."""

import argparse
import json
import math
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, " ".join(message.splitlines()) + "\n")


def main():
    import judge
    import reader

    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("state")
    parser.add_argument("--now", type=float)
    args = parser.parse_args()
    now = time.time() if args.now is None else args.now
    if not math.isfinite(now):
        parser.error("--now must be finite")
    try:
        jobs = reader.read_state(args.state)
    except OSError as error:
        parser.error(str(error))
    print(json.dumps(judge.judge_jobs(jobs, now)))


if __name__ == "__main__":
    main()
