#!/bin/bash
# Deploys new website commits. pirates-website-update.timer runs this every
# minute: when origin/master has a new commit, it fast-forwards the checkout,
# points .venv at an environment with that commit's requirements (built once per
# requirements.txt, so most deploys reuse one) and restarts the website, which
# applies database migrations as it starts. Static files are served straight
# from the checkout, so there is nothing to collect. Every run also installs
# this checkout's copy of the updater and its systemd units if they changed.
set -euo pipefail

repo=${WEBSITE_DIR:-/opt/pirates-website}
venvs=${WEBSITE_VENVS:-/opt/pirates-website-venvs}
state=${WEBSITE_STATE:-/var/lib/pirates-website}
lock=${WEBSITE_LOCK:-/run/lock/pirates-website-update.lock}
deploy_user=${WEBSITE_DEPLOY_USER:-pirates-deploy}
web_user=${WEBSITE_WEB_USER:-pirates-web}
update_bin=${WEBSITE_UPDATE_BIN:-/usr/local/sbin/pirates-website-update}
unit_dir=${WEBSITE_UNIT_DIR:-/etc/systemd/system}

exec 9>"$lock"
# The previous run is still going; the next tick will catch up.
flock -n 9 || exit 0

as_deployer() {
    runuser -u "$deploy_user" -- "$@"
}

bootstrap_admin() {
    (cd "$repo" && runuser -u "$web_user" -- "$repo/.venv/bin/python" "$repo/linux/bootstrap-admin.py")
}

# Gives up on a stalled connection instead of hanging, which would block every
# later update.
git_deploy() {
    as_deployer git -c safe.directory="$repo" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 \
        -C "$repo" "$@"
}

# Replaces $2 with $1 if they differ. The rename keeps a running copy intact.
replace() {
    local src=$1 dest=$2 mode=$3
    if cmp -s "$src" "$dest"; then
        rm -f "$src"
        return 1
    fi
    chmod "$mode" "$src"
    mv -f "$src" "$dest"
}

# Installs the checkout's updater and units, and keeps the timer enabled. Sets
# website_unit_changed when pirates-website.service changed.
website_unit_changed=0
refresh_installed() {
    local unit changed=0
    cp "$repo/linux/update-website.sh" "$update_bin.new"
    if replace "$update_bin.new" "$update_bin" 755; then
        echo "Installed the new updater at $update_bin"
    fi
    for unit in pirates-website.service pirates-website-update.service pirates-website-update.timer; do
        [[ -f "$repo/linux/$unit" ]] || continue
        cp "$repo/linux/$unit" "$unit_dir/$unit.new"
        if replace "$unit_dir/$unit.new" "$unit_dir/$unit" 644; then
            echo "Installed the new $unit"
            changed=1
            [[ $unit != pirates-website.service ]] || website_unit_changed=1
        fi
    done
    if [[ $changed == 1 ]]; then
        systemctl daemon-reload
        # Applies a changed schedule; --no-block because this runs from the timer.
        systemctl restart --no-block pirates-website-update.timer
    fi
    systemctl is-enabled --quiet pirates-website-update.timer || systemctl enable --quiet pirates-website-update.timer
    systemctl is-enabled --quiet pirates-website.service || systemctl enable --quiet pirates-website.service
}

if [[ $(git_deploy symbolic-ref --short HEAD) != master ]]; then
    echo "Website checkout must be on master" >&2
    exit 1
fi
if [[ -n $(git_deploy status --porcelain --untracked-files=no) ]]; then
    echo "Website checkout has tracked local changes; refusing update" >&2
    exit 1
fi
git_deploy fetch --quiet origin +refs/heads/master:refs/remotes/origin/master
target=$(git_deploy rev-parse refs/remotes/origin/master)
git_deploy merge-base --is-ancestor HEAD "$target" || {
    echo "Website checkout is not an ancestor of origin/master; refusing update" >&2
    exit 1
}

applied=""
if [[ -f "$state/applied-commit" ]]; then
    applied=$(<"$state/applied-commit")
fi
if [[ $(git_deploy rev-parse HEAD) == "$target" && "$applied" == "$target" ]]; then
    refresh_installed
    if [[ $website_unit_changed == 1 ]]; then
        systemctl restart pirates-website.service
        echo "Website restarted for its new unit file"
    fi
    bootstrap_admin
    exit 0
fi

requirements=$(git_deploy show "$target:requirements.txt")
key=$( { printf '%s\n' "$requirements"; python3 --version; } | sha256sum | cut -c1-16)
venv="$venvs/req-$key"
if [[ ! -f "$venv/.ready" ]]; then
    echo "Building $venv for the new requirements"
    as_deployer python3 -m venv --clear "$venv"
    printf '%s\n' "$requirements" | as_deployer tee "$venv/requirements.txt" >/dev/null
    as_deployer "$venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$venv/requirements.txt"
    as_deployer touch "$venv/.ready"
fi

if [[ -e "$repo/.venv" && ! -L "$repo/.venv" ]]; then
    echo "$repo/.venv must be a symlink, not an existing directory" >&2
    exit 1
fi
git_deploy merge --ff-only --quiet "$target"
as_deployer ln -sfn "$venv" "$repo/.venv.next"
as_deployer mv -Tf "$repo/.venv.next" "$repo/.venv"

refresh_installed
systemctl restart pirates-website.service
printf '%s\n' "$target" > "$state/applied-commit"
echo "Website restarted at $(git_deploy log -1 --format='%h %s')"
bootstrap_admin
