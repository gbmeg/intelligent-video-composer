#!/usr/bin/env bash
# Destructive teardown script for Intelligent Video Composer on Google Cloud.
# Uses the named gcloud configuration (--configuration=sprint) without activating it.
# WARNING: Deletes the service, job, alert policy, secrets, images, bucket, budget, and service accounts.
set -euo pipefail

if [[ "${CONFIRM_TEARDOWN:-}" != "yes" ]]; then
  echo "Refusing to run destructive teardown without CONFIRM_TEARDOWN=yes." >&2
  exit 1
fi

CONFIG_NAME="${GCLOUD_CONFIG:-sprint}"
PROJECT_ID="${PROJECT_ID:-geminisprint26del-4667}"
REGION="${REGION:-asia-south1}"
BUCKET_NAME="${BUCKET_NAME:-${PROJECT_ID}-composer}"
REPO_NAME="${REPO_NAME:-composer-images}"
SERVICE_NAME="${SERVICE_NAME:-composer-app}"
JOB_NAME="${JOB_NAME:-composer-engine}"
APP_SA="composer-app-sa@${PROJECT_ID}.iam.gserviceaccount.com"
JOB_SA="composer-job-sa@${PROJECT_ID}.iam.gserviceaccount.com"

# Delete any Cloud Monitoring alert policies matching "Composer Render Job Failed".
for POLICY_NAME in $(gcloud monitoring policies list \
  --filter='displayName="Composer Render Job Failed"' \
  --limit=10 \
  --format="value(name)" \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet); do
  gcloud monitoring policies delete "${POLICY_NAME}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
done

# Delete the Cloud Run web service if it exists.
if gcloud run services describe "${SERVICE_NAME}" --region="${REGION}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud run services delete "${SERVICE_NAME}" \
    --region="${REGION}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Delete the Cloud Run render job if it exists.
if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud run jobs delete "${JOB_NAME}" \
    --region="${REGION}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Delete the owner access code secret (no-op if already absent).
gcloud secrets delete composer-owner-code \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Delete the guest access code secret (no-op if already absent).
gcloud secrets delete composer-guest-code \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Delete the optional Gemini API key secret if present (no-op if already absent).
gcloud secrets delete composer-gemini-api-key \
  --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet

# Delete the Artifact Registry Docker repository and its images if it exists.
if gcloud artifacts repositories describe "${REPO_NAME}" --location="${REGION}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud artifacts repositories delete "${REPO_NAME}" \
    --location="${REGION}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Recursively delete all objects and remove the Cloud Storage bucket if it exists.
if gcloud storage buckets describe "gs://${BUCKET_NAME}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud storage rm --recursive "gs://${BUCKET_NAME}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Look up the linked billing account so the $5 budget alert can be removed if permitted.
BILLING_ACCOUNT="$(gcloud billing projects describe "${PROJECT_ID}" \
  --configuration="${CONFIG_NAME}" \
  --format="value(billingAccountName.basename())" --quiet || true)"
if [[ -n "${BILLING_ACCOUNT}" ]]; then
  for BUDGET_NAME in $(gcloud billing budgets list \
    --billing-account="${BILLING_ACCOUNT}" \
    --filter="displayName:composer-5usd-cap" \
    --limit=10 \
    --format="value(name)" \
    --configuration="${CONFIG_NAME}" --quiet || true); do
    # Delete the monthly $5 USD budget alert.
    gcloud billing budgets delete "${BUDGET_NAME}" \
      --configuration="${CONFIG_NAME}" --quiet || true
  done
fi

# Delete the dedicated web service account if it exists.
if gcloud iam service-accounts describe "${APP_SA}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud iam service-accounts delete "${APP_SA}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

# Delete the dedicated render job service account if it exists.
if gcloud iam service-accounts describe "${JOB_SA}" --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet >/dev/null 2>&1; then
  gcloud iam service-accounts delete "${JOB_SA}" \
    --configuration="${CONFIG_NAME}" --project="${PROJECT_ID}" --quiet
fi

echo "Teardown complete for project ${PROJECT_ID}."
