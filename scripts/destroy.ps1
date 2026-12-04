# Tear everything down after the event so nothing keeps billing.
param([string]$Stack = "cloudnex-baggage", [string]$Region = "ap-south-1")
$bucket = aws cloudformation describe-stacks --stack-name $Stack --region $Region --query "Stacks[0].Outputs[?OutputKey=='DashboardBucketName'].OutputValue" --output text
aws s3 rm "s3://$bucket" --recursive --region $Region
sam delete --stack-name $Stack --region $Region --no-prompts
