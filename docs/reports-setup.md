# Winelake Reports: switching the bot on

The page (web/reports), the agent (src/reports_agent) and the sign-in
(Cognito, federated to Identity Center) are in services/reports, wired into
envs/dev. Users are the two jury accounts (services/jury_access): the analyst
sees marts and curated, the personal-data account also curated_pii.

Run everything from the repository root with the `winelake-dev` profile
(`aws sso login --profile winelake-dev` first).

## 1. First apply: pool, page, image repository, roles

    cd terraform/envs/dev
    terraform plan
    terraform apply

Without a SAML metadata URL this makes the Cognito pool, the page in S3 and
CloudFront, the ECR repository, the group lookup role and the user roles.
No runtime and no app client yet.

## 2. Build and push the agent image (Docker Desktop must be running)

AgentCore runs ARM64 containers; an Apple-silicon Mac builds them natively.

    REPO=$(terraform -chdir=terraform/envs/dev output -raw reports_agent_repository)
    TAG=$(python3 images/duckdb/image_tag.py src/reports_agent/image-inputs.txt)
    test "$TAG" = "$(terraform -chdir=terraform/envs/dev output -raw reports_agent_image_tag)" && echo "tag ok"
    REGISTRY=064338742789.dkr.ecr.eu-central-1.amazonaws.com
    aws ecr get-login-password --profile winelake-dev --region eu-central-1 \
      | docker login --username AWS --password-stdin "$REGISTRY"
    docker build --platform linux/arm64 --provenance=false \
      -f src/reports_agent/Dockerfile -t "$REGISTRY/$REPO:$TAG" src/reports_agent
    docker push "$REGISTRY/$REPO:$TAG"
    docker logout "$REGISTRY"

If "tag ok" is not printed, the code changed between the plan and the build:
run step 1 again.

## 3. The SAML app in Identity Center (by hand, once)

Custom SAML apps cannot be made by Terraform.

    terraform -chdir=terraform/envs/dev output -raw reports_saml_acs_url
    terraform -chdir=terraform/envs/dev output -raw reports_saml_audience

IAM Identity Center -> Applications -> Add application -> "I have an
application I want to set up" -> SAML 2.0:

- Display name: `Winelake Reports`
- Application ACS URL: the reports_saml_acs_url output
- Application SAML audience: the reports_saml_audience output
- Copy the **IAM Identity Center SAML metadata file** URL
  (`https://portal.sso.eu-central-1.amazonaws.com/saml/metadata/...`)

Then, in the app:

- Actions -> Edit attribute mappings:
  - `Subject` -> `${user:email}`, format `emailAddress`
  - `email` -> `${user:email}`, format `unspecified`
- Assign users and groups: `WinelakeJuryAnalysts` and
  `WinelakeJuryPersonalData`. Nobody else can sign in.

## 4. Second apply: the runtime and the app client

Put the metadata URL into `reports_saml_metadata_url` in
terraform/envs/dev/terraform.tfvars, then plan and apply again. This makes the
SAML provider, the page's app client and the AgentCore runtime.

## 5. Try it

    terraform -chdir=terraform/envs/dev output -raw reports_url

Open the address, sign in with a jury account. Until AWS raises the Bedrock
quota for Claude Sonnet 4.6 in eu-central-1,
sign-in and the page work, but every question fails with a throttling error.
