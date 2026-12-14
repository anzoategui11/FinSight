# FinSight RAG — Architecture

FinSight RAG is a retrieval-augmented generation (RAG) system for asking questions about company annual filings. Users upload filings (HTML, PDF, TXT). A background worker extracts, chunks, embeds and indexes them in a vector database. Questions are answered by an LLM that may only use the retrieved excerpts, and every answer comes with citations.

## System overview

```mermaid
flowchart LR
    user([User]) --> fe[Streamlit frontend<br/>:8501]
    client([API client / curl]) --> api
    fe -- X-API-Key --> api[FastAPI API<br/>:8000]

    api -- enqueue job --> redis[(Redis<br/>RQ queue 'indexing')]
    api -- save file --> uploads[(Uploads volume)]
    redis --> worker[RQ indexing worker]
    uploads --> worker

    worker -- embed + upsert --> qdrant[(Qdrant<br/>vector DB)]
    api -- similarity search --> qdrant

    worker -- status upsert --> sf[(Postgres<br/>document_catalog)]
    api -- status / counts --> sf

    api -- prompt + context --> llm[OpenRouter LLM]
    api -. traces .-> ls[LangSmith]

    subgraph local[Runs locally: Docker Compose or kind]
        fe; api; worker; redis; qdrant; uploads
    end
```

The **API** and **worker** run from the same backend image (`Dockerfile`, package `app/`) with different start commands. The **frontend** has its own image (`frontend/Dockerfile`).

## Components

| Component | Tech | Role | Code |
|---|---|---|---|
| Frontend | Streamlit | Chat UI, catalog sidebar (companies / document counts), shows retrieved sources | [frontend/app.py](frontend/app.py) |
| API | FastAPI + Uvicorn | Upload, job status, document status, company listing, `/ask` | [app/api.py](app/api.py) |
| Worker | RQ (Redis Queue) | Runs `app.ingest.process_upload` jobs, one at a time | [app/ingest.py](app/ingest.py) |
| Queue | Redis 7 (AOF on) | Job queue and short-lived job state | — |
| Vector store | Qdrant 1.15 | Chunk embeddings, cosine distance, payload filter on `metadata.source` | [app/vector.py](app/vector.py) |
| Catalog | PostgreSQL 17 (container) | One row per filing: status, chunk count, content hash, model, pipeline version, error | [app/catalog.py](app/catalog.py), [sql/catalog.sql](sql/catalog.sql) |
| LLM | OpenRouter via `langchain-openrouter` (external) | Answer generation | [app/rag.py](app/rag.py) |
| Tracing | LangSmith (external) | Traces of the LangChain RAG pipeline | env-configured |
| Embeddings | HuggingFace `sentence-transformers/all-MiniLM-L6-v2` (local, cached in `/models/hf`) | Embeds chunks and queries | [app/vector.py](app/vector.py) |

Shared settings (collection name, embedding model, pipeline version, upload dir) are in [app/config.py](app/config.py) and come from environment variables.

## API surface

All endpoints except `/health` need the `X-API-Key` header, compared in constant time against `FINSIGHT_API_KEY`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness/readiness probe |
| GET | `/companies` | Indexed filing counts per company (from Postgres) |
| POST | `/documents` | Multipart upload (`file`, `company`, `year`) → `202` with `job_id`, `source_file` |
| GET | `/jobs/{job_id}` | RQ job status and result |
| GET | `/documents/{source_file}` | Catalog row for one filing |
| POST | `/ask` | `{"question": ...}` → `{"answer", "sources"}` |

## Data flows

### 1. Ingestion (asynchronous)

1. **Upload** (`POST /documents`): the API checks the ticker format, year and extension, then streams the file to the uploads volume (20 MB limit, empty files rejected). It saves it under a server-generated name, `{COMPANY}_{YEAR}_{stem}_{uuid12}{ext}`, so client paths are never trusted.
2. **Enqueue**: the API puts a job on the `indexing` RQ queue (30 min timeout). If enqueueing fails, the saved file is deleted.
3. **Process** (worker, `process_upload`):
   - Resolves the path and checks it stays inside `UPLOAD_DIR`, then computes a SHA-256 hash of the content.
   - Extracts text: BeautifulSoup/lxml for HTML (scripts and styles removed), pypdf for PDF, plain read for TXT.
   - Chunks with `RecursiveCharacterTextSplitter` (700 chars, 100 overlap). Each chunk keeps `company`, `year`, `source` and `chunk_id` metadata and gets a deterministic UUIDv5 ID (`source:i`).
   - **Idempotency check:** if the catalog row is already `INDEXED` with the same hash, model, pipeline version and chunk count, and Qdrant holds that many points, the job returns `SKIPPED`.
   - Otherwise it marks the row `INDEXING`, creates the collection if needed (vector size is detected from the model), deletes the old points for this source, and upserts in batches of 32.
   - Checks the point count in Qdrant, then marks the row `INDEXED`. Any exception marks it `FAILED` with the error message.

Status lives in Redis (the job) until the worker starts, then in Postgres (the catalog).

### 2. Question answering (synchronous)

`/ask` runs a LangChain runnable pipeline ([app/rag.py](app/rag.py)), traced in LangSmith with named steps:

1. `qdrant_retrieval`: top-5 similarity search across the whole collection.
2. `format_context`: numbered `CONTEXT [n]` blocks with source and chunk ID.
3. `generate_answer`: system prompt + question → OpenRouter LLM → string. The prompt requires bullet points, `[n]` citations, "Insufficient evidence" when the context is missing, no invented figures, and treating source text as untrusted.
4. Returns `{answer, sources}`. If the collection is missing (nothing indexed yet), the API returns `503`.

## Data model

**Postgres `document_catalog`**, primary key `source_file`. Columns: `company`, `filing_year`, `chunk_count`, `embedding_model`, `indexing_status` (`INDEXING` / `INDEXED` / `FAILED`), `content_hash`, `pipeline_version`, `indexed_at`, `updated_at`, `error_message`. Rows are written with an upsert (`INSERT ... ON CONFLICT DO UPDATE`). The table is created from [sql/catalog.sql](sql/catalog.sql) on the container's first start.

**Qdrant collection** `finsight_reports_minilm_v1`: one point per chunk, holding the vector and `page_content` plus `metadata.{company, year, source, chunk_id}`. The collection name includes the model, so changing the embedding model means using a new collection.

## Deployment

### Docker Compose ([compose.yaml](compose.yaml)), the main dev setup
- Services: `api`, `worker`, `redis`, `postgres`, `qdrant`, `frontend`.
- Named volumes: `uploads` and `model_cache` (shared by api and worker), plus `redis_data`, `postgres_data` and `qdrant_data`.
- Only the API (8000), Postgres (5432), Qdrant (6335→6333) and frontend (8501) are published, all on `127.0.0.1`.
- Secrets come from `.env` (`POSTGRES_PASSWORD` is passed to the app as `PGPASSWORD`).

### Kubernetes on kind ([k8s/](k8s/), [KUBERNETES_SETUP.md](KUBERNETES_SETUP.md)), single node, for learning
- `00-namespace`: the `finsight` namespace.
- `01-config`: ConfigMap with internal URLs and paths.
- `02-storage`: ReadWriteOnce PVCs for uploads, qdrant-data, redis-data, postgres-data and model-cache.
- `03-datastores`: Redis, Qdrant and Postgres Deployments (Postgres schema from the `postgres-init` ConfigMap) (`Recreate` strategy, probes) and their ClusterIP Services.
- `04-app`: api, worker and frontend Deployments. Images are loaded into kind (`imagePullPolicy: Never`). Env comes from the `finsight-env` Secret plus the ConfigMap; the frontend only gets `FINSIGHT_API_KEY`.
- No ingress or TLS. Reach the app with `kubectl port-forward`. The shared RWO PVCs tie the api and worker to one node.

## Security posture

- API key auth with constant-time comparison. Server-generated filenames, plus path-traversal checks on both upload and lookup.
- Upload size and type limits.
- Containers run as non-root users (uid 10001 backend, 10002 frontend).
- Internal stores are not published publicly.
- The LLM prompt treats retrieved text as untrusted to reduce prompt injection from filings.
- LangSmith traces contain questions and source excerpts. Treat them as sensitive.

## Known limitations and trade-offs

These come from the README, the k8s docs and the code itself:

- **No cross-system transaction:** the worker deletes vectors before writing new ones, and updates Postgres separately. A crash part way through can leave a source half-indexed until it is reprocessed.
- **Single worker by design:** there is no locking around collection creation or around two jobs on the same source.
- **No content deduplication:** re-uploading the same file produces a new `source_file` and duplicate search results.
- **Orphan uploads:** a file can be saved but never enqueued, and there is no reconciler or idempotency key.
- **Retrieval is global:** there is no company or year filter at query time, even though that metadata is stored.
- **No OCR:** scanned PDFs produce no text and the job fails.
- **RQ is basic:** no retry or dead-letter policy, and no worker metrics.
