"""Read-only Kubernetes tools: get_resources and get_events."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from kubernetes.client.exceptions import ApiException

from sre_mcp.masking import Masker, clamp, finish, mark_bounds

KINDS = ("pods", "deployments", "replicasets", "statefulsets", "daemonsets", "services", "endpoints", "jobs", "nodes")
MAX_OBJECTS = 50


def _error(message: str) -> str:
    return finish({"erreur": message})


def _masked(method):
    """Last safety net: every string of the response goes through the masker."""
    def wrapper(self, *args, **kwargs):
        return finish(self.masker.deep(json.loads(method(self, *args, **kwargs))))
    wrapper.__name__, wrapper.__doc__ = method.__name__, method.__doc__
    return wrapper


def _api_error(error: ApiException) -> str:
    return _error(f"{error.status} {error.reason}")


class KubeTools:
    def __init__(self, core, apps, batch, masker: Masker, namespaces: list[str],
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.core, self.apps, self.batch = core, apps, batch
        self.masker = masker
        self.namespaces = list(namespaces)
        self.now = now

    # -- helpers ---------------------------------------------------------

    def _namespace(self, namespace: str) -> str | None:
        namespace = namespace or self.namespaces[0]
        return namespace if namespace in self.namespaces else None

    def _hidden(self, obj) -> bool:
        meta = obj.metadata
        labels = meta.labels or {}
        return self.masker.is_hidden(meta.name or "", *labels.keys(), *labels.values())

    def _text(self, value: Any) -> Any:
        return self.masker.text(value) if isinstance(value, str) else value

    def _env(self, env) -> list[dict]:
        out = []
        for var in env or []:
            if var.value_from is not None:
                source = var.value_from
                if source.secret_key_ref is not None:
                    ref = f"secretKeyRef: {source.secret_key_ref.name}/{source.secret_key_ref.key}"
                elif source.config_map_key_ref is not None:
                    ref = f"configMapKeyRef: {source.config_map_key_ref.name}/{source.config_map_key_ref.key}"
                elif source.field_ref is not None:
                    ref = f"fieldRef: {source.field_ref.field_path}"
                else:
                    ref = "valueFrom"
                out.append({"nom": var.name, "reference": self.masker.text(ref)})
            else:
                out.append({"nom": self.masker.text(var.name), "valeur": self.masker.env_value(var.name, var.value or "")})
        return out

    def _containers(self, containers, detail: bool) -> list[dict]:
        out = []
        for c in containers or []:
            resources = c.resources
            item = {
                "nom": c.name,
                "image": self._text(c.image),
                "limites": dict(resources.limits or {}) if resources else {},
                "demandes": dict(resources.requests or {}) if resources else {},
            }
            if detail:
                item["env"] = self._env(c.env)
                if c.env_from:
                    item["env_from"] = [
                        self.masker.text(f"configMapRef: {e.config_map_ref.name}") if e.config_map_ref
                        else self.masker.text(f"secretRef: {e.secret_ref.name}") if e.secret_ref else "envFrom"
                        for e in c.env_from
                    ]
                if c.volume_mounts:
                    item["volumes"] = [m.mount_path for m in c.volume_mounts]
            out.append(item)
        return out

    @staticmethod
    def _conditions(conditions) -> list[dict]:
        return [
            {"type": c.type, "statut": c.status, "raison": c.reason, "message": c.message}
            for c in conditions or []
        ]

    def _container_status(self, status) -> dict:
        item: dict[str, Any] = {"nom": status.name, "pret": status.ready, "redemarrages": status.restart_count}
        state = status.state
        if state and state.waiting:
            item["en_attente"] = {"raison": state.waiting.reason, "message": self._text(state.waiting.message)}
        if state and state.terminated:
            item["termine"] = {"raison": state.terminated.reason, "code": state.terminated.exit_code}
        last = status.last_state
        if last and last.terminated:
            item["dernier_arret"] = {
                "raison": last.terminated.reason,
                "code": last.terminated.exit_code,
                "fin": str(last.terminated.finished_at) if last.terminated.finished_at else None,
            }
        return item

    # -- summaries per kind ---------------------------------------------

    def _pod(self, p, detail: bool) -> dict:
        status = p.status
        item = {
            "nom": p.metadata.name,
            "phase": status.phase if status else None,
            "conteneurs": [self._container_status(s) for s in (status.container_statuses or [])] if status else [],
            "spec": self._containers(p.spec.containers if p.spec else [], detail),
        }
        if status and status.init_container_statuses:
            item["init"] = [self._container_status(s) for s in status.init_container_statuses]
        if detail:
            item["noeud"] = p.spec.node_name if p.spec else None
            item["conditions"] = self._conditions(status.conditions if status else None)
            item["demarre"] = str(status.start_time) if status and status.start_time else None
            if p.spec and p.spec.volumes:
                item["volumes"] = [
                    {"nom": v.name, "configmap": v.config_map.name} if v.config_map
                    else {"nom": v.name, "secret": v.secret.secret_name} if v.secret else {"nom": v.name}
                    for v in p.spec.volumes
                ]
        return item

    def _workload(self, obj, detail: bool) -> dict:
        spec, status = obj.spec, obj.status
        annotations = obj.metadata.annotations or {}
        item = {
            "nom": obj.metadata.name,
            "replicas": {
                "voulus": getattr(spec, "replicas", None),
                "prets": getattr(status, "ready_replicas", None) or 0,
                "a_jour": getattr(status, "updated_replicas", None) or 0,
                "disponibles": getattr(status, "available_replicas", None) or 0,
            },
            "conditions": self._conditions(getattr(status, "conditions", None)),
            "revision": annotations.get("deployment.kubernetes.io/revision"),
            "conteneurs": self._containers(spec.template.spec.containers if spec and spec.template else [], detail),
        }
        return item

    def _daemonset(self, obj, detail: bool) -> dict:
        status = obj.status
        return {
            "nom": obj.metadata.name,
            "voulus": status.desired_number_scheduled if status else None,
            "prets": status.number_ready if status else None,
            "conteneurs": self._containers(obj.spec.template.spec.containers, detail),
        }

    def _service(self, s, detail: bool) -> dict:
        return {
            "nom": s.metadata.name,
            "type": s.spec.type,
            "ports": [f"{p.port}/{p.protocol}->{p.target_port}" for p in s.spec.ports or []],
            "selecteur": s.spec.selector or {},
        }

    def _endpoints(self, e, detail: bool) -> dict:
        ready, not_ready = [], []
        for subset in e.subsets or []:
            ready += [a.target_ref.name if a.target_ref else a.ip for a in subset.addresses or []]
            not_ready += [a.target_ref.name if a.target_ref else a.ip for a in subset.not_ready_addresses or []]
        return {"nom": e.metadata.name, "prets": [self._text(x) for x in ready],
                "non_prets": [self._text(x) for x in not_ready]}

    def _job(self, j, detail: bool) -> dict:
        status = j.status
        return {
            "nom": j.metadata.name,
            "actifs": status.active or 0, "reussis": status.succeeded or 0, "echoues": status.failed or 0,
            "conditions": self._conditions(status.conditions),
        }

    def _node(self, n, detail: bool) -> dict:
        status = n.status
        return {
            "nom": n.metadata.name,
            "conditions": self._conditions(status.conditions),
            "capacite": dict(status.capacity or {}),
            "allouable": dict(status.allocatable or {}),
        }

    def _calls(self, kind: str):
        """The list call, the read call and the summary function of a kind."""
        core, apps, batch = self.core, self.apps, self.batch
        return {
            "pods": (core, "namespaced_pod", self._pod),
            "deployments": (apps, "namespaced_deployment", self._workload),
            "replicasets": (apps, "namespaced_replica_set", self._workload),
            "statefulsets": (apps, "namespaced_stateful_set", self._workload),
            "daemonsets": (apps, "namespaced_daemon_set", self._daemonset),
            "services": (core, "namespaced_service", self._service),
            "endpoints": (core, "namespaced_endpoints", self._endpoints),
            "jobs": (batch, "namespaced_job", self._job),
            "nodes": (core, "node", self._node),
        }[kind]

    # -- tools -----------------------------------------------------------

    @_masked
    def get_resources(self, kind: str, name: str = "", namespace: str = "") -> str:
        if kind not in KINDS:
            return _error(f"kind inconnu {kind!r} ; valeurs permises : {', '.join(KINDS)}")
        ns = self._namespace(namespace)
        if ns is None:
            return _error(f"espace {namespace!r} non autorisé ; espaces lisibles : {', '.join(self.namespaces)}")
        api, suffix, summary = self._calls(kind)
        args = {} if kind == "nodes" else {"namespace": ns}
        try:
            if name:
                if self.masker.is_hidden(name):
                    return _error(f"{kind}/{name} introuvable")
                obj = getattr(api, f"read_{suffix}")(name=name, **args)
                if self._hidden(obj):
                    return _error(f"{kind}/{name} introuvable")
                return finish({"kind": kind, "espace": ns, "objet": summary(obj, True)})
            items = [o for o in getattr(api, f"list_{suffix}")(**args).items if not self._hidden(o)]
        except ApiException as error:
            return _api_error(error)
        items.sort(key=lambda o: o.metadata.name or "")
        return finish(mark_bounds({
            "kind": kind, "espace": ns, "total": len(items),
            "objets": [summary(o, False) for o in items[:MAX_OBJECTS]],
        }, len(items) > MAX_OBJECTS))

    @_masked
    def get_events(self, object_name: str = "", namespace: str = "", minutes: int = 60,
                   warnings_only: bool = False, limit: int = 50) -> str:
        ns = self._namespace(namespace)
        if ns is None:
            return _error(f"espace {namespace!r} non autorisé ; espaces lisibles : {', '.join(self.namespaces)}")
        asked = {"minutes": minutes, "limit": limit}
        minutes, limit = clamp(minutes, 1, 360), clamp(limit, 1, 200)
        since = self.now() - timedelta(minutes=minutes)
        try:
            events = self.core.list_namespaced_event(namespace=ns).items
        except ApiException as error:
            return _api_error(error)
        selected = []
        for e in events:
            when = e.last_timestamp or e.event_time or e.first_timestamp or e.metadata.creation_timestamp
            target = e.involved_object
            if when is None or when < since or self.masker.is_hidden(target.name or ""):
                continue
            if object_name and object_name not in (target.name or ""):
                continue
            if warnings_only and e.type != "Warning":
                continue
            selected.append((when, e))
        selected.sort(key=lambda pair: pair[0], reverse=True)
        return finish(mark_bounds({
            "espace": ns,
            "periode_minutes": minutes,
            "total": len(selected),
            "evenements": [
                {
                    "heure": when.isoformat(),
                    "type": e.type,
                    "objet": f"{e.involved_object.kind}/{e.involved_object.name}",
                    "raison": e.reason,
                    "message": self.masker.text(e.message or ""),
                    "nombre": e.count,
                }
                for when, e in selected[:limit]
            ],
        }, len(selected) > limit, minutes=(asked["minutes"], minutes), limit=(asked["limit"], limit)))
