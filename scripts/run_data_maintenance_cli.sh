#!/bin/zsh

set -u
set -o pipefail
umask 077

script_directory="${0:A:h}"
project_root="${script_directory:h}"
python_executable="${project_root}/.conda-env/bin/python"

case "${1:-}" in
  plan|run-due|run-job|run-bootstrap) ;;
  *)
    print -u2 -- "usage: ${0:t} {plan|run-due|run-job|run-bootstrap} [arguments]"
    exit 64
    ;;
esac

cd "${project_root}" || exit 1
exec "${python_executable}" -m invest_agent.market_credentials maintenance "$@"
