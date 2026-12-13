"""Login must not probe IMDS, must share one Cognito client, and must not repeat work."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import jwt
from botocore import UNSIGNED

import pyemvue.auth as auth_mod
from pyemvue import PyEmVue
from pyemvue.auth import Auth, cognito_client_config


def _token(exp_offset: int = 3600) -> str:
    return jwt.encode({"exp": int(time.time()) + exp_offset}, "k", algorithm="HS256")


def _forbid_credential_lookup(*_a, **_k):
    raise AssertionError("boto3 looked up AWS credentials (IMDS probe)")


def test_client_is_unsigned_and_never_resolves_credentials():
    with patch("botocore.session.Session.get_credentials", _forbid_credential_lookup):
        auth = Auth("https://example.invalid", username="a@b.c", password="pw")
    cfg = auth.cognito.client.meta.config
    assert cfg.signature_version is UNSIGNED
    assert cfg.connect_timeout == 6.03
    assert cfg.read_timeout == 10.03
    assert cfg.retries == {"total_max_attempts": 2, "mode": "standard"}


def test_cognito_client_config_defaults():
    cfg = cognito_client_config()
    assert cfg.signature_version is UNSIGNED
    assert cfg.connect_timeout == 5.0


def test_decode_token_needs_no_network():
    auth = Auth("https://example.invalid", username="a@b.c", password="pw")
    with patch("requests.get", side_effect=AssertionError("network used")):
        claims = auth._decode_token(_token())
    assert claims["exp"] > time.time()


def _fake_authenticate(self, password, client_metadata=None):
    self.id_token, self.access_token = _token(), _token()
    self.refresh_token, self.token_type = "refresh", "Bearer"


def test_password_login_is_one_sign_in_one_jwks_one_client():
    auth_mod._jwks_cache = None
    jwks_get = MagicMock()
    jwks_get.return_value.json.return_value = {"keys": []}
    customer = MagicMock(status_code=200)
    customer.json.return_value = {"customerGid": 7, "email": "a@b.c"}
    renew = MagicMock()
    with (
        patch("botocore.session.Session.get_credentials", _forbid_credential_lookup),
        patch("pycognito.Cognito.authenticate", _fake_authenticate),
        patch("pycognito.Cognito.renew_access_token", renew),
        patch(
            "pycognito.Cognito.get_user",
            return_value=SimpleNamespace(_data={"email": "a@b.c"}),
        ),
        patch("requests.get", jwks_get),
        patch("requests.request", return_value=customer) as api,
    ):
        vue = PyEmVue()
        assert vue.login(username="a@b.c", password="pw") is True

    renew.assert_not_called()  # password login already issued fresh tokens
    assert jwks_get.call_count == 1  # one JWKS download, shared
    assert vue.auth.cognito.client is vue.auth_v1.cognito.client  # one client/pool
    assert vue.auth_v1.tokens is vue.auth.tokens
    assert api.call_count == 1  # customer details only


def test_token_login_refreshes_once_and_shares_client():
    auth_mod._jwks_cache = {"keys": []}
    customer = MagicMock(status_code=200)
    customer.json.return_value = {"customerGid": 7, "email": "a@b.c"}
    calls = []

    def fake_renew(self):
        calls.append(1)
        self.id_token, self.access_token = _token(), _token()
        self.token_type = "Bearer"

    with (
        patch("pycognito.Cognito.renew_access_token", fake_renew),
        patch(
            "pycognito.Cognito.get_user",
            return_value=SimpleNamespace(_data={"email": "a@b.c"}),
        ),
        patch("requests.get", side_effect=AssertionError("JWKS must be cached")),
        patch("requests.request", return_value=customer),
    ):
        vue = PyEmVue()
        assert vue.login(id_token=_token(), access_token=_token(), refresh_token="r")
    assert len(calls) == 1
    assert vue.auth.cognito.client is vue.auth_v1.cognito.client


def test_unknown_key_id_refetches_jwks_once():
    auth_mod._jwks_cache = {"keys": []}
    fresh = MagicMock()
    fresh.json.return_value = {"keys": [{"kid": "new"}]}
    attempts = []

    def flaky(self, password, client_metadata=None):
        attempts.append(1)
        if len(attempts) == 1:
            raise IndexError("kid not in pool_jwk")
        _fake_authenticate(self, password)

    with patch("pycognito.Cognito.authenticate", flaky), patch(
        "requests.get", return_value=fresh
    ) as get:
        auth = Auth("https://example.invalid", username="a@b.c", password="pw")
        tokens = auth.refresh_tokens()
    assert len(attempts) == 2 and get.call_count == 1
    assert tokens["refresh_token"] == "refresh"
