#!/usr/bin/env bash
# Idempotent infrastructure bootstrap for Intelligent Video Composer on Google Cloud.
# Uses a dedicated named gcloud configuration (--configuration=sprint) without activating it.
set -euo pipefail

CONFIG_NAME="${GCLOUD_CONFIG:-sprint}"
PROJECT_ID="${PROJECT_ID:-geminisprint26del-4667}"
REGION="${REGION:-asia-south1}"
BUCKET_NAME="${BUCKET_NAME:-${PROJECT_ID}-composer}"
REPO_NAME="${REPO_NAME:-composer-images}"
JOB_NAME="${JOB_NAME:-composer-engine}"
APP_SA_NAME="composer-app-sa"
JOB_SA_NAME="composer-job-sa"
APP_SA="${APP_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
JOB_SA="${JOB_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
OWNER_CODE_FILE="${OWNER_CODE_FILE:-./owner_code.txt}"
GUEST_CODE_FILE="${GUEST_CODE_FILE:-./guest_code.txt}"

# Set the project property on the sprint configuration without activating it.
gcloud config set project "${PROJECT_ID}" --configuration="${CONFIG_NAME}" --quiet

# Set the default Cloud Run region on the sprint configuration.
gcloud config set run/region "${REGION}" --configuration="${CONFIG_NAME}" --quiet

# Verify that an active billing account is linked to the project.
BILLING_ACCOUNT="$(gcloud billing projects describe "${PROJECT_ID}" \
  --configuration="${CONFIG_NAME}" \
  --format="value(billingAccountName.basename())" --quiet)"
if [[ -z "${BILLING_ACCOUNT}" ]]; then
  echo "ERROR: No billing account is linked to ${PROJECT_ID}." >&2
  exit 1
fi

# Enable all required Google Cloud APIs for Cloud Run, Storage, Artifact Registry, Secret Manager, Cloud Build, Gemini, and Budgets.
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  iam.googleapis.com \
  cloudbuild.googleapis.com \
  billingbudgets.googleapis.com \
  aiplatform.googleapis.com \
  storage.googleapis.com \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Create the dedicated least-privilege service account for the web service if it does not exist.
if ! gcloud iam service-accounts describe "${APP_SA}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud iam service-accounts create "${APP_SA_NAME}" \
    --display-name="Composer Web App SA" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Create the dedicated least-privilege service account for the render job if it does not exist.
if ! gcloud iam service-accounts describe "${JOB_SA}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud iam service-accounts create "${JOB_SA_NAME}" \
    --display-name="Composer Render Job SA" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Create the regional Cloud Storage bucket with Uniform Bucket-Level Access and Public Access Prevention.
if ! gcloud storage buckets describe "gs://${BUCKET_NAME}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${BUCKET_NAME}" \
    --location="${REGION}" \
    --uniform-bucket-level-access \
    --public-access-prevention \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Grant the web service SA object read/write access on the composer bucket only.
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" \
  --member="serviceAccount:${APP_SA}" \
  --role="roles/storage.objectUser" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Grant the render job SA object read/write access on the composer bucket only.
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" \
  --member="serviceAccount:${JOB_SA}" \
  --role="roles/storage.objectUser" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Create the regional Artifact Registry Docker repository if it does not exist.
if ! gcloud artifacts repositories describe "${REPO_NAME}" --location="${REGION}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud artifacts repositories create "${REPO_NAME}" \
    --location="${REGION}" \
    --repository-format=docker \
    --description="Composer container images" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Create the owner access code secret from local file if it does not exist (never prints secret).
if ! gcloud secrets describe composer-owner-code --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud secrets create composer-owner-code \
    --replication-policy=automatic \
    --data-file="${OWNER_CODE_FILE}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Create the guest access code secret from local file if it does not exist (never prints secret).
if ! gcloud secrets describe composer-guest-code --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud secrets create composer-guest-code \
    --replication-policy=automatic \
    --data-file="${GUEST_CODE_FILE}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Grant the web service SA read access to the owner code secret only.
gcloud secrets add-iam-policy-binding composer-owner-code \
  --member="serviceAccount:${APP_SA}" \
  --role="roles/secretmanager.secretAccessor" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Grant the web service SA read access to the guest code secret only.
gcloud secrets add-iam-policy-binding composer-guest-code \
  --member="serviceAccount:${APP_SA}" \
  --role="roles/secretmanager.secretAccessor" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Attempt to grant Vertex AI User to the render job SA (may require projectIamAdmin in sandbox projects).
if ! gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${JOB_SA}" \
  --role="roles/aiplatform.user" \
  --condition=None \
  --configuration="${CONFIG_NAME}" --quiet; then
  echo "WARNING: Project-level IAM update refused; grant roles/aiplatform.user via project admin or use a Secret Manager Gemini API key." >&2
fi

# Create the Cloud Run Job definition (8 vCPU / 16 GiB, no retries, 60m timeout) with placeholder image until Phase 3/4 build.
if ! gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud run jobs create "${JOB_NAME}" \
    --image="us-docker.pkg.dev/cloudrun/container/hello:latest" \
    --region="${REGION}" \
    --cpu=8 \
    --memory=16Gi \
    --max-retries=0 \
    --task-timeout=60m \
    --service-account="${JOB_SA}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Grant the web service SA permission to start the render job with per-run env overrides (scoped to this job only).
gcloud run jobs add-iam-policy-binding "${JOB_NAME}" \
  --region="${REGION}" \
  --member="serviceAccount:${APP_SA}" \
  --role="roles/run.jobsExecutorWithOverrides" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Create a $5 USD monthly budget alert at 50%, 90%, and 100% spend if not already present.
if ! gcloud billing budgets list --billing-account="${BILLING_ACCOUNT}" --filter="displayName:composer-5usd-cap" --limit=1 --format="value(name)" --configuration="${CONFIG_NAME}" --quiet | grep -q .; then
  gcloud billing budgets create \
    --billing-account="${BILLING_ACCOUNT}" \
    --display-name="composer-5usd-cap" \
    --budget-amount=5USD \
    --filter-projects="projects/${PROJECT_ID}" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --threshold-rule=percent=1.0 \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet || \
    echo "WARNING: Budget creation refused by account permissions; continuing." >&2
fi

# Create a Cloud Monitoring alert policy for failed composer-engine job executions if not already present (no email address embedded).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! gcloud monitoring policies list --filter='displayName="Composer Render Job Failed"' --limit=1 --format="value(name)" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet | grep -q .; then
  gcloud monitoring policies create \
    --policy-from-file="${SCRIPT_DIR}/alert_job_failed.json" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

echo "Bootstrap complete for project ${PROJECT_ID} in ${REGION}."
