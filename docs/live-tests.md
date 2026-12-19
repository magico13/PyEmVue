# Live API Tests

Optional tests (`tests/test_live_api.py`) that run **read-only** calls against the real Emporia API. They verify the library against production behavior — schema drift, auth changes, endpoint quirks — that the simulator and fixture-based tests can't catch.

## Safety model

- **Read-only by construction**: every write method (`update_outlet`, `set_evse_state`, `set_peak_demand_config`, etc.) is replaced with a guard that raises, and the auth request layer only permits `GET`. Even a bug in the tests cannot mutate the account.
- **PII-free output**: assertions check structure and types only, with static failure messages. Device names, channel/circuit names, GIDs, addresses, timezones, emails, and usage values never appear in test output.
- **No credentials on PRs**: the live workflows never trigger on `pull_request` events, so PR-authored code never runs with secrets present.

## Running locally

Set the environment variables and opt in:

```bash
export PYEMVUE_LIVE_TESTS=1
export PYEMVUE_ID_TOKEN=...
export PYEMVUE_ACCESS_TOKEN=...
export PYEMVUE_REFRESH_TOKEN=...
pytest -m live
```

Tests skip automatically when the variables are absent, so the normal test suite never needs credentials.

## CI triggers

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `live-tests.yml` | manual (`workflow_dispatch`, always runs) and pushes to `master` touching `pyemvue/**.py`, the live tests (`tests/test_live_api.py`, `tests/conftest.py`), or `pyproject.toml` / `requirements.txt` / the workflow itself | Ongoing verification when a change could affect live results merge; doc/fixture/simulator-only pushes skip the live API |
| `publish-to-pypi.yml` | tag pushes (release gate) | A release cannot publish if the library fails against the live API |

All of these require repository secrets, which only exist on `magico13/PyEmVue` (and any fork that configures its own).

## Setting up secrets

Add these repository secrets (Settings → Secrets and variables → Actions):

- `EMPORIA_ID_TOKEN`
- `EMPORIA_ACCESS_TOKEN`
- `EMPORIA_REFRESH_TOKEN`

These come from a normal login (e.g., the `keys.json` file the library writes). Note that `login()` refreshes tokens on every run; with the current Cognito configuration the refresh token is **not** rotated, so a stable set works across runs. If Emporia ever enables refresh-token rotation, the live tests will skip with a clear message rather than fail — at that point the secrets would need to be updated (or switched to username/password, which is not currently recommended due to MFA/lockout friction).

## Running on your own fork

Forks inherit these workflows. Set the same three secrets in **your** fork's repository settings and the tests will run against **your** Emporia account. Your secrets are never exposed to other repositories, and pull requests from your fork to upstream run without any secrets.