#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
umask 022

state=/var/lib/ship
ssh_port=${1:-}

fail() {
    echo "ship setup: $*" >&2
    exit 1
}

check_host() {
    [[ ! -e /run/ship-reboot ]] || fail 'reboot scheduled; retry after restart'
    (( EUID == 0 )) || fail 'run as root'
    . /etc/os-release
    [[ $ID == ubuntu && ($VERSION_ID == 24.04 || $VERSION_ID == 26.04) ]] ||
        fail 'expected Ubuntu 24.04 or 26.04 LTS'
    [[ $ssh_port =~ ^[1-9][0-9]{0,4}$ && $ssh_port -le 65535 ]] || fail 'invalid SSH port'
    [[ -d /run/systemd/system ]] || fail 'systemd is required'
    [[ ! -L $state ]] || fail "$state is a symbolic link"

    local listeners pid=0 line rules path program
    if [[ ! -f $state/ready && ! -f $state/setting-up ]]; then
        for path in /etc/caddy /var/lib/caddy /etc/docker /var/lib/docker /var/lib/containerd \
                    /etc/ssh/sshd_config.d/00-ship.conf /etc/apt/sources.list.d/ship.list \
                    /etc/apt/apt.conf.d/99ship /etc/apt/keyrings/ship-*.asc "$state"; do
            [[ ! -e $path ]] || fail "found $path; use a fresh server"
        done
        for program in docker dockerd caddy; do
            if command -v "$program" >/dev/null; then
                fail "$program is already installed; use a fresh server"
            fi
        done
        if systemctl is-active --quiet firewalld nftables; then
            fail 'found an active firewall; use a fresh server'
        fi
        if command -v ufw >/dev/null; then
            rules=$(ufw status && ufw show added)
            if grep -Eq '^(Status: active|ufw )' <<<"$rules"; then
                fail 'UFW is already configured; use a fresh server'
            fi
        fi
        # Enabling UFW would cut off other public services.
        listeners=$(ss -H -ltn "sport != :$ssh_port" | awk '$4 !~ /^(127\.|\[::1\]:)/')
        [[ -z $listeners ]] || fail "found non-SSH TCP listeners: $listeners"
    elif systemctl is-active --quiet caddy; then
        pid=$(systemctl show --property MainPID --value caddy)
    fi

    # Caddy also needs its loopback admin port for reloads.
    listeners=$(ss -H -lntup '( sport = :80 or sport = :443 or sport = :2019 )')
    while read -r line; do
        [[ -z $line || $line == *"pid=$pid,"* ]] || fail "port already in use: $line"
    done <<<"$listeners"
}

configure_access() {
    # The client already authenticated with a key. Keep the existing root and port settings.
    cat >/etc/ssh/sshd_config.d/00-ship.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
EOF
    sshd -t
    local effective
    effective=$(sshd -T)
    for setting in 'passwordauthentication no' 'kbdinteractiveauthentication no' 'pubkeyauthentication yes'; do
        grep -qx "$setting" <<<"$effective" || fail "expected sshd setting: $setting"
    done
    systemctl reload ssh

    ufw allow "$ssh_port/tcp"
    ufw allow 80/tcp
    ufw allow 443/tcp
    ufw allow 443/udp
    ufw default deny incoming
    ufw default allow outgoing
    ufw --force enable
    if [[ -f $state/ready ]]; then
        local previous
        previous=$(<"$state/ready")
        if [[ $previous != "$ssh_port" ]]; then
            ufw delete allow "$previous/tcp"
        fi
    fi
}

setup() {
    check_host
    if [[ -f $state/jobs.py ]]; then
        python3 -I "$state/jobs.py" --recover
    fi
    echo "Preparing Ubuntu $VERSION_ID…" >&3
    install -d -m 0700 -o root -g root "$state"
    # An interrupted first install can resume without mistaking our packages for someone else's.
    printf '%s\n' "$ssh_port" >"$state/setting-up"

    local apt=(apt-get -y -o DPkg::Lock::Timeout=180 -o APT::Update::Error-Mode=any -o DPkg::Options::=--force-confold)
    "${apt[@]}" update
    "${apt[@]}" install --no-install-recommends --no-upgrade ca-certificates curl python3 ufw unattended-upgrades
    echo "Securing SSH on port $ssh_port and configuring the firewall…" >&3
    configure_access

    cat >/etc/apt/apt.conf.d/99ship <<'EOF'
APT::Periodic::Enable "1";
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";
EOF
    systemctl enable --now apt-daily.timer apt-daily-upgrade.timer

    echo "Checking Docker and Caddy…" >&3
    if [[ ! -f /etc/apt/sources.list.d/ship.list ]]; then
        install -d -m 0755 /etc/apt/keyrings
        curl -fsSL --retry 3 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/ship-docker.asc
        curl -fsSL --retry 3 https://dl.cloudsmith.io/public/caddy/stable/gpg.key -o /etc/apt/keyrings/ship-caddy.asc
        cat >/etc/apt/sources.list.d/ship.list <<EOF
deb [signed-by=/etc/apt/keyrings/ship-docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable
deb [signed-by=/etc/apt/keyrings/ship-caddy.asc] https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main
EOF
        "${apt[@]}" update
    fi

    # Supply the conffile before apt starts Caddy so it never serves a sample site.
    if [[ ! -e /etc/caddy/Caddyfile ]]; then
        [[ ! -f $state/ready ]] || fail 'missing /etc/caddy/Caddyfile'
        install -d -m 0755 /etc/caddy
        printf '{\n\tadmin localhost:2019\n}\n' >/etc/caddy/Caddyfile
    fi
    "${apt[@]}" install --no-install-recommends --no-upgrade docker-ce docker-ce-cli containerd.io docker-buildx-plugin caddy
    systemctl enable --now docker caddy
    local version
    version=$(docker version --format '{{.Server.Version}}')
    dpkg --compare-versions "$version" ge 28 || fail "Docker 28 or newer required, found $version"
    docker buildx version
    mv "$state/setting-up" "$state/ready"
}

# The script itself arrives on stdin over SSH.
log=$(mktemp)
trap 'result=$?; if (( result )); then cat "$log" >&2; fi; rm -f "$log"' EXIT
setup </dev/null 3>&1 >"$log" 2>&1
