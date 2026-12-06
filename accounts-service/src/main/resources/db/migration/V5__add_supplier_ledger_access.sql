CREATE TABLE accountsdb.ledgers (
    ledger_id varchar(255) PRIMARY KEY CHECK (length(ledger_id) > 0),
    supplier_creation_allowed boolean NOT NULL DEFAULT false
);

CREATE TABLE accountsdb.ledger_owners (
    ledger_id varchar(255) NOT NULL REFERENCES accountsdb.ledgers(ledger_id),
    issuer varchar(512) NOT NULL,
    subject varchar(255) NOT NULL,
    PRIMARY KEY (ledger_id, issuer, subject)
);
