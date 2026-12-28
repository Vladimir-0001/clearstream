#!/usr/bin/env bash
# Static's public host: the website and the demo on a small server of their own (docs/PUBLIC-HOST.md). What runs ON
# that host, as root. host-setup.sh sends this file with what it needs and calls the steps; each can be run again.
#
#   host.sh base                 updates, swap, firewall (22, 80, 443), login by key only, Docker, the demo's own user
#   host.sh front DOMAIN         the web server: DOMAIN's website, demo.DOMAIN's demo, a real certificate for both
#   host.sh demo IMAGE [ORIGIN]  the demo with the small limits, its start at boot and its nightly reset
#   host.sh door site|demo open|closed   show a name's page to the world, or one that says to come back later
#   host.sh traffic              count what left this host today; at the day's limit the demo's visitors rest until midnight
#   host.sh check                what is true right now; fails if something that must hold doesn't
#
# The web server is the host's own, not a container: the website stays up while the demo is off. Both doors are
# closed until somebody opens them.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FILES="$(cd "$HERE/../../deployment/demo" && pwd)"
WHO=static                       # uid 1000, the image's user too; no password and no key: nobody signs in as it
PORT=8080                        # the demo's door, on 127.0.0.1 only
SITE=/srv/static-demo-site       # the website, as the web server reads it
DOORS=/srv/static-demo-doors     # site, demo: a file here opens that name to the world (front.conf)
# Bytes that may leave in a day. The plan has 4 TB a month and is slowed to 10 Mbit/s after that: 31 such days, each
# of STOP_BYTES stay below it.
DAY_BYTES=${DAY_BYTES:-110000000000}  # then visitors wait until midnight; Apple's reviewer still plays
STOP_BYTES=${STOP_BYTES:-125000000000}  # then the whole demo closes until midnight
COUNT=/var/lib/static-demo/traffic
REST=~static/.local/share/clearstream-demo/state/data  # the demo app's /data
ACME=/var/www/static-demo-acme
CERT=/etc/letsencrypt/live/static-demo
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a LC_ALL=C.UTF-8

say() { echo "host: $*" >&2; }
die() { say "$*"; exit 1; }
apt() { apt-get -q -y -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confold "$@" >/dev/null; }
as_demo() { (cd / && runuser -u "$WHO" -- env HOME="/home/$WHO" XDG_RUNTIME_DIR=/run/user/1000 \
  DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus "$@"); }

step_base() {
  # shellcheck source=/dev/null
  . /etc/os-release
  [[ "$ID $VERSION_ID" == "ubuntu 26.04" ]] || die "this is $PRETTY_NAME; only Ubuntu 26.04 is tried"
  local owner; owner=$(getent passwd 1000 | cut -d: -f1 || true)
  [[ -z "$owner" || "$owner" == "$WHO" ]] || die "user id 1000 is $owner's here; the demo needs a blank host"
  grep -qE '^(ssh|ecdsa|sk)-' "/root/.ssh"/authorized_keys || die "root has no login key; turning passwords off would lock us out"
  cloud-init status --wait >/dev/null 2>&1 || true  # its own first-boot updates hold apt's lock

  if [[ ! -f /swapfile ]]; then
    say "1 GB of swap"
    fallocate -l 1G /swapfile.new && chmod 0600 /swapfile.new && mkswap -q /swapfile.new && mv /swapfile.new /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
    swapon /swapfile
  fi
  echo 'vm.swappiness=10' > /etc/sysctl.d/60-static-demo.conf && sysctl -q -p /etc/sysctl.d/60-static-demo.conf

  say "updates (a few minutes the first time)"
  apt-get -q -o DPkg::Lock::Timeout=600 update >/dev/null
  apt dist-upgrade
  apt install ufw unattended-upgrades docker.io docker-compose-v2 nginx libnginx-mod-http-brotli-filter certbot \
    rsync zstd curl
  timedatectl set-timezone America/New_York  # the reset is at 04:10 there
  # Security updates by themselves; a restart they need comes after the nightly reset.
  cat > /etc/apt/apt.conf.d/60static-demo <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-WithUsers "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:40";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
CONF
  mkdir -p /etc/systemd/journald.conf.d
  printf '[Journal]\nSystemMaxUse=100M\nMaxRetentionSec=14day\n' > /etc/systemd/journald.conf.d/60-static-demo.conf
  systemctl restart systemd-journald

  say "login by key only"  # 00-: the first value sshd reads wins, and cloud-init writes a 50-
  cat > /etc/ssh/sshd_config.d/00-static-demo.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
AllowUsers root
X11Forwarding no
AllowAgentForwarding no
CONF
  mkdir -p /run/sshd && sshd -t
  systemctl try-reload-or-restart ssh.service

  say "firewall: 22, 80 and 443 in, nothing else"
  ufw --force reset >/dev/null
  rm -f /etc/ufw/*.rules.20[0-9][0-9][01][0-9][0-3][0-9]_[0-2][0-9][0-5][0-9][0-5][0-9]  # the copies that reset leaves
  ufw default deny incoming >/dev/null && ufw default allow outgoing >/dev/null
  for port in 22 80 443; do ufw allow "$port/tcp" >/dev/null; done
  ufw --force enable >/dev/null

  systemctl enable -q --now docker.service
  [[ -n "$owner" ]] || useradd --uid 1000 --user-group --create-home --shell /bin/bash "$WHO"
  passwd -q -l "$WHO" && usermod -aG docker "$WHO"
  install -d -o "$WHO" -g "$WHO" -m 0700 "/home/$WHO/.config" "/home/$WHO/.config/clearstream-demo"
  install -d -o "$WHO" -g "$WHO" -m 0755 "/home/$WHO/.local" "/home/$WHO/.local/share" \
    "/home/$WHO/.local/share/clearstream-demo" "/home/$WHO/.local/share/clearstream-demo/seed"
  loginctl enable-linger "$WHO"
}

step_demo() {
  local image=${1:?demo IMAGE [ORIGIN]} origin=${2:-} tree=/opt/static-demo
  # The demo's user reads its own copy of the files: /root stays closed.
  rm -rf -- "$tree" && mkdir -p "$tree/scripts" "$tree/deployment"
  cp -r "$HERE" "$tree/scripts/demo" && cp -r "$FILES" "$tree/deployment/demo"
  chmod -R a+rX "$tree"
  chown -R "$WHO:$WHO" "/home/$WHO/.config/clearstream-demo" "/home/$WHO/.local/share/clearstream-demo"
  as_demo "$tree/scripts/demo/demo.sh" install
  # The website shares the one CPU, so the demo gets three quarters of it. The memory is small on purpose too.
  as_demo env DEMO_PORT=$PORT DEMO_ORIGIN="$origin" DEMO_CPUS=0.75 DEMO_MEMORY=512m DEMO_HLS_SIZE=128m \
    DEMO_CACHE_SIZE=64m "$tree/scripts/demo/demo.sh" env "$image"
  as_demo systemctl --user enable -q clearstream-demo.service
  as_demo systemctl --user enable -q --now clearstream-demo-reset.timer
  as_demo "/home/$WHO/.local/share/clearstream-demo/bin/demo.sh" reset
  as_demo systemctl --user start clearstream-demo.service

  printf '[Unit]\nDescription=Count the traffic of Static'"'"'s public host\n[Service]\nType=oneshot\nExecStart=%s\n' \
    "$tree/scripts/demo/host.sh traffic" > /etc/systemd/system/static-demo-traffic.service
  printf '[Unit]\nDescription=Count the traffic of Static'"'"'s public host\n[Timer]\nOnCalendar=*:0/2\n[Install]\nWantedBy=timers.target\n' \
    > /etc/systemd/system/static-demo-traffic.timer
  systemctl daemon-reload
  systemctl enable -q --now static-demo-traffic.timer
}

# The network card counts since the last start, so what was seen last is kept beside the day's sum. Only demo-spent and
# visitors-rest (app/demo.py ``resting``) are written here: a door somebody closed by hand stays closed.
step_traffic() {
  local today nic now day='' was='' used=0
  today=$(date +%F)
  nic=$(ip -o route show default | awk '{print $5; exit}')
  now=$(<"/sys/class/net/$nic/statistics/tx_bytes")
  [[ ! -s "$COUNT" ]] || read -r day was used < "$COUNT"
  [[ "$day" == "$today" ]] || used=0
  [[ -n "$was" ]] || was=$now
  (( now >= was )) || was=0
  used=$(( used + now - was ))
  install -d -m 0755 "$(dirname "$COUNT")" "$DOORS"
  echo "$today $now $used" > "$COUNT.new" && mv "$COUNT.new" "$COUNT"
  if (( used >= STOP_BYTES )); then touch "$DOORS/demo-spent"; else rm -f -- "$DOORS/demo-spent"; fi
  # As the demo's own user: root follows no link a program in there may have left.
  if [[ -d "$REST" ]]; then
    if (( used >= DAY_BYTES )); then runuser -u "$WHO" -- touch "$REST/visitors-rest"
    else runuser -u "$WHO" -- rm -f -- "$REST/visitors-rest"; fi
  fi
  echo "traffic $(( used / 1000000 )) MB of $(( DAY_BYTES / 1000000 )) MB today$( (( used < DAY_BYTES )) || echo ', visitors wait until midnight')"
}

# Is NAME this host, seen from outside? A file only this host has, asked for by name.
reaches_us() {
  local word; word=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
  echo "$word" > "$ACME/.well-known/acme-challenge/static-demo-hello"
  local try
  for try in 1 2 3; do  # a web server that was just reloaded answers from the old settings for a moment
    [[ "$(curl -s -m 10 "http://$1/.well-known/acme-challenge/static-demo-hello" || true)" == "$word" ]] && return 0
    sleep 2
  done
  return 1
}

write_front() {  # DOMAIN: the web server's settings, with the https half only once there is a certificate
  local new; new=$(mktemp -d)
  sed "s/@DOMAIN@/$1/g" "$FILES/host/front.conf" > "$new/nginx.conf"
  [[ -s "$CERT/fullchain.pem" ]] || sed -i '/# https:begin/,/# https:end/d' "$new/nginx.conf"
  nginx -t -q -c "$new/nginx.conf" || die "the web server refuses its settings"
  install -m 0644 "$new/nginx.conf" /etc/nginx/nginx.conf
  rm -rf -- "$new"
  systemctl enable -q nginx && systemctl reload-or-restart nginx
}

step_front() {
  local domain=${1:?front DOMAIN}
  [[ "$domain" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || die "$domain is no domain name"
  install -d -m 0755 "$SITE" "$DOORS" "$ACME" "$ACME/.well-known" "$ACME/.well-known/acme-challenge"
  # From publish.py, by way of host-setup.sh. The old copy goes only once the new one is whole.
  [[ -s "$HERE/../../site/index.html" ]] || die "no website next to this script (host-setup.sh sends it)"
  rsync -a --delete-after --chmod=D755,F644 --chown=root:root --exclude=/off.html "$HERE/../../site/" "$SITE/"
  sed "s/@DOMAIN@/$domain/g" "$FILES/host/off.html" > "$SITE/off.html"
  write_front "$domain"
  local name names=("$domain" "demo.$domain")
  for name in "${names[@]}"; do
    reaches_us "$name" || { say "certificate pending: $name doesn't lead here yet. Point it at this host, then run this again"; return 3; }
  done
  # www is a courtesy: with it if it leads here, and once it is in the certificate it stays there.
  if reaches_us "www.$domain" || openssl x509 -noout -checkhost "www.$domain" -in "$CERT/fullchain.pem" 2>/dev/null | grep -q 'does match'; then
    names+=("www.$domain")
  fi
  # No e-mail address: nothing personal here. The desktop's check warns 14 days before a certificate runs out.
  certbot certonly -q --non-interactive --agree-tos --register-unsafely-without-email --keep-until-expiring \
    --webroot -w "$ACME" --cert-name static-demo --expand -d "$(IFS=,; echo "${names[*]}")" \
    --deploy-hook 'systemctl reload nginx' ${ACME_SERVER:+--server "$ACME_SERVER"}
  write_front "$domain"
  systemctl enable -q --now certbot.timer
  say "the web server answers for ${names[*]}"
}

step_door() {
  [[ "${1:-}" =~ ^(site|demo)$ && "${2:-}" =~ ^(open|closed)$ ]] || die "door site|demo open|closed"
  install -d -m 0755 "$DOORS"
  if [[ "$2" == open ]]; then touch "$DOORS/$1"; else rm -f -- "$DOORS/$1"; fi
  say "the $1's door is $2"
}

step_check() {
  local bad=0
  ok() { if eval "$2" >/dev/null 2>&1; then echo "ok    $1"; else echo "FAIL  $1"; bad=1; fi; }
  ok "login by key only" "[[ \$(sshd -T) == *'passwordauthentication no'*'kbdinteractiveauthentication no'* ]]"
  ok "firewall on" "[[ \$(ufw status) == 'Status: active'* ]]"
  ok "only 22, 80 and 443 listen to the outside" \
    "! ss -Hltn | awk '{print \$4}' | grep -vE '^(127\\.|\\[::1\\])' | sed 's/.*://' | grep -vxE '22|80|443'"
  ok "security updates by themselves" "systemctl is-enabled unattended-upgrades apt-daily-upgrade.timer"
  if [[ -d /opt/static-demo ]]; then
    ok "the demo is healthy" "curl -fsS -m 10 http://127.0.0.1:$PORT/healthz"
    ok "the demo starts at boot" "as_demo systemctl --user is-enabled clearstream-demo.service"
    ok "the nightly reset is set" "as_demo systemctl --user is-active clearstream-demo-reset.timer"
    ok "the day's traffic is counted" "systemctl is-active static-demo-traffic.timer"
    step_traffic
  else
    echo "wait  no demo here yet"
  fi
  echo "door  site $([[ -e $DOORS/site ]] && echo open || echo closed), demo $([[ -e $DOORS/demo ]] && echo open || echo closed)"
  ok "the web server is up" "systemctl is-active nginx"
  if [[ -s "$CERT/fullchain.pem" ]]; then
    ok "the certificate is good for 14 days more" "openssl x509 -checkend 1209600 -noout -in $CERT/fullchain.pem"
    ok "the certificate renews by itself" "systemctl is-active certbot.timer"
  else
    echo "wait  no certificate yet (host.sh front DOMAIN, once the names lead here)"
  fi
  free -m | awk '/^Mem/ {print "memory " $3 " MB of " $2 " used, " $7 " MB available"} /^Swap/ {print "swap " $3 " MB used"}'
  df -h / | awk 'NR == 2 {print "disk " $3 " of " $2 " used"}'
  return $bad
}

[[ $EUID == 0 ]] || die "run as root"
case "${1:-}" in
  base) step_base ;;
  demo) shift; step_demo "$@" ;;
  front) shift; step_front "$@" ;;
  door) shift; step_door "$@" ;;
  traffic) step_traffic ;;
  check) step_check ;;
  *) sed -n '2,13p' "$0" >&2; exit 2 ;;
esac
