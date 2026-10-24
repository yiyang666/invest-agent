#!/bin/zsh

set -u
set -o pipefail
umask 077

script_directory="${0:A:h}"
project_root="${script_directory:h}"
python_executable="${project_root}/.conda-env/bin/python"
cd "${project_root}" || exit 1
exec "${python_executable}" -m invest_agent.market_credentials quotes
