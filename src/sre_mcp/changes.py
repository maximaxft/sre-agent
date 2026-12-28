"""Recent changes of the GitOps repository, read through the GitHub API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

from sre_mcp.masking import Masker, clamp, finish, mark_bounds

PATCH_CHARS = 4000


class ChangesTool:
    def __init__(self, repo: str, branch: str, masker: Masker, client: httpx.Client, token: str = "",
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.repo, self.branch, self.masker = repo, branch, masker
        self.client = client
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.now = now

    def _get(self, path: str, params: dict | None = None):
        response = self.client.get(path, params=params, headers=self.headers, timeout=20)
        if response.status_code in (403, 429) and response.headers.get("X-RateLimit-Remaining") == "0":
            reset = response.headers.get("X-RateLimit-Reset")
            when = (datetime.fromtimestamp(int(reset), timezone.utc).strftime("%H:%M UTC") if reset else "un moment")
            raise _Readable(f"limite de l'API GitHub atteinte, réessayer après {when}")
        if response.status_code >= 400:
            raise _Readable(f"GitHub a répondu {response.status_code} pour {self.repo}")
        return response.json()

    def get_recent_changes(self, hours: int = 24, limit: int = 10) -> str:
        asked = {"hours": hours, "limit": limit}
        hours, limit = clamp(hours, 1, 168), clamp(limit, 1, 30)
        since = (self.now() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            listed = self._get(f"/repos/{self.repo}/commits", {"sha": self.branch, "since": since, "per_page": limit})
            commits = []
            for entry in listed[:limit]:
                detail = self._get(f"/repos/{self.repo}/commits/{entry['sha']}")
                budget, files, cut = PATCH_CHARS, [], False
                for f in detail.get("files", []):
                    patch = f.get("patch") or ""
                    if len(patch) > budget:
                        patch, cut = patch[:budget], True
                    budget -= len(patch)
                    files.append({"nom": f.get("filename"), "statut": f.get("status"), "patch": patch})
                info = detail.get("commit", {})
                commits.append({
                    "sha": entry["sha"][:7],
                    "date": (info.get("author") or {}).get("date"),
                    "message": info.get("message", ""),
                    "fichiers": files,
                    "patch_tronque": cut,
                })
        except _Readable as error:
            return finish({"erreur": str(error)})
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            return finish({"erreur": f"GitHub injoignable : {type(error).__name__}"})
        cut = len(listed) >= limit or any(c["patch_tronque"] for c in commits)
        return finish(self.masker.deep(mark_bounds({
            "depot": self.repo, "branche": self.branch, "periode_heures": hours,
            "total": len(commits), "commits": commits,
        }, cut, hours=(asked["hours"], hours), limit=(asked["limit"], limit))))


class _Readable(Exception):
    """An error whose message can be shown to the agent as is."""
