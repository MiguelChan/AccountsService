package com.mgl.accountsservice.grpc;

import com.finance.accounts.v1.CheckLedgerSupplierCreationRequest;
import com.finance.accounts.v1.CheckLedgerSupplierCreationResponse;
import com.finance.accounts.v1.LedgerSupplierAccessServiceGrpc;
import com.finance.accounts.v1.SetLedgerApplicationPolicyRequest;
import com.finance.accounts.v1.SetLedgerApplicationPolicyResponse;
import com.finance.authorization.v1.AdministratorRef;
import com.finance.authorization.v1.ApplicationPolicyServiceGrpc.ApplicationPolicyServiceBlockingStub;
import com.finance.authorization.v1.ApplicationRef;
import com.finance.authorization.v1.PolicyEffect;
import com.finance.authorization.v1.ResourceRef;
import com.finance.authorization.v1.ResourceType;
import com.finance.authorization.v1.SetApplicationPolicyRequest;
import io.grpc.Context;
import io.grpc.Contexts;
import io.grpc.Metadata;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.StreamObserver;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.support.TransactionTemplate;

/** Applies ledger access rules for the supplier pilot. */
final class GrpcLedgerSupplierAccess extends LedgerSupplierAccessServiceGrpc.LedgerSupplierAccessServiceImplBase {
    private static final Context.Key<String> OWNER = Context.key("ledger-owner");
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;
    private final ApplicationPolicyServiceBlockingStub policies;
    private final String issuer;

    GrpcLedgerSupplierAccess(JdbcTemplate jdbc, TransactionTemplate transactions,
        ApplicationPolicyServiceBlockingStub policies, String issuer) {
        this.jdbc = jdbc;
        this.transactions = transactions;
        this.policies = policies;
        this.issuer = issuer;
    }

    static ServerInterceptor authenticate(String domain, String suppliersClient) {
        return new ServerInterceptor() {
            @Override
            public <Q, S> ServerCall.Listener<Q> interceptCall(ServerCall<Q, S> call, Metadata headers,
                ServerCallHandler<Q, S> next) {
                try {
                    if (call.getMethodDescriptor().getFullMethodName().equals(
                        LedgerSupplierAccessServiceGrpc.getSetLedgerApplicationPolicyMethod().getFullMethodName())) {
                        return Contexts.interceptCall(Context.current().withValue(OWNER, PeerIdentity.ownerSubject(call, domain)),
                            call, headers, next);
                    }
                    if (!suppliersClient.equals(PeerIdentity.clientId(call, domain))) {
                        throw Status.PERMISSION_DENIED.asRuntimeException();
                    }
                    return next.startCall(call, headers);
                } catch (StatusRuntimeException e) {
                    call.close(e.getStatus(), new Metadata());
                    return new ServerCall.Listener<>() { };
                }
            }
        };
    }

    @Override
    public void checkLedgerSupplierCreation(CheckLedgerSupplierCreationRequest request,
        StreamObserver<CheckLedgerSupplierCreationResponse> observer) {
        respond(observer, () -> {
            String ledger = ledgerId(request.getLedgerId());
            Boolean allowed = jdbc.queryForObject("""
                SELECT EXISTS (
                    SELECT 1 FROM accountsdb.ledgers WHERE ledger_id = ? AND supplier_creation_allowed
                )
                """, Boolean.class, ledger);
            return CheckLedgerSupplierCreationResponse.newBuilder().setAllowed(Boolean.TRUE.equals(allowed)).build();
        });
    }

    @Override
    public void setLedgerApplicationPolicy(SetLedgerApplicationPolicyRequest request,
        StreamObserver<SetLedgerApplicationPolicyResponse> observer) {
        respond(observer, () -> {
            String owner = OWNER.get();
            if (owner == null) {
                throw Status.UNAUTHENTICATED.asRuntimeException();
            }
            String ledger = ledgerId(request.getLedgerId());
            if (!"suppliers.create".equals(request.getOperationId()) || !request.hasEnabled()
                || !issuer.equals(request.getApplication().getIssuer())) {
                throw Status.INVALID_ARGUMENT.asRuntimeException();
            }
            PolicyEffect effect = switch (request.getEffect()) {
              case LEDGER_APPLICATION_POLICY_EFFECT_ALLOW -> PolicyEffect.POLICY_EFFECT_ALLOW;
              case LEDGER_APPLICATION_POLICY_EFFECT_DENY -> PolicyEffect.POLICY_EFFECT_DENY;
              default -> throw Status.INVALID_ARGUMENT.asRuntimeException();
            };
            transactions.executeWithoutResult(transaction -> {
                var owners = jdbc.queryForList("""
                    SELECT subject FROM accountsdb.ledger_owners
                    WHERE ledger_id = ? AND issuer = ? AND subject = ?
                    FOR SHARE
                    """, String.class, ledger, issuer, owner);
                if (owners.isEmpty()) {
                    throw Status.PERMISSION_DENIED.asRuntimeException();
                }
                policies.withDeadlineAfter(3, TimeUnit.SECONDS).setApplicationPolicy(SetApplicationPolicyRequest.newBuilder()
                    .setActor(AdministratorRef.newBuilder().setIssuer(issuer).setSubject(owner))
                    .setApplication(ApplicationRef.newBuilder().setIssuer(issuer).setSubject(request.getApplication().getSubject()))
                    .setOperationId(request.getOperationId())
                    .setResource(ResourceRef.newBuilder().setType(ResourceType.RESOURCE_TYPE_LEDGER).setId(ledger))
                    .setEffect(effect).setEnabled(request.getEnabled()).setRequestId(request.getRequestId()).build());
            });
            return SetLedgerApplicationPolicyResponse.getDefaultInstance();
        });
    }

    private static String ledgerId(String value) {
        if (value.isBlank() || value.length() > 255 || value.indexOf(0) >= 0) {
            throw Status.INVALID_ARGUMENT.asRuntimeException();
        }
        return value;
    }

    private static <T> void respond(StreamObserver<T> observer, Supplier<T> action) {
        try {
            if (Context.current().getDeadline() == null) {
                throw Status.INVALID_ARGUMENT.asRuntimeException();
            }
            if (Context.current().isCancelled()) {
                throw Status.CANCELLED.asRuntimeException();
            }
            observer.onNext(action.get());
            observer.onCompleted();
        } catch (StatusRuntimeException e) {
            observer.onError(e);
        } catch (RuntimeException e) {
            observer.onError(Status.UNAVAILABLE.asRuntimeException());
        }
    }
}
