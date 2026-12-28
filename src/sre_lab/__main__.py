"""Command line of the lab: python -m sre_lab fault 06 | reset | verify [--only 06]."""

import argparse
import os
import sys
from pathlib import Path

from sre_lab.catalog import load_faults
from sre_lab.faults import Lab
from sre_lab.reader import write_reader_kubeconfig
from sre_lab.runner import SubprocessRunner
from sre_lab.verify import run_all

EVALS = Path("evals")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="sre_lab")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fault").add_argument("id")
    commands.add_parser("reset")
    commands.add_parser("verify").add_argument("--only", metavar="ID")
    commands.add_parser("reader-kubeconfig")
    scoring = commands.add_parser("score", help="compare an investigation folder with the real cause")
    scoring.add_argument("id")
    scoring.add_argument("folder")
    args = parser.parse_args(argv)

    if args.command == "score":
        import json

        import yaml

        from sre_lab.score import score

        fault_file = EVALS / "faults" / f"{args.id}.yaml"
        if not fault_file.is_file():
            print(f"error: unknown fault {args.id!r}", file=sys.stderr)
            return 1
        fault = yaml.safe_load(fault_file.read_text(encoding="utf-8"))
        diagnosis = json.loads((Path(args.folder) / "diagnosis.json").read_text(encoding="utf-8"))
        print(json.dumps(score(diagnosis, fault), ensure_ascii=False))
        return 0

    if args.command == "reader-kubeconfig":
        target = Path("data/sre-reader.kubeconfig")
        try:
            write_reader_kubeconfig(SubprocessRunner(), target)
        except (RuntimeError, OSError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(f"Wrote {target.as_posix()}: export SRE_READER_KUBECONFIG={target.as_posix()}")
        return 0

    gitops_dir = Path(os.environ.get("GITOPS_DIR", "../sre-lab-gitops"))
    lab = Lab(SubprocessRunner(), gitops_dir, Path("data/lab-state.json"))
    try:
        if args.command == "reset":
            print("Lab reset." if lab.reset() else "Nothing to reset.")
            return 0
        faults = load_faults(EVALS / "faults")
        wanted = args.id if args.command == "fault" else args.only
        if wanted and wanted not in faults:
            raise ValueError(f"unknown fault {wanted!r}, expected one of {', '.join(faults)}")
        if args.command == "fault":
            lab.inject(faults[wanted])
            print(f"Fault {wanted} injected.")
            return 0
        alerts_dir = Path(os.environ.get("SRE_ALERTS_DIR", "data/alerts"))
        selected = [faults[wanted]] if wanted else list(faults.values())
        results = run_all(lab, selected, alerts_dir, EVALS, report_name=f"labo-{wanted}" if wanted else "labo")
        return 0 if all(result.ok for result in results) else 1
    except (RuntimeError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
