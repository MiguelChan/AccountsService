# RFC: User Identity and Ledger Access Across AuthorizationService and AccountsService

- **Status:** Draft for review; not implemented.
- **Date:** 2026-11-28.
- **Owner:** Miguel Chan.
- **Scope:** Interactive user authentication, existing application authentication, and authorization for private financial books.
- **Verified baselines:** AccountsService `f82052df38c282cf502d950a2ca91d39adbd8949`; AuthorizationService `e2e62d4c6073b1136b85eb746bb6580d15d05bcd`.
- **Related design:** [Finance Ledger](finance-ledger.md).

## 1. Summary and decisions

A person must be able to sign in, create a private ledger, and share that ledger without exposing it to other users or unrelated applications. A registered application may act on its own behalf only when it has both a service-level permission and an explicit grant for the particular ledger.

AuthorizationService owns authentication, stable subject identifiers, OAuth clients, token lifecycle, the operation catalog and ledger-scoped application policy. AccountsService owns ledgers, membership and financial authorization. AccountsService verifies who may administer policy for a ledger and submits authorized changes with the verified actor over gRPC. Neither service's application administrator status implies ownership of a ledger.

This RFC proposes the following implementation baseline. These are design decisions proposed for review, not claims about existing behavior:

1. Add an Authorization Code flow with mandatory PKCE S256 for human users.
2. Use opaque user access tokens with authenticated online introspection. Do not add JWTs or reuse application token subjects as people.
3. Use a same-origin backend-for-frontend (BFF) in AccountsService for the first browser client. OAuth secrets and access tokens remain on the server.
4. Keep the existing service-to-service OAuth endpoints and token format unchanged. Add separate versioned endpoints for user delegation.
5. Identify a user by `(issuer, subject)` and an application by `(issuer, application subject)`, with an explicit principal kind.
6. Keep `owner`, `editor` and `viewer` roles in AccountsService. A token's scope never substitutes for membership.
7. Ship authenticated private books before account balances, transactions, invitations or imports.

## 2. Evidence and current behavior

| Area | Verified implementation | Consequence |
| --- | --- | --- |
| Accounts API | Anonymous account/subaccount CRUD; caller-supplied user strings | No existing field is a trustworthy ledger owner. |
| Human login | Spring form login and HTTP Basic; authenticated `/api/profile` returns a profile | A browser session inside AuthorizationService is not automatically an AccountsService identity. |
| Application OAuth | `/oauth/token` accepts only `client_credentials` | The existing token flow does not delegate a human user's permissions. |
| Application token validation | Recipient-authenticated `/oauth/introspect`, live grant/version checks and revocation | Reusable for machine callers, with a separate ledger policy evaluated in AuthorizationService. |
| Subject meaning | Existing introspection `sub` is the source application's ID | It must never be interpreted as the application's owner profile ID. |
| Registration metadata | Existing application `redirectUrl` is constrained to an origin | It is not an OAuth callback allowlist. Exact callback URI registration needs new storage. |
| User delegation | No authorization-code, PKCE or consumer-user access-token implementation | AuthorizationService changes are required before browser ledger access can ship. |

Primary evidence is pinned in [section 19](#19-references). Existing tests were inspected during the preceding review; no runtime integration is claimed by this specification.

## 3. Goals and non-goals

The first usable slice must allow a verified user to create, list and read only their own ledgers, establish the creator as owner atomically, and reject anonymous, wrong-audience, expired and application identities where a user is required. A subsequent slice adds collaborators and application grants without changing the identity contract.

This work does not implement an accounting engine, bank aggregation, payments, foreign exchange, public-client SPA tokens, refresh tokens, OIDC discovery/ID tokens, social login, account recovery, MFA, or automatic migration of legacy accounts. Those capabilities require separate work. The user grant is a constrained OAuth extension with a trusted introspection identity contract; it must not be advertised as a complete OpenID Connect provider.

## 4. Actors and trust boundaries

| Actor | Identity | Allowed responsibility |
| --- | --- | --- |
| Human user | AuthorizationService issuer + stable profile subject | Use an explicitly granted ledger membership. |
| Ledger browser | Same-origin browser session with AccountsService BFF | Submit user interactions; never hold a client secret or trust a user ID from local storage. |
| Finance web OAuth client | Confidential server-side client registration | Exchange authorization codes on behalf of a signed-in user. |
| Accounts API OAuth resource | Separate confidential recipient registration | Introspect tokens addressed to AccountsService. |
| External application | Existing source client/application identity | Perform explicitly granted API actions on specifically granted ledgers. |

The BFF and resource server may initially run in the same AccountsService process, but use separate client registrations and credentials. AuthorizationService remains a separate service and database. AccountsService must not read its credential tables or share its session store.

No browser-supplied `X-User-Id`, `requestingUser`, email, owner ID, role, token kind or scope is authoritative. Proxies must strip identity headers, and request authorization comes only from validated authentication context.

```mermaid
sequenceDiagram
    participant Browser
    participant BFF as AccountsService BFF
    participant Auth as AuthorizationService
    participant API as AccountsService API
    participant DB as Accounts PostgreSQL
    Browser->>BFF: Start login
    BFF-->>Browser: Redirect with state and S256 challenge
    Browser->>Auth: Authorize, authenticate, approve access
    Auth-->>Browser: Redirect with single-use code, state, issuer
    Browser->>BFF: Callback
    BFF->>Auth: Code + verifier + client authentication
    Auth-->>BFF: Opaque user access token
    BFF-->>Browser: Rotate local session cookie
    Browser->>BFF: Create ledger + CSRF token
    BFF->>Auth: Introspect using resource credentials
    Auth-->>BFF: Verified user claims
    BFF->>API: Internal invocation with verified principal
    API->>DB: Atomic ledger + owner membership + audit write
    API-->>Browser: 201 ledger representation
```

## 5. Identity and authorization model

### 5.1 Typed principal

The security layer produces one of two authenticated principal types. A Java implementation should use distinct user/application classes, not an untyped map or caller-selected enum.

| Field | User principal | Application principal |
| --- | --- | --- |
| `kind` | `user` | `application` |
| `issuer` | Configured, verified issuer | Configured, verified issuer |
| `subject` | Immutable, non-recycled profile ID | Immutable source application ID |
| `clientId` | Client acting for the user | Source client ID |
| `audience` | Accounts resource client ID | Accounts resource client ID |
| `scopes` | Delegated scope ceiling | Live application scopes |
| `expiresAt` | Introspected expiry | Introspected expiry |
| Additional permission source | Current ledger membership | Endpoint permission AND current ledger application grant |

Emails/usernames are display/contact information and may change. They are never authorization keys. Store the exact configured issuer without silently normalizing paths or case. Subject mappings must remain stable if internal profile storage changes; identifier reuse is prohibited.

Effective user access is: **active user token AND required scope AND active membership with the required role**. Effective application access is: **active machine token AND exact endpoint/action/method permission AND an explicit ALLOW for that ledger and operation with no active DENY**. Neither user consent nor client ownership creates a membership.

### 5.2 Proposed role matrix

| Operation | Owner | Editor | Viewer | Application |
| --- | --- | --- | --- | --- |
| Create a private ledger | Yes, as a verified user | Yes, as a verified user | Yes, as a verified user | No |
| Read an existing ledger | Yes | Yes | Yes | Only explicit `ledger.read` grant |
| Change ledger metadata | Yes | No | No | No in this version |
| Manage members or application grants | Yes | No | No | No |
| Record future financial transactions | Yes | Yes | No | Only explicit transaction-write grant |
| Stage future imports | Yes | Yes | No | Only explicit import-submit grant |
| Commit future imports | Yes | Yes | No | Separate explicit import-commit grant |

Roles are per ledger, not global labels on a profile. The last owner cannot be removed or downgraded. Applications cannot be owners or manage membership in this version. A new grant cannot grant more service capability than the application has in AuthorizationService.

## 6. User OAuth registration and protocol

### 6.1 Separate registrations

Add user-client configuration associated with a registered application: allowed grant types, exact redirect URIs, allowed resource audiences, allowed user scopes, client authentication method, active flag and configuration version. No application gets the authorization-code grant automatically.

The first finance web client is confidential, first-party and server-side. Register the full callback, for example `https://finance.example.test/auth/callback`; `.test` URLs in this RFC are examples, not deployment values. Reject wildcard hosts, fragments, credentials, unregistered query variations and prefix matching. HTTPS is mandatory in production. A separately enabled development registration may allow exact loopback HTTP callbacks.

Do not loosen the existing application's origin-only `redirectUrl` validator. Use a new callback-URI table. Finance web and Accounts API registrations must be explicitly configured; an application owner cannot self-assign trusted issuer status or user scopes.

### 6.2 Proposed endpoints

| Endpoint | Caller authentication | Purpose |
| --- | --- | --- |
| `GET /oauth/v2/authorize` | AuthorizationService user session | Validate request, authenticate user, obtain approval and issue code. |
| `POST /oauth/v2/authorize/decision` | User session + CSRF token | Approve or deny a server-stored authorization request. |
| `POST /oauth/v2/token` | Confidential web client's HTTP Basic credentials | Redeem a code and verifier. |
| `POST /oauth/v2/introspect` | Recipient resource's HTTP Basic credentials | Validate only user tokens for this recipient. |
| `POST /oauth/v2/revoke` | Issuing web client's HTTP Basic credentials | Revoke an access token issued to that client. |

These routes are proposed additions. Existing `/oauth/token`, `/oauth/introspect` and `/oauth/revoke` retain their machine-only contract. New routes must not accidentally enter the old permit-all OAuth chain without controller/protocol-level authentication and validation.

### 6.3 Authorization request and login

Required query parameters are `response_type=code`, `client_id`, exact `redirect_uri`, one `audience`, `scope`, random `state`, `code_challenge` and `code_challenge_method=S256`. Initial scopes are `ledger.create`, `ledger.read` and `ledger.manage`; financial-write/import scopes are introduced only with their corresponding features. Scopes are endpoint ceilings and contain no ledger IDs or caller-assigned roles.

The BFF generates state and verifier with at least 256 bits of cryptographic randomness. It stores a bounded pending-login record server-side for at most five minutes, bound to the initiating browser session, issuer, client, callback, audience and requested scopes. Use the verifier syntax and S256 calculation from [RFC 7636](https://www.rfc-editor.org/rfc/rfc7636.html). Only S256 is accepted.

AuthorizationService validates client and redirect URI before any redirect. Invalid client/callback requests render a local error and must never redirect to an untrusted URI. Once redirect validation succeeds, protocol errors may return to that exact URI with the original state and an OAuth error.

Unauthenticated users are sent through the existing login flow. Store an authorization-request identifier server-side and resume only that validated request after login; do not trust an arbitrary `returnUrl` or the existing generic success redirect. Login and approval both require CSRF protection. Rotate the authorization-server session on successful authentication. The approval page names the client, resource and requested capabilities; deny produces `access_denied` and no code. Do not claim access to a ledger merely because the user approved scopes.

The callback contains `code`, unchanged `state` and `iss`. AccountsService checks state, initiating session and exact expected issuer before redemption, then consumes the pending login attempt once. Issuer binding follows the mix-up defense in [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html). Error callbacks are also bound to state/issuer; missing or mismatching values fail the attempt.

### 6.4 Code redemption

The token request is a form-encoded HTTPS POST, with client credentials only in HTTP Basic:

```http
POST /oauth/v2/token
Authorization: Basic <server-side-client-credentials>
Content-Type: application/x-www-form-urlencoded

grant_type=authorization_code&code=<one-time-code>&redirect_uri=https%3A%2F%2Ffinance.example.test%2Fauth%2Fcallback&code_verifier=<verifier>
```

The code is a cryptographically random opaque value, stored only as a digest and valid for 60 seconds. Bind it to user subject, issuer, web client, exact callback, audience, scope, S256 challenge, authentication session/security version and client configuration version. A code may be consumed once through an atomic database operation; two concurrent exchanges must yield one success. Issuance, code consumption and token persistence belong to one transaction. If code reuse is detected, reject it and revoke any access token previously derived from that code.

Missing/mismatched verifier, expired/reused code, wrong client, changed callback or invalidated user/client state returns `invalid_grant` without distinguishing the reason. Failed verifier attempts do not disable validation or create a reusable downgrade path. Unsupported grants return `unsupported_grant_type`; duplicate fields, query-string credentials and ambiguous authentication mechanisms are rejected. A transport timeout does not justify blindly redeeming the same code repeatedly: the BFF restarts login if the exchange outcome is uncertain.

Success:

```json
{
  "access_token": "u1_<43-base64url-characters>",
  "token_type": "Bearer",
  "expires_in": 300,
  "scope": "ledger.create ledger.read ledger.manage"
}
```

The proposed user-token format is `u1_` followed by 32 random bytes encoded as 43 unpadded base64url characters. The prefix selects the protocol path; it is not proof of identity. Store only the digest. Keep the existing 43-character unprefixed machine tokens unchanged. Return no refresh or ID token in this slice. Token responses use `Cache-Control: no-store` and `Pragma: no-cache`.

### 6.5 User introspection

AccountsService authenticates as the resource recipient, not as the browser's web client. Form body: `token=<opaque-value>`. The recipient may only introspect tokens whose audience matches its active registration. Success has this proposed shape:

```json
{
  "active": true,
  "token_kind": "user",
  "token_type": "Bearer",
  "iss": "https://auth.example.test",
  "sub": "profile-example-123",
  "client_id": "finance-web-example",
  "aud": "accounts-api-example",
  "iat": 1795867200,
  "exp": 1795867500,
  "scope": "ledger.create ledger.read ledger.manage"
}
```

The response must not include passwords, names, email addresses or ledger memberships. Recipient/user/client deactivation, token revocation, session-security-version invalidation and expiration produce exactly `{"active":false}`. Version/eligibility checks run on every validation; reinstating eligibility does not revive an old invalidated token. Incorrect introspection client credentials return `401 invalid_client`, not an active/inactive answer about the supplied token.

AccountsService verifies response types, exact issuer, audience, user kind, nonempty subject, allowed client, integer issuance/expiry times and scope before constructing a user principal. Require `iat <= exp`, a maximum delegated lifetime of 300 seconds, no future issuance beyond a configured 30-second clock tolerance, and `exp > current time`; expiry is not extended by that tolerance. Reject booleans where integers are required. Reject malformed responses and expired tokens. Do not accept a JWT or ID token as this access token. No positive introspection cache is allowed in the first implementation.

User tokens and machine tokens use separate endpoint contracts and data models. Do not change the meaning of existing machine `sub`; normalize its trusted response into an application principal only after its current recipient/endpoint checks pass.

## 7. Browser session and BFF behavior

Proposed AccountsService routes:

| Route | Behavior |
| --- | --- |
| `GET /auth/login` | Begin the bounded state/PKCE flow; reject arbitrary external return targets. |
| `GET /auth/callback` | Validate and consume callback state; redeem code; rotate the local session. |
| `GET /auth/session` | Return minimal current user information after online token validation; 401 when not authenticated. |
| `GET /auth/csrf` | Supply a session-bound CSRF token without granting authentication. |
| `POST /auth/logout` | Require CSRF, invalidate local state and revoke the current delegated token. |

Use a server-side session store shared across replicas. Store the delegated token encrypted at rest if persisted, with encryption keys outside the database; it cannot be digest-only because the BFF must present it for introspection. Session IDs must be high-entropy and rotated after login. Proposed production cookie: `__Host-finance-session; Secure; HttpOnly; Path=/; SameSite=Lax`, without Domain. Lax permits the top-level GET redirect callback; CSRF protection still applies to all cookie-authenticated mutations. A separately named insecure development cookie may exist only in an explicit loopback profile.

The browser never receives OAuth access tokens in JSON, URLs, cookies or local/session storage. The callback response immediately redirects to a clean same-origin page and sets `Referrer-Policy: no-referrer`; proxies and access logs must redact callback query strings. Do not share AuthorizationService's cookie or session store with AccountsService.

The BFF may pass a verified principal to an internal service method within the same process, but never via a caller-controllable HTTP header. If later separated into another process, it must send the access token through the resource authentication boundary instead.

All `/api/v2/**` writes authenticated by cookie require CSRF. Bearer-only requests have no session authentication; reject requests containing both a finance session cookie and an Authorization credential with 400 rather than silently choosing an identity. Cross-origin browser access is disabled initially. Production allows only configured exact origins if a later UI deployment requires it.

No refresh token means that access expires after five minutes and the client re-enters authorization. A still-valid AuthorizationService login may avoid another password prompt, but cannot skip callback validation or the approval policy. This is a deliberate first-version usability limit, not a claim that a browser session extends token validity.

Logout removes local access immediately even if remote revocation is unavailable. Retry a bounded encrypted revocation task for at most the token's remaining lifetime; remote token expiry is the final bound. Logging out of the finance BFF does not log out every AuthorizationService session. A future global logout requires an explicit supported invalidation mechanism.

## 8. AccountsService resource authorization

For every `/api/v2/**` request:

1. Resolve either a finance session or one Bearer credential. Reject duplicates/ambiguity and enforce cookie CSRF before mutation.
2. Send user tokens to the fixed user-introspection URL, or machine tokens to the existing fixed machine-introspection URL. Never discover URLs from an untrusted token.
3. Verify recipient, issuer, expiry and expected protocol fields; normalize into a typed principal.
4. Require the action's scope. For a machine principal also require the registered endpoint ID, actual HTTP method and action; never trust a permission path as an instruction to call another URL.
5. For an application, ask AuthorizationService to evaluate the exact operation and ledger over gRPC. Query the requested ledger and, for a user, check current local membership. Scope all nested account/import/transaction IDs to the same ledger in SQL.
6. Execute only after authorization succeeds. Attribute the action to the verified principal and client, not the request body's claimed user.

A token's validity establishes the authenticated actor. User lists filter by membership in AccountsService. Application lists require a separate authorized enumeration contract with AuthorizationService and stay outside the pilot.

Application tokens cannot create user memberships or books. Application policy is opt-in and scoped to one ledger and operation. Submitting imports does not imply committing them. A valid token without an effective ALLOW receives the same hidden-resource behavior as an unrelated user on the Accounts HTTP API.

Remote validation and local permissions are checked for each request. Policy changes affect evaluations started after confirmation. A request already authorized and executing can finish. Local writes lock the ledger row in shared mode and recheck local invariants and, for users, membership in the same transaction. Membership and owner changes lock that ledger exclusively. A database membership-version check is an acceptable alternative only if it proves equivalent serialization. Local read authorization and data selection use one consistent SQL statement or snapshot.

## 9. Initial ledger API contract

All routes are proposed JSON APIs under `/api/v2`. Responses use `Cache-Control: no-store`; there is no anonymous fallback. Initial creation is user-only and requires `ledger.create`.

### 9.1 Create and read

`POST /api/v2/ledgers` requires an `Idempotency-Key` and a body with exactly `name` and `currency`:

```json
{"name":"Personal finances","currency":"MXN"}
```

`name` must be nonblank, at most 100 Unicode code points, with no control characters. `currency` is an uppercase code in a server-managed supported currency/precision registry. Unknown currency codes are rejected, not inferred from locale. The first release uses one immutable currency per ledger. Reject caller-supplied owner, memberships or permissions and other unknown body fields.

Ledger creation, the verified creator's owner membership, idempotency result and audit record commit atomically. A successful response is 201 with a Location header and this shape:

```json
{
  "ledger": {
    "id": "018f1d61-8e1e-7a10-9a2b-123456789abc",
    "name": "Personal finances",
    "currency": "MXN",
    "status": "active",
    "version": 1
  },
  "membership": {"role":"owner"}
}
```

`GET /api/v2/ledgers/{ledgerId}` returns 200 with that caller's ledger representation and role plus a strong ETag derived from the ledger version (for example `"ledger-v1"`); unrelated/missing ledgers return the same generic 404. `GET /api/v2/ledgers?limit=50&offset=0` returns `ledgers`, `limit`, `offset`, `hasMore`, filtered by active user membership. Bounds: limit 1–100, offset 0–100000. Use deterministic created-time/ID order and document that offset pagination is not a concurrent snapshot. User lists include current roles. Application listing is deferred.

An owner's `PATCH /api/v2/ledgers/{ledgerId}` can update only `name`. Require an ETag/If-Match version, reject currency/owner/membership fields, return 412 for a stale version and 428 when the precondition is absent. No ledger hard-delete endpoint ships in this slice.

### 9.2 Membership and application grant follow-up

Membership collaboration is a later slice with the same identity keys. First private-book creation does not require an invitation system. Proposed owner routes are `GET /ledgers/{id}/memberships`, `POST /ledgers/{id}/invitations` and `PATCH/DELETE /ledgers/{id}/memberships/{membershipId}`. Accepting an invitation requires an authenticated user matching the intended recipient. An email supplied by the owner alone is not evidence that an arbitrary subject owns that email. Exact recipient-verification and invitation APIs must be specified before collaboration ships.

The first policy write uses the [ledger gRPC contract](../../accounts-grpc-contract/src/main/proto/finance/accounts/v1/ledger_supplier_access.proto). AccountsService verifies the current owner and forwards the verified actor, application issuer and subject, ledger ID, operation, effect and request ID to [AuthorizationService](https://github.com/MiguelChan/AuthorizationService/pull/63). AuthorizationService stores and audits the change and validates that the app and operation exist. ALLOW and DENY are independent and DENY takes precedence. The browser-facing listing and management APIs remain a follow-up.

### 9.3 Idempotency

For creation, scope keys to `(issuer, user subject, route operation, key)`. Proposed keys are 16–128 printable ASCII characters, no control characters. Persist a canonical validated-payload fingerprint, original response/status, created ledger ID and actor with a unique database constraint. Matching retries replay the original 201/result without a second book; a different payload returns 409. Concurrent matching requests wait a bounded time for the first commit, or return 409 `REQUEST_IN_PROGRESS` with Retry-After. Rollback leaves no success reservation. Retain results for at least 24 hours; after expiry the client must not assume a retry is deduplicated. Replays require current authentication and authorization and must not leak a ledger after owner/membership removal.

## 10. Failure and response semantics

OAuth endpoints use OAuth error JSON. Ledger/BFF JSON errors use `{"error":{"code":"...","message":"...","requestId":"..."}}`. Public messages contain no secrets, SQL, tokens, client-password details or evidence of another person's ledger. This is the v2 contract; v1's existing response envelopes remain unchanged.

| Condition | Resource/BFF result | Required side effect |
| --- | --- | --- |
| Missing/expired/revoked token or invalid local session | 401 `UNAUTHENTICATED` | No resource access; clear invalid BFF session. Bearer authentication failures carry a Bearer challenge. |
| Valid identity missing endpoint scope | 403 `INSUFFICIENT_SCOPE` | No mutation. |
| Ledger missing or caller has no membership/grant | 404 `LEDGER_NOT_FOUND` | Same body regardless of existence. |
| Known ledger, viewer attempts write | 403 `FORBIDDEN` | No mutation. |
| Cookie mutation without valid CSRF | 403 `CSRF_REQUIRED` | Reject before resource execution. |
| Duplicate/ambiguous credentials | 400 `INVALID_AUTHENTICATION_REQUEST` | No introspection fallback. |
| Invalid body/bounds/unknown fields | 400 `INVALID_REQUEST` | No database mutation. |
| Last owner removal/demotion or key payload conflict | 409 specific safe conflict code | Roll back the policy/data change. |
| Malformed/failed/timed-out introspection, or rejected resource credentials | 503 `AUTHORIZATION_UNAVAILABLE` | Fail closed; retain no authorization result; alert for invalid service credentials. |
| Capacity exhausted | 429 `RATE_LIMITED` or 503 for service overload | Retry-After; no unbounded queue. |
| Storage unavailable | 503 `STORAGE_UNAVAILABLE` | No partial success. |
| Unexpected internal failure | 500 `INTERNAL_ERROR` | Rollback and correlate by request ID. |

An authenticated `active:false` response means the caller's token is invalid. A 401 returned by the introspection HTTP endpoint means our service credentials failed; it must not be mislabeled as the caller having a bad password. Invalid issuer/audience/kind/expiry in an otherwise well-formed active response yields 401; structurally malformed protocol responses yield 503. No stale cached permission or development bypass is allowed during an outage.

## 11. Persistence and consistency

AuthorizationService additions are logically separate from existing machine-token tables:

| Record | Key data and constraints |
| --- | --- |
| User OAuth client | Existing application reference; unique public client ID; exact callback rows; allowlisted scopes/audiences/grants; active/config version. |
| Authorization request | Random handle digest; browser/session binding; validated client/redirect/audience/scopes/challenge; five-minute expiry. |
| Authorization code | Unique digest; user/client/resource/session versions; exact callback and S256 challenge; 60-second expiry; consumed flag and derived token reference. |
| User access token | Unique digest; user subject, client, recipient, issuer, scope, issue/expiry times; revoked flag; authentication/session, client configuration and both web/resource credential versions. |
| User eligibility/security state | Stable non-recycled subject; active/security version; update path that invalidates affected delegated tokens. |

AccountsService additions:

| Record | Key data and constraints |
| --- | --- |
| Ledger | UUID; name; immutable currency; status; version; creation/update timestamps. |
| Membership | UUID; ledger FK; exact issuer + user subject; role; active/version; unique `(ledger, issuer, subject)`. |
| Creation idempotency | Unique actor/operation/key; validated payload hash; stored response; expiry; ledger reference. |
| BFF session | High-entropy session handle; encrypted token; expiry; CSRF binding; fixed issuer/client/resource metadata. |
| Security audit | Actor kind/issuer/subject/client; action; ledger ID when allowed; result; UTC time; request ID. No token material. |

Creation must never leave a ledger without its initial owner. Last-owner protection must work under concurrent removal/demotion requests, not just an in-memory count. All local membership writers follow the serialization rule from section 8. Ledger creation requires a local audit insert in the same transaction. AuthorizationService commits application policy and its authoritative audit record together. The ledger and policy services each use their own transaction.

Application policy rows live in AuthorizationService and refer to AccountsService's immutable ledger ID. No foreign key crosses service databases. Database migrations are additive and explicit; do not run them as an accidental startup side effect. Bound/prune expired pending logins, codes, sessions and idempotency records without deleting live state. Retention for security audit requires a reviewed operational/privacy policy before production.

## 12. Security and operational requirements

Use a maintained OAuth authorization-server implementation for code/PKCE/client validation and adapt the user/opaque-token stores; do not implement the protocol as a collection of handwritten controller checks. Library selection and compatibility with the current Spring stack are an implementation gate. Existing bespoke machine OAuth behavior must retain its regression coverage.

Fixed, operator-configured issuer and HTTPS URLs prevent token-driven SSRF. Allow redirects only for the browser's validated authorization response; the HTTP clients for token exchange/introspection do not follow redirects. Configure a trusted proxy boundary before recognizing forwarded HTTPS headers.

Suggested starting limits, subject to measured tuning: three-second total introspection deadline, bounded connection pools, no automatic retries within a resource mutation, 16 KiB token/introspection response cap, and bounded pending-login/session counts. Never hold a ledger transaction open while making an introspection HTTP call. Rate-limit login, code exchange, introspection and ledger creation; do not use raw tokens as metric labels.

Metrics include code outcomes, login outcomes, introspection latency/unavailability, 401/403/404 rates, cross-ledger denials, idempotency conflicts, capacity rejections and last-owner conflicts. Logs record request IDs and safe event categories. Do not log authorization headers, code/verifier/state values, callback query strings, passwords, tokens or complete financial request bodies. Secret rotation must be exercised in staging for both web-client and resource credentials. No production capacity or availability target is asserted by this RFC.

## 13. Validation and acceptance matrix

The required end-to-end path is browser → AuthorizationService login/approval → AccountsService callback → real token exchange/introspection → real ledger SQL mutation/read. A mocked introspection response alone cannot establish this path.

| Test group | Required evidence |
| --- | --- |
| Code/PKCE | Missing/plain/mismatched challenge rejected; wrong verifier/client/callback rejected; expired/replayed code rejected; concurrent exchanges issue one token; reuse invalidates derived token. |
| Redirect/mix-up/CSRF | Unregistered URI never receives a redirect; malicious return URL rejected; swapped state/issuer/session rejected; login/approval/logout and cookie writes reject missing CSRF. |
| Identity separation | Machine token cannot create a user-owned ledger; an app-owned profile is not inferred; body/header owner spoofing never changes actor; user and machine token formats cannot cross protocol validators. |
| Token lifecycle | Expiry, revoke, user deactivation, session-security invalidation and credential/config changes stop subsequent authorization checks; wrong recipient cannot introspect. |
| Two-user isolation | User A creates a book; B cannot read/update it, enumerate it or use nested IDs; anonymous requests fail; owner is assigned from validated subject only. |
| Role lifecycle | Viewer reads but cannot write; editor cannot manage members; removing/demoting the last owner fails, including concurrent operations. |
| App grants | Valid service grant without an effective ALLOW denied. An active DENY overrides ALLOW for the same ledger and operation. Import-submit does not grant import-commit. Foreign applications and wrong methods are denied. |
| Database atomicity | Forced owner/audit insert failure leaves no ledger; concurrent idempotent create yields one ledger/owner/result; changed payload conflicts; rollback is safe to retry. |
| Outages | Auth timeout/5xx/bad JSON/bad service credentials never permit resource execution; no stale-positive-cache fallback; database failure produces no partial book. |
| Browser handling | Cookie flags/rotation enforced; token absent from browser storage and callback logs; clean callback redirect; logout clears local state even during revocation outage. |
| Compatibility | Existing account CRUD, CORS/HTTPS filters and machine OAuth recipient/version/revocation tests remain green. |

Run unit/contract checks, real PostgreSQL integration tests and packaged HTTP tests for each slice. Use browser automation for redirect/session/CSRF assertions. Keep shared OpenAPI examples and executable tests aligned when endpoint implementation begins. A local stub may test outage cases, but must be labeled as such and complement the real two-service path. Production readiness requires a separate deployment/configuration and operational review.

## 14. Small stacked implementation plan

| Slice | Repository | Reviewable result and exit criterion |
| --- | --- | --- |
| 1. Identity contract and engine selection | Both, separate PRs | Finalize scopes, client registrations, identity/version model and maintained OAuth library; contract examples/tests have agreed fields. |
| 2. User authorization code | AuthorizationService | Add client/callback/request/code state, login continuation, approval and S256 redemption; existing machine paths unchanged. |
| 3. User token lifecycle | AuthorizationService | User introspection/revoke and version invalidation with real SQL tests; publish the versioned contract. |
| 4. Resource authentication | AccountsService | Normalize typed user/application principals, fixed recipient introspection, 401/503 separation and default-deny v2 chain; no ledger API enabled yet. |
| 5. BFF login | AccountsService | Complete browser round trip, session/CSRF/logout and real two-service integration. |
| 6. Private books | AccountsService | Atomic create/owner/idempotency, filtered list/read, versioned owner rename; two-user HTTP/SQL tests pass. |
| 7. Collaboration | AccountsService and AuthorizationService | Explicit invitation identity verification, role lifecycle/last owner and ledger policy through the AuthorizationService catalog and evaluator. |

Dependent PRs target the preceding branch until its squash merge, then rebase and revalidate the child. Each repository has its own stack/worktree. All PRs start as drafts. No branch renaming, cross-repository merge or runtime implementation is authorized merely by this document's publication.

The minimal usable milestone is slices 1–6: two users can independently sign in and create/read private books. Financial postings and external imports follow the earlier Finance Ledger design after this boundary is proven. Slice 7 is required before advertising shared books or application uploads.

## 15. Compatibility, rollout and rollback

Keep existing anonymous v1 account data physically/logically separate from new ledger-owned records. No v1 query or cascade may reach v2 data. Do not store real ledger records until all v2 routes are authenticated and permission-scoped. Existing `createdBy` strings are not an ownership migration source.

Deploy additive AuthorizationService storage/protocol first with the new flow disabled for unregistered clients. Configure exact callback, issuer, web-client and resource credentials in a disposable staging environment. Deploy AccountsService v2 disabled, apply explicit migrations, run the two-service acceptance path, then enable for controlled users. Fail startup if enabled v2 lacks required issuer/credentials/crypto configuration; a disabled feature must not expose partially protected routes.

Rollback disables new login and v2 routes with explicit unavailability, revokes affected delegated tokens and preserves ledger/history tables. Do not downgrade to anonymous access, delete data, or resurrect a revoked token on re-enable. Existing v1 and machine OAuth paths remain independently operational if their regressions pass.

## 16. Impact

Users gain private books and a separate finance session; initial five-minute delegated-token expiry can require repeating authorization. Collaborator invitations and application submissions are unavailable until their dedicated slice ships.

Engineers maintain two service contracts and separate global authentication from ledger authorization. Operators manage two client credentials, a fixed issuer, encrypted BFF sessions, bounded retention and the new failure metrics. Online introspection adds a synchronous availability dependency for protected actions; a later cache/offline-token proposal must explicitly address revocation tradeoffs rather than changing this contract silently.

## 17. Open decisions and release gates

These questions must be resolved in the named slice. They do not permit insecure placeholder behavior:

- **Slice 1:** choose the maintained OAuth engine and confirm its opaque token/subject adapters; define administrative user-client provisioning and eligibility/deactivation policy. <!-- TODO: needs implementation research and selection -->
- **Slice 1:** confirm first-party approval UX and exact deployment origins/callbacks; example hosts are not configuration. <!-- TODO: needs deployment input -->
- **Slice 3:** specify the user/security-version mutation APIs and recovery behavior. Current administrator profiles have no complete consumer-user lifecycle. <!-- TODO: needs lifecycle contract -->
- **Slice 5:** select the shared server-side session store/encryption-key provider and test restart/rotation behavior. <!-- TODO: needs deployment input -->
- **Slice 6:** confirm supported currency registry and audit/idempotency retention values against product/operational requirements. Proposed starting values are not compliance claims. <!-- TODO: needs product/operations input -->
- **Slice 7:** specify recipient verification/invitations and an authenticated application eligibility lookup. These capabilities are not assumed to exist. <!-- TODO: needs follow-up API contract -->

Refresh rotation, OIDC, mobile/public clients, global logout, identity federation and application acting-on-behalf-of-user are future scope. A new feature must not silently widen the existing machine grant into user impersonation.

## 18. Alternatives considered

- **Interpret a machine token as its owner's profile:** rejected because application authentication does not establish user presence or consent and collapses two different subjects.
- **Trust requestingUser, email, JWT-looking payloads or forwarded identity headers:** rejected because clients can forge them.
- **Share JSESSIONID across services or forward user passwords:** rejected as the proposed integration boundary; it couples stores/credential handling and does not establish a scoped delegated grant.
- **Introduce JWT validation immediately:** not selected; the current machine flow deliberately uses online revocation. A separate JWT/JWKS/key-rotation design would be needed.
- **Browser SPA with embedded client secret:** rejected; the first client uses a confidential server-side BFF. Public-client support is deferred.
- **Store all ledger roles in token scopes:** rejected; membership and application policy changes must be reflected by online checks without reissuing every token.
- **Implement all finance features in the first PR:** rejected; identity isolation is independently testable and precedes monetary writes.

## 19. References

Verified source snapshots, not live deployment assertions:

- [AccountsService Finance Ledger design](https://github.com/MiguelChan/AccountsService/blob/f82052df38c282cf502d950a2ca91d39adbd8949/docs/design/finance-ledger.md).
- [AccountsService security policy](https://github.com/MiguelChan/AccountsService/blob/f82052df38c282cf502d950a2ca91d39adbd8949/accounts-service/src/main/java/com/mgl/accountsservice/spring/WebSecurityConfig.java).
- [AuthorizationService user login/security](https://github.com/MiguelChan/AuthorizationService/blob/e2e62d4c6073b1136b85eb746bb6580d15d05bcd/authorization-service/src/main/java/com/mchan/authorization/service/spring/security/WebSecurityConfig.java).
- [Current machine OAuth contract](https://github.com/MiguelChan/AuthorizationService/blob/e2e62d4c6073b1136b85eb746bb6580d15d05bcd/docs/oauth-client-credentials.md).
- [Current OAuth controller](https://github.com/MiguelChan/AuthorizationService/blob/e2e62d4c6073b1136b85eb746bb6580d15d05bcd/authorization-service/src/main/java/com/mchan/authorization/service/authorization/spring/controllers/SpringOauthController.java).
- [Current subject/introspection implementation](https://github.com/MiguelChan/AuthorizationService/blob/e2e62d4c6073b1136b85eb746bb6580d15d05bcd/authorization-service/src/main/java/com/mchan/authorization/service/authorization/components/OauthTokensComponent.java).
- [Existing identity/security capability gaps](https://github.com/MiguelChan/AuthorizationService/blob/e2e62d4c6073b1136b85eb746bb6580d15d05bcd/docs/security-audit-2026-10-05.md).
- [RFC 6749: OAuth framework](https://www.rfc-editor.org/rfc/rfc6749.html), [RFC 7636: PKCE](https://www.rfc-editor.org/rfc/rfc7636.html), [RFC 7662: introspection](https://www.rfc-editor.org/rfc/rfc7662.html), [RFC 9207: issuer identification](https://www.rfc-editor.org/rfc/rfc9207.html), [RFC 9700: OAuth security best current practice](https://www.rfc-editor.org/rfc/rfc9700.html).

## 20. Changelog and verification boundary

2026-11-28: Initial detailed proposal based on code review and the approved private-ledger direction. Baseline refreshed to AuthorizationService `e2e62d4`, which includes a subsequent frontend-CI fix. No proposed endpoint, data migration or integration test in this RFC is implemented by this documentation change. Static Markdown/example/link checks are the only validation performed for the document itself.


## 21. Internal gRPC transport decision (2026-11-28)

The internal service-to-service validation transport is gRPC with versioned Protobuf. The user-facing OAuth authorization, code exchange, introspection and revocation HTTP contracts remain standards-facing APIs. Sections 6 and 8 describe their logical identity/security rules; Accounts' internal validation calls use IdentityService rather than HTTP introspection. The same validation component backs both adapters, and issuer/audience/expiry/kind/revocation semantics must match. There is no runtime fallback from failed gRPC authentication to HTTP.

The [first gRPC slice](grpc-first-slice.md) implements only existing APPLICATION principals through IdentityService.IntrospectAccessToken and AccountsAccessService.GetCaller, with mTLS peer binding, recipient credentials, deadlines and exact RPC permission enforcement. The canonical identity schema is in AuthorizationService and its vendored mirror is checked by the two-service E2E. USER is reserved and rejected by the first receiver until the delegated-user flow and ledger membership gates in this RFC are implemented. No first-slice call grants ledger data access.
