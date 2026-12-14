# FinSight RAG on local Kubernetes (kind)

This is the existing Docker Compose application, with additional Kubernetes manifests. Docker Compose remains available as the fallback. Local-only teaching deployment: 1 node, 1 API, 1 worker, 1 Qdrant, 1 Redis, 1 Postgres, 1 Streamlit; no ingress/TLS.

## 0. Requirements

- Docker Desktop running with enough resources (consider 6–8 GB memory for the cluster plus Docker overhead)
- `kubectl` and `kind` installed and on PATH
- Working `.env` from Compose (copy `.env.example` and fill it in if starting fresh)
- `POSTGRES_PASSWORD` set in `.env`
- Existing Qdrant collection snapshot from Compose, if you want to retain the indexed reports

## 1. Create a single-node cluster and build images

From PowerShell at the project root:

```powershell
kind create cluster --name finsight
kubectl config use-context kind-finsight
kubectl get nodes

docker build -t finsight-backend:k8s .
docker build -t finsight-frontend:k8s -f frontend/Dockerfile .
kind load docker-image finsight-backend:k8s finsight-frontend:k8s --name finsight
```

The image tags in `k8s/04-app.yaml` must match these tags. The `Never` pull policy means the pod must find the image inside the kind node. When rebuilding, `kind load docker-image` again and `kubectl rollout restart deployment/api deployment/worker deployment/frontend -n finsight`.

## 2. Create namespace and secrets

**Never commit `.env`.** The following commands create a Kubernetes Secret with its local values:

```powershell
kubectl apply -f k8s/00-namespace.yaml
kubectl create secret generic finsight-env --from-env-file=.env -n finsight
```

`POSTGRES_PASSWORD` from that Secret is given to the `postgres` pod and, as `PGPASSWORD`, to the API and worker. The ConfigMap sets `PGHOST`, `PGUSER` and `PGDATABASE`. Streamlit receives only the `FINSIGHT_API_KEY` value. ConfigMap `REDIS_URL`, `QDRANT_URL`, and `UPLOAD_DIR` override any leftover Docker Compose values in the env Secret.

Secrets in a local kind cluster are for development, not a complete production secret-management solution. Kubernetes Secrets are not automatically encrypted at rest on all clusters.

## 3. Deploy the services

```powershell
kubectl apply -f k8s/01-config.yaml
kubectl apply -f k8s/02-storage.yaml
kubectl apply -f k8s/03-datastores.yaml
kubectl apply -f k8s/04-app.yaml

kubectl get pods,pvc,svc -n finsight
kubectl rollout status deployment/qdrant -n finsight --timeout=180s
kubectl rollout status deployment/redis -n finsight --timeout=180s
kubectl rollout status deployment/postgres -n finsight --timeout=180s
kubectl rollout status deployment/api -n finsight --timeout=180s
kubectl rollout status deployment/worker -n finsight --timeout=180s
kubectl rollout status deployment/frontend -n finsight --timeout=180s
```

**Important storage limitation:** both API and worker mount the same `uploads` PVC and `model-cache` PVC with `ReadWriteOnce`. Kubernetes permits this when all pods run on the same node. Do **not** scale them across multiple nodes with this setup. For production, use S3 for uploads and a downloaded model baked into the image or separate per-pod model cache. Qdrant, Redis and Postgres have dedicated PVCs and `Recreate` deployment strategies to avoid simultaneous writers.

## 4. Bring existing Qdrant vectors into the Kubernetes database

Your Compose instance and Kubernetes instance have **separate** data volumes. Snapshot migration is required again. Keep the Compose Qdrant snapshot safe.

Start a dedicated PowerShell terminal (keep it running):

```powershell
kubectl port-forward -n finsight service/qdrant 6335:6333
```

From a second terminal in your project root:

```powershell
$collection = "finsight_reports_minilm_v1"  # must match your .env
curl.exe -X POST "http://localhost:6335/collections/$collection/snapshots/upload?priority=snapshot&wait=true" -F "snapshot=@finsight-backup.snapshot"
Invoke-RestMethod "http://localhost:6335/collections/$collection"
```

Do not upload into an existing nonempty collection unless you intend to overwrite it. Use Qdrant v1.15.5 in both deployments for this example and check snapshot version compatibility. Stop the Compose worker before making a new snapshot if documents are still being indexed. The Postgres catalog is not copied either: the cluster starts with an empty `document_catalog` (created from the `postgres-init` ConfigMap). To carry it over, `pg_dump` the Compose database and restore it into the `postgres` pod.

## 5. Port-forward Streamlit and API

Separate terminals:

```powershell
kubectl port-forward -n finsight service/frontend 8501:8501
kubectl port-forward -n finsight service/api 8000:8000
```

Open http://localhost:8501 and http://localhost:8000/docs.

If Compose is still running, stop its app services or use alternate local ports such as `18501:8501` and `18000:8000` to avoid collisions.

## 6. Test the full flow

```powershell
Invoke-RestMethod http://localhost:8000/health
$headers = @{ "X-API-Key" = "YOUR_FINSIGHT_API_KEY" }
$body = @{ question = "What were Apple's principal risks in 2024?" } | ConvertTo-Json
Invoke-RestMethod -Uri http://localhost:8000/ask -Method Post -Headers $headers -ContentType 'application/json' -Body $body
Invoke-RestMethod -Uri http://localhost:8000/companies -Headers $headers
```

To test uploads, use the FastAPI docs or:

```powershell
curl.exe -X POST "http://localhost:8000/documents" -H "X-API-Key: YOUR_FINSIGHT_API_KEY" -F "company=TEST" -F "year=2024" -F "file=@test.txt"
```

Save the returned job ID and query `GET /jobs/{job_id}` with the same header. Verify the new filing with `kubectl exec -n finsight deploy/postgres -- psql -U finsight -c "SELECT * FROM document_catalog"` and that `/ask` can retrieve its content.

## 7. Troubleshooting

```powershell
kubectl get pods -n finsight -o wide
kubectl describe pod -n finsight <pod-name>
kubectl logs -n finsight deployment/api --tail=100
kubectl logs -n finsight deployment/worker --tail=100
kubectl logs -n finsight deployment/qdrant --tail=100
kubectl get pvc -n finsight
```

- `ImagePullBackOff` / `ErrImageNeverPull`: load locally built images into the `kind` node again.
- `Pending` pod: check available memory and PVC provisioning; verify all pods use the one node.
- `/ask` returns 503: verify Qdrant collection restored and collection name is identical.
- `/companies` fails: check the `postgres` pod is ready, and that `POSTGRES_PASSWORD` in the `finsight-env` Secret matches the one the database was first initialised with (changing it later does not change the stored password).
- Frontend shows error: verify `service/api` is available and API key matches.
- Upload job stuck: inspect Redis and worker logs and shared upload PVC.

## 8. Cleanup

```powershell
kind delete cluster --name finsight
```

**Caution:** deleting this ephemeral kind cluster can destroy its local persistent data. Preserve snapshots first.

## Production improvements

Use managed Redis, managed Postgres and managed Qdrant (or carefully operated StatefulSets with appropriate storage), S3/object storage instead of shared PVCs, production identity/secrets, ingress with TLS, resource tuning, telemetry, and per-document indexing locks. The manifest uses one worker only to avoid collisions in the current ingestion logic.
