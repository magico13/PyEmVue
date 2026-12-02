from __future__ import annotations

from datetime import datetime
import logging
import threading
import time
from typing import Any, Optional, Callable
import jwt
import requests

# These provide AWS cognito authentication support
from botocore import UNSIGNED
from botocore.config import Config as BotoConfig
from pycognito import Cognito
from pycognito.exceptions import TokenVerificationException

_LOGGER = logging.getLogger(__name__)

CLIENT_ID = "4qte47jbstod8apnfic0bunmrq"
USER_POOL = "us-east-2_ghlOXVLi1"
USER_POOL_URL = f"https://cognito-idp.us-east-2.amazonaws.com/{USER_POOL}"
JWKS_URL = USER_POOL_URL + "/.well-known/jwks.json"

# Cognito's InitiateAuth / RespondToAuthChallenge calls are unauthenticated, so the
# boto3 client must never go looking for AWS credentials. Without UNSIGNED, creating
# the client walks botocore's credential chain, which ends with probes of the EC2
# instance metadata service (169.254.169.254, ~1 s timeout each, ~2 s per client on a
# host that has no IMDS). It also defaults to a 60 s connect timeout and 5 legacy
# retries, so an unreachable address costs minutes rather than seconds.
COGNITO_CONNECT_TIMEOUT = 5.0
COGNITO_READ_TIMEOUT = 10.0


def cognito_client_config(
    connect_timeout: float = COGNITO_CONNECT_TIMEOUT,
    read_timeout: float = COGNITO_READ_TIMEOUT,
) -> BotoConfig:
    """Botocore config for the Cognito client: unsigned, short timeouts, at most 1 retry."""
    return BotoConfig(
        signature_version=UNSIGNED,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        retries={"max_attempts": 1, "mode": "standard"},
    )


_jwks_lock = threading.Lock()
_jwks_cache: Optional["dict[str, Any]"] = None


def get_jwks(force_refresh: bool = False, timeout: float = 5.0) -> "dict[str, Any]":
    """Return the user pool's JWKS, fetched at most once per process.

    Every Cognito instance and Auth object used to download this document
    separately (3-4 times per login).
    """
    global _jwks_cache
    with _jwks_lock:
        if _jwks_cache is None or force_refresh:
            response = requests.get(JWKS_URL, timeout=timeout)
            response.raise_for_status()
            _jwks_cache = response.json()
        return _jwks_cache


class Auth:
    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        connect_timeout: float = 6.03,
        read_timeout: float = 10.03,
        tokens: Optional["dict[str, Any]"] = None,
        token_updater: Optional[Callable[["dict[str, Any]"], None]] = None,
        max_retry_attempts: int = 5,
        initial_retry_delay: float = 0.5,
        max_retry_delay: float = 30.0,
        as_bearer: bool = False,
        cognito_client: Any = None,
    ):
        self.host = host
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.token_updater = token_updater
        self.as_bearer = as_bearer
        self.max_retry_attempts = max(max_retry_attempts, 1)
        self.initial_retry_delay = max(initial_retry_delay, 0.5)
        self.max_retry_delay = max(max_retry_delay, 0)
        self.tokens = {}

        self._password = None
        self.cognito: Optional[Cognito] = None

        has_tokens = bool(
            tokens
            and isinstance(tokens.get("access_token"), str)
            and tokens["access_token"].strip()
            and isinstance(tokens.get("id_token"), str)
            and tokens["id_token"].strip()
            and isinstance(tokens.get("refresh_token"), str)
            and tokens["refresh_token"].strip()
        )
        has_credentials = bool(
            isinstance(username, str)
            and username.strip()
            and isinstance(password, str)
            and password.strip()
        )

        if has_tokens:
            assert tokens is not None
            # use existing tokens
            self.cognito = Cognito(
                USER_POOL,
                CLIENT_ID,
                user_pool_region="us-east-2",
                id_token=tokens["id_token"],
                access_token=tokens["access_token"],
                refresh_token=tokens["refresh_token"],
                botocore_config=cognito_client_config(connect_timeout, read_timeout),
            )
            self.tokens = tokens
        elif has_credentials:
            assert username is not None and password is not None
            # log in with username and password
            self.cognito = Cognito(
                USER_POOL,
                CLIENT_ID,
                user_pool_region="us-east-2",
                username=username.strip(),
                botocore_config=cognito_client_config(connect_timeout, read_timeout),
            )
            self._password = password
        if self.cognito is not None and cognito_client is not None:
            # Share one client (and so one HTTPS connection pool) between the
            # legacy and v1 Auth objects instead of building a second one.
            self.cognito.client = cognito_client

    def refresh_tokens(self) -> "dict[str, str]":
        """Refresh and return new tokens."""
        if self.cognito is None:
            raise ValueError(
                "Either valid tokens (access_token, id_token, refresh_token) "
                "or non-empty username and password must be provided."
            )
        try:
            self._authenticate_or_renew()
        except (IndexError, TokenVerificationException):
            # Unknown signing key id: the pool may have rotated its keys.
            self.cognito.pool_jwk = get_jwks(force_refresh=True)
            self._authenticate_or_renew()
        self._password = None

        tokens = self._extract_tokens_from_cognito()
        self.tokens = tokens

        if self.token_updater is not None:
            self.token_updater(tokens)

        return tokens

    def _authenticate_or_renew(self) -> None:
        # Share one JWKS download across all Cognito/Auth instances.
        if self.cognito.pool_jwk is None:
            self.cognito.pool_jwk = get_jwks()
        if self._password:
            # A password login already returns a fresh id/access/refresh token set,
            # so the extra refresh-token round trip that used to follow is redundant.
            self.cognito.authenticate(password=self._password)
        else:
            self.cognito.renew_access_token()

    def get_username(self) -> str:
        """Get the username associated with the logged in user."""
        user = self.cognito.get_user()
        return user._data["email"]

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        """Make a request."""
        if not self.tokens or not self.tokens["access_token"]:
            raise ValueError("Not authenticated. Incorrect username or password?")

        dec_access_token = self._decode_token(self.tokens["access_token"])

        attempts = 0
        while attempts < self.max_retry_attempts:
            attempts += 1
            if datetime.now() > datetime.fromtimestamp(dec_access_token["exp"]):
                # expired, get new tokens
                self.tokens = self.refresh_tokens()

            response = self._do_request(method, path, **kwargs)

            if response.status_code == 401:
                # if unauthorized, try refreshing the tokens
                self.tokens = self.refresh_tokens()
                # then run the request again with updated tokens
                response = self._do_request(method, path, **kwargs)

            if response.status_code >= 500:
                # if server error, retry with exponential backoff
                delay = min(
                    self.initial_retry_delay * (2 ** (attempts - 1)),
                    self.max_retry_delay,
                )
                time.sleep(delay)
                continue

            if response.status_code < 500:
                return response

        return response

    def _extract_tokens_from_cognito(self) -> "dict[str, Any]":
        return {
            "access_token": self.cognito.access_token,
            "id_token": self.cognito.id_token,  # Emporia uses this token for authentication
            "refresh_token": self.cognito.refresh_token,
            "token_type": self.cognito.token_type,
        }

    def _do_request(self, method: str, path: str, **kwargs) -> requests.Response:
        headers = kwargs.get("headers")

        if headers is None:
            headers = {}
        else:
            headers = dict(headers)
        if self.as_bearer:
            # The newer API uses standard Bearer token authorization
            headers["Authorization"] = f"Bearer {self.tokens['id_token']}"
        else:
            headers["authtoken"] = self.tokens["id_token"]

        return requests.request(
            method,
            f"{self.host}/{path}",
            **kwargs,
            headers=headers,
            timeout=(self.connect_timeout, self.read_timeout),
        )

    def _decode_token(self, token: str, verify_exp: bool = False) -> dict:
        """Decode a JWT token's claims without verifying its signature.

        Only used to read the expiry before a request. Cognito verified the token
        when it was issued and the Emporia API verifies it on every call, so
        downloading the JWKS (a blocking network call) here added nothing.
        """
        return jwt.api_jwt.decode(
            token,
            options={
                "verify_signature": False,
                "verify_exp": verify_exp,
                "verify_iat": False,
                "verify_nbf": False,
                "verify_aud": False,
                "verify_iss": False,
            },
        )


class SimulatedAuth(Auth):
    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        as_bearer: bool = False,
        cognito_client: Any = None,
    ):
        self.host = host
        self.username = username
        self.password = password
        self.as_bearer = as_bearer
        self.connect_timeout = 6.03
        self.read_timeout = 10.03
        self.tokens = self.refresh_tokens()

    def refresh_tokens(self) -> dict[str, str]:
        return {"id_token": "simulator"}

    def get_username(self) -> str:
        """Get the username associated with the logged in user."""
        return self.username or "simulator"

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        """Make a request."""
        response = self._do_request(method, path, **kwargs)

        if response.status_code == 401:
            # if unauthorized, try refreshing the tokens
            self.tokens = self.refresh_tokens()
            # then run the request again with updated tokens
            response = self._do_request(method, path, **kwargs)

        return response
