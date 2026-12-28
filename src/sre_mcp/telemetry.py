"""Telemetry tools: Prometheus metrics, OpenSearch logs, Jaeger traces.

Every backend is reached through the Kubernetes API server's service proxy,
with GET only, so the read-only account is enough.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sre_mcp.masking import Masker, clamp, finish, mark_bounds

PROMETHEUS = "prometheus:9090"
OPENSEARCH = "opensearch:9200"
JAEGER = "jaeger:16686"
JAEGER_API = "jaeger/ui/api/v3"
MAX_SERIES = 20
MAX_POINTS = 60
MAX_SPANS = 50
MESSAGE_CHARS = 500


class ProxyError(Exception):
    """An HTTP error returned by a backend through the proxy."""

    def __init__(self, status: int, body: str = ""):
        super().__init__(f"{status} {body[:200]}")
        self.status = status
        self.body = body


Proxy = Callable[[str, str, dict], str]


def _value(value: dict) -> Any:
    """The plain value of an OTLP AnyValue."""
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value:
            return value[key]
    if "arrayValue" in value:
        return [_value(v) for v in value["arrayValue"].get("values", [])]
    return None


def _attrs(items: list[dict]) -> dict:
    return {item["key"]: _value(item.get("value", {})) for item in items or []}


def _rfc3339(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TelemetryTools:
    def __init__(self, proxy: Proxy, masker: Masker,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.proxy = proxy
        self.masker = masker
        self.now = now

    def _get(self, backend: str, path: str, params: dict) -> dict:
        return json.loads(self.proxy(backend, path, params))

    def _done(self, payload: dict) -> str:
        return finish(self.masker.deep(payload))

    @staticmethod
    def _unreachable(name: str, error: Exception) -> str:
        return finish({"erreur": f"{name} injoignable : {error}"})

    # -- metrics ---------------------------------------------------------

    def query_metrics(self, promql: str, minutes: int = 0) -> str:
        asked = minutes
        try:
            if minutes <= 0:
                body = self._get(PROMETHEUS, "api/v1/query", {"query": promql})
            else:
                minutes = clamp(minutes, 1, 360)
                end = int(self.now().timestamp())
                step = max(15, math.ceil(minutes * 60 / MAX_POINTS))
                body = self._get(PROMETHEUS, "api/v1/query_range", {
                    "query": promql, "start": end - minutes * 60, "end": end, "step": step,
                })
        except ProxyError as error:
            try:
                reason = json.loads(error.body).get("error", error.body)
            except ValueError:
                reason = error.body
            return finish({"erreur": f"requête PromQL refusée ({error.status}) : {self.masker.text(str(reason))[:500]}"})
        except Exception as error:  # network, timeout, bad body
            return self._unreachable("Prometheus", error)
        result = body.get("data", {}).get("result", [])
        series = [s for s in result if not self.masker.is_hidden(*s.get("metric", {}).values())]
        out, cut = [], len(series) > MAX_SERIES
        for s in series[:MAX_SERIES]:
            item = {"libelles": s.get("metric", {})}
            if "value" in s:
                item["valeur"] = s["value"][1]
            else:
                values = s.get("values", [])
                cut = cut or len(values) > MAX_POINTS
                item["points"] = [[int(float(t)), v] for t, v in values][-MAX_POINTS:]
            out.append(item)
        bounds = {"minutes": (asked, minutes)} if asked > 0 else {}
        return self._done(mark_bounds({
            "requete": promql,
            "periode_minutes": max(minutes, 0),
            "total": len(series),
            "series": out,
        }, cut, **bounds))

    # -- logs ------------------------------------------------------------

    def search_logs(self, service: str = "", text: str = "", minutes: int = 15,
                    severity: str = "", limit: int = 50) -> str:
        asked = {"minutes": minutes, "limit": limit}
        minutes, limit = clamp(minutes, 1, 120), clamp(limit, 1, 200)
        must: list[dict] = [{"range": {"observedTimestamp": {"gte": f"now-{minutes}m"}}}]
        if service:
            must.append({"term": {"resource.service.name.keyword": service}})
        if text:
            must.append({"match_phrase": {"body": text}})
        if severity:
            must.append({"match": {"severity.text": severity}})
        must_not = [{"wildcard": {"resource.service.name.keyword": f"*{name}*"}} for name in self.masker.hidden_names]
        query = {
            "size": limit,
            "sort": [{"observedTimestamp": {"order": "desc"}}],
            "query": {"bool": {"must": must, "must_not": must_not}},
            "_source": ["observedTimestamp", "body", "severity", "resource.service.name"],
        }
        try:
            body = self._get(OPENSEARCH, "otel-logs-*/_search",
                             {"source": json.dumps(query), "source_content_type": "application/json"})
        except Exception as error:
            return self._unreachable("OpenSearch", error)
        lines, hits = [], body.get("hits", {}).get("hits", [])
        cut = len(hits) >= limit  # a full page: there may be more lines
        for hit in hits:
            doc = hit.get("_source", {})
            resource = doc.get("resource", {})
            name = resource.get("service.name") or resource.get("service", {}).get("name", "")
            if self.masker.is_hidden(name):
                continue
            message = doc.get("body")
            message = message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)
            cut = cut or len(message) > MESSAGE_CHARS
            lines.append({
                "heure": doc.get("observedTimestamp"),
                "service": name,
                "severite": (doc.get("severity") or {}).get("text"),
                "message": self.masker.text(message)[:MESSAGE_CHARS],
            })
        return self._done(mark_bounds({"periode_minutes": minutes, "total": len(lines), "lignes": lines}, cut,
                                      minutes=(asked["minutes"], minutes), limit=(asked["limit"], limit)))

    # -- traces ----------------------------------------------------------

    def get_traces(self, service: str, minutes: int = 15, errors_only: bool = False, limit: int = 5) -> str:
        asked = {"minutes": minutes, "limit": limit}
        minutes, limit = clamp(minutes, 1, 60), clamp(limit, 1, 20)
        end = self.now()
        params = {
            "query.service_name": service,
            "query.start_time_min": _rfc3339(end - timedelta(minutes=minutes)),
            "query.start_time_max": _rfc3339(end),
            "query.search_depth": limit,
        }
        try:
            body = self._get(JAEGER, f"{JAEGER_API}/traces", params)
        except ProxyError as error:
            if error.status == 404:
                body = {"result": {"resourceSpans": []}}
            else:
                return self._unreachable("Jaeger", error)
        except Exception as error:
            return self._unreachable("Jaeger", error)

        spans_by_trace: dict[str, list[dict]] = defaultdict(list)
        for resource_spans in body.get("result", {}).get("resourceSpans", []):
            span_service = _attrs(resource_spans.get("resource", {}).get("attributes", [])).get("service.name", "")
            if self.masker.is_hidden(str(span_service)):
                continue
            for scope in resource_spans.get("scopeSpans", []):
                for span in scope.get("spans", []):
                    start, stop = int(span.get("startTimeUnixNano", 0)), int(span.get("endTimeUnixNano", 0))
                    status = span.get("status") or {}
                    error = status.get("code") in ("STATUS_CODE_ERROR", 2)
                    item = {
                        "service": span_service,
                        "nom": span.get("name"),
                        "debut_ns": start,
                        "duree_ms": round((stop - start) / 1e6, 3),
                        "statut": {"code": "erreur", "message": status.get("message", "")} if error else {"code": "ok"},
                        "attributs": self.masker.attributes(_attrs(span.get("attributes", []))),
                    }
                    exceptions = [
                        self.masker.attributes(_attrs(ev.get("attributes", [])))
                        for ev in span.get("events", []) if ev.get("name") == "exception"
                    ]
                    if exceptions:
                        item["exceptions"] = exceptions
                    spans_by_trace[span.get("traceId", "")].append(item)

        result = []
        for trace_id, spans in spans_by_trace.items():
            spans.sort(key=lambda s: s["debut_ns"])
            has_error = any(s["statut"]["code"] == "erreur" for s in spans)
            if errors_only and not has_error:
                continue
            result.append({
                "trace_id": trace_id,
                "debut_ns": spans[0]["debut_ns"],
                "en_erreur": has_error,
                "spans_total": len(spans),
                "spans": [{k: v for k, v in s.items() if k != "debut_ns"} for s in spans[:MAX_SPANS]],
            })
        result.sort(key=lambda t: t["debut_ns"], reverse=True)
        for trace in result:
            del trace["debut_ns"]
        cut = len(result) > limit or any(t["spans_total"] > MAX_SPANS for t in result[:limit])
        return self._done(mark_bounds({"service": service, "periode_minutes": minutes, "traces": result[:limit]}, cut,
                                      minutes=(asked["minutes"], minutes), limit=(asked["limit"], limit)))


def kube_proxy(api_client, namespace: str, timeout_s: float = 20) -> Proxy:
    """A Proxy that sends GET requests through the API server's service proxy."""

    def get(service_port: str, path: str, params: dict) -> str:
        request = api_client.param_serialize(
            method="GET",
            resource_path="/api/v1/namespaces/{namespace}/services/{name}/proxy/{path}",
            path_params={"namespace": namespace, "name": service_port, "path": path},
            query_params=list(params.items()),
            auth_settings=["BearerToken"],
        )
        response = api_client.call_api(*request, _request_timeout=timeout_s)
        data = response.read() if hasattr(response, "read") else response.data
        body = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data or "")
        if response.status >= 400:
            raise ProxyError(response.status, body)
        return body

    return get
