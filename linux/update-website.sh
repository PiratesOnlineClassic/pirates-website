#!/bin/bash
set -euo pipefail

repo=${WEBSITE_DIR:-/opt/pirates-website}
venvs=${WEBSITE_VENVS:-/opt/pirates-website-venvs}
state=${WEBSITE_STATE:-/var/lib/pirates-website}
lock=${WEBSITE_LOCK:-/run/lock/pirates-website-update.lock}
deploy_user=${WEBSITE_DEPLOY_USER:-pirates-deploy}

exec 9>"$lock"
flock -n 9 || { echo "Another website update is running" >&2; exit 1; }

as_deployer() {
    runuser -u "$deploy_user" -- "$@"
}

git_deploy() {
    as_deployer git -C "$repo" "$@"
}

if [[ $(git_deploy symbolic-ref --short HEAD) != master ]]; then
    echo "Website checkout must be on master" >&2
    exit 1
fi
if [[ -n $(git_deploy status --porcelain --untracked-files=no) ]]; then
    echo "Website checkout has tracked local changes; refusing update" >&2
    exit 1
fi
git_deploy fetch origin +refs/heads/master:refs/remotes/origin/master
target=$(git_deploy rev-parse refs/remotes/origin/master)
git_deploy merge-base --is-ancestor HEAD "$target" || {
    echo "Website checkout is not an ancestor of origin/master; refusing update" >&2
    exit 1
}

venv="$venvs/$target"
if [[ ! -f "$venv/.ready" ]]; then
    as_deployer mkdir -p "$venv"
    as_deployer python3 -m venv "$venv"
    as_deployer sh -c 'git -C "$1" show "$2:requirements.txt" > "$3"' \
        sh "$repo" "$target" "$venv/requirements.txt"
    as_deployer "$venv/bin/python" -m pip install -r "$venv/requirements.txt"
    as_deployer touch "$venv/.ready"
fi

if [[ -e "$repo/.venv" && ! -L "$repo/.venv" ]]; then
    echo "$repo/.venv must be a symlink, not an existing directory" >&2
    exit 1
fi
git_deploy merge --ff-only "$target"
as_deployer ln -sfn "$venv" "$repo/.venv.next"
as_deployer mv -Tf "$repo/.venv.next" "$repo/.venv"

applied=""
if [[ -f "$state/applied-commit" ]]; then
    applied=$(<"$state/applied-commit")
fi
if [[ "$applied" != "$target" ]]; then
    systemctl restart pirates-website.service
    printf '%s\n' "$target" > "$state/applied-commit"
    echo "Website restarted at $target"
else
    echo "Website is already at $target"
fi
