#!/bin/zsh

set -u
set -o pipefail
umask 077

script_directory="${0:A:h}"
project_root="${script_directory:h}"
python_executable="${project_root}/.conda-env/bin/python"
private_automation_directory="${project_root}/data/private/automation"

mkdir -p "${private_automation_directory}"
chmod 700 "${private_automation_directory}"

export PATH="${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export TZ=Asia/Shanghai

cd "${project_root}" || exit 1
exec "${python_executable}" -B -m invest_agent.automation.morning --deliver
