# Authentication Controls Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the authentication guarantees below consistent across browser, device and API key requests while preserving existing credential policies.

**Architecture:** Keep provider verification, credential resolution and authorization separate. Use the existing FastAPI dependencies and SQLModel transactions. Treat each task as independently reviewable and leave an implementation alone when its existing tests already demonstrate the required behavior.

**Tech Stack:** FastAPI, Pydantic, Authlib, joserfc, SQLModel, PostgreSQL and pytest.

**Spec:** [Authentication](../../sign_in.md), [operator configuration](../../sign_in_operations.md), [privilege mode](../../explicit_privilege_mode.md) and the target behaviors below. Protocol references: [OpenID Connect Core §3.1.3.7](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation) and [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html). Use [ASVS 5.0](https://owasp.org/www-project-application-security-verification-standard/) for review criteria. This proposal is not a list of confirmed defects or a compliance assessment.

## Global Constraints

- Keep passwords, credential lifetimes, refresh retry policy, API key expiry options and privilege defaults unchanged.
- Preserve public response formats, OAuth error codes and CLI behavior. Document any necessary client-visible change in `CHANGELOG.md` under `Unreleased` before shipping it.
- Keep existing function signatures and tables. If a task requires a schema change, stop for a separate migration design. No new service or dependency is proposed.
- Use the local database in `.agents/skills/run-checks/SKILL.md`. For each task, run its check first. If a requirement lacks coverage, add the smallest public-behavior test, run it before editing application code, then rerun the same command. Expect no failures and record skips separately. Reuse equivalent tests.

## Review Focus

- A configuration error identifies the field without printing its value (tasks 1 and 2).
- Two providers assign the same subject string to different people (task 3).
- A key is revoked in a different API process from the one serving the next request (task 4).
- A user ends one session while keeping another signed in (task 5).
- A human administrator and an administrative service account request the same privilege mode (task 6).

---

### Task 1: Keep credentials out of diagnostics

**Files:** `app/api/main.py` (`handle_request_validation`), `app/api/errors.py`, `app/auth/providers.py`, `app/auth/events.py`. Tests: `tests/auth/test_hub_auth_errors.py`, `tests/auth/test_hub_tokens.py`, `tests/auth/test_auth_password_links.py`.

- [ ] Establish the response contract for each authentication entry point. Retain the existing protocol error and HTTP status. For validation details, return only known field locations, stable error types and fixed messages. Leave unrelated resource validation alone.
- [ ] In `test_auth_validation_omits_submitted_values`, use a synthetic marker in a rejected credential request. Assert the expected status and error code, `marker not in response.text` and `marker not in caplog.text`. Confirm a useful operation name and request ID remain available to operators.
- [ ] At the FastAPI exception boundary, build public details from allowed fields. Exclude raw inputs, exception context and interpolated validator messages. For provider failures, log the configured provider key, operation, request ID and a bounded reason code. Do not include raw exceptions, URLs, headers, cookies or bodies. Keep intentional one-time credential delivery separate from error handling.
- [ ] Run `uv run pytest -q tests/auth/test_hub_auth_errors.py tests/auth/test_hub_tokens.py tests/auth/test_auth_password_links.py`. Record reverse-proxy log configuration as a separate deployment check under [logging and reverse proxies](../../sign_in_operations.md#logging-and-reverse-proxies). Application tests cannot verify it.

### Task 2: Validate provider and client configuration at startup

**Files:** `app/config.py` (`OidcProvider`, `get_settings`), `app/auth/clients.py`, `app/auth/providers.py`. Tests: `tests/auth/test_auth_providers.py`, `tests/auth/test_auth_clients.py`, `tests/auth/test_hub_secrets.py`.

- [ ] Preserve the documented distinction between invalid static configuration and temporary provider unavailability. Use Pydantic field validators for individual values and model validators for cross-field constraints. Keep network discovery out of settings validation.
- [ ] Require unique provider keys, unambiguous issuer mappings, registered client IDs and exact callback registrations. Preserve the documented loopback rules and public versus confidential client requirements. Reject provider parameters that override protocol-owned fields. Keep the no-client API-key-only configuration valid.
- [ ] Reuse the malformed configuration and missing secret tests. Assert errors identify the relevant setting without echoing the configuration document. Verify an unavailable provider leaves unrelated providers usable and recovers through the existing discovery retry mechanism.
- [ ] Run `uv run pytest -q tests/auth/test_auth_providers.py tests/auth/test_auth_clients.py tests/auth/test_hub_secrets.py`. Document any newly rejected settings and how operators can update them before rollout.

### Task 3: Preserve the identity binding through sign-in and linking

**Files:** `app/auth/providers.py`, `app/auth/login_transactions.py`, `app/auth/identity.py`, `app/auth/linking.py`. Tests: `tests/auth/test_auth_providers.py`, `tests/auth/test_auth_linking.py`, `tests/auth/test_auth_oidc_integration.py`.

- [ ] Keep two registrations distinct: the Crucible client callback registered with the API and the API callback registered with the upstream provider. Bind the selected provider, client, callback, state, nonce and applicable PKCE material to one login transaction. Use S256 for PKCE. Record provider compatibility decisions before changing support requirements.
- [ ] Use `check_response_issuer` and `verified_identity` at the provider boundary. Delegate signature and standard claim validation to Authlib and joserfc with the configured issuer, client ID, signing algorithms and transaction nonce. Preserve the existing single-audience policy. Pass only a verified identity to account resolution.
- [ ] Resolve identities by the exact `(issuer, subject)` pair. Treat email and display name as profile attributes. Keep linking an explicit action bound to the initiating account and session. In `confirm_link`, verify the initiating session and identity ownership in the same transaction as the association. A declined review must leave associations unchanged.
- [ ] Reuse the claim validation cases and `test_dex_identical_subject_at_a_second_issuer_stays_separate`. Verify a subsequent sign-in returns the original account and a declined link creates no association.
- [ ] Run `uv run pytest -q -rs tests/auth/test_auth_providers.py tests/auth/test_auth_linking.py tests/auth/test_auth_oidc_integration.py`. Require a separate run with the repository's Dex and Authentik fixtures before approving provider-flow changes. A skipped integration case is not evidence of interoperability.

### Task 4: Make API key revocation consistent across workers

**Files:** `app/auth/api_keys.py` (`find_api_key`, `revoke_key`, `revoke_user_keys`, `replace_keys`), `app/auth/authentication.py` (`find_key`, `load_principal`). Tests: `tests/auth/test_api_key_hashing.py`, `tests/auth/test_api_key_routes.py`.

- [ ] Set the consistency contract: requests beginning after a revocation commits must observe it on every worker. Requests already authorized may finish. Rotation should publish the replacement and retire the prior key in one commit; a rollback leaves the original usable.
- [ ] If not already covered, add `test_key_revocation_visible_across_workers` with two isolated application processes sharing one local test database. Authenticate a fixture key on worker A, revoke it on B, wait for the successful response, then assert A returns 401 and an unrelated active key still succeeds. Two clients in the same interpreter do not prove worker isolation.
- [ ] Keep only the digest and non-secret metadata in persistent storage. If a change is needed, prefer resolving the active key and current account in the existing request database lookup. Use cached identifiers only as hints. Do not introduce a distributed cache for this requirement. Keep role and membership resolution current.
- [ ] Run `uv run pytest -q tests/auth/test_api_key_hashing.py tests/auth/test_api_key_routes.py`. If the query changes, compare database round trips per authenticated request before and after. Preserve one-time key display and service account rotation semantics.

### Task 5: Define exactly what each session action ends

**Files:** `app/auth/tokens.py` (`refresh_tokens`, `revoke_tokens`, `cancel_pending_sign_ins`), `app/auth/sessions.py` (`end_session`, `end_sessions`), `app/auth/devices.py`. Tests: `tests/auth/test_hub_tokens.py`, `tests/users/test_account_sessions.py`, `tests/auth/test_auth_device_flow.py`.

| Action | End | Preserve |
|---|---|---|
| Sign out | Current token family | Other sessions and API keys |
| End one session | Selected family | Other sessions and API keys |
| Sign out everywhere else | Other sessions | Current family and API keys |
| End all sessions for a person | All their sessions and unfinished sign-in approvals | API keys and other people’s sessions |

- [ ] Reuse the session termination and refresh tests. For the selected family, assert both access and refresh stop working after commit. Assert another family still works after ending one session. Use the existing clock fixture for time-based assertions.
- [ ] Route each action through the matching session or token helper. Make refresh and termination serialize on the same family state using the existing database transaction. Recheck active status within that transaction before issuing tokens. Preserve original authentication time across refresh; token renewal is not a new sign-in.
- [ ] Keep recent browser authentication distinct from MFA. Apply `max_age_supported` and `session_step_up` as documented. Do not infer MFA from a recent timestamp or a trusted network.
- [ ] Run `uv run pytest -q tests/auth/test_hub_tokens.py tests/users/test_account_sessions.py tests/auth/test_auth_device_flow.py tests/auth/test_hub_auth_postgres.py`.

### Task 6: Keep privilege mode separate from credential requirements

**Files:** `app/auth/authentication.py`, `app/auth/authorization.py`, `app/auth/permissions.py`. Tests: `tests/access/test_privilege_mode.py`, `tests/auth/test_hub_step_up.py`, `tests/auth/test_auth_credential_routes.py`.

- [ ] Use the [privilege mode table](../../explicit_privilege_mode.md) as the acceptance matrix. Preserve normal mode for sessions by default and the compatibility default for administrative keys. Explicit `normal` must suppress platform privileges. Explicit `elevated` follows the table, including the service account distinction.
- [ ] Resolve credential kind, account, role and effective mode once in the principal. Use `require_permission` and `permission_filter` for corresponding detail and collection access. Do not retry a denied request in another mode.
- [ ] Apply `require_platform_admin`, `require_recent_session` and `require_credential_change` according to the operation's documented requirements. For example, promoting a service account to administrator requires an elevated human administrator with a browser sign-in within ten minutes. An administrative API key must receive 403 `hub_session_required` for that operation.
- [ ] Reuse the privilege matrix tests. For the promotion case, assert the status, error code and unchanged target role on refusal. Check that a qualifying browser session can perform the operation.
- [ ] Run `uv run pytest -q tests/access/test_privilege_mode.py tests/auth/test_hub_step_up.py tests/auth/test_auth_credential_routes.py`.

## Acceptance and rollout

- [ ] Record each task as **already covered**, **changed and verified** or **pending**, with the test name and result. Keep operator checks separate from application evidence.
- [ ] Run `uv run pytest -q -rs tests/auth tests/users/test_account_sessions.py tests/access/test_privilege_mode.py` on local PostgreSQL. Record browser and provider cases separately when those services run in CI.
- [ ] For externally visible changes, update the linked reference pages and changelog. Review each behavior change independently. Do not combine changes to credential policy, provider compatibility or privilege defaults with this work.
