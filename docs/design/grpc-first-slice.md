# gRPC first slice: Accounts caller identity

This implementation starts the service-to-service stack without claiming that user delegation or ledger APIs already exist.

```mermaid
sequenceDiagram
    participant App as Registered application
    participant Accounts as AccountsAccessService
    participant Auth as IdentityService
    participant DB as Authorization PostgreSQL
    App->>Accounts: mTLS + Bearer, GetCaller
    Accounts->>Auth: mTLS + recipient Basic, IntrospectAccessToken (3s deadline)
    Auth->>DB: Current credential/grant/token state
    Auth-->>Accounts: Inactive or typed application principal
    Accounts->>Accounts: Check issuer, audience, peer client ID and exact permission
    Accounts-->>App: Own verified application principal or gRPC error
```

## Interfaces and source of truth

`accounts-grpc-contract/src/main/proto/finance/accounts/v1/accounts.proto` owns `finance.accounts.v1.AccountsAccessService/GetCaller`. The request has no identity fields. The result contains the verified caller principal, never client secrets or access tokens. This method is an identity bootstrap/diagnostic operation and exposes no account or financial records.

`finance/identity/v1/identity.proto` is vendored from AuthorizationService's canonical `authorization-grpc-contract` module. Both repos generate Java stubs; generated files are not committed. The E2E compares proto bytes before any build. The existing English identity RFC remains the future user-flow target; this slice implements application principals only and deliberately rejects USER/unspecified kinds.

## Deployment and permission profile

gRPC is disabled by default. Enable with `app.grpc.enabled=true` and configure host/port, cert/key, CA and trust-domain. There is no plaintext bypass. Additionally set `app.grpc.auth-host`, `app.grpc.auth-port`, `app.grpc.auth-cert`, `app.grpc.auth-key`, `app.grpc.auth-client-id`, `app.grpc.auth-client-secret`, `app.grpc.issuer` and `app.grpc.endpoint-id`. Spring environment variables may supply these properties; keep private keys and secrets outside Git.

Accounts' outgoing certificate must have URI SAN `spiffe://<trust-domain>/client/<recipient-client-id>`, with clientAuth EKU. Callers present their own source-client URI SAN plus Bearer token. Servers have DNS SAN/serverAuth certificates; trust chains and hostname verification are required. The incoming server listener and outgoing Auth channel use separate cert/key configuration.

Register the Accounts RPC as method POST, path `/finance.accounts.v1.AccountsAccessService/GetCaller`, action `accounts.caller.read`. A source application needs an explicit target-owned grant and a token addressed to the Accounts resource client ID. Accounts requires the configured endpoint ID plus exact action, method and path, as well as issuer/audience/expiry and source-peer binding. The existing HTTP catalog is used through this explicit RPC profile; no other permission shape is accepted.

Invalid or inactive caller tokens produce UNAUTHENTICATED; an authenticated token missing the exact method permission produces PERMISSION_DENIED. Auth transport failure, timeout or bad recipient credentials produce UNAVAILABLE, not a stale success or an incorrect user-password error. Both metadata duplication and peer-identity substitution are rejected. No app identity is converted into a user identity or ledger membership.

The Auth channel has an explicit three-second call deadline, no application retries and a 64 KiB response limit. The listener has four workers, queue64, per-connection concurrent calls32, 8 KiB request and 4 KiB metadata limits. Shutdown closes listeners, worker pools and managed channels. TLS ingress, capacity and certificate rotation remain deployment acceptance work; no production readiness is claimed.

## Real E2E

The harness and CI job are delivered in the E2E child layer; the runtime-only parent does not include them yet. From that child branch, run `JAVA_HOME=<Java25> python3 scripts/test-grpc.py --authorization-root <matching-auth-checkout>`. `--skip-build` is for already built matching jars/probe only. No remote URL/database is accepted. The script creates an owned PostgreSQL16 instance, applies Auth migrations with a separate DML-only runtime role, starts real jars with ephemeral CA/certificates, registers actual OAuth apps/permissions through HTTPS and uses generated gRPC stubs over sockets.

The matrix covers valid two-hop caller identity and HTTP parity, missing/duplicate Bearer, invalid/expired/revoked/wrong-audience tokens, wrong peer/SAN/no client cert, wrong recipient secret, exact permission denial, live grant revocation/regrant behavior, recipient credential rotation and Auth outage. All token/secret fixtures stay private, diagnostics are sanitized, and owned JVMs/container/certs are removed on failure and success. Existing Accounts HTTP/PostgreSQL regressions remain a separate required check.

The CI job pins the Auth runtime commit rather than following a moving branch. This cross-repository dependency must be refreshed explicitly after its upstream squash merge. No automatic merge is performed.

## Supplier pilot ledger authorization

Set `app.grpc.ledger-pilot.suppliers-client` to the provisioned SuppliersService
OAuth client ID to enable the ledger supplier gRPC service. Apply migration V5
and provision the ledger and its owners. Only the configured SuppliersService
peer can check ledger eligibility.

For the pilot, the operator CA issues owner certificates with one URI SAN
`spiffe://<trust-domain>/ledger-owner/<verified-user-subject>`. Provision the
subject from the configured AuthorizationService issuer and only give this
certificate to the verified user. Application certificates use the separate
`client` URI path. The admin RPC derives the actor from the mTLS identity, checks
the current owner record under a database lock, then forwards the change with
the AccountsService operational credential. The administrative OAuth user flow
described by the identity RFC has its own delivery.
