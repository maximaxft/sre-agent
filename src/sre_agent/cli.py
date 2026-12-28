"""The sre-agent command."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from sre_agent import check
from sre_agent.agent.runner import InvestigationResult, investigate
from sre_agent.config import ConfigError, choose_provider, load_config, load_dotenv, render_init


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


def _load(args: argparse.Namespace):
    load_dotenv(Path(".env"))
    path = Path(args.config)
    try:
        config = load_config(path)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return None, path, None
    data_dir = Path(config.agent.data_dir)
    if not data_dir.is_absolute():
        data_dir = path.resolve().parent / data_dir
    return config, path, data_dir


def summary(result: InvestigationResult) -> str:
    d = result.diagnosis
    verified = f"{sum(result.evidence)}/{len(result.evidence)}"
    cost = "unknown" if result.cost_usd is None else f"{result.cost_usd:.2f} $"
    parts = [result.statut]
    if d:
        parts += [d.statut, d.composant or "-", d.categorie or "-", f"evidence verified {verified}"]
    parts.append(f"cost {cost}")
    if result.error:
        parts.append(result.error)
    return " | ".join(parts)


def _investigate(args: argparse.Namespace) -> int:
    from orchestrator.investigations import new_id, save_result

    config, path, data_dir = _load(args)
    if config is None:
        return 1
    data = json.loads(Path(args.alert).read_text(encoding="utf-8"))
    payload = data["payload"] if isinstance(data, dict) and "received_at" in data and "payload" in data else data
    result = asyncio.run(investigate(payload, config, path))
    folder = save_result(data_dir / "investigations", new_id(payload, datetime.now(timezone.utc)), payload, result,
                         config.agent.model)
    print(folder)
    print(summary(result))
    return 0 if result.statut == "ok" else 1


def _run(args: argparse.Namespace) -> int:
    import uvicorn

    from orchestrator.investigations import Investigations
    from orchestrator.receiver import create_app

    config, path, data_dir = _load(args)
    if config is None:
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    investigations = Investigations(config, path, data_dir)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        worker = asyncio.create_task(investigations.worker())
        yield
        worker.cancel()

    app = create_app(data_dir / "alerts", on_alert=investigations.submit, lifespan=lifespan)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _config_check(args: argparse.Namespace) -> int:
    load_dotenv(Path(".env"))
    results = check.run_checks(Path(args.config))
    try:
        "✓✗".encode(sys.stdout.encoding or "ascii")
        ascii_only = False
    except (UnicodeEncodeError, LookupError):
        ascii_only = True  # a Windows console in cp1252 would print both marks as "?"
    for item in results:
        print(item.line(ascii_only))
    return 1 if any(c.state == "fail" for c in results) else 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="sre-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="write a commented sre-agent.yaml")
    init.add_argument("--repo", default="<owner>/sre-lab-gitops", help="GitOps repository, owner/name")
    init.add_argument("--lab", action="store_true", help="settings for the kind lab of this repository")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    init.add_argument("--output", default="sre-agent.yaml", help=argparse.SUPPRESS)

    run = commands.add_parser("run", help="receive alerts and investigate them, one at a time")
    run.add_argument("--config", default="sre-agent.yaml")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=9095)

    one = commands.add_parser("investigate", help="investigate one saved alert")
    one.add_argument("alert", help="a file from the receiver, or a bare Alertmanager payload")
    one.add_argument("--config", default="sre-agent.yaml")

    conf = commands.add_parser("config", help="configuration commands")
    conf_commands = conf.add_subparsers(dest="config_command", required=True)
    conf_check = conf_commands.add_parser("check", help="check the model, the cluster access and the GitOps repository")
    conf_check.add_argument("--config", default="sre-agent.yaml")

    args = parser.parse_args(argv)
    handlers = {"init": _init, "run": _run, "investigate": _investigate, "config": _config_check}
    return handlers[args.command](args)
