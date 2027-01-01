#!/usr/bin/env bash
# Provision a non-US Google Compute Engine VM (Tokyo asia-northeast1-b) for QuantX Module 3.
# Usage:
#   PROJECT_ID="your-billed-gcp-project" ./deploy/gcp/provision_gce.sh
#
# Notes:
# - Binance blocks US IPs (HTTP 451); asia-northeast1-b (Tokyo) provides low latency & unrestricted access.
# - No public HTTP/8080/8000 firewall ports are opened; access FreqUI & QuantX strictly via IAP SSH tunnel.
# - Requires a standard billed GCP project with compute.googleapis.com enabled.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID to your standard billed Google Cloud project ID}"
ZONE="${ZONE:-asia-northeast1-b}"
INSTANCE_NAME="${INSTANCE_NAME:-quantx-freqtrade-vm}"
MACHINE_TYPE="${MACHINE_TYPE:-e2-standard-2}"
BOOT_DISK_SIZE="${BOOT_DISK_SIZE:-50GB}"
BOOT_DISK_TYPE="${BOOT_DISK_TYPE:-pd-balanced}"

export CLOUDSDK_CORE_INTERACTIVE_UX_STYLE=OFF

echo "==> Checking billing status on project: ${PROJECT_ID}"
BILLING_ENABLED=$(gcloud billing projects describe "${PROJECT_ID}" \
  --format="value(billingEnabled)" --quiet)
if [[ "${BILLING_ENABLED}" != "True" ]]; then
  echo "ERROR: Project ${PROJECT_ID} does not have an active billing account linked." >&2
  exit 1
fi

echo "==> Creating GCE VM ${INSTANCE_NAME} in ${ZONE} (${MACHINE_TYPE}, ${BOOT_DISK_SIZE} ${BOOT_DISK_TYPE})"
gcloud compute instances create "${INSTANCE_NAME}" \
  --project="${PROJECT_ID}" \
  --zone="${ZONE}" \
  --machine-type="${MACHINE_TYPE}" \
  --image-family="ubuntu-2404-lts-amd64" \
  --image-project="ubuntu-os-cloud" \
  --boot-disk-size="${BOOT_DISK_SIZE}" \
  --boot-disk-type="${BOOT_DISK_TYPE}" \
  --shielded-secure-boot \
  --shielded-vtpm \
  --shielded-integrity-monitoring \
  --labels="app=quantx,module=quant,mode=dryrun" \
  --metadata="enable-oslogin=TRUE" \
  --quiet

echo ""
echo "==> VM created successfully!"
echo "Next steps:"
echo "  1. SSH into the VM and run bootstrap:"
echo "     gcloud compute ssh ${INSTANCE_NAME} --project=${PROJECT_ID} --zone=${ZONE} --tunnel-through-iap"
echo "  2. On the VM, clone QuantX and run:"
echo "     bash deploy/gcp/bootstrap_vm.sh"
echo "  3. Forward FreqUI (8080) & QuantX Terminal (8000) securely to your local machine:"
echo "     gcloud compute ssh ${INSTANCE_NAME} --project=${PROJECT_ID} --zone=${ZONE} --tunnel-through-iap -- -L 8080:127.0.0.1:8080 -L 8000:127.0.0.1:8000"
