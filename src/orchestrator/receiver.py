"""Receives Alertmanager webhooks and stores each one as a JSON file."""

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException, Request

MAX_BODY_BYTES = 1_048_576
log = logging.getLogger("sre_agent.receiver")


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "payload too large")
    return bytes(body)


def _parse(body: bytes) -> tuple[dict, str]:
    """Return the payload and its first alert name, or raise a 400."""
    try:
        payload = json.loads(body)
        alerts = payload["alerts"]
        if not all(isinstance(alert["labels"], dict) for alert in alerts):
            raise TypeError("labels must be a mapping")
        name = str(alerts[0]["labels"].get("alertname", ""))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise HTTPException(400, "not an Alertmanager webhook payload") from None
    return payload, re.sub(r"[^A-Za-z0-9_-]", "", name)[:64] or "unknown"


def create_app(alerts_dir: Path, on_alert: Optional[Callable[[dict], Any]] = None, lifespan=None) -> FastAPI:
    """on_alert is called with each payload once it is saved; lifespan is FastAPI's, for a worker."""
    app = FastAPI(title="sre-agent alert receiver", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.post("/alerts")
    async def receive(request: Request) -> dict:
        payload, name = _parse(await _read_body(request))
        now = datetime.now(timezone.utc)
        alerts_dir.mkdir(parents=True, exist_ok=True)
        target = alerts_dir / f"{now:%Y%m%dT%H%M%S.%fZ}-{name}.json"
        # Write then rename, so that readers never see a half-written file.
        partial = target.with_suffix(".tmp")
        partial.write_text(
            json.dumps({"received_at": now.isoformat(), "payload": payload}, indent=2),
            encoding="utf-8",
        )
        partial.replace(target)
        answer: dict = {"saved": target.name}
        if on_alert is not None:
            try:
                answer["investigation"] = on_alert(payload)
            except Exception:  # the alert is saved: never lose the 200 for a queueing problem
                log.exception("could not queue the alert %s", target.name)
        return answer

    return app


app = create_app(Path(os.environ.get("SRE_ALERTS_DIR", "data/alerts")))
