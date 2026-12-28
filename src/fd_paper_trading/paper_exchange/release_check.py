"""Read the private target checklist. No network, database access or activation."""
import argparse
import json
from pathlib import Path

from . import acceptance, site_plan


def _fingerprint(target, data, source, now):
    site = data["acceptance"]
    if not acceptance.matches_site(site, source):
        raise ValueError
    if target == "plan":
        digest = site_plan.plan_digest(site)
        if not acceptance.blank(site) or not 0 <= now - site["plan"]["approved_at"] < acceptance.TTL:
            raise ValueError
        return digest
    digest = site_plan.review_digest(site)
    # Preview the validation with the requested decision, without modifying any files.
    candidate = dict(site, review=dict(site["review"], evidence_digest=digest))
    if not acceptance.matrix({"acceptance": candidate}, source, now=now)["complete"]:
        raise ValueError
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("public", "local_synthetic"), required=True)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--report", type=Path, help="Write a new redacted decision file")
    output.add_argument("--fingerprint", choices=("plan", "review"), help="Print only the private content digest")
    args = parser.parse_args(argv)
    checked_at = int(acceptance.time())
    data = acceptance.read()
    if args.fingerprint:
        try:
            print(_fingerprint(args.fingerprint, data, args.source, checked_at))
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            print("Cannot fingerprint. Check the plan, evidence, timestamps and deployment settings.")
            return 2
        return 0
    review = acceptance.matrix(data, args.source, now=checked_at)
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
