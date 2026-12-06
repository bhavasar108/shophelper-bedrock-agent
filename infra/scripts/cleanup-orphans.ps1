<#
.SYNOPSIS
  Lists (and optionally deletes) ShopHelper leftovers that Terraform does not own,
  e.g. log groups that AgentCore Runtime creates, a console-created Knowledge Base.
.EXAMPLE
  ./cleanup-orphans.ps1            # dry run: list only
  ./cleanup-orphans.ps1 -Delete    # delete after you've checked the list
#>
param(
  [string]$Region = "us-east-1",
  [switch]$Delete
)
$ErrorActionPreference = "Stop"

Write-Host "Log groups for AgentCore / shophelper in $Region:" -ForegroundColor Cyan
$groups = @()
foreach ($prefix in @("/aws/bedrock-agentcore/", "/aws/lambda/shophelper-", "/aws/vendedlogs/bedrock-agentcore")) {
  $names = aws logs describe-log-groups --region $Region --log-group-name-prefix $prefix --query "logGroups[].logGroupName" --output text
  if ($names) { $groups += ($names -split "\s+") | Where-Object { $_ } }
}
$groups | ForEach-Object { Write-Host "  $_" }

Write-Host "`nResources still tagged Project=shophelper:" -ForegroundColor Cyan
aws resourcegroupstaggingapi get-resources --region $Region --tag-filters Key=Project,Values=shophelper --query "ResourceTagMappingList[].ResourceARN" --output table

Write-Host "`nBedrock Knowledge Bases (delete console-created ones manually):" -ForegroundColor Cyan
aws bedrock-agent list-knowledge-bases --region $Region --query "knowledgeBaseSummaries[?contains(name,'shophelper')].[knowledgeBaseId,name]" --output table

if ($Delete) {
  foreach ($g in $groups) {
    Write-Host "Deleting log group $g" -ForegroundColor Yellow
    aws logs delete-log-group --region $Region --log-group-name $g
  }
} else {
  Write-Host "`nDry run. Re-run with -Delete to remove the log groups listed above." -ForegroundColor Green
}
