# State in the Yotovi dev account's state bucket, under winelake/ (the only
# prefix winelake's CI roles may touch: terraform/bootstrap/dev/winelake.tf
# in the partner company's data-lake repository). For a local plan:
#   terraform init -backend-config="profile=<sso-profile>"
terraform {
  backend "s3" {
    bucket       = "<state-bucket>"
    key          = "winelake/terraform.tfstate"
    region       = "eu-central-1"
    use_lockfile = true
    encrypt      = true
  }
}
