"""Read the private target checklist. No network, database access or activation."""
import argparse
import json
from pathlib import Path

from . import acceptance


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("public", "local_synthetic"), required=True)
    parser.add_argument("--report", type=Path, help="Write a new redacted decision file")
    args = parser.parse_args(argv)
    checked_at = int(acceptance.time())
    review = acceptance.matrix(acceptance.read(), args.source, now=checked_at)
    output = dict(checked_at=checked_at, source=args.source, **review)
    if args.report:
        try:
            with args.report.open("x", encoding="utf-8") as stream:
                json.dump(output, stream, indent=2)
        except OSError:
            parser.error("Choose a writable, unused report path")
    print(json.dumps(output))
    return 0 if review["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
