package com.mgl.accountsservice.grpc;

import com.finance.accounts.v1.AccountsAccessServiceGrpc;
import com.finance.identity.v1.IdentityServiceGrpc;
import com.finance.identity.v1.IntrospectAccessTokenRequest;
import com.finance.identity.v1.IntrospectAccessTokenResponse;
import com.finance.identity.v1.Principal;
import io.grpc.Context;
import io.grpc.Contexts;
import io.grpc.Metadata;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import java.time.Instant;
import java.util.concurrent.TimeUnit;

/** Enforces recipient-bound identity and the exact registered RPC permission. */
public final class CallerAuthentication implements ServerInterceptor {
    public static final Context.Key<Principal> PRINCIPAL = Context.key("verified-principal");
    private static final Metadata.Key<String> AUTHORIZATION = Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);
    private final IdentityServiceGrpc.IdentityServiceBlockingStub identity;
    private final String issuer;
    private final String audience;
    private final String trustDomain;
    private final int endpointId;

    /** Creates a fixed-recipient policy; none of these values comes from a token. */
    public CallerAuthentication(IdentityServiceGrpc.IdentityServiceBlockingStub identity, String issuer,
                                String audience, String trustDomain, int endpointId) {
        this.identity = identity;
        this.issuer = issuer;
        this.audience = audience;
        this.trustDomain = trustDomain;
        this.endpointId = endpointId;
    }

    @Override
    public <Q, S> ServerCall.Listener<Q> interceptCall(ServerCall<Q, S> call, Metadata headers, ServerCallHandler<Q, S> next) {
        try {
            final String peer = PeerIdentity.clientId(call, trustDomain);
            int count = 0;
            if (headers.getAll(AUTHORIZATION) != null) {
                for (String ignored : headers.getAll(AUTHORIZATION)) {
                    count++;
                }
            }
            String value = headers.get(AUTHORIZATION);
            if (count != 1 || value == null || !value.matches("(?i:Bearer) [A-Za-z0-9_-]{43}")) {
                throw Status.UNAUTHENTICATED.asRuntimeException();
            }
            if (!call.getMethodDescriptor().getFullMethodName().equals(AccountsAccessServiceGrpc.getGetCallerMethod().getFullMethodName())) {
                throw Status.PERMISSION_DENIED.asRuntimeException();
            }
            IntrospectAccessTokenResponse response;
            try {
                response = identity.withDeadlineAfter(3, TimeUnit.SECONDS).introspectAccessToken(
                    IntrospectAccessTokenRequest.newBuilder().setAccessToken(value.substring(7)).build());
            } catch (StatusRuntimeException e) {
                throw Status.UNAVAILABLE.withDescription("Authorization unavailable").asRuntimeException();
            }
            Principal principal = response.getPrincipal();
            long now = Instant.now().getEpochSecond();
            if (!response.getActive() || !response.hasPrincipal() || principal.getKind() != Principal.Kind.APPLICATION
                || !issuer.equals(principal.getIssuer()) || !audience.equals(principal.getAudience())
                || !peer.equals(principal.getClientId()) || principal.getSubject().isBlank()
                || principal.getExpiresAtEpochSeconds() <= now || principal.getIssuedAtEpochSeconds() > now + 30
                || principal.getIssuedAtEpochSeconds() <= 0 || principal.getIssuedAtEpochSeconds() >= principal.getExpiresAtEpochSeconds()
                || principal.getExpiresAtEpochSeconds() - principal.getIssuedAtEpochSeconds() > 3600) {
                throw Status.UNAUTHENTICATED.asRuntimeException();
            }
            String path = "/" + call.getMethodDescriptor().getFullMethodName();
            boolean permitted = principal.getScopesList().contains("accounts.caller.read")
                && principal.getPermissionsList().stream().anyMatch(permission -> permission.getEndpointId() == endpointId
                    && permission.getAction().equals("accounts.caller.read") && permission.getHttpMethod().equals("POST")
                    && permission.getPath().equals(path));
            if (!permitted) {
                throw Status.PERMISSION_DENIED.asRuntimeException();
            }
            return Contexts.interceptCall(Context.current().withValue(PRINCIPAL, principal), call, headers, next);
        } catch (StatusRuntimeException e) {
            call.close(e.getStatus(), new Metadata());
        } catch (RuntimeException e) {
            call.close(Status.UNAVAILABLE.withDescription("Authorization unavailable"), new Metadata());
        }
        return new ServerCall.Listener<>() { };
    }
}
