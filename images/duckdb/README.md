# DuckDB image

One container image for every pipeline step that needs DuckDB: transform
now, the Iceberg merge and the data-quality checks later. Each Lambda points
at the same image and picks its own handler with `image_config.command`.
Watchdog, validate and archive stay as zips: they are plain Python, and on a
managed runtime AWS patches Python and the OS for us. This image only gets
patches when we rebuild it.

## What is in it

| File | Role |
|---|---|
| `Dockerfile` | the recipe: the Lambda Python 3.14 base, the packages, `src/lakecore`, `src/transform`, `schemas/*.yml` |
| `requirements.txt` | the Python packages, exact versions with the sha256 of each wheel |
| `inputs.txt` | every file that goes into the image; the tag is a hash of them |
| `image_tag.py` | prints the tag for the current checkout (CI uses it) |

## How an image reaches a Lambda

1. **Tag** = a hash of the files in `inputs.txt`. The same files give the
   same tag, so a change that does not touch the image does not rebuild it,
   and a revert gets the old tag back. Tags are immutable in ECR.
2. **CI** (`terraform-apply.yml`, job `image`, only on a push to `develop` or
   `main`, before the apply): if the repository has no image with that tag,
   build it for `linux/amd64`, push it, and leave it. A pull request only
   builds it (`image-build.yml`), with no AWS access. After the apply, the
   image the Lambdas run is tagged `deployed-<env>-<digest>`, and the
   lifecycle policy keeps the last 10 (`images_to_keep`) images with a
   `deployed-` tag, apart from the other images, so a push whose apply then
   fails cannot push the running image out.
3. **Terraform** (`terraform/services/images`) computes the same tag, looks
   it up in ECR and gives the Lambdas `<repository>@<digest>`, never a tag.
   This works in every plan (CI, a pull request, a laptop), because the plan
   role can read ECR. When the tag is not in ECR yet (a pull request that
   changes the image), the plan shows `<repository>:<tag>` instead: that
   image is built and pushed before the apply.

## Updating the base image (security patches)

The base image is pinned by digest, so it never changes by itself and never
gets OS or Python patches unless someone bumps it.

**Normally this arrives by itself:** Dependabot (`.github/dependabot.yml`,
`docker` entry, weekly) checks `public.ecr.aws/lambda/python:3.14` and opens a
pull request into `develop` that changes the digest in the `FROM` line as soon
as AWS publishes a new one. `image-build.yml` builds and smoke-tests the new
image on that pull request. Review it like any other: the scan of the image
pushed after the merge should not have more findings than the one before.

**On top of the base, we install the OS security updates ourselves** (#83).
In #61 we chose to wait for AWS to rebuild the base, but its rebuild in #78
still had every HIGH finding, so now the Dockerfile upgrades the OS packages
after the `FROM` line, pinned to one Amazon Linux 2023 release:

```
ARG AL2023_RELEASE=2023.12.20261026
RUN microdnf -y --releasever=${AL2023_RELEASE} upgrade && microdnf clean all ...
```

A release (`2023.<minor>.<yyyymmdd>`) is a frozen snapshot of the Amazon Linux
repository: the same value always gives the same packages. That keeps dev and
prod on the same bytes. A plain `upgrade` without it would take whatever is
newest on the day of the build, and dev and prod would get different packages
under the same image tag.

To bump it by hand (if a fix is needed before Dependabot's weekly run):

1. Find the current digest of `public.ecr.aws/lambda/python:3.14`:

   ```
   docker buildx imagetools inspect public.ecr.aws/lambda/python:3.14 --format '{{json .Manifest.Digest}}'
   ```

   (without Docker: see "Getting a digest without Docker" below).
2. Put it into the `FROM` line of `Dockerfile`: `...python:3.14@sha256:<new digest>`.
3. Open a pull request. `image-build.yml` builds the new image; the image
   tag changes (the Dockerfile is an input), so the merge builds, pushes and
   deploys it.
4. After the merge, run the transform dev test again (see its issue).

**To bump the OS packages** (when the ECR scan shows HIGH findings that a
newer Amazon Linux release fixes):

1. See the newest release and what it would upgrade, without installing
   anything (the base only has `microdnf`, which has no `updateinfo`):

   ```
   BASE=$(grep '^FROM' images/duckdb/Dockerfile | cut -d' ' -f2)
   docker run --rm --platform linux/amd64 --entrypoint sh "$BASE" -c \
     'microdnf --releasever=latest upgrade --assumeno'
   ```

   The new `system-release-2023.x.yyyymmdd` in the list is the release.
2. Put it into `ARG AL2023_RELEASE=` in `Dockerfile`.
3. Open a pull request; the image tag changes, so the merge builds, pushes
   and deploys it. After the merge, compare the ECR scan with the one before.

When a newer base image digest arrives (Dependabot), keep the release line if
it is still newer than the base's own (`cat /etc/system-release` in the base);
otherwise remove or raise it.

Do the same in the same pull request for the Python packages when they need
an update:

1. Change the version in `requirements.txt`.
2. Get the sha256 of the new Linux wheel:

   ```
   pip download duckdb==<version> --no-deps --only-binary=:all: \
       --python-version 3.14 --implementation cp \
       --platform manylinux_2_28_x86_64 -d /tmp/wheels
   shasum -a 256 /tmp/wheels/*.whl
   ```
3. Replace the `--hash=sha256:...` line.

Dependabot only watches the base image. The Python packages in
`requirements.txt` are updated by hand, as above.

### Getting a digest without Docker

```
TOKEN=$(curl -s "https://public.ecr.aws/token/?scope=repository:lambda/python:pull" | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")
curl -sI -H "Authorization: Bearer $TOKEN" \
     -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json" \
     https://public.ecr.aws/v2/lambda/python/manifests/3.14 | grep -i docker-content-digest
```

## Building and running it locally

Only for trying things out; the real image is always built by CI.

```
docker build --platform linux/amd64 -f images/duckdb/Dockerfile -t duckdb-local .
docker run --rm --platform linux/amd64 -w /var/task --entrypoint python duckdb-local \
    -c "import duckdb, lakecore.registry as r; print(duckdb.__version__, len(r.load_registry()))"
```
