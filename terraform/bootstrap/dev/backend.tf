# The bucket below is created by this very stack, so the first apply runs on
# local state and is migrated afterwards — see README.md in this directory.
terraform {
  backend "s3" {
    bucket       = "winelake-tfstate-dev"
    key          = "bootstrap/terraform.tfstate"
    region       = "eu-central-1"
    use_lockfile = true
    encrypt      = true
  }
}
