# Knowledge Base for policy/FAQ docs (tool: search_policies).
# The S3 docs bucket is always created (cents/month). The KB itself is OFF by default.
#
# Vector store choice: S3 Vectors (near-zero idle cost), NOT OpenSearch Serverless
# (multi-OCU minimum billed every hour). Provider support for an S3 Vectors KB storage
# configuration was NOT confirmed when this scaffold was written. Until it is:
#   1. terraform apply (creates the docs bucket + uploads docs)
#   2. Create the KB in the console: Bedrock > Knowledge Bases > S3 Vectors quick-create,
#      data source = this bucket. Note the KB ID into config/.env (KB_ID=...).
#   3. Before terraform destroy, delete the KB in the console (or import it into TF).

variable "name" {
  type = string
}

variable "account_id" {
  type = string
}

variable "docs_dir" {
  description = "Local folder with the policy/FAQ markdown files."
  type        = string
}

variable "enable_kb" {
  type    = bool
  default = false
}

resource "aws_s3_bucket" "docs" {
  bucket        = "${var.name}-kb-docs-${var.account_id}"
  force_destroy = true # learning project: allow terraform destroy to remove uploaded docs
}

resource "aws_s3_bucket_public_access_block" "docs" {
  bucket                  = aws_s3_bucket.docs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "docs" {
  for_each     = fileset(var.docs_dir, "*.md")
  bucket       = aws_s3_bucket.docs.id
  key          = "policies/${each.value}"
  source       = "${var.docs_dir}/${each.value}"
  etag         = filemd5("${var.docs_dir}/${each.value}")
  content_type = "text/markdown"
}

# --- Placeholder: enable once provider support for S3 Vectors is confirmed ---
# resource "aws_bedrockagent_knowledge_base" "this" {
#   count    = var.enable_kb ? 1 : 0
#   name     = "${var.name}-kb"
#   role_arn = <kb service role>
#   knowledge_base_configuration {
#     type = "VECTOR"
#     vector_knowledge_base_configuration {
#       embedding_model_arn = "arn:aws:bedrock:<region>::foundation-model/amazon.titan-embed-text-v2:0"
#     }
#   }
#   storage_configuration {
#     type = "S3_VECTORS"   # <-- verify name against provider docs
#     ...
#   }
# }

output "docs_bucket_name" {
  value = aws_s3_bucket.docs.bucket
}

output "docs_bucket_arn" {
  value = aws_s3_bucket.docs.arn
}
