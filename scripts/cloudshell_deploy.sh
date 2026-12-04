#!/usr/bin/env bash
# One-shot deploy from AWS CloudShell (or any Linux shell with aws + sam + node).
# Does not need Python 3.12 or Docker: Lambda dependencies are fetched as
# prebuilt arm64 wheels for Python 3.12.
# Usage: bash scripts/cloudshell_deploy.sh [stack] [region] [alert-email]
set -euo pipefail
STACK=${1:-cloudnex-baggage}; REGION=${2:-ap-south-1}; EMAIL=${3:-}
cd "$(dirname "$0")/.."
ROOT=$(pwd)

echo "== 1/5 Packaging Lambda code (arm64, Python 3.12 wheels)"
rm -rf .build && mkdir -p .build/lambda
python3 -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
python3 -m pip install --quiet -r backend/requirements.txt --target .build/lambda \
  --platform manylinux2014_aarch64 --implementation cp --python-version 3.12 --only-binary=:all:
cp -r backend/app .build/lambda/
sed 's#CodeUri: backend/#CodeUri: lambda/#' template.yaml > .build/template.yaml

echo "== 2/5 Deploying stack $STACK to $REGION (takes ~3-5 min)"
sam deploy --template-file .build/template.yaml --stack-name "$STACK" --region "$REGION" \
  --resolve-s3 --capabilities CAPABILITY_IAM --no-confirm-changeset --no-fail-on-empty-changeset \
  --parameter-overrides "AlertEmail=$EMAIL"

out() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(out ApiUrl); BUCKET=$(out DashboardBucketName); DIST=$(out DistributionId); URL=$(out DashboardUrl)

echo "== 3/5 Smoke test API"
curl -sf "$API/api/health" && echo

echo "== 4/5 Building dashboard"
cd "$ROOT/frontend"
npm ci --no-audit --no-fund --loglevel=error
VITE_API_URL="$API" npm run build --silent

echo "== 5/5 Uploading dashboard"
aws s3 sync dist "s3://$BUCKET" --delete --region "$REGION" --only-show-errors
aws cloudfront create-invalidation --distribution-id "$DIST" --paths "/*" >/dev/null
curl -sf -X POST "$API/api/sim/reset" >/dev/null || true

echo
echo "=============================================="
echo " API:       $API"
echo " Dashboard: $URL"
echo " (CloudFront may need ~5 minutes the first time)"
echo "=============================================="
