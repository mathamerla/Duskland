#!/usr/bin/env bash
set -euo pipefail

trivy_image='ghcr.io/aquasecurity/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb'
image="duskland-security:${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
container="trivy-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"

case "${1:-}" in
  scan)
    : "${REPORT_DIR:?}" "${RUNNER_TEMP:?}" "${GITHUB_WORKSPACE:?}" "${RUNNER_NAME:?}"
    command -v flock >/dev/null
    umask 077
    cache_dir="${TRIVY_CACHE_DIR:-${HOME:?}/.cache/duskland-security/trivy/${RUNNER_NAME}}"
    mkdir -p -- "$cache_dir"
    cache_dir=$(realpath -e -- "$cache_dir")
    for excluded in "$GITHUB_WORKSPACE" "$RUNNER_TEMP"; do
      excluded=$(realpath -e -- "$excluded")
      case "$cache_dir/" in "$excluded/"*) echo '::error::Cache must be outside workspace and runner temp'; exit 1 ;; esac
    done
    [[ -O "$cache_dir" && $(stat -c '%a' "$cache_dir") == 700 ]] || {
      echo '::error::Trivy cache must be owned by runner UID with mode 700'; exit 1;
    }
    # Hold the same lock through DB update, analysis and freshness validation.
    exec 9>"$cache_dir/.lock"
    flock -w 600 9
    exit_code=0
    bash "$0" execute "$cache_dir" > "$REPORT_DIR/raw/scanner.log" 2>&1 || exit_code=$?
    printf '%s\n' "$exit_code" > "$REPORT_DIR/raw/exit-code"
    if [[ "$exit_code" != 0 ]]; then
      echo '::error::Image build, Trivy scan or database validation failed; raw diagnostics withheld.'
    fi
    exit "$exit_code"
    ;;
  execute)
    cache_dir="${2:?}"
    docker build --platform linux/amd64 --target final --tag "$image" "$GITHUB_WORKSPACE"
    docker image inspect "$image" --format '{{.Id}}' > "$REPORT_DIR/raw/docker-image-id"
    docker save --output "$REPORT_DIR/image.tar" "$image"
    python3 .github/scripts/security-trivy-image.py "$REPORT_DIR/image.tar" "$image" "$REPORT_DIR/raw/image-id"
    docker run --rm --name "$container" \
      --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
      --security-opt no-new-privileges \
      --tmpfs /tmp:rw,nosuid,nodev,size=1g --env HOME=/tmp \
      --mount "type=bind,source=${REPORT_DIR}/image.tar,target=/input/image.tar,readonly" \
      --mount "type=bind,source=${REPORT_DIR}/raw,target=/reports" \
      --mount "type=bind,source=${cache_dir},target=/cache" \
      "$trivy_image" image --config '' --ignorefile '' \
      --input /input/image.tar --cache-dir /cache --cache-backend memory \
      --scanners vuln --pkg-types os --disable-telemetry --skip-version-check \
      --exit-code 0 --exit-on-eol 1 --timeout 15m --no-progress \
      --format json --output /reports/report.json
    python3 .github/scripts/security-trivy-db.py "$cache_dir/db/metadata.json"
    ;;
  cleanup)
    # Attempt every cleanup even when an earlier operation fails.
    status=0
    docker info >/dev/null 2>&1 || status=1
    if docker container inspect "$container" >/dev/null 2>&1; then
      docker rm --force "$container" >/dev/null || status=1
    fi
    if docker image inspect "$image" >/dev/null 2>&1; then
      docker image rm "$image" >/dev/null || status=1
    fi
    if [[ -n "${REPORT_DIR:-}" ]]; then
      case "$REPORT_DIR" in
        "${RUNNER_TEMP:?}"/security-trivy-*) rm -rf -- "$REPORT_DIR" || status=1 ;;
        *) echo '::error::Unexpected Trivy report directory'; status=1 ;;
      esac
    fi
    exit "$status"
    ;;
  *) echo 'Usage: security-trivy.sh scan|cleanup' >&2; exit 1 ;;
esac
