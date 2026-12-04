# Deploy backend (SAM) + dashboard (S3/CloudFront) from Windows PowerShell.
# Prereqs: AWS CLI v2, AWS SAM CLI, Python 3.x, Node 18+, `aws configure` done.
param(
  [string]$Stack = "cloudnex-baggage",
  [string]$Region = "ap-south-1",
  [string]$AlertEmail = "",
  [switch]$NoCdn   # use for new AWS accounts still under verification; host the dashboard on Vercel
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== 1/4 Packaging Lambda code (arm64 wheels, any Python 3.x works)" -ForegroundColor Cyan
Remove-Item .build -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory .build/lambda | Out-Null
python -m pip install -r backend/requirements.txt --target .build/lambda --platform manylinux2014_aarch64 --implementation cp --python-version 3.12 --only-binary=:all: --quiet
if ($LASTEXITCODE -ne 0) { throw "pip packaging failed" }
Copy-Item backend/app .build/lambda/app -Recurse
(Get-Content template.yaml) -replace 'CodeUri: backend/', 'CodeUri: lambda/' | Set-Content .build/template.yaml

Write-Host "== 2/4 Deploying stack $Stack to $Region (3-5 min)" -ForegroundColor Cyan
sam deploy --template-file .build/template.yaml --stack-name $Stack --region $Region --resolve-s3 --capabilities CAPABILITY_IAM `
  --no-confirm-changeset --no-fail-on-empty-changeset `
  --parameter-overrides "AlertEmail=$AlertEmail" "EnableCdn=$(if ($NoCdn) {'false'} else {'true'})"
if ($LASTEXITCODE -ne 0) { throw "sam deploy failed" }

function Out($key) {
  aws cloudformation describe-stacks --stack-name $Stack --region $Region `
    --query "Stacks[0].Outputs[?OutputKey=='$key'].OutputValue" --output text
}
$api = Out "ApiUrl"
if ($NoCdn) {
  Write-Host ""
  Write-Host "Backend deployed. API: $api" -ForegroundColor Green
  Write-Host "Dashboard: deploy the 'frontend' folder on Vercel with env VITE_API_URL=$api" -ForegroundColor Green
  exit 0
}
$bucket = Out "DashboardBucketName"; $dist = Out "DistributionId"; $url = Out "DashboardUrl"

Write-Host "== 3/4 Building dashboard against $api" -ForegroundColor Cyan
Push-Location frontend
npm ci
$env:VITE_API_URL = $api
npm run build
Pop-Location

Write-Host "== 4/4 Uploading dashboard" -ForegroundColor Cyan
aws s3 sync frontend/dist "s3://$bucket" --delete --region $Region
aws cloudfront create-invalidation --distribution-id $dist --paths "/*" | Out-Null

Write-Host ""
Write-Host "API:       $api" -ForegroundColor Green
Write-Host "Dashboard: $url  (CloudFront can take ~5 min the first time)" -ForegroundColor Green
