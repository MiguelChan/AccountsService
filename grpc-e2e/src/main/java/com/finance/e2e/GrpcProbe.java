package com.finance.e2e;

import com.finance.accounts.v1.AccountsAccessServiceGrpc;
import com.finance.accounts.v1.GetCallerRequest;
import com.finance.identity.v1.IdentityServiceGrpc;
import com.finance.identity.v1.IntrospectAccessTokenRequest;
import com.finance.identity.v1.Principal;
import io.grpc.ManagedChannel;
import io.grpc.Metadata;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.GrpcSslContexts;
import io.grpc.netty.shaded.io.grpc.netty.NettyChannelBuilder;
import io.grpc.stub.MetadataUtils;
import java.io.File;
import java.io.FileInputStream;
import java.util.Properties;
import java.util.concurrent.TimeUnit;

/** Real TLS/socket probe. Fixture properties are private and never printed. */
public final class GrpcProbe {
    private GrpcProbe() {
    }

    public static void main(String[] args) throws Exception {
        Properties fixture = new Properties();
        try (FileInputStream input = new FileInputStream(System.getenv("FINANCE_GRPC_FIXTURE"))) {
            fixture.load(input);
        }
        var ssl = GrpcSslContexts.forClient().trustManager(new File(fixture.getProperty("ca")));
        if (!fixture.getProperty("cert", "").isEmpty()) {
            ssl.keyManager(new File(fixture.getProperty("cert")), new File(fixture.getProperty("key")));
        }
        ManagedChannel channel = NettyChannelBuilder.forAddress("localhost", Integer.parseInt(fixture.getProperty("port")))
            .sslContext(ssl.build()).disableRetry().build();
        String actual;
        try {
            Metadata headers = new Metadata();
            if (!fixture.getProperty("authorization", "").isEmpty()) {
                var key = Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);
                headers.put(key, fixture.getProperty("authorization"));
                if (fixture.getProperty("duplicate", "false").equals("true")) {
                    headers.put(key, fixture.getProperty("authorization"));
                }
            }
            if (fixture.getProperty("mode").equals("auth")) {
                var response = IdentityServiceGrpc.newBlockingStub(channel).withDeadlineAfter(5, TimeUnit.SECONDS)
                    .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(headers))
                    .introspectAccessToken(IntrospectAccessTokenRequest.newBuilder().setAccessToken(fixture.getProperty("token")).build());
                if (response.getActive()) {
                    checkPrincipal(response.getPrincipal(), fixture);
                    actual = "ACTIVE";
                } else {
                    if (response.hasPrincipal()) {
                        throw new AssertionError("Inactive response leaked claims");
                    }
                    actual = "INACTIVE";
                }
            } else {
                var response = AccountsAccessServiceGrpc.newBlockingStub(channel).withDeadlineAfter(5, TimeUnit.SECONDS)
                    .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(headers)).getCaller(GetCallerRequest.getDefaultInstance());
                checkPrincipal(response.getPrincipal(), fixture);
                actual = "OK";
            }
        } catch (StatusRuntimeException error) {
            actual = error.getStatus().getCode().name();
        } finally {
            channel.shutdownNow();
            if (!channel.awaitTermination(5, TimeUnit.SECONDS)) {
                throw new AssertionError("Probe channel did not stop");
            }
        }
        if (!fixture.getProperty("expected").equals(actual)) {
            throw new AssertionError("Expected " + fixture.getProperty("expected") + " but got " + actual);
        }
        System.out.println("RPC probe passed: " + actual);
    }

    private static void checkPrincipal(Principal principal, Properties fixture) {
        if (principal.getKind() != Principal.Kind.APPLICATION || !principal.getSubject().equals(fixture.getProperty("subject"))
            || !principal.getClientId().equals(fixture.getProperty("source")) || !principal.getAudience().equals(fixture.getProperty("audience"))
            || !principal.getIssuer().equals(fixture.getProperty("issuer"))) {
            throw new AssertionError("Principal kind, source, subject, issuer or recipient mismatch");
        }
    }
}
