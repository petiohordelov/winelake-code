# The reports agent: the container AgentCore Runtime runs
# (terraform/services/reports/agent.tf). Python's standard library and boto3,
# nothing else: app.py serves /ping and /invocations on port 8080.
#
# Built only by CI, for linux/arm64 (AgentCore Runtime runs ARM64 containers
# only), with this directory as the build context:
#   docker build --platform linux/arm64 -f src/reports_agent/Dockerfile src/reports_agent
# Everything is pinned (the base image by digest, the OS packages by a Debian
# snapshot, the Python packages by version and hash), so dev and prod run the
# same bytes. The digest is the multi-platform
# index of python:3.14-slim; docker picks the arm64 image from it.

FROM public.ecr.aws/docker/library/python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# OS security updates the base image does not have yet, as in the DuckDB image
# (images/duckdb/Dockerfile). Pinned to one moment of snapshot.debian.org, a
# frozen copy of the Debian package archives, so the same Dockerfile always
# gives the same packages: a newer moment means a new value here, so a new
# image tag, built and tested again in dev and prod. The lists go in the same
# RUN, so they never end up in a layer. A snapshot's signatures are past their
# "valid until" date by design, hence Check-Valid-Until=false; the packages
# are still verified against Debian's keys.
# Not fixed by this: CVE-2026-5435 and CVE-2026-19499 in glibc. Debian has no
# fix for trixie (both marked minor, no-dsa); they are in ns_printrr/fp_nquery
# and strfmon, which neither Python nor our code calls. Accepted until Debian
# ships one; then a newer snapshot here picks it up.
ARG DEBIAN_SNAPSHOT=20261116T000000Z
RUN printf '%s\n' \
        "Types: deb" \
        "URIs: https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}" \
        "Suites: trixie trixie-updates" \
        "Components: main" \
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" \
        "" \
        "Types: deb" \
        "URIs: https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}" \
        "Suites: trixie-security" \
        "Components: main" \
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" \
        > /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Check-Valid-Until=false update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# Our code, the prompt and the knowledge files. .dockerignore keeps the tests out.
# Readable by the agent user whatever the files' modes are on the machine that
# builds the image (a file saved 0600 on a laptop broke the start once).
COPY --chmod=0644 *.py prompt.bg.md ./
COPY --chmod=0755 knowledge/ ./knowledge/
RUN chmod 0644 knowledge/*

# Not root: the code needs nothing but to read its own files and call AWS.
RUN useradd --system --uid 10001 --no-create-home agent
USER agent

EXPOSE 8080

# The commit the image was built from, for tracing. Not part of the tag: the
# tag only changes when the image's content changes (see image-inputs.txt).
ARG COMMIT=unknown
LABEL org.opencontainers.image.revision="${COMMIT}"

CMD ["python", "app.py"]
