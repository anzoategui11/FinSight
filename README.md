# FinSight RAG — API + indexing worker

A local Docker Compose development implementation:

- `api`: FastAPI upload, query, and status endpoints
- `worker`: Redis Queue (RQ) consumer that extracts, chunks, embeds, and indexes
- `redis`: asynchronous job queue
- `qdrant`: vector database
- `postgres`: filing catalog (PostgreSQL 17)
- OpenRouter (external): language model
- LangSmith (external): query tracing

## Setup

1. Copy `.env.example` to `.env`, fill all credentials, and set a strong `POSTGRES_PASSWORD`. Keep `.env` out of git.
2. Run `docker compose up --build -d` and inspect logs: `docker compose logs -f worker api`. On its first start the `postgres` container creates the `document_catalog` table from `sql/catalog.sql`; the data persists in the `postgres_data` volume.
3. Open http://localhost:8000/docs (the endpoints require the configured X-API-Key header).

To inspect the catalog: `docker compose exec postgres psql -U finsight -c "SELECT * FROM document_catalog"`. Postgres is also published on `127.0.0.1:5432` for local SQL clients.

`sql/catalog.sql` only runs when the data volume is empty. To apply a schema change in development, run it by hand with `psql`, or reset the catalog with `docker compose down` followed by `docker volume rm` on the project's `postgres_data` volume.

### Upload a report (PowerShell)

```powershell
curl.exe -X POST http://localhost:8000/documents -H "X-API-Key: YOUR_LOCAL_KEY" -F "company=AAPL" -F "year=2024" -F "file=@data/raw/original_doc/AAPL_2024.html"
```

The response is `202 Accepted` with a `job_id` and `source_file`. Poll:

```powershell
curl.exe -H "X-API-Key: YOUR_LOCAL_KEY" http://localhost:8000/jobs/JOB_ID
curl.exe -H "X-API-Key: YOUR_LOCAL_KEY" http://localhost:8000/documents/SOURCE_FILE
```

### Ask a question

```powershell
curl.exe -X POST http://localhost:8000/ask -H "X-API-Key: YOUR_LOCAL_KEY" -H "Content-Type: application/json" -d '{"question":"What risks did Apple mention?"}'
```

Note: PowerShell quoting for native executables depends on your shell version. FastAPI's interactive `/docs` page is often easier for initial tests.

## Design notes and limitations

- Uploaded filenames are unique, so re-uploading an identical filing under a new ID creates a new catalog row and potentially duplicate search results. Deduplication by logical filing ID + content digest is a follow-up improvement.
- The worker runs **one indexing job at a time** by default. Avoid concurrent workers indexing the same source or creating the Qdrant collection simultaneously; add locks before scaling.
- The indexer deletes existing source vectors before writing replacements. This is not a cross-system transaction with the Postgres catalog; use versioned vectors plus a cutover for production.
- Upload status is held in Redis until the worker begins, then in Postgres. Jobs lost between saving and enqueueing can leave an orphan upload. Production needs durable object storage, job reconciler, and idempotency keys.
- Only supports HTML, PDF and plain-text filings; scanned PDFs require an OCR pipeline (not provided).
- Embedding model must fit vector dimensions in the target Qdrant collection. For a changed model, use a new collection name.
- Qdrant, Redis and Postgres are not exposed publicly; API and dashboard are bound to localhost. Docker Compose does not make this deployment production hardened.
- RQ is a simple dev queue. Hardening could include retries, dead-letter recovery, explicit trace propagation, worker health metrics, and outbox transactions.
- Avoid committing real financial or confidential uploaded documents. LangSmith traces can contain questions and retrieved source excerpts.
