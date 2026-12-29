"""Assemble a private, unapproved draft from a blank checklist and four local reports."""
import argparse
import json
import os
from pathlib import Path
from time import time

from . import acceptance, recovery_proof, site_capacity, site_plan, site_review

FILES = {"soak": "soak.json", "peak": "capacity.json", "restore": "restore.json", "rollback": "cycle.json"}


def assemble(template, folder, source, now):
    identity = acceptance.identity()
    site = acceptance.read(template)["acceptance"]
    if not identity or not acceptance.blank(site):
        raise ValueError("Use a blank checklist and pin the deployment")
    if site_plan.pin():
        if not acceptance.matches_site(site, source) or site_plan.plan_digest(site) != site_plan.pin():
            raise ValueError("Expected the pre-approved plan")
    else:
        # Legacy unpinned reports can only produce a blocked diagnostic draft.
        if site["version"] != acceptance.VERSION or site["scope"] != "target" or any(site[k] for k in identity):
            raise ValueError("Invalid template")
        site.update(identity, source=source)
    for key, name in FILES.items():
        row = site["checks"][key]
        row.update(observation=acceptance.read(folder / name), at=now)
        if key == "soak":
            result = site_review.soak(row, site)
        elif key == "peak":
            result = site_capacity.check_peak(row, site)
        else:
            result = recovery_proof.check_proof(row, site, key)
        if not result:
            raise ValueError("Invalid measurement")
        # The checkers compare the input form with the actual observation.
        # Never use a template's zeroes as a fallback or grant an approval.
        _, measured, at = result
        if not 0 <= now - at < acceptance.TTL:
            raise ValueError("Stale measurement")
        for field in acceptance.CHECKS[key][1]:
            if field in site_plan.BUDGETS.get(key, ()):
                continue
            row[field] = measured[field]
            if type(row[field]) is not int:
                raise ValueError("Incomplete measurement")
        row["at"] = at
    return {"acceptance": site}


def save_private(path, data):
    payload = json.dumps(data, indent=2, allow_nan=False).encode()
    if len(payload) > acceptance.MAX_BYTES:
        raise ValueError("Oversized draft")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--source", required=True, choices=("local_synthetic", "public"))
    parser.add_argument("--draft", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        data = assemble(args.template.resolve(), args.folder.resolve(), args.source, int(time()))
        save_private(args.draft, data)
    except (KeyError, TypeError, ValueError, OSError, RecursionError, AttributeError):
        print("Draft unavailable. Check private inputs, deployment pins, measurement completeness and unused path.")
        return 2
    print("Draft saved on hold. Review all source reports, budgets, device checks and incidents before signing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
