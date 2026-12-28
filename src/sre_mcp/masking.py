"""Masking of secrets and hidden names, and bounds on every tool response."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

MASK = "[masqué]"

# One word of an identifier (split on _ . -) that names a secret: DB_PASSWORD, x-api-key, AWS_SECRET_ACCESS_KEY.
_SECRET_WORD = r"(?i:password|passwd|pass|pwd|secret|token|apikey|key|auth|authorization|credentials?)"
_SECRET_IDENT = (
    r"(?:(?:[A-Za-z0-9]+[_.-])*" + _SECRET_WORD + r"(?:[_.-][A-Za-z0-9]+)*"
    r"|[A-Za-z0-9]*[a-z0-9](?:Password|Secret|Token|Key|Auth))"  # camelCase: apiKey, accessToken
)
_VALUE = r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&\"'}\]]+)"


def _keep_quotes(match: re.Match, group: int) -> str:
    value = match.group(group)
    quote = value[0] if value[0] in "\"'" else ""
    return quote + MASK + quote


_SECRETS = [
    (re.compile(r"Bearer\s+\S+", re.I), "Bearer " + MASK),
    (re.compile(r"(Basic\s+)[A-Za-z0-9+/=]{6,}", re.I), r"\1" + MASK),
    (re.compile(r"sk-ant-[\w-]+"), MASK),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), MASK),  # OpenAI and similar
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), MASK),  # Google
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), MASK),  # GitHub
    (re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"), MASK),  # JWT
    (re.compile(r"(://[^:/\s@]*:)[^@/\s]+@"), r"\1" + MASK + "@"),  # password in a URL
    # A Kubernetes env pair, name and value on two lines (also inside a diff).
    (
        re.compile(r"(name:\s*[\"']?(?:" + _SECRET_IDENT + r")[\"']?[ \t]*\n[+\- \t]*value:[ \t]*)" + _VALUE),
        lambda m: m.group(1) + _keep_quotes(m, 2),
    ),
    # key=value, key: value, "key": "value".
    (
        re.compile(r"(?<![A-Za-z0-9_.-])(" + _SECRET_IDENT + r")([\"']?[ \t]*[=:][ \t]*)(?!Basic\s|Bearer\s|\[masqué\])"
                   + _VALUE),
        lambda m: m.group(1) + m.group(2) + _keep_quotes(m, 3),
    ),
]
_SECRET_NAME = re.compile(r"^(?:" + _SECRET_IDENT + r")$")


def is_secret_name(name: str) -> bool:
    """DB_PASSWORD, x-api-key, apiKey, http.request.header.authorization: names whose value is a secret."""
    return bool(_SECRET_NAME.match(name))


class Masker:
    def __init__(
        self,
        hidden_names: Iterable[str] = (),
        hidden_terms: Iterable[str] = (),
        hidden_attribute_prefixes: Iterable[str] = (),
    ):
        self.hidden_names = [n.lower() for n in hidden_names if n]
        self.prefixes = tuple(p for p in hidden_attribute_prefixes if p)
        words = sorted({*hidden_terms, *hidden_names} - {""}, key=len, reverse=True)
        self._words = re.compile("|".join(re.escape(w) for w in words), re.I) if words else None

    def text(self, value: str) -> str:
        for pattern, replacement in _SECRETS:
            value = pattern.sub(replacement, value)
        if self._words:
            value = self._words.sub(MASK, value)
        return value

    def deep(self, node: Any) -> Any:
        """Mask every string of a JSON-like structure, keys included."""
        if isinstance(node, str):
            return self.text(node)
        if isinstance(node, dict):
            return {
                self.deep(k) if isinstance(k, str) else k: MASK
                if isinstance(k, str) and is_secret_name(k) and isinstance(v, (str, int, float)) else self.deep(v)
                for k, v in node.items()
            }
        if isinstance(node, (list, tuple)):
            return [self.deep(item) for item in node]
        return node

    def is_hidden(self, *values: str) -> bool:
        return any(name in (v or "").lower() for v in values for name in self.hidden_names)

    def env_value(self, name: str, value: str) -> str:
        if is_secret_name(name):
            return MASK
        return self.text(value)

    def attributes(self, attrs: dict) -> dict:
        kept = {}
        for key, value in attrs.items():
            if self.prefixes and key.startswith(self.prefixes):
                continue
            if is_secret_name(key):
                kept[self.text(key)] = MASK
                continue
            kept[self.text(key)] = self.text(value) if isinstance(value, str) else value
        return kept


def mark_bounds(payload: dict, cut: bool = False, **asked_applied: tuple[int, int]) -> dict:
    """Say when an answer is partial: a request lowered to its bound, or items cut."""
    lowered = {k: {"demande": a, "applique": b} for k, (a, b) in asked_applied.items() if a != b}
    if lowered:
        payload["bornes"] = lowered
    if lowered or cut:
        payload["tronque"] = True
    return payload


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def _lists(node: Any) -> Iterable[list]:
    if isinstance(node, list):
        yield node
        for item in node:
            yield from _lists(item)
    elif isinstance(node, dict):
        for item in node.values():
            yield from _lists(item)


def finish(payload: dict, limit: int = 30_000) -> str:
    """Serialize a tool response, trimming the biggest list until it fits."""
    out = _dump(payload)
    if len(out) <= limit:
        return out
    payload = json.loads(out)  # a private copy we can trim
    payload["tronque"] = True
    while len(out := _dump(payload)) > limit:
        candidates = [items for items in _lists(payload) if items]
        if not candidates:
            return _dump({"erreur": "réponse trop grande, préciser la demande", "tronque": True})
        biggest = max(candidates, key=lambda items: len(_dump(items)))
        biggest.pop()
    return out
