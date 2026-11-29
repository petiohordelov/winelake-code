provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile != "" ? var.aws_profile : null

  default_tags {
    tags = var.tags
  }
}

# us-east-1, only for the certificate of the reports page's own address:
# CloudFront reads certificates from that region and no other.
provider "aws" {
  alias   = "us_east_1"
  region  = "us-east-1"
  profile = var.aws_profile != "" ? var.aws_profile : null

  default_tags {
    tags = var.tags
  }
}

# The second region, for the backup of raw (#116). Only S3 and KMS are
# allowed there (region SCP), so the provider's own STS calls go to the home
# region.
provider "aws" {
  alias      = "dr"
  region     = var.dr_region
  sts_region = var.aws_region
  profile    = var.aws_profile != "" ? var.aws_profile : null

  default_tags {
    tags = var.tags
  }
}
