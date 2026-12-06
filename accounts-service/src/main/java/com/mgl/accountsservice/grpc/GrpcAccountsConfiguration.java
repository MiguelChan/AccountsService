package com.mgl.accountsservice.grpc;

import com.finance.identity.v1.IdentityServiceGrpc;
import io.grpc.ManagedChannel;
import io.grpc.Metadata;
import io.grpc.netty.shaded.io.grpc.netty.GrpcSslContexts;
import io.grpc.netty.shaded.io.grpc.netty.NettyChannelBuilder;
import io.grpc.stub.MetadataUtils;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.concurrent.TimeUnit;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** Owns the mTLS auth channel and opt-in Accounts gRPC server. */
@Configuration
@ConditionalOnProperty(name = "app.grpc.enabled", havingValue = "true")
public class GrpcAccountsConfiguration {
    /** Owns a fixed-endpoint mTLS channel with no plaintext fallback or application retries. */
    @Bean(destroyMethod = "close")
    public AuthChannel authGrpcChannel(@Value("${app.grpc.auth-host}") String host,
        @Value("${app.grpc.auth-port}") int port, @Value("${app.grpc.auth-cert}") String cert,
        @Value("${app.grpc.auth-key}") String key, @Value("${app.grpc.ca}") String ca) throws Exception {
        return new AuthChannel(NettyChannelBuilder.forAddress(host, port).disableRetry().maxInboundMessageSize(65536)
            .sslContext(GrpcSslContexts.forClient().trustManager(new File(ca)).keyManager(new File(cert), new File(key)).build()).build());
    }

    /** Requires explicit credentials/TLS configuration when gRPC is enabled. */
    @Bean(initMethod = "start", destroyMethod = "close")
    public GrpcEndpoint accountsGrpcEndpoint(AuthChannel channel,
        @Value("${app.grpc.host:127.0.0.1}") String host, @Value("${app.grpc.port:9091}") int port,
        @Value("${app.grpc.cert}") String cert, @Value("${app.grpc.key}") String key, @Value("${app.grpc.ca}") String ca,
        @Value("${app.grpc.trust-domain}") String domain, @Value("${app.grpc.issuer}") String issuer,
        @Value("${app.grpc.auth-client-id}") String client, @Value("${app.grpc.auth-client-secret}") String secret,
        @Value("${app.grpc.endpoint-id}") int endpoint) throws Exception {
        if (!domain.matches("[a-z0-9.-]+") || client.isBlank() || !secret.matches("[A-Za-z0-9_-]{43}")
            || endpoint <= 0 || !issuer.startsWith("https://")) {
            throw new IllegalArgumentException("Explicit valid gRPC recipient configuration required");
        }
        Metadata metadata = new Metadata();
        metadata.put(Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER), "Basic "
            + Base64.getEncoder().encodeToString((client + ":" + secret).getBytes(StandardCharsets.UTF_8)));
        IdentityServiceGrpc.IdentityServiceBlockingStub stub = IdentityServiceGrpc.newBlockingStub(channel.channel)
            .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(metadata));
        return new GrpcEndpoint(host, port, cert, key, ca, new GrpcAccountsService(),
            new CallerAuthentication(stub, issuer, client, domain, endpoint));
    }

    /** Stops transport threads explicitly; shutdown is bounded and checked. */
    public static final class AuthChannel implements AutoCloseable {
        private final ManagedChannel channel;

        private AuthChannel(ManagedChannel channel) {
            this.channel = channel;
        }

        @Override
        public void close() throws InterruptedException {
            channel.shutdownNow();
            if (!channel.awaitTermination(5, TimeUnit.SECONDS)) {
                throw new IllegalStateException("Auth gRPC channel failed to terminate");
            }
        }
    }
}
