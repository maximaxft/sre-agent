import json
from datetime import datetime, timezone

from sre_mcp.masking import Masker
from sre_mcp.telemetry import ProxyError, TelemetryTools

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
MASKER = Masker(["flagd"], ["paymentFailure"], ["feature_flag"])


class FakeProxy:
    def __init__(self, body="{}", error=None):
        self.calls = []
        self.body, self.error = body, error

    def __call__(self, service_port, path, params):
        self.calls.append((service_port, path, params))
        if self.error:
            raise self.error
        return self.body if isinstance(self.body, str) else json.dumps(self.body)


def tools(proxy):
    return TelemetryTools(proxy, MASKER, now=lambda: NOW)


def vector(*metrics):
    return {"status": "success", "data": {"resultType": "vector",
                                          "result": [{"metric": m, "value": [1, "1"]} for m in metrics]}}


def test_instant_query_by_default():
    proxy = FakeProxy(vector({"__name__": "up", "job": "cart"}))
    out = json.loads(tools(proxy).query_metrics("up"))
    assert proxy.calls[0][:2] == ("prometheus:9090", "api/v1/query")
    assert out["series"][0]["libelles"]["job"] == "cart" and out["series"][0]["valeur"] == "1"


def test_range_query_has_at_most_60_points():
    proxy = FakeProxy({"status": "success", "data": {"resultType": "matrix", "result": []}})
    tools(proxy).query_metrics("up", minutes=99999)
    _, path, params = proxy.calls[0]
    assert path == "api/v1/query_range"
    assert int(params["step"]) >= 360
    assert (int(params["end"]) - int(params["start"])) / int(params["step"]) <= 60


def test_series_are_capped_at_20():
    proxy = FakeProxy(vector(*[{"pod": f"p{i}"} for i in range(50)]))
    out = json.loads(tools(proxy).query_metrics("up"))
    assert len(out["series"]) == 20 and out["total"] == 50


def test_series_with_flagd_labels_are_dropped():
    proxy = FakeProxy(vector({"job": "flagd"}, {"job": "cart"}))
    out = tools(proxy).query_metrics("up")
    assert "flagd" not in out.lower() and "cart" in out


def test_bad_promql_is_a_readable_error():
    proxy = FakeProxy(error=ProxyError(400, '{"status":"error","error":"parse error at char 3"}'))
    out = json.loads(tools(proxy).query_metrics("up{"))
    assert "parse error" in out["erreur"]


def log_hits(*docs):
    return {"hits": {"hits": [{"_source": d} for d in docs]}}


def log(service, body, severity="Error", ts="2026-12-28T11:59:00Z"):
    return {"observedTimestamp": ts, "body": body, "severity": {"text": severity},
            "resource": {"service.name": service}}


def test_logs_query_filters_service_and_window():
    proxy = FakeProxy(log_hits())
    tools(proxy).search_logs(service="checkout", text="refused", minutes=999, limit=999)
    service_port, path, params = proxy.calls[0]
    assert (service_port, path) == ("opensearch:9200", "otel-logs-*/_search")
    assert params["source_content_type"] == "application/json"
    query = json.loads(params["source"])
    assert query["size"] == 200
    must = json.dumps(query["query"])
    assert "now-120m" in must and "checkout" in must and "refused" in must
    assert query["sort"][0]["observedTimestamp"]["order"] == "desc"


def test_log_lines_are_cut_and_masked():
    proxy = FakeProxy(log_hits(log("payment", "paymentFailure " + "x" * 2000)))
    line = json.loads(tools(proxy).search_logs())["lignes"][0]
    assert len(line["message"]) <= 500 and "paymentFailure" not in line["message"]
    assert line == {**line, "service": "payment", "severite": "Error", "heure": "2026-12-28T11:59:00Z"}


def test_logs_of_hidden_services_are_dropped():
    proxy = FakeProxy(log_hits(log("flagd", "hello"), log("cart", "ok")))
    out = tools(proxy).search_logs()
    assert "flagd" not in out.lower() and "cart" in out


def span(trace, name, service_attrs=None, error=False, attrs=None, start=0, end=5_000_000, events=None):
    return {
        "traceId": trace, "spanId": name, "name": name,
        "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in (attrs or {}).items()],
        "status": {"code": "STATUS_CODE_ERROR", "message": "boom"} if error else {},
        "events": events or [],
    }


def traces(*groups):
    return {"result": {"resourceSpans": [
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
         "scopeSpans": [{"spans": spans}]}
        for service, spans in groups
    ]}}


def test_traces_use_v3_api_and_drop_flag_attributes():
    body = traces(("checkout", [span("t1", "PlaceOrder", attrs={"feature_flag.key": "paymentFailure",
                                                                  "rpc.method": "Charge"})]))
    proxy = FakeProxy(body)
    out = tools(proxy).get_traces("checkout", minutes=999, limit=999)
    service_port, path, params = proxy.calls[0]
    assert (service_port, path) == ("jaeger:16686", "jaeger/ui/api/v3/traces")
    assert params["query.service_name"] == "checkout" and params["query.search_depth"] == 20
    assert params["query.start_time_min"] == "2026-12-28T11:00:00Z"
    assert "feature_flag" not in out and "paymentFailure" not in out and "Charge" in out
    first = json.loads(out)["traces"][0]["spans"][0]
    assert first["service"] == "checkout" and first["duree_ms"] == 5.0


def test_errors_only_keeps_failing_traces():
    body = traces(("cart", [span("ok", "GetCart"), span("bad", "AddItem", error=True)]))
    out = json.loads(tools(FakeProxy(body)).get_traces("cart", errors_only=True))
    assert [t["trace_id"] for t in out["traces"]] == ["bad"]
    assert out["traces"][0]["spans"][0]["statut"] == {"code": "erreur", "message": "boom"}


def test_spans_of_hidden_services_are_dropped():
    body = traces(("flagd", [span("t1", "ResolveBoolean")]), ("cart", [span("t1", "GetCart")]))
    out = tools(FakeProxy(body)).get_traces("cart")
    assert "flagd" not in out.lower() and "ResolveBoolean" not in out


def test_exception_events_are_kept():
    ev = [{"name": "exception", "attributes": [{"key": "exception.message", "value": {"stringValue": "conn refused"}}]}]
    out = tools(FakeProxy(traces(("checkout", [span("t", "x", events=ev)])))).get_traces("checkout")
    assert "conn refused" in out


def test_spans_per_trace_are_capped_at_50():
    body = traces(("cart", [span("t", f"s{i}") for i in range(80)]))
    out = json.loads(tools(FakeProxy(body)).get_traces("cart"))
    assert len(out["traces"][0]["spans"]) == 50 and out["traces"][0]["spans_total"] == 80


def test_jaeger_404_means_no_traces():
    out = json.loads(tools(FakeProxy(error=ProxyError(404, "not found"))).get_traces("cart"))
    assert out["traces"] == []


def test_backend_down_is_a_readable_error():
    for call in (lambda t: t.query_metrics("up"), lambda t: t.search_logs(), lambda t: t.get_traces("cart")):
        out = json.loads(call(tools(FakeProxy(error=ConnectionError("timed out")))))
        assert "injoignable" in out["erreur"] and "timed out" in out["erreur"]


class FakeResponse:
    def __init__(self, status, data):
        self.status, self.data = status, data

    def read(self):
        return self.data


class FakeApiClient:
    def __init__(self, status=200, data=b'{"ok": true}'):
        self.status, self.data, self.serialized = status, data, None

    def param_serialize(self, **kwargs):
        self.serialized = kwargs
        return ("GET", "url", {}, None, [])

    def call_api(self, *args, **kwargs):
        return FakeResponse(self.status, self.data)


def test_kube_proxy_targets_the_service_proxy_path():
    from sre_mcp.telemetry import kube_proxy

    api = FakeApiClient()
    assert kube_proxy(api, "otel-demo")("prometheus:9090", "api/v1/query", {"query": "up"}) == '{"ok": true}'
    assert api.serialized["resource_path"] == "/api/v1/namespaces/{namespace}/services/{name}/proxy/{path}"
    assert api.serialized["path_params"] == {"namespace": "otel-demo", "name": "prometheus:9090", "path": "api/v1/query"}
    assert api.serialized["query_params"] == [("query", "up")]


def test_kube_proxy_turns_http_errors_into_proxy_errors():
    import pytest
    from sre_mcp.telemetry import kube_proxy

    with pytest.raises(ProxyError) as error:
        kube_proxy(FakeApiClient(404, b"404 page not found"), "otel-demo")("jaeger:16686", "x", {})
    assert error.value.status == 404 and "not found" in error.value.body


def test_lowered_log_request_is_marked_tronque():
    out = json.loads(tools(FakeProxy(log_hits(log("cart", "ok")))).search_logs(limit=10000, minutes=43200))
    assert out["tronque"] is True
    assert out["bornes"] == {"minutes": {"demande": 43200, "applique": 120}, "limit": {"demande": 10000, "applique": 200}}


def test_a_full_page_of_logs_says_there_may_be_more():
    hits = log_hits(*[log("cart", f"l{i}") for i in range(5)])
    assert json.loads(tools(FakeProxy(hits)).search_logs(limit=5))["tronque"] is True
    assert "tronque" not in json.loads(tools(FakeProxy(log_hits(log("cart", "x")))).search_logs(limit=5))


def test_a_cut_log_message_is_marked():
    out = json.loads(tools(FakeProxy(log_hits(log("cart", "x" * 2000)))).search_logs())
    assert out["tronque"] is True


def test_an_answer_within_bounds_has_no_tronque():
    out = json.loads(tools(FakeProxy(log_hits(log("cart", "ok")))).search_logs(limit=50, minutes=15))
    assert "tronque" not in out and "bornes" not in out


def test_cut_series_and_spans_are_marked():
    many = vector(*[{"job": f"j{i}"} for i in range(30)])
    assert json.loads(tools(FakeProxy(many)).query_metrics("up"))["tronque"] is True
    body = traces(("cart", [span("t", f"s{i}") for i in range(80)]))
    assert json.loads(tools(FakeProxy(body)).get_traces("cart", minutes=999))["bornes"]["minutes"]["applique"] == 60
    assert json.loads(tools(FakeProxy(body)).get_traces("cart"))["tronque"] is True
