# The DuckDB image: one image for every pipeline step that needs DuckDB
# (transform, the Iceberg merge and the quality checks). Each Lambda
# picks its own handler with image_config.command in Terraform, so there is
# no CMD here.
#
# Built only by CI, for linux/amd64 (the Lambdas run on x86_64), from the
# repository root:
#   docker build --platform linux/amd64 -f images/duckdb/Dockerfile .
# Everything is pinned (the base image by digest, the OS packages by Amazon
# Linux release, the Python packages by version and hash), so dev and prod run
# the same bytes. How to update: README.md.

FROM public.ecr.aws/lambda/python:3.14@sha256:497df5d229e6d5c54279a6a48e7f597ff386bd02a9b3b37e788bb881108fc081

# OS security updates the base image does not have yet (#83). Pinned to one
# Amazon Linux 2023 release, a frozen snapshot of the package repository, so
# the same Dockerfile always gives the same packages: a newer release means a
# new value here, so a new image tag, built and tested again in dev and prod.
# The base image only has microdnf (dnf is a link to it). The cache goes in
# the same RUN, so it never ends up in a layer.
ARG AL2023_RELEASE=2023.12.20261112
RUN microdnf -y --releasever=${AL2023_RELEASE} upgrade \
    && microdnf clean all \
    && rm -rf /var/cache/dnf /var/cache/yum

COPY images/duckdb/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes \
        --target "${LAMBDA_TASK_ROOT}" -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# Our code and the registry. .dockerignore keeps the tests out.
COPY src/lakecore/ ${LAMBDA_TASK_ROOT}/lakecore/
COPY src/transform/ ${LAMBDA_TASK_ROOT}/transform/
COPY src/merge/ ${LAMBDA_TASK_ROOT}/merge/
COPY src/checks/ ${LAMBDA_TASK_ROOT}/checks/
COPY schemas/*.yml ${LAMBDA_TASK_ROOT}/schemas/
COPY schemas/erasure/*.yml ${LAMBDA_TASK_ROOT}/schemas/erasure/

# The commit the image was built from, for tracing. Not part of the tag:
# the tag only changes when the image's content changes (see inputs.txt).
ARG COMMIT=unknown
LABEL org.opencontainers.image.revision="${COMMIT}"
