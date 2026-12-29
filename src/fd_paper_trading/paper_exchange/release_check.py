"""Read the private target checklist. No network, database access or activation."""
import argparse
import json
from pathlib import Path

from . import acceptance, site_bundle, site_plan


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


def append_stage(data, folder, source, now):
    """Archive a reviewed stage, even on hold. Never change a previous evidence file."""
    status = acceptance.matrix(data, source, now=now)["rollout"]
    if status["state"] != "pending":
        raise ValueError
    stages = data.get("rollout", [])
    previous = stages[-1]["digest"] if stages else data["acceptance"]["review"]["evidence_digest"]
    form = acceptance.read(folder / "decision.json")
    if set(form) != {"percent", "reference", "at", "decision"} or form["percent"] != status["next_percent"]:
        raise ValueError
    entry = dict(form, capacity=acceptance.read(folder / "capacity.json"),
                 stability=acceptance.read(folder / "soak.json"))
    entry["digest"] = site_plan.stage_digest(previous, entry)
    output = dict(data, rollout=[*stages, entry])
    if acceptance.matrix(output, source, now=now)["rollout"]["state"] == "invalid":
        raise ValueError
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("public", "local_synthetic"), required=True)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--report", type=Path, help="Write a new redacted decision file")
    output.add_argument("--fingerprint", choices=("plan", "review"), help="Print only the private content digest")
    parser.add_argument("--rollout", action="store_true", help="Require all three post-approval load stages")
    parser.add_argument("--stage-folder", type=Path, help="Read capacity.json, soak.json and decision.json")
    parser.add_argument("--archive", type=Path, help="Create the next private evidence file")
    args = parser.parse_args(argv)
    if bool(args.stage_folder) != bool(args.archive) or (args.stage_folder and not args.rollout):
        parser.error("Recording a stage requires --rollout, --stage-folder and --archive together")
    if args.fingerprint and args.rollout:
        parser.error("Fingerprint the original site review separately")
    checked_at = int(acceptance.time())
    data = acceptance.read()
    if args.stage_folder:
        try:
            data = append_stage(data, args.stage_folder.resolve(), args.source, checked_at)
            site_bundle.save_private(args.archive, data)
        except (KeyError, TypeError, ValueError, OSError, RecursionError, AttributeError):
            print("Stage unavailable. Check the approved site record, stage order, observations and unused output path.")
            return 2
    if args.fingerprint:
        try:
            print(_fingerprint(args.fingerprint, data, args.source, checked_at))
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            print("Cannot fingerprint. Check the plan, evidence, timestamps and deployment settings.")
            return 2
        return 0
    review = acceptance.matrix(data, args.source, now=checked_at)
    output = dict(checked_at=checked_at, source=args.source, **review)
    if args.rollout:
        output["site_complete"] = review["complete"]
        output["complete"] = review["rollout"]["state"] == "complete"
        if not output["complete"]:
            output["blockers"] = [*review["blockers"], "rollout_" + review["rollout"]["state"]]
    if args.report:
        try:
            with args.report.open("x", encoding="utf-8") as stream:
                json.dump(output, stream, indent=2)
        except OSError:
            parser.error("Choose a writable, unused report path")
    print(json.dumps(output))
    if args.rollout:
        return {"complete": 0, "pending": 3}.get(review["rollout"]["state"], 2)
    return 0 if review["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
