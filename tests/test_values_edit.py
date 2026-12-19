import yaml

from sre_lab.values_edit import set_value

VALUES = """\
components:
  checkout:
    # Keep this low.
    resources:
      limits:
        memory: 32Mi
    envOverrides:
      - name: OLD
        value: "1"
  recommendation:
    enabled: true
"""


def test_changes_a_value_and_keeps_the_rest():
    assert set_value(VALUES, "components.checkout.resources.limits.memory", "10Mi") == VALUES.replace("32Mi", "10Mi")


def test_creates_missing_keys():
    result = yaml.safe_load(set_value(VALUES, "components.recommendation.imageOverride.tag", "nope"))
    assert result["components"]["recommendation"] == {"enabled": True, "imageOverride": {"tag": "nope"}}


def test_creates_keys_under_an_empty_one():
    assert yaml.safe_load(set_value("components:\n", "components.quote.replicas", 2)) == {
        "components": {"quote": {"replicas": 2}}
    }


def test_replaces_a_whole_list():
    new = [{"name": "PAYMENT_ADDR", "value": "payment:9999"}]
    result = yaml.safe_load(set_value(VALUES, "components.checkout.envOverrides", new))
    assert result["components"]["checkout"]["envOverrides"] == new


def test_a_string_zero_stays_a_string():
    result = yaml.safe_load(set_value(VALUES, "components.shipping.replicas", "0"))
    assert result["components"]["shipping"]["replicas"] == "0"
