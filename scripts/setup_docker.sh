#!/usr/bin/env sh
set -eu
IMAGE="${1:-trace-cobol-runner:1.0}"
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
echo "Building pinned GnuCOBOL runtime image '$IMAGE'..."
docker build -t "$IMAGE" -f "$ROOT/docker/Dockerfile" "$ROOT"
echo "Image ready. The verifier will detect it automatically."
docker image inspect "$IMAGE" --format '{{.Id}} {{.Created}}'
