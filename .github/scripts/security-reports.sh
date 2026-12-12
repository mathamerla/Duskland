#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  prepare)
    command -v python3 >/dev/null
    umask 077
    report_dir=$(mktemp -d "${RUNNER_TEMP:?}/security-${2:?}-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}.XXXXXX")
    mkdir "$report_dir/raw" "$report_dir/publish"
    printf 'REPORT_DIR=%s\n' "$report_dir" >> "${GITHUB_ENV:?}"
    ;;
  cleanup)
    # Remove a running container before deleting its writable mount.
    container="${2:?}-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
    if docker container inspect "$container" >/dev/null 2>&1; then
      docker rm --force "$container" >/dev/null
    fi
    if [[ -n "${REPORT_DIR:-}" ]]; then
      case "$REPORT_DIR" in
        "${RUNNER_TEMP:?}"/security-*) rm -rf -- "$REPORT_DIR" ;;
        *) echo '::error::Unexpected report directory'; exit 1 ;;
      esac
    fi
    ;;
  *) echo 'Usage: security-reports.sh prepare SCANNER | cleanup CONTAINER_PREFIX' >&2; exit 1 ;;
esac
