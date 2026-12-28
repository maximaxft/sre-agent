import json
from datetime import datetime, timedelta, timezone

from sre_lab.catalog import Expected, Fault, Injection
from sre_lab.verify import first_alert_after, run_all

START = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def write_alert(directory, seconds, name="PodContainerWaiting", status="firing", start=START):
    received = start + timedelta(seconds=seconds)
    path = directory / f"{received:%Y%m%dT%H%M%S.%fZ}-{name}.json"
    payload = {"status": status, "alerts": [{"labels": {"alertname": name}}]}
    path.write_text(json.dumps({"received_at": received.isoformat(), "payload": payload}))
    return path


def test_returns_the_first_matching_alert(tmp_path):
    write_alert(tmp_path, -10)
    write_alert(tmp_path, 5, name="KafkaConsumerLag")
    write_alert(tmp_path, 10, status="resolved")
    expected = write_alert(tmp_path, 20)
    write_alert(tmp_path, 30)

    assert first_alert_after(tmp_path, START, ["PodContainerWaiting"]) == expected


def test_can_look_for_a_resolved_alert(tmp_path):
    write_alert(tmp_path, 5)
    expected = write_alert(tmp_path, 10, status="resolved")

    assert first_alert_after(tmp_path, START, ["PodContainerWaiting"], status="resolved") == expected


def test_returns_none_without_a_match(tmp_path):
    write_alert(tmp_path, -10)

    assert first_alert_after(tmp_path, START, ["PodContainerWaiting"]) is None
    assert first_alert_after(tmp_path / "missing", START, ["PodContainerWaiting"]) is None


def fault(id, alert, transient=False):
    injection = (
        Injection(type="transient_flag", flag="f", variant="on", duration_s=1)
        if transient
        else Injection(type="flag", flag="f", variant="on")
    )
    expected = Expected(cause="c", correctif_par_pr=False, alertes=[alert], rien_a_corriger=transient)
    return Fault(id=id, nom=f"Panne {id}", injection=injection, attendu=expected)


class FakeLab:
    """Injecting a fault makes its alerts arrive, with the given status and delay."""

    def __init__(self, alerts_dir, arrivals):
        self.alerts_dir, self.arrivals, self.calls = alerts_dir, arrivals, []

    def reset(self):
        self.calls.append("reset")

    def inject(self, fault):
        self.calls.append(fault.id)
        for delay, status in self.arrivals.get(fault.id, []):
            write_alert(self.alerts_dir, delay, fault.attendu.alertes[0], status, datetime.now(timezone.utc))


def run(tmp_path, faults, arrivals):
    alerts = tmp_path / "alerts-in"
    alerts.mkdir()
    lab = FakeLab(alerts, arrivals)
    results = run_all(lab, faults, alerts, tmp_path / "evals", timeout_s=0.2, wait_ready=lambda: None, poll_s=0.01)
    [report] = (tmp_path / "evals/results").iterdir()
    return lab, results, report.read_text(encoding="utf-8")


def test_reports_delay_and_keeps_the_alert(tmp_path):
    lab, [result], report = run(tmp_path, [fault("06", "PodContainerWaiting")], {"06": [(90, "firing")]})

    assert result.alerte == "PodContainerWaiting"
    assert 89 < result.delai_s < 91
    assert result.ok
    assert lab.calls == ["reset", "06", "reset"]
    saved = json.loads((tmp_path / "evals/alerts/06.json").read_text())
    assert saved["payload"]["status"] == "firing"
    assert "| 06 | Panne 06 | PodContainerWaiting | 90 | ✓ |" in report


def test_missing_and_late_alerts_fail(tmp_path):
    faults = [fault("01", "ServiceHighErrorRate"), fault("02", "ServiceHighErrorRate")]
    _, results, report = run(tmp_path, faults, {"02": [(400, "firing")]})

    assert [r.ok for r in results] == [False, False]
    assert "| 01 | Panne 01 | — | — | ✗ |" in report


def test_transient_case_must_resolve(tmp_path):
    faults = [fault("00", "ServiceHighErrorRate", transient=True)]
    _, [result], _ = run(tmp_path, faults, {"00": [(60, "firing"), (200, "resolved")]})
    assert result.resolue is True and result.ok


def test_transient_case_that_never_resolves_fails(tmp_path):
    faults = [fault("00", "ServiceHighErrorRate", transient=True)]
    _, [result], _ = run(tmp_path, faults, {"00": [(60, "firing")]})
    assert result.resolue is False and not result.ok


def test_saved_alert_leaves_out_the_previous_fault(tmp_path):
    """Alertmanager adds recently resolved alerts of the same group to a firing message."""
    lab, alerts = FakeLab(tmp_path / "in", {}), tmp_path / "in"
    alerts.mkdir()

    def inject(_):
        path = write_alert(alerts, 1, "ContainerOOMKilled", start=datetime.now(timezone.utc))
        content = json.loads(path.read_text())
        content["payload"]["alerts"] = [
            {"status": "resolved", "labels": {"alertname": "ContainerOOMKilled", "pod": "checkout-1"}},
            {"status": "firing", "labels": {"alertname": "ContainerOOMKilled", "pod": "email-1"}},
        ]
        path.write_text(json.dumps(content))

    lab.inject = inject
    run_all(lab, [fault("05", "ContainerOOMKilled")], alerts, tmp_path / "evals",
            timeout_s=0.2, wait_ready=lambda: None, poll_s=0.01)

    saved = json.loads((tmp_path / "evals/alerts/05.json").read_text())
    assert [a["labels"]["pod"] for a in saved["payload"]["alerts"]] == ["email-1"]
