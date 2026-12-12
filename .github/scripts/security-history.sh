#!/usr/bin/env bash
set -euo pipefail

# These checks establish input availability, not proof of complete scanner coverage.
if [[ "$(git rev-parse --is-shallow-repository)" != false ]]; then
  echo '::error::Gitleaks requires a complete checkout; shallow history rejected.'
  exit 1
fi
if [[ "$(git rev-list --all --count)" -eq 0 ]]; then
  echo '::error::Gitleaks requires at least one commit.'
  exit 1
fi
