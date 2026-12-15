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

    listeners=$(ss -H -lntup '( sport = :80 or sport = :443 )')
    while read -r line; do
        [[ -z $line || $line == *"pid=$pid,"* ]] || fail "port already in use: $line"
    done <<<"$listeners"
}

configure_access() {
    # The client already authenticated with a key. Keep the existing root and port settings.
    cat >/etc/ssh/sshd_config.d/00-ship.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
LoginGraceTime 30
MaxAuthTries 3
MaxStartups 10:30:60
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

configure_swap() {
    local swap=$state/swapfile active
    active=$(swapon --noheadings --raw --show=NAME)
    if [[ ! -f $swap ]]; then
        # Respect provider swap, including inactive entries configured for the next boot.
        if [[ -n $active ]] || awk '!/^ *#/ && $3 == "swap" {found=1} END {exit !found}' /etc/fstab; then
            return
        fi
        rm -f "$swap.next"
        (( $(df -B1 --output=avail "$state" | tail -1) >= 2*1024*1024*1024 + 5000000000 )) ||
            fail 'need 2 GiB for swap plus 5 GB free; configure swap or expand storage first'
        (umask 077; dd if=/dev/zero of="$swap.next" bs=1M count=2048 status=none)
        mkswap "$swap.next"
        mv "$swap.next" "$swap"
    fi
    if ! grep -Fxq "$swap" <<<"$active"; then
        swapon "$swap"
    fi
    if ! grep -q "^${swap}[[:space:]]" /etc/fstab; then
        printf '\n%s none swap sw,nofail 0 0\n' "$swap" >>/etc/fstab
    fi
    echo 'vm.swappiness=10' >/etc/sysctl.d/90-ship-swap.conf
    sysctl -p /etc/sysctl.d/90-ship-swap.conf
}

configure_host() {
    configure_swap
    timedatectl set-timezone UTC
    if [[ $(timedatectl show -p CanNTP --value) == no ]]; then
        "${apt[@]}" install --no-install-recommends systemd-timesyncd
        systemctl restart systemd-timedated
    fi
    timedatectl set-ntp true

    # Ubuntu's Apport can replace core_pattern late in boot.
    if [[ -f /etc/default/apport ]]; then
        sed -i 's/^enabled=.*/enabled=0/' /etc/default/apport
        systemctl disable --now apport.service
    fi
    echo 'kernel.core_pattern=|/bin/false' >/etc/sysctl.d/99-ship-core.conf
    sysctl -p /etc/sysctl.d/99-ship-core.conf

    install -d /etc/systemd/journald.conf.d
    cat >/etc/systemd/journald.conf.d/90-ship.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=500M
SystemKeepFree=2G
MaxRetentionSec=30day
EOF
    systemctl restart systemd-journald
    journalctl --flush
}

configure_services() {
    local units=/etc/systemd/system service i
    install -d "$units/caddy.service.d" /etc/docker
    cat >"$units/caddy.service.d/ship.conf" <<'EOF'
[Unit]
StartLimitIntervalSec=60
StartLimitBurst=5
[Service]
Restart=on-failure
RestartSec=5
RuntimeDirectory=ship-caddy
RuntimeDirectoryMode=0700
EOF
    cat >"$units/shipbuild.slice" <<'EOF'
[Slice]
CPUWeight=20
MemoryMax=60%
MemorySwapMax=512M
[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now shipbuild.slice
    configure_daemons
    if [[ -f $state/restart-docker && -f $state/ready ]]; then
        # Enable live restore in the running daemon before its first restart.
        systemctl reload docker
        for ((i=0; i<10; i++)); do
            [[ $(docker info --format '{{.LiveRestoreEnabled}}') == true ]] && break
            sleep 1
        done
        (( i < 10 )) || fail 'Docker did not enable live restore; refusing to restart it'
    fi
    for service in docker caddy; do
        if [[ -f $state/restart-$service ]]; then
            echo "Restarting $service to apply new settings…" >&3
            systemctl restart "$service"
            rm "$state/restart-$service"
        fi
    done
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
    if [[ ! -f $state/ready ]]; then
        "${apt[@]}" --with-new-pkgs upgrade
    fi
    "${apt[@]}" install --no-install-recommends --no-upgrade ca-certificates curl python3 ufw unattended-upgrades
    echo "Securing SSH on port $ssh_port and configuring the firewall…" >&3
    configure_access
    configure_host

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
        printf '{\n\tadmin off\n}\n' >/etc/caddy/Caddyfile
    fi
    "${apt[@]}" install --no-install-recommends --no-upgrade docker-ce docker-ce-cli containerd.io docker-buildx-plugin caddy
    systemctl enable --now docker caddy
    local version
    version=$(docker version --format '{{.Server.Version}}')
    dpkg --compare-versions "$version" ge 28 || fail "Docker 28 or newer required, found $version"
    docker buildx version
    [[ $(docker info --format '{{.CgroupDriver}}:{{.CgroupVersion}}') == systemd:2 ]] ||
        fail 'build limits require Docker with systemd and cgroup v2'
    configure_services
    if [[ -f /run/reboot-required ]]; then
        echo 'Reboot required. Run ship maintain with --reboot during a maintenance window.' >&3
    fi
    touch "$state/baseline"
    mv "$state/setting-up" "$state/ready"
}

# The script itself arrives on stdin over SSH.
log=$(mktemp)
trap 'result=$?; if (( result )); then cat "$log" >&2; fi; rm -f "$log"' EXIT
setup </dev/null 3>&1 >"$log" 2>&1
