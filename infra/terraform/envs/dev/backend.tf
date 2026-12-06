# Local state by default (simplest for a learning project; state stays on your machine).
# For a team, switch to an S3 backend with lockfile:
# terraform {
#   backend "s3" {
#     bucket       = "<your-tf-state-bucket>"
#     key          = "shophelper/dev/terraform.tfstate"
#     region       = "us-east-1"
#     use_lockfile = true
#   }
# }
