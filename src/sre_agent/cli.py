"""The sre-agent command."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sre_agent.config import choose_provider, load_dotenv, render_init


def _init(args: argparse.Namespace) -> int:
    target = Path(args.output)
    if target.exists() and not args.force:
        print(f"{target} already exists: add --force to overwrite it", file=sys.stderr)
        return 1
    load_dotenv(Path(".env"))
    provider, why = choose_provider(os.environ)
    target.write_text(render_init(args.lab, args.repo, os.environ), encoding="utf-8")
    print(f"wrote {target}: model provider {provider} ({why})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sre-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="write a commented sre-agent.yaml")
    init.add_argument("--repo", default="<owner>/sre-lab-gitops", help="GitOps repository, owner/name")
    init.add_argument("--lab", action="store_true", help="settings for the kind lab of this repository")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    init.add_argument("--output", default="sre-agent.yaml", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command == "init":
        return _init(args)
    return 2
