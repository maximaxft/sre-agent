import json
from datetime import datetime, timedelta, timezone

import httpx

from sre_mcp.changes import ChangesTool
from sre_mcp.masking import Masker

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def commit(sha, message="chore: update values", patch="-  memory: 32Mi\n+  memory: 10Mi"):
    return {
        "sha": sha,
        "commit": {"message": message, "author": {"date": "2026-12-28T11:00:00Z", "name": "lab"}},
        "files": [{"filename": "otel-demo/values.yaml", "status": "modified", "patch": patch}],
    }


class GitHub:
    def __init__(self, commits=(), status=200, headers=None):
        self.commits = {c["sha"]: c for c in commits}
        self.status, self.headers, self.requests = status, headers or {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, headers=self.headers, json={"message": "API rate limit exceeded"})
        path = request.url.path
        if path.endswith("/commits"):
            return httpx.Response(200, json=[{"sha": sha} for sha in self.commits])
        return httpx.Response(200, json=self.commits[path.rsplit("/", 1)[1]])


def tool(github, token=""):
    client = httpx.Client(transport=httpx.MockTransport(github), base_url="https://api.github.com")
    return ChangesTool("me/sre-lab-gitops", "main", Masker(["flagd"], ["paymentFailure"], []), client,
                       token=token, now=lambda: NOW)


def test_lists_commits_with_their_diff():
    out = json.loads(tool(GitHub([commit("abcdef1234567")])).get_recent_changes())
    c = out["commits"][0]
    assert c["sha"] == "abcdef1" and c["message"] == "chore: update values" and c["date"] == "2026-12-28T11:00:00Z"
    assert c["fichiers"][0]["nom"] == "otel-demo/values.yaml" and "10Mi" in c["fichiers"][0]["patch"]


def test_window_and_count_are_bounded():
    github = GitHub()
    tool(github).get_recent_changes(hours=9999, limit=9999)
    params = github.requests[0].url.params
    assert params["sha"] == "main" and int(params["per_page"]) == 30
    since = datetime.fromisoformat(params["since"].replace("Z", "+00:00"))
    assert since == NOW - timedelta(hours=168)
    assert github.requests[0].url.path == "/repos/me/sre-lab-gitops/commits"


def test_long_patch_is_cut():
    out = json.loads(tool(GitHub([commit("a" * 40, patch="+" + "x" * 10_000)])).get_recent_changes())
    total = sum(len(f["patch"]) for f in out["commits"][0]["fichiers"])
    assert total <= 4000 and out["commits"][0]["patch_tronque"] is True


def test_rate_limit_is_a_readable_error():
    reset = int((NOW + timedelta(minutes=30)).timestamp())
    github = GitHub(status=403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
    out = json.loads(tool(github).get_recent_changes())
    assert out["erreur"] == "limite de l'API GitHub atteinte, réessayer après 12:30 UTC"


def test_other_http_errors_are_readable():
    out = json.loads(tool(GitHub(status=404)).get_recent_changes())
    assert "404" in out["erreur"]


def test_network_failure_is_readable():
    def boom(request):
        raise httpx.ConnectError("no route")

    out = json.loads(tool(boom).get_recent_changes())
    assert "GitHub injoignable" in out["erreur"]


FAKE_TOKEN = "x" * 12  # deliberately not a real-looking token


def test_token_is_sent_but_never_echoed():
    github = GitHub([commit("b" * 40)])
    out = tool(github, token=FAKE_TOKEN).get_recent_changes()
    assert github.requests[0].headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
    assert FAKE_TOKEN not in out
    failing = GitHub(status=500)
    assert FAKE_TOKEN not in tool(failing, token=FAKE_TOKEN).get_recent_changes()


def test_hidden_terms_in_diff_are_masked():
    out = tool(GitHub([commit("c" * 40, message="enable paymentFailure", patch="+ flagd: on")])).get_recent_changes()
    assert "paymentFailure" not in out and "flagd" not in out.lower()


def test_lowered_window_is_marked_tronque():
    out = json.loads(tool(GitHub()).get_recent_changes(hours=720, limit=5))
    assert out["tronque"] is True and out["bornes"] == {"hours": {"demande": 720, "applique": 168}}
