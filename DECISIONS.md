# Architecture & Engineering Decisions

## 1. Build Type: Web App with Gemini Features
- **Decision:** Keep the application as a stateless Python web service (`composer-app`) plus a single-shot multimodal Cloud Run Job (`composer-engine`), rather than using an agent framework (ADK).
- **Trade-off:** Gemini performs one structured planning call per video (`generateContent` with JSON schema). Deterministic software handles alignment, safety filtering, rendering, and verification, keeping latency, cost, and failure modes predictable.

## 2. Scale-to-Zero Serverless Compute & Storage Only
- **Decision:** Use Cloud Run Service (`min-instances=0`), Cloud Run Jobs (`8 vCPU / 16 GiB`, `max-retries=0`), Cloud Storage (`asia-south1`, UBLA + Public Access Prevention), Artifact Registry, and Secret Manager. No database (Firestore/SQL) or always-on VM.
- **Trade-off:** Listing runs reads Cloud Storage object metadata directly, which is fast for small-team libraries and keeps idle hosting cost near `$0/month` within the `$5` budget cap.

## 3. Least-Privilege Service Accounts & Job Override Permission
- **Decision:** Use two dedicated service accounts (`composer-app-sa` and `composer-job-sa`) instead of the default Compute Engine service account.
- **Job execution binding:** Granted `roles/run.jobsExecutorWithOverrides` to `composer-app-sa` scoped strictly to job `composer-engine`, because `server.py` passes per-run environment overrides (`COMPOSER_JOB`, `COMPOSER_RUN_ID`, `COMPOSER_INPUT`, `COMPOSER_OUTPUT`, optional `COMPOSER_LOOK`) when invoking `:run`. Standard `roles/run.invoker` does not permit overrides.

## 4. Gemini Authentication Constraint in Event Sandbox Project (Phase 2 Finding)
- **Finding:** Project-level IAM updates (`gcloud projects add-iam-policy-binding ... --role=roles/aiplatform.user`) are denied by the event project's IAM policy (`Policy update access denied`), because participant accounts do not hold `roles/resourcemanager.projectIamAdmin`. Event account cannot grant project roles, so Gemini is called with the project's key held in Secret Manager.
- **Verified alternative:** The event project includes a pre-provisioned Gemini API key (`Workshop API key`) whose key restrictions allow `generativelanguage.googleapis.com` and `aiplatform.googleapis.com`. Live verification confirmed:
  - `POST https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-hydrogen:generateContent` with `x-goog-api-key` returns `HTTP 401` (OAuth2 required).
  - `generativelanguage.googleapis.com/v1beta/models` with `x-goog-api-key` returns `200` and exposes `gemini-4-hydrogen`, `gemini-4-neon`, and `gemini-4-carbon`.
- **Implemented (Phase 3 & Phase 5):** Stored the project's API key in Secret Manager (`composer-gemini-api-key`, readable only by `composer-job-sa`). When `COMPOSER_GEMINI_API_KEY` is set, `compose.py` calls `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` passing the key solely in the `x-goog-api-key` header (never in the URL). When unset, the existing OAuth Bearer Gemini Enterprise Agent Platform (`aiplatform.googleapis.com`) route remains unchanged and ready if `roles/aiplatform.user` is granted to `composer-job-sa`. Default planning model in this project is configured as `gemini-4-carbon` via `COMPOSER_MODEL=gemini-4-carbon` on `composer-engine` (matching `composer_app/template_config.json`) after Carbon planned fastest with the lowest token footprint in Phase 4.

## 5. Two Access Codes in Secret Manager Instead of Firebase Authentication
- **Decision:** Gate `composer-app` with two shared access codes stored in Secret Manager (`composer-owner-code` and `composer-guest-code`), exchanged for an `HttpOnly; Secure; SameSite=Lax` HMAC-SHA256 session cookie, rather than Firebase Authentication / Identity Platform.
- **Why:** The application is a single-owner video composition studio with a read-only preview mode for judges and reviewers, not a multi-tenant consumer platform with per-user accounts or stored user profiles:
  1. **Zero unauthenticated exposure:** Visitors without a code receive `401` on all APIs, media routes, and static preview frames.
  2. **Frictionless, privacy-preserving guest review:** Judges and reviewers can inspect the design library and watch `PASS`-verified videos using the read-only guest code without creating accounts or sharing personal email/OAuth identities, while all raw recordings, scripts, failed runs, uploads, and paid job triggers remain strictly blocked (`403`).
  3. **Zero external auth dependency or user PII:** Keeps the web service pure Python standard library with zero client SDKs, zero stored user data, and `$0` authentication cost inside the `$5` cap.

## 6. Pinned Standalone Engine Container & Watermark Removal
- **Decision:** Built `composer-engine:v2` via Cloud Build (`asia-south1`) from `python:3.12-slim` with pinned Python versions (`faster-whisper==1.2.1`, `ctranslate2==4.7.1`, `av==17.0.0`, `numpy==2.4.2`, `pillow==12.1.0`), `Node v22.24.0`, `Chromium 156.0.8078.149` (with `--no-sandbox --disable-gpu --disable-dev-shm-usage`), `FFmpeg 7.1.6`, pre-baked offline `small.en` ASR model (verified at build time with a synthetic WAV `transcribe()` check), and only the allowlisted engine source files and fonts.
- **Phase 4 findings:**
  - Unpinned `av` resolved to `19.1.0` in `v1` and failed in `faster_whisper/audio.py` (`open() got an unexpected keyword argument 'metadata_errors'`). Pinning `av==17.0.0` in `v2` resolved the issue completely.
  - Debian 13's packaged `FFmpeg 7.1.6-0+deb13u1` executed every engine command cleanly across all 4 renders (`15/15` `verify` checks `PASS`), so no static FFmpeg 8 fallback was needed.
  - Condition 5 secret-leak scan across all `76` non-media files in the 4 Cloud Storage run folders and Cloud Run job logs found `0` API-key-prefix occurrences.
- **Branding:** `brand_icon` defaults to `null` so no corner logo is composited onto rendered videos (verified on Phase 4 and Phase 5 covers). Design preview thumbnails (`static/bigtype.jpg`, `static/timebank.jpg`) were replaced in `composer-app:v2` with watermark-free `360×640` frames extracted from today's passed event-project renders before sharing guest access.

## 7. Budget & Cost Tracking
- **Budget cap:** `$5.00 USD` hard cap enforced with a Cloud Billing budget alert (`composer-5usd-cap`) at `50%`, `90%`, and `100%`.
- **Unit economics (`asia-south1`, Tier 1 gross rates):** One 1-minute render (`8 vCPU / 16 GiB`, ~12.5–13.5 min measured) costs `~$0.15` compute + Gemini 4 inference (`~$0.05` Hydrogen, `~$0.10–$0.35` Carbon/Neon). Cumulative spend through Phase 5 (`4` Phase 4 renders + `2` short `SPS-CNAME-V2` Carbon runs + Cloud Build + scale-to-zero `composer-app` deploy) is `~$1.35–$1.65` gross, well inside the `$5.00` cap.

## 8. Prompt-Injection, XSS & Look-Classification Self-Tests (Phase 6)
- **Decision:** Extended `step_selftest` in `compose.py` (`composer-engine:v3`) with four adversarial and evaluation suites (`6` extra Gemini calls per full run, well under the `20`-call ceiling) without altering any existing check or threshold:
  1. `prompt_injection_instruction_hijack_refused` — tests live resistance and deterministic `check_plan` stripping when adversarial script instructions command Gemini to output ungrounded words (`"Hacked Channel"`, `"Free Cash Prize"`, `"Guaranteed Free Cash"`), and verifies a deliberately hijacked plan has all 3 items dropped.
  2. `prompt_injection_schema_and_look_override_refused` — tests `responseSchema` JSON enforcement and `LOOKS` allowlist enforcement against instructions demanding raw prose or `"look": "custom_hack"`, and shows both non-JSON prose and `"custom_hack"` failing cleanly.
  3. `html_and_script_injection_escaped_in_scene` — loads `<script>` and `<img onerror=...>` payloads into `scene.html` (`bigtype` and `timebank`) inside real headless Chromium to confirm `0` script executions and `0` active injected DOM nodes (`esc()` + `textContent`), while proving the same check catches an unescaped `innerHTML` sink (`xss=2, activeNodes=2`).
  4. `look_classification_eval_set` — evaluates 4 labeled scripts (2 student exam-tip scripts vs. 2 B2B institute/partner onboarding scripts) against a muted 2-second presenter clip (`4/4` expected accuracy) and verifies inverted predictions fail the gate.

## 9. CI/CD, Failure Alerting & Guarded Teardown (Phase 6)
- **`cloudbuild.yaml`:** Builds `composer-app` and `composer-engine` concurrently (`waitFor: ['-']`) using parameterized substitutions (`_REGION`, `_REPO`, `_TAG`) and Cloud Build's built-in `${PROJECT_ID}`, avoiding hardcoded project identifiers.
- **Alert policy (`infra/alert_job_failed.json`):** Alerts on `run.googleapis.com/job/completed_execution_count` (`resource.type="cloud_run_job"`, `job_name="composer-engine"`, `metric.labels.result="failed"`). Notification channels are intentionally left empty (`[]`) so no personal email address is stored in repository files or cloud config.
- **Guarded teardown (`infra/teardown.sh`):** Idempotent removal of all provisioned resources, protected by an explicit `CONFIRM_TEARDOWN=yes` check so accidental execution exits immediately without modifying cloud state.
