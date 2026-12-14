-- Runs once on first start of the postgres container (docker-entrypoint-initdb.d).
CREATE TABLE IF NOT EXISTS document_catalog (
    source_file      VARCHAR(255) PRIMARY KEY,
    company          VARCHAR(20)  NOT NULL,
    filing_year      INTEGER      NOT NULL,
    chunk_count      INTEGER      DEFAULT 0,
    embedding_model  VARCHAR(255),
    indexing_status  VARCHAR(20)  NOT NULL,
    content_hash     VARCHAR(64),
    pipeline_version VARCHAR(50),
    indexed_at       TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    error_message    VARCHAR(4000)
);

CREATE INDEX IF NOT EXISTS document_catalog_status_company
    ON document_catalog (indexing_status, company);
