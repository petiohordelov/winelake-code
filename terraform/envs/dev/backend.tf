# Bucket is created by terraform/bootstrap/dev. Backend blocks cannot use
# variables, so for local runs pass the profile at init time:
#   terraform init -backend-config="profile=winelake-dev"
terraform {
  backend "s3" {
    bucket       = "winelake-tfstate-dev"
    key          = "data-lake/dev/terraform.tfstate"
    region       = "eu-central-1"
    use_lockfile = true
    encrypt      = true
  }
}
