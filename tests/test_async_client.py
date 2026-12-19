"""Async login and monitoring against local HTTP endpoints."""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import time
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from pyemvue import (
    AsyncPyEmVue,
    AuthenticationChallenge,
    CognitoError,
    EmporiaStreamClient,
)
from pyemvue.async_auth import AsyncAuth
from pyemvue.enums import Scale, Unit


def jwt(exp: int) -> str:
    payload = (
        base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    )
    return f"header.{payload}.signature"


@pytest.mark.asyncio
async def test_async_authentication_and_monitoring(
    devices_v1_json: dict[str, Any],
    devices_legacy_json: dict[str, Any],
    sites_v1_json: dict[str, Any],
    channels_v1_json: list[dict[str, Any]],
    usages_v1_json: dict[str, Any],
) -> None:
    calls: list[tuple[str, Any]] = []

    async def cognito(request: web.Request) -> web.Response:
        target = request.headers["X-Amz-Target"].split(".")[-1]
        body = await request.json()
        calls.append((target, body))
        if target == "InitiateAuth":
            assert body["AuthFlow"] == "USER_SRP_AUTH"
            assert body["AuthParameters"]["SRP_A"]
            return web.json_response(
                {
                    "ChallengeName": "PASSWORD_VERIFIER",
                    "Session": "srp-session",
                    "ChallengeParameters": {
                        "SALT": "1234",
                        "SRP_B": "5678",
                        "SECRET_BLOCK": base64.b64encode(b"test block").decode(),
                        "USERNAME": "user@example.com",
                        "USER_ID_FOR_SRP": "user-id-for-srp",
                    },
                }
            )
        assert target == "RespondToAuthChallenge"
        assert body["Session"] == "srp-session"
        answers = body["ChallengeResponses"]
        assert answers["USERNAME"] == "user@example.com"
        assert answers["PASSWORD_CLAIM_SIGNATURE"]
        assert answers["PASSWORD_CLAIM_SECRET_BLOCK"]
        return web.json_response(
            {
                "AuthenticationResult": {
                    "AccessToken": "access",
                    "IdToken": "id",
                    "RefreshToken": "refresh",
                }
            }
        )

    async def get_devices(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer id"
        return web.json_response(devices_v1_json)

    async def get_sites(request: web.Request) -> web.Response:
        return web.json_response(sites_v1_json)

    async def get_channels(request: web.Request) -> web.Response:
        return web.json_response(channels_v1_json)

    async def get_usages(request: web.Request) -> web.Response:
        assert request.query["device_gids"] == "1001,1002"
        assert request.query["scale"] == "SECOND"
        assert request.query["energy_unit"] == "VOLTAGE"
        return web.json_response(usages_v1_json["voltage"])

    async def get_status(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "devices_connected": [{"device_gid": 1001, "connected": True}],
                "outlets": [
                    {
                        "device_gid": 5001,
                        "device_id": "D5001A0000000000000001",
                        "outlet_on": True,
                    }
                ],
                "evses": [{"device_gid": 4001, "charger_on": False}],
            }
        )

    async def get_legacy(request: web.Request) -> web.Response:
        assert request.headers.get("authtoken") == "id"
        return web.json_response(devices_legacy_json)

    async def put_outlet(request: web.Request) -> web.Response:
        assert request.headers.get("authtoken") == "id"
        body = await request.json()
        assert body == {
            "deviceGid": 5001,
            "outletOn": False,
            "loadGid": 0,
            "deviceId": "D5001A0000000000000001",
        }
        return web.json_response({**body, "outletOn": False})

    async def get_outlets_v1(request: web.Request) -> web.Response:
        assert request.query["device_ids"] == "D5001A0000000000000001"
        return web.json_response(
            {
                "success": [
                    {
                        "device_id": "D5001A0000000000000001",
                        "name": "Garage Plug",
                        "outlet_on": False,
                        "connected": True,
                    }
                ],
                "error": [],
            }
        )

    async def put_device_settings(request: web.Request) -> web.Response:
        body = await request.json()
        assert body == {
            "device_id": "D5001A0000000000000001",
            "device_type": "OUTLET",
            "outlet_on": True,
        }
        return web.json_response(
            {
                "command_acknowledged": None,
                "outlets": [
                    {
                        "device_id": "D5001A0000000000000001",
                        "device_gid": 5001,
                        "outlet_on": True,
                        "connected": True,
                    }
                ],
            }
        )

    async def get_customer(request: web.Request) -> web.Response:
        return web.json_response({"email": "user@example.com", "customerGid": 1})

    async def get_chart(request: web.Request) -> web.Response:
        assert request.query["apiMethod"] == "getChartUsage"
        assert request.query["scale"] == "1MIN"
        return web.json_response(
            {
                "firstUsageInstant": "2026-11-01T00:00:00Z",
                "usageList": [1.5, 0.0, None],
            }
        )

    app = web.Application()
    app.router.add_post("/", cognito)
    app.router.add_get("/v1/customers/devices", get_devices)
    app.router.add_get("/v1/customers/sites", get_sites)
    app.router.add_get("/v1/customers/devices/channels", get_channels)
    app.router.add_get("/v1/customers/devices/usages", get_usages)
    app.router.add_get("/v1/customers/devices/status", get_status)
    app.router.add_get("/customers/devices", get_legacy)
    app.router.add_put("/devices/outlet", put_outlet)
    app.router.add_get("/v1/devices/outlets", get_outlets_v1)
    app.router.add_put("/v1/customers/devices/settings", put_device_settings)
    app.router.add_get("/customers", get_customer)
    app.router.add_get("/AppAPI", get_chart)

    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        with patch(
            "requests.request", side_effect=AssertionError("Blocking HTTP call")
        ):
            async with AsyncPyEmVue(api_url=base, cognito_url=base + "/") as vue:
                assert await vue.login("user@example.com", "password")
                devices = await vue.get_devices_v1()
                assert len(devices) == len(devices_v1_json["devices"])
                assert any(d.children for d in devices)
                assert not (await vue.get_devices_v1(include_channels=False))[
                    0
                ].channels
                assert await vue.get_devices()
                assert await vue.get_customer_details()
                assert await vue.get_sites()
                assert len(await vue.get_channels()) == len(channels_v1_json)
                outlets, chargers = await vue.get_devices_status(devices)
                assert outlets[0].outlet_on
                assert chargers[0].device_gid == 4001
                updated = await vue.update_outlet(outlets[0], on=False)
                assert not updated.outlet_on
                v1_outlets = await vue.get_outlets_v1(["D5001A0000000000000001"])
                assert v1_outlets[0].name == "Garage Plug"
                acknowledged, toggled = await vue.set_outlet_state(
                    "D5001A0000000000000001", True
                )
                # raw command_acknowledged pass-through; the mock sends null
                assert acknowledged is None
                assert toggled[0].outlet_on
                assert next(d for d in devices if d.device_gid == 1001).connected
                usage = await vue.get_device_list_usage_v1(
                    [1001, 1002], scale=Scale.SECOND, energy_unit=Unit.VOLTS
                )
                assert usage[1001].channels["Mains_A"].usage == pytest.approx(120.4)
                channel = next(d for d in devices if d.device_gid == 1001).channels[0]
                chart, first = await vue.get_chart_usage(
                    channel, scale=Scale.MINUTE.value
                )
                assert chart == [1.5, 0.0, None]
                assert first == datetime.datetime(
                    2026, 11, 1, tzinfo=datetime.timezone.utc
                )
                assert vue.auth_v1.tokens["refresh_token"] == "refresh"

    assert [name for name, _ in calls] == ["InitiateAuth", "RespondToAuthChallenge"]


@pytest.mark.asyncio
async def test_concurrent_401_refresh_is_single_flight() -> None:
    refreshes = 0
    seen_tokens: list[str] = []

    async def cognito(request: web.Request) -> web.Response:
        nonlocal refreshes
        body = await request.json()
        assert body["AuthFlow"] == "REFRESH_TOKEN_AUTH"
        assert body["AuthParameters"]["REFRESH_TOKEN"] == "refresh"
        refreshes += 1
        await asyncio.sleep(0.03)
        return web.json_response(
            {"AuthenticationResult": {"AccessToken": "new-access", "IdToken": "new-id"}}
        )

    async def sites(request: web.Request) -> web.Response:
        token = request.headers["Authorization"]
        seen_tokens.append(token)
        if token == "Bearer old-id":
            return web.Response(status=401)
        assert token == "Bearer new-id"
        return web.json_response({"sites": [{"site_gid": 12}]})

    app = web.Application()
    app.router.add_post("/", cognito)
    app.router.add_get("/v1/customers/sites", sites)
    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=base, cognito_url=base + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "old-access",
                    "id_token": "old-id",
                    "refresh_token": "refresh",
                }
            )
            results = await asyncio.gather(*(vue.get_sites() for _ in range(10)))
            assert all(sites[0].site_gid == 12 for sites in results)
            assert vue.auth_v1.tokens["refresh_token"] == "refresh"
    assert refreshes == 1
    assert "Bearer old-id" in seen_tokens
    assert "Bearer new-id" in seen_tokens


@pytest.mark.asyncio
async def test_expired_token_refreshes_before_request() -> None:
    observed: list[str] = []

    async def cognito(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "AuthenticationResult": {
                    "AccessToken": "new-access",
                    "IdToken": "new-id",
                }
            }
        )

    async def sites(request: web.Request) -> web.Response:
        observed.append(request.headers["Authorization"])
        return web.json_response({"sites": []})

    app = web.Application()
    app.router.add_post("/", cognito)
    app.router.add_get("/v1/customers/sites", sites)
    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=base, cognito_url=base + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "old-access",
                    "id_token": jwt(int(time.time()) - 100),
                    "refresh_token": "refresh",
                }
            )
            assert await vue.get_sites() == []
    assert observed == ["Bearer new-id"]


@pytest.mark.asyncio
async def test_challenge_completion_and_token_validation() -> None:
    async def cognito(request: web.Request) -> web.Response:
        body = await request.json()
        if body["ChallengeName"] != "SOFTWARE_TOKEN_MFA":
            raise AssertionError("Unexpected challenge")
        assert body["Session"] == "mfa-session"
        return web.json_response(
            {
                "AuthenticationResult": {
                    "AccessToken": "access",
                    "IdToken": "id",
                    "RefreshToken": "refresh",
                }
            }
        )

    app = web.Application()
    app.router.add_post("/", cognito)
    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        async with aiohttp.ClientSession() as session:
            auth = AsyncAuth(session, cognito_url=base + "/")
            assert (
                await auth.respond_to_challenge(
                    "SOFTWARE_TOKEN_MFA",
                    "mfa-session",
                    {"USERNAME": "me", "SOFTWARE_TOKEN_MFA_CODE": "123456"},
                )
            )["id_token"] == "id"
            with pytest.raises(ValueError, match="refresh token"):
                AsyncAuth(session)._store_tokens(
                    {"AuthenticationResult": {"AccessToken": "a", "IdToken": "b"}}
                )


@pytest.mark.asyncio
async def test_async_stream_refresh_does_not_use_executor() -> None:
    refreshes = 0

    async def cognito(request: web.Request) -> web.Response:
        nonlocal refreshes
        refreshes += 1
        return web.json_response(
            {"AuthenticationResult": {"AccessToken": "new-access", "IdToken": "new-id"}}
        )

    async def stream(request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != "Bearer new-id":
            return web.Response(status=401)
        response = web.StreamResponse(
            status=200, headers={"Content-Type": "text/event-stream"}
        )
        await response.prepare(request)
        await response.write(
            b'event: DEVICE_STATUS.DELTA\ndata: {"device_gid": 1001, "connected": true}\n\n'
        )
        return response

    app = web.Application()
    app.router.add_post("/", cognito)
    app.router.add_get("/v1/customers/stream", stream)
    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=base, cognito_url=base + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "old-access",
                    "id_token": "old-id",
                    "refresh_token": "refresh",
                }
            )
            client = EmporiaStreamClient(auth=vue, initial_retry_delay=0.001)
            events = client.listen()
            first = await asyncio.wait_for(events.__anext__(), 5)
            assert first.device_gid == 1001
            assert first.connected is True
            await events.aclose()
    assert refreshes == 1


@pytest.mark.asyncio
async def test_client_leaves_borrowed_session_open() -> None:
    async with aiohttp.ClientSession() as session:
        client = AsyncPyEmVue(session=session)
        async with client:
            pass
        assert not session.closed


def test_challenge_has_required_context() -> None:
    challenge = AuthenticationChallenge("SMS_MFA", "session", {"USERNAME": "name"})
    assert (challenge.name, challenge.session, challenge.parameters) == (
        "SMS_MFA",
        "session",
        {"USERNAME": "name"},
    )


@pytest.mark.asyncio
async def test_mfa_challenge_survives_on_client() -> None:
    async def idp(request: web.Request) -> web.Response:
        data = await request.json()
        if data.get("AuthFlow") == "USER_SRP_AUTH":
            return web.json_response(
                {
                    "ChallengeName": "SOFTWARE_TOKEN_MFA",
                    "Session": "mfa-session",
                    "ChallengeParameters": {"USERNAME": "user"},
                }
            )
        assert data["Session"] == "mfa-session"
        assert data["ChallengeResponses"]["SOFTWARE_TOKEN_MFA_CODE"] == "000000"
        return web.json_response(
            {
                "AuthenticationResult": {
                    "AccessToken": "access",
                    "IdToken": "id",
                    "RefreshToken": "refresh",
                }
            }
        )

    async def devices(request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == "Bearer id"
        return web.json_response({"devices": []})

    app = web.Application()
    app.router.add_post("/", idp)
    app.router.add_get("/v1/customers/devices", devices)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=url, cognito_url=url + "/") as vue:
            with pytest.raises(AuthenticationChallenge) as challenge:
                await vue.login("fake@example.test", "fake-secret")
            assert challenge.value.name == "SOFTWARE_TOKEN_MFA"
            await vue.respond_to_challenge(
                challenge.value.name,
                challenge.value.session,
                {"USERNAME": "user", "SOFTWARE_TOKEN_MFA_CODE": "000000"},
            )
            assert await vue.get_devices_v1() == []


@pytest.mark.asyncio
async def test_cognito_errors_are_distinguishable_from_connection_errors() -> None:
    async def idp(request: web.Request) -> web.Response:
        return web.json_response(
            {"__type": "NotAuthorizedException", "message": "Invalid credentials"},
            status=400,
        )

    app = web.Application()
    app.router.add_post("/", idp)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(cognito_url=url + "/") as vue:
            with pytest.raises(CognitoError) as failure:
                await vue.login("fake@example.test", "invalid")
            assert failure.value.code == "NotAuthorizedException"
            assert failure.value.status == 400


@pytest.mark.asyncio
async def test_async_usage_maps_fifteen_minute_scale() -> None:
    seen_params: list[Any] = []

    async def usages(request: web.Request) -> web.Response:
        seen_params.append(request.query)
        return web.json_response({"instant": "2026-11-02T12:00:00Z", "device_usages": []})

    app = web.Application()
    app.router.add_get("/v1/customers/devices/usages", usages)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=url, cognito_url=url + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "access",
                    "id_token": "id",
                    "refresh_token": "refresh",
                }
            )
            await vue.get_device_list_usage_v1([1], scale=Scale.MINUTES_15)
            await vue.get_device_list_usage_v1([1], scale="MINUTES_15")
            await vue.get_device_list_usage_v1([1], scale=Scale.MINUTE)
    assert [p["scale"] for p in seen_params] == [
        "FIFTEEN_MINUTES",
        "FIFTEEN_MINUTES",
        "MINUTE",
    ]


@pytest.mark.asyncio
async def test_owned_session_uses_explicit_timeouts() -> None:
    async with AsyncPyEmVue() as vue:
        timeout = vue._session.timeout
        assert timeout.connect == 10.0
        assert timeout.total == 60.0

    borrowed = aiohttp.ClientSession()
    try:
        async with AsyncPyEmVue(session=borrowed) as vue:
            assert vue._session is borrowed
        assert not borrowed.closed
    finally:
        await borrowed.close()


@pytest.mark.asyncio
async def test_server_errors_are_retried_with_backoff() -> None:
    attempts = 0

    async def sites(request: web.Request) -> web.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return web.Response(status=503)
        return web.json_response({"sites": [{"site_gid": 7}]})

    app = web.Application()
    app.router.add_get("/v1/customers/sites", sites)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=url, cognito_url=url + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "access",
                    "id_token": "id",
                    "refresh_token": "refresh",
                }
            )
            with patch("pyemvue.async_auth.asyncio.sleep") as sleep:
                result = await vue.get_sites()
            assert result[0].site_gid == 7
            assert attempts == 3
            assert [call.args[0] for call in sleep.call_args_list] == [0.5, 1.0]


@pytest.mark.asyncio
async def test_persistent_server_error_raises_after_max_attempts() -> None:
    attempts = 0

    async def sites(request: web.Request) -> web.Response:
        nonlocal attempts
        attempts += 1
        return web.Response(status=500)

    app = web.Application()
    app.router.add_get("/v1/customers/sites", sites)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        async with AsyncPyEmVue(api_url=url, cognito_url=url + "/") as vue:
            await vue.login(
                tokens={
                    "access_token": "access",
                    "id_token": "id",
                    "refresh_token": "refresh",
                }
            )
            with patch("pyemvue.async_auth.asyncio.sleep"):
                with pytest.raises(aiohttp.ClientResponseError):
                    await vue.get_sites()
    assert attempts == 3
