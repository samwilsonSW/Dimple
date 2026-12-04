#!/usr/bin/env bash
# Archive the Swift app and upload it to TestFlight, headless.
#
# Signing and upload both authenticate with an App Store Connect API key, so no
# Apple ID has to be signed into Xcode. Expects, outside the repo:
#   ~/.appstoreconnect/dimple.env      ASC_KEY_ID=... and ASC_ISSUER_ID=...
#   ~/.appstoreconnect/private_keys/AuthKey_<ASC_KEY_ID>.p8   (chmod 600)
#   frontend/Secrets.xcconfig          copied from Secrets.xcconfig.example
#
# Usage: scripts/testflight.sh [build-number]   (default: UTC timestamp)
set -euo pipefail

# Use full Xcode even if xcode-select still points at the Command Line Tools.
export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FRONTEND="$ROOT/frontend"
ENV_FILE="$HOME/.appstoreconnect/dimple.env"

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE" >&2; exit 1; }
# shellcheck source=/dev/null
source "$ENV_FILE"
: "${ASC_KEY_ID:?set in $ENV_FILE}" "${ASC_ISSUER_ID:?set in $ENV_FILE}"

KEY_PATH="$HOME/.appstoreconnect/private_keys/AuthKey_${ASC_KEY_ID}.p8"
[[ -f "$KEY_PATH" ]] || { echo "missing $KEY_PATH" >&2; exit 1; }
[[ -f "$FRONTEND/Secrets.xcconfig" ]] || { echo "missing frontend/Secrets.xcconfig" >&2; exit 1; }

# Build numbers only have to increase per marketing version; a timestamp always does.
BUILD_NUMBER="${1:-$(date -u +%Y%m%d%H%M)}"
OUT="$FRONTEND/build"
ARCHIVE="$OUT/dimple-frontend.xcarchive"
AUTH=(-allowProvisioningUpdates
      -authenticationKeyPath "$KEY_PATH"
      -authenticationKeyID "$ASC_KEY_ID"
      -authenticationKeyIssuerID "$ASC_ISSUER_ID")

rm -rf "$OUT"
echo "==> archiving build $BUILD_NUMBER"
xcodebuild archive \
  -project "$FRONTEND/dimple-frontend.xcodeproj" \
  -scheme dimple-frontend \
  -configuration Release \
  -destination "generic/platform=iOS" \
  -archivePath "$ARCHIVE" \
  CURRENT_PROJECT_VERSION="$BUILD_NUMBER" \
  "${AUTH[@]}"

echo "==> exporting + uploading to App Store Connect"
xcodebuild -exportArchive \
  -archivePath "$ARCHIVE" \
  -exportOptionsPlist "$FRONTEND/ExportOptions.plist" \
  -exportPath "$OUT/export" \
  "${AUTH[@]}"

echo "==> uploaded build $BUILD_NUMBER; TestFlight shows it after Apple finishes processing"
