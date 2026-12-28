import json

from sre_mcp.masking import MASK, Masker, clamp, finish

m = Masker(["flagd"], ["paymentFailure"], ["feature_flag"])


def test_secret_patterns_are_masked():
    s = m.text("Authorization: Bearer abc.def key=sk-ant-api03-XYZ postgres://u:pw@db:5432/x")
    assert "abc.def" not in s and "sk-ant" not in s and ":pw@" not in s
    assert "postgres://" in s and "db:5432" in s


def test_other_providers_keys_are_masked():
    s = m.text(
        "openai sk-proj-abcdefghijklmnopqrstuvwxyz0123 google AIzaSyA1234567890abcdefghijklmnopqrstu "
        "github ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    )
    assert "sk-proj" not in s and "AIzaSy" not in s and "ghp_" not in s


def test_key_value_secrets_are_masked():
    s = m.text("password=hunter2 api_key: abc123 token=xyz")
    assert "hunter2" not in s and "abc123" not in s and "xyz" not in s


def test_secret_like_env_names_hide_their_value():
    assert m.env_value("DB_PASSWORD", "hunter2") == MASK
    assert m.env_value("OPENAI_API_KEY", "x") == MASK
    assert m.env_value("PAYMENT_ADDR", "payment:8080") == "payment:8080"


def test_env_value_also_masks_hidden_terms():
    assert "flagd" not in m.env_value("FLAGD_HOST", "flagd")


def test_hidden_terms_are_masked_case_insensitively():
    assert "paymentfailure" not in m.text("flag PaymentFailure on").lower()


def test_hidden_names_are_masked_in_text():
    assert "flagd" not in m.text("dial tcp flagd:8013: connection refused").lower()


def test_hidden_names_match_inside_values():
    assert m.is_hidden("flagd-7c9f-abc") and not m.is_hidden("payment-5d8")
    assert m.is_hidden("x", "FLAGD")


def test_hidden_attribute_prefixes_drop_keys():
    assert m.attributes({"feature_flag.key": "x", "http.status_code": 500}) == {"http.status_code": 500}


def test_attribute_values_are_masked():
    assert m.attributes({"msg": "paymentFailure on"}) == {"msg": f"{MASK} on"}


def test_finish_caps_size_and_flags_truncation():
    out = json.loads(finish({"items": ["x" * 1000] * 100}, limit=5000))
    assert len(json.dumps(out, ensure_ascii=False)) <= 5000 and out["tronque"] is True
    assert out["items"]


def test_finish_trims_nested_lists():
    out = finish({"traces": [{"spans": ["y" * 500] * 100}]}, limit=3000)
    assert len(out) <= 3000 and json.loads(out)["tronque"] is True


def test_finish_leaves_small_payloads_alone():
    assert json.loads(finish({"a": [1, 2]})) == {"a": [1, 2]}


def test_finish_without_lists_still_fits():
    out = finish({"text": "z" * 10_000}, limit=1000)
    assert len(out) <= 1000 and json.loads(out)["tronque"] is True


def test_clamp_bounds_requests():
    assert clamp(10_000, 1, 200) == 200 and clamp(-3, 1, 200) == 1


def test_deep_masks_every_string_key_and_value():
    out = m.deep({"wait-for-flagd": ["paymentFailure", {"k": "Bearer abc"}], "n": 3})
    assert "flagd" not in json.dumps(out).lower() and "abc" not in json.dumps(out) and out["n"] == 3


import pytest as _pytest

from sre_mcp.masking import MASK as _MASK
from sre_mcp.masking import Masker as _Masker

_SECRET = "hunter2zz"


@_pytest.mark.parametrize("text", [
    f"POSTGRES_PASSWORD={_SECRET}",
    f"AWS_SECRET_ACCESS_KEY={_SECRET}",
    f"DB_TOKEN: {_SECRET}",
    f'{{"level":"error","password":"{_SECRET}"}}',
    f'token: "{_SECRET}"',
    f"password='{_SECRET} with spaces'",
    f"x-api-key: {_SECRET}",
    f"apiKey={_SECRET}",
    f"Authorization: Basic {_SECRET}Zm9vYmFy",
    f"redis://:{_SECRET}@cache:6379",
    f"- name: POSTGRES_PASSWORD\n  value: {_SECRET}",
    f"+        - name: DB_PASS\n+          value: \"{_SECRET}\"",
])
def test_common_secret_forms_are_masked(text):
    out = _Masker().text(text)
    assert _SECRET not in out and _MASK in out


@_pytest.mark.parametrize("text", ["replicas: 3", "monkey=banana", "keyboard: qwerty", "bypass=true",
                                    "- name: SHIPPING_ADDR\n  value: shipping:50051"])
def test_ordinary_values_stay(text):
    assert _Masker().text(text) == text


@_pytest.mark.parametrize("name", ["STRIPE_KEY", "DB_PASS", "GITHUB_TOKEN", "OAUTH_CLIENT_SECRET", "apiKey"])
def test_secret_env_names_are_masked(name):
    assert _Masker().env_value(name, _SECRET) == _MASK


def test_values_under_secret_keys_are_masked_in_structures():
    m = _Masker()
    assert m.deep({"password": _SECRET, "replicas": 3}) == {"password": _MASK, "replicas": 3}
    assert m.attributes({"http.request.header.x-api-key": _SECRET, "http.method": "GET"}) == {
        "http.request.header.x-api-key": _MASK, "http.method": "GET"}
