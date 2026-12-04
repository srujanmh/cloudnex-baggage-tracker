#!/usr/bin/env bash
# Deploy backend (SAM) + dashboard (S3/CloudFront). Usage: ./scripts/deploy.sh [stack] [region] [alert-email]
set -euo pipefail
STACK=${1:-cloudnex-baggage}; REGION=${2:-ap-south-1}; EMAIL=${3:-}
cd "$(dirname "$0")/.."

sam build
sam deploy --stack-name "$STACK" --region "$REGION" --resolve-s3 --capabilities CAPABILITY_IAM \
  --no-confirm-changeset --no-fail-on-empty-changeset --parameter-overrides "AlertEmail=$EMAIL"

out() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(out ApiUrl); BUCKET=$(out DashboardBucketName); DIST=$(out DistributionId); URL=$(out DashboardUrl)

(cd frontend && npm ci && VITE_API_URL="$API" npm run build)
aws s3 sync frontend/dist "s3://$BUCKET" --delete --region "$REGION"
aws cloudfront create-invalidation --distribution-id "$DIST" --paths "/*" >/dev/null

echo "API:       $API"
echo "Dashboard: $URL  (CloudFront can take ~5 min the first time)"
