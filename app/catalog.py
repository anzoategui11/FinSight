import os
from contextlib import contextmanager
import psycopg


@contextmanager
def connection():
    # Connection settings come from the standard libpq variables
    # (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE) or DATABASE_URL.
    # Autocommit avoids holding a transaction open during long indexing jobs.
    conn = psycopg.connect(os.getenv('DATABASE_URL', ''), autocommit=True,
                           application_name='finsight')
    try:
        yield conn
    finally:
        conn.close()


def get_filing(conn, source):
    with conn.cursor() as cur:
        cur.execute('''SELECT source_file, company, filing_year, chunk_count,
            embedding_model, indexing_status, content_hash, pipeline_version,
            error_message, updated_at
            FROM document_catalog WHERE source_file = %s''', (source,))
        row = cur.fetchone()
        return dict(zip(['source_file', 'company', 'year', 'chunk_count',
                         'embedding_model', 'status', 'content_hash',
                         'pipeline_version', 'error', 'updated_at'], row)) if row else None


def set_status(conn, source, company, year, count, model, status, digest, version, error=None):
    with conn.cursor() as cur:
        cur.execute('''INSERT INTO document_catalog AS t
              (source_file, company, filing_year, chunk_count, embedding_model,
               indexing_status, content_hash, pipeline_version, error_message, indexed_at)
            VALUES (%(source)s, %(company)s, %(year)s, %(count)s, %(model)s,
              %(status)s, %(digest)s, %(version)s, %(error)s,
              CASE WHEN %(status)s::varchar = 'INDEXED' THEN now() END)
            ON CONFLICT (source_file) DO UPDATE SET
              company = EXCLUDED.company, filing_year = EXCLUDED.filing_year,
              chunk_count = EXCLUDED.chunk_count, embedding_model = EXCLUDED.embedding_model,
              indexing_status = EXCLUDED.indexing_status, content_hash = EXCLUDED.content_hash,
              pipeline_version = EXCLUDED.pipeline_version,
              error_message = EXCLUDED.error_message, updated_at = now(),
              indexed_at = COALESCE(EXCLUDED.indexed_at, t.indexed_at)''',
            dict(source=source, company=company, year=year, count=count, model=model,
                 status=status, digest=digest, version=version, error=error))


def company_document_counts(conn):
    """Count successfully indexed filings by company."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT company, COUNT(*)
            FROM document_catalog
            WHERE indexing_status = 'INDEXED'
            GROUP BY company
            ORDER BY company
        """)
        return [{"company": ticker, "document_count": int(count)}
                for ticker, count in cur.fetchall()]
