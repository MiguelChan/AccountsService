package com.mgl.accountsservice.grpc;

import com.finance.accounts.v1.AccountsAccessServiceGrpc;
import com.finance.accounts.v1.GetCallerRequest;
import com.finance.accounts.v1.GetCallerResponse;
import com.finance.identity.v1.Principal;
import io.grpc.Status;
import io.grpc.stub.StreamObserver;

/** First authenticated gRPC vertical slice; does not confer access to ledger data. */
public final class GrpcAccountsService extends AccountsAccessServiceGrpc.AccountsAccessServiceImplBase {
    @Override
    public void getCaller(GetCallerRequest request, StreamObserver<GetCallerResponse> observer) {
        Principal principal = CallerAuthentication.PRINCIPAL.get();
        if (principal == null) {
            observer.onError(Status.UNAUTHENTICATED.asRuntimeException());
            return;
        }
        observer.onNext(GetCallerResponse.newBuilder().setPrincipal(principal).build());
        observer.onCompleted();
    }
}
