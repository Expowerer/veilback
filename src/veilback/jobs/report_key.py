"""Make or check the report key that encrypts finished 360 reports (docs/operator-guide.md, "Report key").

    python -m veilback.jobs.report_key --new       # on an offline machine: prints both halves once
    python -m veilback.jobs.report_key --public    # reads a private key from stdin, prints its public half (no secret)

Nothing is written to a file, the database or a log, and a private key is never an argument."""
from __future__ import annotations

import argparse
import base64
import sys
from typing import Sequence

from veilback.core import report_crypto as rc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--new", action="store_true", help="make a new key pair")
    what.add_argument("--public", action="store_true", help="the public half of the private key on stdin")
    args = ap.parse_args(argv)
    if args.new:
        private, public = rc.new_key_pair()
        print(f"SURVEYS_REPORT_KEY={private}")
        print(f"SURVEYS_REPORT_PUBLIC_KEY={public}")
        return 0
    try:
        private = rc.parse_private(sys.stdin.readline().strip().removeprefix("SURVEYS_REPORT_KEY="), "stdin")
    except rc.ReportKeyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(base64.b64encode(rc.public_of(private)).decode("ascii"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
