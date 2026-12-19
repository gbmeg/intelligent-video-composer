# Intelligent Video Composer

Turn a green-background talking-head recording and its spoken script into a verified vertical (`1080×1920`, 30 fps) video on Google Cloud Run — with no timeline editing and no per-video code.

## What It Does
1. **Input:** Upright video (`9:16`, 30 fps, 5–180 seconds) of a presenter on a flat green background (a real green screen, or the green fill of a background-removal tool) (`recording.mp4`), together with the exact spoken script (`16–600` words).
2. **Multimodal Gemini 4 Planning:** Gemini (`gemini-4-carbon` default; `gemini-4-hydrogen` and `gemini-4-neon` also supported) watches a compressed preview of the recording alongside the script and design library, selects the right visual design for the audience (`Big Type` for student-facing exam tips; `Time Bank` for business/partner onboarding), and proposes verbatim script phrases for headlines, numbers, lists, cover, and topic tag.
3. **Deterministic Grounding & Word Timing:** Local speech-to-text (`faster-whisper small.en`) measures exact word timestamps. A deterministic checker (`check_plan`) drops any proposed headline, number, list item, cover, or tag that is not verbatim in the script or that is cut away from an earlier negation (`not`, `don't`, `never`, `without`) in the same sentence.
4. **Serverless Rendering & Read-Back Verification:** Headless Chromium + Node 22 + FFmpeg render the composited vertical video inside a scale-to-zero Cloud Run Job (`8 vCPU / 16 GiB`). Before a run can be marked `PASS`, the finished MP4 must pass **15 automated read-back checks** plus **27 negative and adversarial `selftest` checks** (including prompt-injection, schema/look hijack, headless-Chromium XSS escaping, and look-classification evals).

## Architecture
```mermaid
flowchart LR
    U["Browser (Owner / Guest)"] -->|HTTPS + HttpOnly Cookie| S["Cloud Run Service: composer-app (min-instances=0)"]
    SM["Secret Manager"] -->|Access codes & optional API key| S
    SM -->|Optional API key| J
    S -->|Read / Upload / Byte-Range Stream| GCS["Cloud Storage Bucket (UBLA + PAP)"]
    S -->|Run with per-job env overrides| J["Cloud Run Job: composer-engine (8 vCPU / 16 GiB)"]
    J -->|Read inputs & write verified runs| GCS
    J -->|Multimodal structured JSON planning| G["Gemini 4 API"]
    CB["Cloud Build (cloudbuild.yaml)"] -->|Push images| AR["Artifact Registry"]
    AR -.->|Container images| S
    AR -.->|Container images| J
    CM["Cloud Monitoring Alert Policy"] -.->|Alerts on result=failed| J
```

## Repository Layout
- `composer_app/` — Stateless Python standard-library web service (`server.py`, `page.html`, `template_config.json`, `static/`, `Dockerfile`). Scales to zero when idle.
- `composer_template/` — Standalone render engine (`compose.py`, `cloud_entry.py`, `capture.mjs`, `scene.html`, `template_config.json`, `fonts/`, `Dockerfile`).
- `infra/setup.sh` — Idempotent Google Cloud bootstrap script (APIs, least-privilege service accounts, GCS bucket, Artifact Registry, Secret Manager secrets, Cloud Run Job, Cloud Monitoring alert policy, and `$5` budget alert).
- `infra/alert_job_failed.json` — Cloud Monitoring alert policy definition for failed `composer-engine` executions (contains no email addresses).
- `infra/teardown.sh` — Idempotent cleanup script guarded by `CONFIRM_TEARDOWN=yes`.
- `cloudbuild.yaml` — Builds and pushes both `composer-app` and `composer-engine` images in parallel.
- `DECISIONS.md` — Architecture choices, security model, trade-offs, and cost breakdown.

## Deploy in Your Own Google Cloud Project

### Prerequisites
- A Google Cloud project with billing enabled and `gcloud` CLI installed.
- Two strong random access codes saved **outside** the repository (for example `/tmp/owner_code.txt` and `/tmp/guest_code.txt`).

### 1. Configure Environment & Bootstrap Infrastructure
If you use a separate `gcloud` named configuration (recommended so your default profile stays untouched), create it first or set `GCLOUD_CONFIG=default`:

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="asia-south1"
export GCLOUD_CONFIG="sprint"   # or "default" in your own workstation setup
export OWNER_CODE_FILE="/path/outside/repo/owner_code.txt"
export GUEST_CODE_FILE="/path/outside/repo/guest_code.txt"

bash ./infra/setup.sh
```

**Gemini authentication options:**
- **Recommended (keyless OAuth on Vertex AI / Gemini Enterprise Agent Platform):** `setup.sh` grants `roles/aiplatform.user` to `composer-job-sa@${PROJECT_ID}.iam.gserviceaccount.com`. No API key is needed; set `COMPOSER_GEMINI_PROJECT=${PROJECT_ID}` on the job.
- **Fallback (sandbox projects without project-level IAM admin):** Store a Gemini API key in Secret Manager (`composer-gemini-api-key`), grant `roles/secretmanager.secretAccessor` to `composer-job-sa` only, and pass `--set-secrets=COMPOSER_GEMINI_API_KEY=composer-gemini-api-key:latest` on `composer-engine`. The key is sent solely in the `x-goog-api-key` header.

### 2. Build Both Container Images
```bash
gcloud builds submit . \
  --config=cloudbuild.yaml \
  --substitutions="_REGION=${REGION},_REPO=composer-images,_TAG=v3" \
  --region="${REGION}" \
  --configuration="${GCLOUD_CONFIG}" \
  --project="${PROJECT_ID}" \
  --quiet
```

### 3. Configure the Render Job (`composer-engine`)
For keyless Vertex AI / Agent Platform auth:
```bash
gcloud run jobs update composer-engine \
  --image="${REGION}-docker.pkg.dev/${PROJECT_ID}/composer-images/composer-engine:v3" \
  --region="${REGION}" \
  --set-env-vars="COMPOSER_MODEL=gemini-4-carbon,COMPOSER_GEMINI_PROJECT=${PROJECT_ID}" \
  --configuration="${GCLOUD_CONFIG}" \
  --project="${PROJECT_ID}" \
  --quiet
```
*(If using the Secret Manager API key fallback instead, add `--set-secrets="COMPOSER_GEMINI_API_KEY=composer-gemini-api-key:latest"`.)*

### 4. Deploy the Web Service (`composer-app`)
```bash
gcloud run deploy composer-app \
  --image="${REGION}-docker.pkg.dev/${PROJECT_ID}/composer-images/composer-app:v3" \
  --region="${REGION}" \
  --service-account="composer-app-sa@${PROJECT_ID}.iam.gserviceaccount.com" \
  --min-instances=0 --max-instances=3 --cpu=1 --memory=512Mi --port=8080 \
  --no-invoker-iam-check \
  --set-env-vars="COMPOSER_PROJECT=${PROJECT_ID},COMPOSER_REGION=${REGION},COMPOSER_RUN_JOB=composer-engine,COMPOSER_BUCKET=${PROJECT_ID}-composer,COMPOSER_PREFIX=composer" \
  --set-secrets="COMPOSER_APP_CODE=composer-owner-code:latest,COMPOSER_APP_GUEST_CODE=composer-guest-code:latest" \
  --configuration="${GCLOUD_CONFIG}" \
  --project="${PROJECT_ID}" \
  --quiet
```

## Run the Web App Locally
```bash
cd composer_app
COMPOSER_APP_LOCAL=1 \
COMPOSER_GCLOUD_CONFIG="${GCLOUD_CONFIG}" \
COMPOSER_PROJECT="${PROJECT_ID}" \
COMPOSER_REGION="${REGION}" \
COMPOSER_BUCKET="${PROJECT_ID}-composer" \
COMPOSER_RUN_JOB="composer-engine" \
COMPOSER_APP_CODE="local-owner-test-code" \
COMPOSER_APP_GUEST_CODE="local-guest-test-code" \
python3 -B server.py
```
Then open `http://localhost:8080`.

## Access Control & Verification Guarantees
- **No code (`401`):** Every API route, static design preview, raw input, and rendered file is refused without a valid session cookie.
- **Guest code (read-only):** Shows only the design library and runs whose `result.json` status is `PASS`. Raw recordings, scripts, internal prompt/log files, failed runs, uploads, and render triggers are refused (`403`).
- **Owner code:** Full library view, MP4 + script upload (`POST /api/add`, up to `31 MB`, never overwrites), and live render launch (`POST /api/compose`). Even for the owner, MP4 downloads are blocked (`403`) on runs that did not pass verification.
- **15 Read-Back Checks (`verify`):** `1080×1920`, `30 fps`, exact planned frame count, audio stream present, loudness `-16 ± 1.5 LUFS`, true peak `≤ -1.0 dBTP`, first 4 and last 3 words matched by speech-to-text, `≥ 90%` of caption words matched by speech-to-text, quiet `60 ms` edges, `≤ 0.25 s` extra speech-level sound outside captions, frame-by-frame presenter face match `≥ 0.85`, zero frame offset, planned camera moves followed, zero caption opacity over the presenter's head, and captions visible in `≥ 85%` of frames.
- **27 Negative & Adversarial Checks (`selftest`):** Verifies deterministic rejection of invented words/numbers/lists/tags/covers, phrases cut away from negations (`not`/`don't`), mismatched scripts, missing/shifted presenter frames, truncated/appended audio, **plus 4 prompt-injection & eval suites** (script instruction hijack, JSON schema / look override, headless-Chromium `<script>`/`<img onerror>` XSS escaping across both designs, and a 4-case student-vs-B2B look-classification eval).

## Operations, Monitoring & Teardown
- **Logs:** Inspect service logs with `gcloud logging read "resource.labels.service_name=composer-app" --limit=20 --project="${PROJECT_ID}"` and render job logs with `gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=composer-engine" --limit=50 --project="${PROJECT_ID}"`.
- **Alerting & Cost Guardrails:** `setup.sh` provisions the `Composer Render Job Failed` Cloud Monitoring alert policy (`run.googleapis.com/job/completed_execution_count` with `result="failed"`) and a `$5 USD` monthly budget alert (`50%`, `90%`, `100%`), alongside application caps (`MAX_RUNNING=2`, `MAX_PER_DAY=40`).
- **Teardown (destructive — deletes all cloud resources and bucket contents):**
  ```bash
  CONFIRM_TEARDOWN=yes PROJECT_ID="${PROJECT_ID}" GCLOUD_CONFIG="${GCLOUD_CONFIG}" bash ./infra/teardown.sh
  ```
