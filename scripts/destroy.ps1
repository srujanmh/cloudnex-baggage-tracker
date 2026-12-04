# Tear everything down after the event so nothing keeps billing.
param([string]$Stack = "cloudnex-baggage", [string]$Region = "ap-south-1")

# The table has deletion protection on; switch it off first or the stack delete stops.
$table = aws cloudformation describe-stack-resources --stack-name $Stack --region $Region `
  --query "StackResources[?ResourceType=='AWS::DynamoDB::Table' || ResourceType=='AWS::DynamoDB::GlobalTable'].PhysicalResourceId" --output text
foreach ($t in ($table -split "\s+" | Where-Object { $_ })) {
  aws dynamodb update-table --table-name $t --no-deletion-protection-enabled --region $Region | Out-Null
}

$bucket = aws cloudformation describe-stacks --stack-name $Stack --region $Region `
  --query "Stacks[0].Outputs[?OutputKey=='DashboardBucketName'].OutputValue" --output text
if ($bucket -and $bucket -ne "None") { aws s3 rm "s3://$bucket" --recursive --region $Region }

sam delete --stack-name $Stack --region $Region --no-prompts
