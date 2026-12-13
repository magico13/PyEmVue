"""Non-blocking Cognito authentication and Emporia HTTP requests."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any, Optional, Union

import aiohttp
from pycognito.aws_srp import AWSSRP

from pyemvue.auth import CLIENT_ID, USER_POOL


class AuthenticationChallenge(Exception):
    """Cognito requires an additional sign-in step."""

    def __init__(self, name: str, session: str, parameters: dict[str, Any]) -> None:
        self.name = name
        self.session = session
        self.parameters = parameters
        super().__init__(f"Cognito authentication requires {name}")


class CognitoError(Exception):
    """Cognito rejected an authentication request."""

    def __init__(self, code: str, status: int, message: str) -> None:
        self.code = code
        self.status = status
        super().__init__(message)


class AsyncAuth:
    """Async Cognito SRP login, token refresh and authenticated requests."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        host: str = "https://api.emporiaenergy.com/v1",
        cognito_url: str = "https://cognito-idp.us-east-2.amazonaws.com/",
        tokens: Optional[dict[str, str]] = None,
    ) -> None:
        self._session = session
        self.host = host.rstrip("/")
        self._cognito_url = cognito_url
        self.tokens = dict(tokens) if tokens else {}
        self._refresh_lock = asyncio.Lock()

    async def _cognito(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with self._session.post(
            self._cognito_url,
            headers={
                "Content-Type": "application/x-amz-json-1.1",
                "X-Amz-Target": f"AWSCognitoIdentityProviderService.{operation}",
            },
            json=payload,
        ) as response:
            try:
                result = await response.json(content_type=None)
            except ValueError as error:
                response.raise_for_status()
                raise ValueError("Unexpected Cognito response") from error
            if response.status >= 400:
                details = result if isinstance(result, dict) else {}
                raw_code = details.get("__type") or response.headers.get(
                    "x-amzn-errortype"
                )
                code = (
                    raw_code.rsplit("#", 1)[-1].split(":", 1)[0]
                    if isinstance(raw_code, str)
                    else f"HTTP{response.status}"
                )
                raw_message = details.get("message") or details.get("Message")
                message = (
                    raw_message
                    if isinstance(raw_message, str)
                    else f"Cognito HTTP {response.status}"
                )
                raise CognitoError(code, response.status, message)
            if not isinstance(result, dict):
                raise ValueError("Unexpected Cognito response")
            return result

    def _store_tokens(self, result: dict[str, Any]) -> dict[str, str]:
        auth = result.get("AuthenticationResult", result)
        if not isinstance(auth, dict):
            raise ValueError("Invalid Cognito authentication result")
        access = auth.get("AccessToken")
        id_token = auth.get("IdToken")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(id_token, str)
            or not id_token
        ):
            raise ValueError("Cognito did not return access and ID tokens")
        refresh = auth.get("RefreshToken") or self.tokens.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise ValueError("Cognito did not return a refresh token")
        self.tokens = {
            "access_token": access,
            "id_token": id_token,
            "refresh_token": refresh,
        }
        return self.tokens

    async def login(self, username: str, password: str) -> dict[str, str]:
        """Authenticate using Cognito SRP without blocking on network I/O."""
        if not username or not username.strip() or not password or not password.strip():
            raise ValueError("Non-empty username and password required")

        # Use the existing pycognito dependency for local SRP mathematics.
        # Only the HTTP calls below perform network I/O.
        srp = AWSSRP(
            username.strip(), password, USER_POOL, CLIENT_ID, client=self._session
        )
        auth_params = srp.get_auth_params()
        initial = await self._cognito(
            "InitiateAuth",
            {
                "AuthFlow": "USER_SRP_AUTH",
                "AuthParameters": auth_params,
                "ClientId": CLIENT_ID,
            },
        )
        if initial.get("ChallengeName") == "PASSWORD_VERIFIER":
            challenge_response = srp.process_challenge(
                initial["ChallengeParameters"], auth_params
            )
            payload: dict[str, Any] = {
                "ClientId": CLIENT_ID,
                "ChallengeName": "PASSWORD_VERIFIER",
                "ChallengeResponses": challenge_response,
            }
            if initial.get("Session"):
                payload["Session"] = initial["Session"]
            result = await self._cognito("RespondToAuthChallenge", payload)
        else:
            result = initial

        if result.get("ChallengeName"):
            raise AuthenticationChallenge(
                result["ChallengeName"],
                result.get("Session", ""),
                result.get("ChallengeParameters", {}),
            )
        return self._store_tokens(result)

    async def respond_to_challenge(
        self, name: str, session: str, responses: dict[str, str]
    ) -> dict[str, str]:
        """Complete a Cognito MFA or new-password challenge."""
        result = await self._cognito(
            "RespondToAuthChallenge",
            {
                "ClientId": CLIENT_ID,
                "ChallengeName": name,
                "ChallengeResponses": responses,
                "Session": session,
            },
        )
        if result.get("ChallengeName"):
            raise AuthenticationChallenge(
                result["ChallengeName"],
                result.get("Session", ""),
                result.get("ChallengeParameters", {}),
            )
        return self._store_tokens(result)

    async def refresh_tokens(
        self, expired_token: Optional[str] = None
    ) -> dict[str, str]:
        """Refresh once for concurrent requests using the same expired token."""
        async with self._refresh_lock:
            if expired_token and self.tokens.get("id_token") != expired_token:
                return self.tokens
            refresh_token = self.tokens.get("refresh_token")
            if not refresh_token:
                raise ValueError("No refresh token available")
            result = await self._cognito(
                "InitiateAuth",
                {
                    "AuthFlow": "REFRESH_TOKEN_AUTH",
                    "AuthParameters": {"REFRESH_TOKEN": refresh_token},
                    "ClientId": CLIENT_ID,
                },
            )
            return self._store_tokens(result)

    @staticmethod
    def _expired(token: str) -> bool:
        try:
            payload = token.split(".")[1]
            claims = json.loads(
                base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
            )
            return (
                isinstance(claims.get("exp"), (int, float))
                and claims["exp"] <= time.time()
            )
        except (IndexError, ValueError, TypeError):
            return False

    async def id_token(self) -> str:
        token = self.tokens.get("id_token")
        if not token:
            raise ValueError("Not authenticated")
        if self._expired(token):
            token = (await self.refresh_tokens(expired_token=token))["id_token"]
        return token

    async def request(
        self,
        method: str,
        path: str,
        *,
        v1: bool = True,
        params: Optional[dict[str, str]] = None,
        json: Optional[dict[str, Any]] = None,
        max_attempts: int = 3,
    ) -> Union[dict[str, Any], list[Any]]:
        """Request JSON from either Emporia API.

        Refreshes tokens once on 401 and retries server errors with a short
        exponential backoff, mirroring the synchronous client's behavior.
        """
        url = self.host.removesuffix("/v1") + ("/v1/" if v1 else "/") + path.lstrip("/")
        token = await self.id_token()
        attempts = 0
        refreshed = False
        while True:
            attempts += 1
            headers = (
                {"Authorization": f"Bearer {token}"} if v1 else {"authtoken": token}
            )
            async with self._session.request(
                method, url, headers=headers, params=params, json=json
            ) as response:
                if response.status == 401 and not refreshed:
                    refreshed = True
                    token = (await self.refresh_tokens(expired_token=token))["id_token"]
                    continue
                if response.status >= 500 and attempts < max_attempts:
                    delay = min(0.5 * (2 ** (attempts - 1)), 8.0)
                    await asyncio.sleep(delay)
                    continue
                response.raise_for_status()
                if response.status == 204:
                    return {}
                if response.content_type not in ("application/json", ""):
                    return {}
                result = await response.json(content_type=None)
                if not isinstance(result, (dict, list)):
                    raise ValueError("Unexpected Emporia response")
                return result
