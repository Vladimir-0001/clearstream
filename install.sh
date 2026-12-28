#!/bin/sh
# Install Static on this computer, or start it again. It is safe to run more than once.
#
#   sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)"
#
# With options, put a word before them:  sh -c "$(curl ...)" install --yes
#
# What it does, in this order: looks at this computer, says what it will do, asks once, then does it.
#   1. Installs Docker if it's missing, with Docker's own script (https://get.docker.com). That step uses sudo.
#   2. Puts Static in a folder called clearstream in your home folder.
#   3. If you choose another drive for films: connects it at every start, and makes one folder on it, called Static.
#      That step uses sudo. If you don't choose one here, the set-up page in the browser can offer the drives: a small
#      system service connects the one you choose there, and does nothing else. It removes itself once a drive is
#      connected, or after 24 hours. --drive none leaves it out; --offer-drives brings it back for another 24 hours.
#   4. Builds and starts it, then shows the page where you create your account.
#
# What it never does: open anything to the internet, format a drive, change anything on it outside its Static folder,
# change a settings file (.env) that is already there, or remove or overwrite anything in volumes/, where your account
# is. --uninstall keeps your settings and every film.
#
# Run it with --help for the options. AI-AGENTS.md has the steps for an AI agent.

set -eu

REPO=https://github.com/Vladimir-0001/clearstream.git
MIN_COMPOSE=2.24
MIN_FREE_GB=4
MIN_DRIVE_MB=100
MIN_PASSWORD=12

usage() {
  cat <<'HELP'
Usage: install.sh [options]

  --yes                    don't ask; go ahead with the plan (installing Docker and using sudo included)
  --dry-run                say what would happen and change nothing
  --home-network           let phones and TVs on your home network open Static
  --this-computer-only     only this computer can open Static (the default)
  --drive NAME             keep films on this drive (--list-drives shows the names); "none" is this computer's own disk,
                           and the set-up page in the browser won't offer other drives either
  --list-drives            show the drives Static could keep films on, and do nothing else
  --dir PATH               where to put Static (default: clearstream in your home folder)
  --account-password-file FILE
                           create the administrator's account with the password in the first line of FILE
                           (12 characters or more; only you may be able to read the file)
  --setup-link             print the link for creating your account, and do nothing else (in a terminal only)
  --offer-drives           let the set-up page in the browser offer this computer's drives again, for 24 hours
  --uninstall              stop Static and disconnect its drive; your account, settings and films stay where they are
  --from URL               get Static from another Git address
  --help                   show this
HELP
}

say() { printf '%s\n' "$*"; }
die() { printf '\n%s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# at_least 2.24 2.31.0: is the second version the first one or newer?
at_least() {
  want_major=${1%%.*}; want_minor=${1#*.}
  got=${2#v}; got_major=${got%%.*}; got_minor=${got#*.}; got_minor=${got_minor%%[!0-9]*}
  case $got_major in ''|*[!0-9]*) return 1 ;; esac
  [ "$got_major" -gt "$want_major" ] || { [ "$got_major" -eq "$want_major" ] && [ "${got_minor:-0}" -ge "$want_minor" ]; }
}

is_static() { [ -f "$1/docker-compose.yml" ] && [ -f "$1/app/main.py" ] && grep -q '^name: clearstream$' "$1/docker-compose.yml"; }

as_root() { if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi; }

# Docker as this account can use it: through sudo when the account isn't allowed to talk to it directly. The account
# isn't added to the "docker" group, because that would quietly give it full control of the computer.
dock() { if [ "$DOCKER" = "sudo docker" ]; then sudo docker "$@"; else docker "$@"; fi; }

# ask QUESTION DEFAULT(y or n): true for yes
ask() {
  printf '%s ' "$1"
  answer=
  read -r answer || answer=n
  case ${answer:-$2} in [Yy]|[Yy][Ee][Ss]) return 0 ;; *) return 1 ;; esac
}

is_private() {
  case $1 in
    10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|169.254.*) return 0 ;;
    100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) return 0 ;;
    *) return 1 ;;
  esac
}

# This computer's address on the network it is on. Nothing is sent: it only reads the routing table.
home_address() {
  if have ip; then
    ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1
  elif have ipconfig && [ "$(uname -s)" = Darwin ]; then
    ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true
  fi
}

# Could "the home network" be the internet here? A rented server often is directly on it, sometimes behind an address
# that looks like a home one, so a known hosting company's machine counts too.
on_the_internet() {
  HOME_ADDRESS=$(home_address)
  [ -n "$HOME_ADDRESS" ] || return 0
  if have ip; then
    for each in $(ip -4 -o addr show scope global 2>/dev/null | sed -n 's/.* inet \([0-9.]*\).*/\1/p'); do
      is_private "$each" || return 0
    done
  fi
  is_private "$HOME_ADDRESS" || return 0
  case $(cat "${STATIC_DMI:-/sys/class/dmi/id}/sys_vendor" 2>/dev/null || true) in
    *Amazon*|*Google*|*DigitalOcean*|*Hetzner*|*Vultr*|*Linode*|*Akamai*|*OpenStack*|*OVH*|*Scaleway*|*Oracle*) return 0 ;;
  esac
  return 1
}

port_taken() { have ss && [ -n "$(ss -Hltn "sport = :$1" 2>/dev/null)" ]; }
free_port() { try=$1; while port_taken "$try"; do try=$((try + 10)); done; echo "$try"; }

free_gb() {
  place=$1
  while [ ! -d "$place" ]; do place=$(dirname "$place"); done
  df -Pk "$place" 2>/dev/null | awk 'NR == 2 { print int($4 / 1048576) }'
}

# --- the drive for films --------------------------------------------------------------------------------------------
#
# The drive is connected with systemd mount units, and each does one job:
#   /srv/static-real/NAME    the drive itself, for root only; left out when the system already connects the drive
#   /srv/static-real/NAME.ro the same drive read-only
#   /srv/static-drives/NAME  that read-only drive again, which is what the app sees. Mounting read-only takes two steps, and
#                            a running container only hears of the first, so this one starts from a mount already read-only.
#   /srv/static-saves/Static only its Static folder, where qBittorrent saves
# A read-only container folder isn't enough: a drive connected later would be writable in it.
# STATIC_ROOT is for the tests: it stands in front of /srv, /etc, /proc and /run.

ROOT=${STATIC_ROOT:-}
UNITS=$ROOT/etc/systemd/system
HELPER_FILE=$ROOT/usr/local/lib/static/drives.sh  # a copy of this file that only root can change
HELPER_UNITS="static-drives@.service static-drives-off.service static-drives-off.timer static-drives.socket"
OURS="# Made by Static's install.sh. install.sh --uninstall removes it."

kernel_has() { grep -qsw "$1" "$ROOT/proc/filesystems" || PATH=$PATH:/usr/sbin:/sbin modinfo "$1" >/dev/null 2>&1; }

# The name systemd mounts this format by, or nothing when this computer can't read it.
driver_for() {
  case $1 in
    # ntfs-3g first: ntfs3 refuses a drive that was pulled out while in use until Windows has checked it.
    ntfs) if PATH=$PATH:$ROOT/usr/sbin:$ROOT/sbin have mount.ntfs-3g; then echo ntfs-3g; elif kernel_has ntfs3; then echo ntfs3; fi ;;
    exfat) if kernel_has exfat; then echo exfat; fi ;;
    *) echo "$1" ;;
  esac
}

size() { LC_ALL=C awk -v n="$1" 'BEGIN { if (n >= 1e12) printf "%.1f TB", n / 1e12; else printf "%.0f GB", n / 1e9 }'; }
clean_name() { printf '%s' "$1" | LC_ALL=C sed 's/[^A-Za-z0-9._-]\{1,\}/-/g; s/^[.-]*//; s/-*$//'; }  # as in read_drives
unit_for() { systemd-escape -p --suffix="$1" "$2"; }

# Why Static can't connect a drive on this computer, or nothing when it can.
no_drives_because() {
  if [ "$(uname -s)" != Linux ]; then echo "this works on Linux only"; return; fi
  case $(uname -r) in *[Mm]icrosoft*) echo "this works on Linux itself, not inside Windows"; return ;; esac
  for each in lsblk findmnt systemctl systemd-escape setpriv; do
    have "$each" || { echo "this computer has no $each"; return; }
  done
  if [ ! -d "$ROOT/run/systemd/system" ] || [ -L "$ROOT/srv" ]; then echo "this system starts in a way Static doesn't know"; return; fi
  if have systemd-detect-virt && systemd-detect-virt -cq; then echo "this system runs in a container, so its host decides about drives"; return; fi
  ! $INSTALL_DOCKER || return 0
  case $(command -v docker) in
    /snap/*|/var/lib/snapd/*) echo "Docker from the Snap store can't reach other drives"; return ;;
  esac
  [ "$DOCKER" = docker ] || return 0
  case $(dock info -f '{{.OperatingSystem}} {{.SecurityOptions}}' 2>/dev/null) in
    *"Docker Desktop"*) echo "Docker Desktop can't reach drives that are connected later" ;;
    *rootless*) echo "Docker without root can't reach drives that are connected later" ;;
  esac
}

# One line for each drive: ok|name|device|id|format|size|free, or no|name|device||format|size|reason. A last line
# "own" means parts this computer runs on were left out. The drive with the ID in KEPT_ID may share its name.
# Only reads what the system already knows; nothing is mounted.
read_drives() {
  noread=
  for each in ntfs exfat; do [ -n "$(driver_for "$each")" ] || noread="$noread $each"; done
  columns=NAME,KNAME,PKNAME,TYPE,FSTYPE,LABEL,UUID,SIZE,FSAVAIL,PARTTYPE,RO
  { lsblk -P -b -p -o "$columns,MOUNTPOINTS" 2>/dev/null || lsblk -P -b -p -o "$columns,MOUNTPOINT"; } | LC_ALL=C awk -v noread="$noread " -v keep="$KEPT_ID" '
    function field(key,   at, rest) {  # a quote inside a value is written \\x22, so the next quote ends it
      at = index($0, " " key "=\"")
      if (!at) return ""
      rest = substr($0, at + length(key) + 3)
      return substr(rest, 1, index(rest, "\"") - 1)
    }
    function own(dev,   n, i, list) {
      if (dev in mine) return
      mine[dev] = 1
      n = split(up[dev], list, " ")
      for (i = 1; i <= n; i++) own(list[i])
    }
    function runs_on(all,   n, i, list) {  # is one of its places a part of the running system?
      n = split(all, list, /\\x0a/)
      for (i = 1; i <= n; i++)
        if (list[i] ~ /^(\/|\[SWAP\]|\/(home|opt|root|srv))$/ || list[i] ~ /^\/(boot|efi|usr|var|etc|nix|snap|sysroot)(\/|$)/) return 1
      return 0
    }
    {
      $0 = " " $0
      d = field("KNAME"); parent = field("PKNAME")
      if (parent != "") { up[d] = up[d] " " parent; child[parent] = 1 }
      if (d in type) next
      row[++rows] = d; path[d] = field("NAME"); type[d] = field("TYPE"); fs[d] = field("FSTYPE"); id[d] = field("UUID"); bytes[d] = field("SIZE") + 0
      avail[d] = field("FSAVAIL"); part[d] = tolower(field("PARTTYPE")); locked[d] = field("RO")
      where[d] = field("MOUNTPOINTS") field("MOUNTPOINT")
      name = field("LABEL")
      gsub(/(\\x[0-9a-fA-F][0-9a-fA-F]|[^A-Za-z0-9._-])+/, "-", name)
      sub(/^[.-]+/, "", name); name = substr(name, 1, 64); sub(/-+$/, "", name)
      if (name == "") { name = path[d]; sub(/.*\//, "", name); if (fs[d] != "" && id[d] != "") name = "drive-" substr(id[d], 1, 8) }
      called[d] = name
      if (id[d] != "") ids[id[d]]++
      if (runs_on(where[d])) own(d)
    }
    END {
      system_parts = " c12a7328-f81f-11d2-ba4b-00a0c93ec93b 0xef 21686148-6449-6e6f-744e-656564454649" \
        " e3c9e316-0b5c-4db8-817d-f92df00215ae de94bba4-06d1-4d40-a16a-bfd50179d6ac 0x27" \
        " 0657fd6d-a4ab-43c4-84e5-0933c84b4f4f 0x82 bc13c2ff-59e6-4262-a352-b275fd6f7172 "
      for (i = 1; i <= rows; i++) {
        d = row[i]; f = fs[d]; why[d] = "-"
        if (type[d] == "loop" || type[d] == "rom" || d ~ /\/(zram|ram|nbd)[0-9]|\/mmcblk[0-9]+(boot|rpmb)/ || bytes[d] == 0) continue
        if ((d in mine) || f == "swap" || (part[d] != "" && index(system_parts, " " part[d] " "))) { left = 1; continue }
        if (f == "" && ((d in child) || part[d] ~ /^0x(5|f|85)$/ || bytes[d] < 1e9)) continue
        if (f == "") why[d] = "there is nothing on it that this computer can read, and Static never formats a drive"
        else if (f == "crypto_LUKS" || f == "BitLocker") why[d] = (d in child) ? "-" : "it is locked with encryption"
        else if (f ~ /_member$/ || f ~ /^(bcache|drbd|ceph_bluestore)$/) why[d] = (d in child) ? "-" : "it is one part of a set of drives"
        else if (bytes[d] < 4e9) why[d] = "it is too small"
        else if (f == "vfat" || f == "msdos") why[d] = "its format (FAT32) cannot hold a film larger than 4 GB"
        else if (f ~ /^(hfs|hfsplus|apfs)$/) why[d] = "it has a Mac format, which this system cannot write"
        else if (f !~ /^(ext[234]|xfs|btrfs|ntfs|exfat)$/) why[d] = "Static cannot use its format (" f ")"
        else if (index(noread, " " f " ")) why[d] = "this system cannot read its format (" f ") yet"
        else if (locked[d] == "1") why[d] = "it is read-only"
        else if (type[d] !~ /^(disk|part)$/ && where[d] == "") why[d] = "this system has not connected it yet"
        else if (id[d] !~ /^[A-Za-z0-9-]+$/) why[d] = "it has no ID"
        else if (ids[id[d]] > 1) why[d] = "another drive here has the same ID, as a copy of a drive does; unplug one of them"
        else { why[d] = ""; names[called[d]]++ }
      }
      for (i = 1; i <= rows; i++) {
        d = row[i]
        if (why[d] == "" && names[called[d]] > 1 && id[d] != keep) why[d] = "another drive here has the same name; rename one of them or unplug it"
        if (why[d] == "") print "ok|" called[d] "|" path[d] "|" id[d] "|" fs[d] "|" sprintf("%.0f", bytes[d]) "|" avail[d]
        else if (why[d] != "-") print "no|" called[d] "|" path[d] "|" (id[d] == keep ? keep : "") "|" fs[d] "|" sprintf("%.0f", bytes[d]) "|" why[d]
      }
      if (left) print "own"
    }'
}

look_at_drives() { DRIVES=; NO_DRIVES=$(no_drives_because); [ -n "$NO_DRIVES" ] || DRIVES=$(read_drives) || DRIVES=; }
usable_drives() { printf '%s\n' "$DRIVES" | grep '^ok|' || true; }
drive_names() { usable_drives | cut -d '|' -f 2 | tr '\n' ' ' | sed 's/ $//; s/ /, /g'; }

# The list a person chooses from. Without numbers it's for --list-drives.
show_drives() {
  number=1
  own=$(free_gb "$DIR")
  say "  $( $1 && echo "1  " )This computer's own disk: ${own:-?} GB free"
  while IFS='|' read -r state name dev _ format bytes rest; do
    [ "$state" = ok ] || continue
    number=$((number + 1))
    if [ -n "$rest" ]; then room="$(size "$rest") free of $(size "$bytes")"; else room="$(size "$bytes") in all; the free space shows once it's connected"; fi
    say "  $( $1 && echo "$number  " )$name: $room ($format, $dev)"
  done <<LIST
$DRIVES
LIST
  if printf '%s\n' "$DRIVES" | grep -q -e '^no' -e '^own'; then
    say ""
    say "Not offered:"
    while IFS='|' read -r state name dev _ _ bytes rest; do
      if [ "$state" = no ]; then say "  - $name ($dev, $(size "$bytes")): $rest"
      elif [ "$state" = own ]; then say "  - drives a computer starts from (this one, or one that came out of another computer)"; fi
    done <<LIST
$DRIVES
LIST
  fi
}

# choose_drive LINE: from now on Static's films go there. Sets DRIVE and what is known about it, or leaves with words.
choose_drive() {
  IFS='|' read -r _ DRIVE DEVICE ID FORMAT _ _ <<LINE
$1
LINE
  # Where the whole drive is mounted now, leaving out our own mounts. btrfs has no "/" of its own when it's mounted
  # by a subvolume, so any place will do there.
  PLACE=$(findmnt -rno FSROOT,TARGET -S "$DEVICE" 2>/dev/null \
    | awk -v any="$FORMAT" -v ours="$ROOT/srv/static-" 'index($2, ours) != 1 && ($1 == "/" || any == "btrfs") { print $2; exit }') || PLACE=
  PLACE=$(printf '%s\n' "$PLACE" | sed 's/\\x20/ /g')
  BY_SYSTEM=false
  if [ -n "$PLACE" ] && from_the_system "$PLACE"; then BY_SYSTEM=true; fi
  case $PLACE in
    *\\*) die "The drive $DRIVE is open at a folder whose name Static can't read. Close it there, then run this again. Nothing was changed." ;;
    *[!A-Za-z0-9/._@:+,-]*)
      if $BY_SYSTEM; then die "Your system connects the drive $DRIVE at $PLACE, and Static can't use a folder with a space or a special letter in its name. Nothing was changed."; fi ;;
  esac
}

# Does the system connect it at every start (from /etc/fstab or a unit), or did somebody just open it?
from_the_system() { [ -n "$(systemctl show -p FragmentPath --value "$(unit_for mount "$1")" 2>/dev/null)" ]; }

# The drive that is connected for Static now, plugged in or not. Its name comes from our own unit, which only root can write.
connected_drive() {
  have systemd-escape || return 0
  each=$(unit_for mount "$ROOT/srv/static-drives")
  for file in "$UNITS/${each%.mount}"-*.mount; do
    if [ -f "$file" ] && grep -qxF "$OURS" "$file"; then sed -n "s|^Where=$ROOT/srv/static-drives/||p" "$file"; return; fi
  done
}

# That drive's own ID, plugged in or not, from the same unit: the drive is one of the units that bring it back.
connected_id() {
  sed -n 's/^WantedBy=.* dev-disk-by\\x2duuid-\(.*\)\.device$/\1/p' "$UNITS/$(unit_for mount "$ROOT/srv/static-drives/$connected")" \
    | sed 's/\\x2d/-/g'
}

setting() { sed -n "s/^$1=//p" "$DIR/.env" 2>/dev/null | tail -n 1; }

# Connects the drive this Static already uses once more, after --uninstall or on a new system. It's found by its own ID:
# two drives can have the same name, and with the wrong one every film would look gone.
find_kept_drive() {
  KEPT_ID=$(setting STATIC_DRIVE_ID)
  case $KEPT_ID in *[!A-Za-z0-9-]*) die "STATIC_DRIVE_ID in $DIR/.env isn't a drive's ID. Nothing was changed." ;; esac
  if [ "$(clean_name "$kept")" != "$kept" ]; then die "Static can't use the drive name in $DIR/.env: $kept. Nothing was changed."; fi
  look_at_drives
  [ -z "$NO_DRIVES" ] || die "Static can't use another drive here: $NO_DRIVES. Nothing was changed."
  if [ -z "$KEPT_ID" ]; then
    # Only the name is known, as in settings written by hand. Then it takes a person's word, as in a first install.
    [ -n "$WANT_DRIVE" ] || die "This Static keeps its films on a drive called $kept, but not which one is written down. If the $kept that is plugged in now is the right one, run this again with --drive $kept. Nothing was changed."
    find_named_drive
    return
  fi
  line=$(usable_drives | awk -F '|' -v id="$KEPT_ID" '$4 == id')
  if [ -z "$line" ]; then
    why=$(printf '%s\n' "$DRIVES" | awk -F '|' -v id="$KEPT_ID" '$1 == "no" && $4 == id { print $7; exit }')
    if [ -n "$why" ]; then die "Static can't use the drive $kept: $why. Nothing was changed."; fi
    if printf '%s\n' "$DRIVES" | awk -F '|' -v name="$kept" '$2 == name { found = 1 } END { exit !found }'; then
      die "The drive $kept that has Static's films isn't here. Is it plugged in and switched on? Another drive with that name is, but it's not the same one. If you moved the films to it yourself, take the line STATIC_DRIVE_ID out of $DIR/.env, then run this again with --drive $kept. Nothing was changed."
    fi
    die "The drive $kept that has Static's films isn't here. Is it plugged in and switched on? --list-drives shows what is. Nothing was changed."
  fi
  choose_drive "$line"
  DRIVE=$kept  # the folder Static knows it by, even if the drive has a new name since
}

find_named_drive() {
  line=$(usable_drives | awk -F '|' -v name="$WANT_DRIVE" '$2 == name')
  if [ -z "$line" ]; then
    why=$(printf '%s\n' "$DRIVES" | awk -F '|' -v name="$WANT_DRIVE" '$1 == "no" && $2 == name { print $7; exit }')
    if [ -n "$why" ]; then die "Static can't use the drive $WANT_DRIVE: $why. Nothing was changed."; fi
    die "There is no drive called $WANT_DRIVE here. Is it plugged in and switched on? --list-drives shows what is. Nothing was changed."
  fi
  choose_drive "$line"
}

# Writes a drive's ID into settings that don't have it yet. Without it a later install asks for the drive by name.
write_drive_id() {
  if [ -z "$1" ] || [ ! -f "$DIR/.env" ] || [ "$(setting STATIC_DRIVE_ID)" = "$1" ]; then return 0; fi
  ( if [ -n "$(tail -c 1 "$DIR/.env")" ]; then echo; fi; echo "STATIC_DRIVE_ID=$1" ) 2>/dev/null >>"$DIR/.env" || true
}

# Sets DRIVE: from --drive, from the settings of an install that is already here, or by asking.
find_drive() {
  DRIVE=
  if [ -e "$DIR/.env" ] || [ -L "$DIR/.env" ] || [ -d "$DIR/volumes/config/clearstream" ]; then
    kept=$(kept_drive)
    if uses_helper; then
      if [ ! -d "$ROOT/srv/static-helper" ]; then
        # After --uninstall. These containers can't start without the folders; a drive to choose makes it a new start.
        if [ -n "$kept" ]; then FOLDERS=true; else HELPER=true; fi
      elif [ -z "$kept" ] && [ -e "$UNITS/static-drives.socket" ] && ! helper_is_fine && can_sudo; then HELPER=true; fi
      # The folder without the service: it has turned itself off, and only --offer-drives brings it back.
    fi
    if [ -n "$WANT_DRIVE" ] && [ "$WANT_DRIVE" != "${kept:-none}" ]; then
      if [ -n "$kept" ]; then place="the drive $kept"; else place="this computer's own disk"; fi
      die "This Static already keeps its films on $place, and can't move them yet. Leave --drive out to start it. Nothing was changed."
    fi
    # The settings file is never rewritten, so a drive it only half names would be dropped without a word.
    if [ -n "$WANT_DRIVE" ] && [ -n "$(setting STATIC_DRIVE)" ]; then
      case :$(setting COMPOSE_FILE): in *:docker-compose.drive.yml:*) ;; *)
        die "$DIR/.env names the drive $kept, but its COMPOSE_FILE line leaves out docker-compose.drive.yml, so Static wouldn't use the drive. Set it to COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml, then run this again. Nothing was changed." ;;
      esac
    fi
    [ -n "$kept" ] || return 0
    # Set up already, by us or by hand: nothing to do, even while the drive is unplugged.
    if [ -e "$UNITS/$(unit_for mount "$ROOT/srv/static-drives/$kept")" ] || findmnt "$ROOT/srv/static-drives/$kept" >/dev/null 2>&1; then return 0; fi
    find_kept_drive
    return
  fi
  [ "$WANT_DRIVE" != none ] || return 0
  look_at_drives
  if [ -n "$WANT_DRIVE" ]; then
    [ -z "$NO_DRIVES" ] || die "Static can't use another drive here: $NO_DRIVES. Nothing was changed."
    find_named_drive
  elif $ASK && [ -n "$(usable_drives)" ]; then
    say "Where should Static keep films? It never formats a drive or changes the files already on it."
    say ""
    show_drives true
    say ""
    count=$(($(usable_drives | wc -l) + 1))
    while :; do
      printf 'Number? [1] '
      read -r answer || die "Nothing was changed."
      case ${answer:=1} in *[!0-9]*|????*) answer=0 ;; esac
      if [ "$answer" -ge 1 ] && [ "$answer" -le "$count" ]; then break; fi
      say "Type a number from 1 to $count."
    done
    say ""
    if [ "$answer" -gt 1 ]; then choose_drive "$(usable_drives | sed -n "$((answer - 1))p")"; fi
  elif [ -z "$NO_DRIVES" ] && can_sudo; then HELPER=true; fi  # nobody was asked, so the set-up page can
}

# The drive this install keeps films on, chosen here (.env) or on the set-up page. After --uninstall only the app's own
# note is left of the second. It is only the name of a folder: which drive it is, the ID in .env says (find_kept_drive).
kept_drive() {
  name=$(setting STATIC_DRIVE)
  if [ -z "$name" ] && uses_helper; then
    name=$(connected_drive)
    [ -n "$name" ] || name=$(clean_name "$(head -n 1 "$DIR/volumes/config/clearstream/films-drive" 2>/dev/null | cut -c 1-64)")
  fi
  printf '%s' "$name"
}
uses_helper() { case ":$(setting COMPOSE_FILE):" in *:docker-compose.picker.yml:*) ;; *) return 1 ;; esac; }
helper_is_fine() { cmp -s "$DIR/install.sh" "$HELPER_FILE" && systemctl is-active --quiet static-drives.socket; }
# Could the plan's sudo steps be done? Without a person to type a password, only when it needs none.
can_sudo() { [ "$(id -u)" -eq 0 ] || { have sudo && { $ASK || sudo -n true 2>/dev/null; }; }; }

# The account Static runs as, which has to be able to read the drive and write in its Static folder.
owner_ids() {
  [ -z "$OWNER" ] || return 0
  OWNER=$(setting PUID); GROUP=$(setting PGID)
  if [ -z "$OWNER" ]; then if [ "$(id -u)" -eq 0 ]; then OWNER=1000; else OWNER=$(id -u); fi; fi
  if [ -z "$GROUP" ]; then if [ "$(id -u)" -eq 0 ]; then GROUP=1000; else GROUP=$(id -g); fi; fi
  # Both end up in files that root reads.
  case $OWNER$GROUP in *[!0-9]*) die "PUID and PGID in $DIR/.env have to be plain numbers, such as 1000." ;; esac
}

# as_owner FOLDER TEST: as that account, and from inside the folder. Only root can walk into static-real, and Static's
# containers don't walk there either: Docker hands them the folder itself.
as_owner() {
  # shellcheck disable=SC2016  # the inner shell fills these in
  as_root sh -c 'cd "$1" && exec setpriv --reuid="$2" --regid="$3" --clear-groups sh -c "$4"' sh "$1" "$OWNER" "$GROUP" "$2"
}

NEWLINE='
'
# mount_unit WHERE WHAT TYPE OPTIONS "UNITS IT NEEDS" "UNITS THAT BRING IT BACK" [CONDITION]: writes one mount unit.
# LazyUnmount: the drive can be pulled out while a film plays, and has to come back when it's plugged in again.
mount_unit() {
  case $* in *"$NEWLINE"*) die "A name on the drive $DRIVE has a line break in it, so Static can't use the drive." ;; esac
  unit=$(unit_for mount "$1")
  if [ -e "$UNITS/$unit" ] && ! grep -qxF "$OURS" "$UNITS/$unit"; then
    die "$UNITS/$unit already exists and isn't Static's, so it was left alone."
  fi
  as_root tee "$UNITS/$unit" >/dev/null <<UNIT
$OURS
[Unit]
Description=Static: $1
DefaultDependencies=no
BindsTo=$5
After=$5
Conflicts=umount.target
Before=umount.target
${7:-}

[Mount]
What=$2
Where=$1
Type=$3
Options=$4,nosuid,nodev,noexec,nofail
LazyUnmount=yes

[Install]
WantedBy=$6
UNIT
  as_root chmod 644 "$UNITS/$unit"
}

# A name in /etc only means something with its folders there; the modes don't depend on this account's umask.
drive_folders() {
  as_root mkdir -p "$ROOT/srv/static-real" "$ROOT/srv/static-drives" "$ROOT/srv/static-saves"
  # Only Static's own group comes in: exFAT and NTFS know no owners, so this keeps other accounts out of the films.
  as_root chown "0:$GROUP" "$ROOT/srv/static-drives" "$ROOT/srv/static-saves"
  as_root chmod 750 "$ROOT/srv/static-drives" "$ROOT/srv/static-saves"
  as_root chmod 700 "$ROOT/srv/static-real"
}

connect_drive() {
  owner_ids
  if [ ! -e "$UNITS/$(unit_for mount "$ROOT/srv/static-drives/$DRIVE")" ]; then
    disconnect_drives  # what an earlier try with another drive left behind
    UNDO=true
  fi
  if [ -n "$PLACE" ] && ! $BY_SYSTEM; then
    as_root umount "$DEVICE" 2>/dev/null || die "The drive $DRIVE is in use at $PLACE. Close what uses it, then run this again. Nothing was changed."
  fi
  drive_folders
  device=$(unit_for device "/dev/disk/by-uuid/$ID")
  if $BY_SYSTEM; then
    base=$PLACE
    base_unit=$(unit_for mount "$PLACE")
  else
    base=$ROOT/srv/static-real/$DRIVE
    case $FORMAT in
      ntfs|exfat) options="uid=$OWNER,gid=$GROUP,umask=027" ;;
      ext*) options=rw,errors=remount-ro ;;  # a drive can ask to stop the whole computer when it finds a fault in itself
      *) options=rw ;;
    esac
    mount_unit "$base" "/dev/disk/by-uuid/$ID" "$(driver_for "$FORMAT")" "$options" "$device" "$device"
    base_unit=$unit
    as_root systemctl daemon-reload
    if ! as_root systemctl enable "$base_unit" >/dev/null 2>&1 || ! as_root systemctl start "$base_unit" >/dev/null 2>&1; then
      if [ "$FORMAT" = ntfs ]; then
        die "The drive $DRIVE couldn't be connected. Windows may have left it half open, or it was pulled out while in use: connect it to Windows, let Windows check it if it asks to, choose Shut down there (not Sleep), then run this again."
      fi
      die "The drive $DRIVE couldn't be connected. It may need a repair: sudo fsck $DEVICE shows what is wrong. Nothing on it was changed."
    fi
  fi
  check_drive
  # Both views come back with the drive: after a restart, and when it's unplugged and plugged in again.
  # A bind mount is writable for a moment before "ro" takes hold, and a running container keeps it that way. So the
  # drive is made read-only where no container looks, and what containers see is made from that.
  mount_unit "$ROOT/srv/static-real/$DRIVE.ro" "$base" none bind,ro "$base_unit" "$base_unit $device"
  views=$unit
  mount_unit "$ROOT/srv/static-drives/$DRIVE" "$ROOT/srv/static-real/$DRIVE.ro" none bind,ro "$views" "$views $base_unit $device"
  views="$views $unit"
  # Whoever owns the drive could turn Static into a link later, and a mount would follow it out of the drive.
  mount_unit "$ROOT/srv/static-saves/Static" "$base/Static" none bind,rw "$base_unit" "$base_unit $device" \
    "ConditionPathIsSymbolicLink=!$base/Static"
  as_root systemctl daemon-reload
  # shellcheck disable=SC2086  # three unit names
  as_root systemctl enable $views "$unit" >/dev/null 2>&1 && as_root systemctl restart $views "$unit" \
    || die "The drive $DRIVE couldn't be connected for Static. Nothing on it was removed."
  UNDO=false
  say "Connected the drive $DRIVE. How to unplug it safely: docs/SETUP.md, \"Unplugging the drive\"."
}

# Looks at the drive once it's connected, and makes the one folder that is Static's.
check_drive() {
  if as_root test -e "$base/Windows/System32" || as_root test -e "$base/etc/os-release" || as_root test -e "$base/usr/lib/os-release"; then
    die "The drive $DRIVE has a Windows or Linux system on it, so Static leaves it alone. Choose another drive."
  fi
  # A drive of films is often nearly full, and Static itself goes on this computer's own disk. So only a drive with no
  # room for Static's folder is refused; on the others the films play, and app/diskguard.py stops downloads in time.
  space=$(as_root df -Pm "$base" | awk 'NR == 2 { print int($4) }')
  if [ "${space:-0}" -lt "$MIN_DRIVE_MB" ]; then die "The drive $DRIVE is full. Make some room on it, or choose another drive, then run this again."; fi
  if [ "$space" -lt $((MIN_FREE_GB * 1024)) ]; then
    say "The drive $DRIVE is nearly full. The films on it will play; make room on it before you add more."
  fi
  as_owner "$base" 'test -r . && test -x .' \
    || die "The drive $DRIVE belongs to another account, which doesn't let Static (account number $OWNER) read it. Static never changes that itself."
  if as_root test -L "$base/Static"; then die "The folder Static on the drive $DRIVE is a link to somewhere else. Rename it, then run this again."; fi
  if as_root test -e "$base/Static"; then
    as_owner "$base" 'test -d Static && test -w Static && test -x Static' \
      || die "The drive $DRIVE already has something called Static that Static (account number $OWNER) can't write in. Rename it, then run this again."
  else
    # Static makes it when it may. Root does only where that account can't write, so nobody can put a link in its place
    # while root works on it; and root never follows one.
    as_owner "$base" 'mkdir -m 755 Static 2>/dev/null' \
      || { as_root mkdir -m 755 "$base/Static" && as_root chown -h "$OWNER:$GROUP" "$base/Static"; } \
      || die "The drive $DRIVE can only be read, not written. If it has a lock switch, open it. If it comes from Windows, choose Shut down there first (not Sleep)."
    if ! as_owner "$base" 'test -w Static'; then
      as_root rmdir "$base/Static"
      die "Static (account number $OWNER) can't write on the drive $DRIVE. If /etc/fstab connects it, its options there decide who may."
    fi
  fi
}

# Takes away our mount units and the empty folders they used, and nothing else.
disconnect_drives() {
  gone=false
  for kind in drives saves real; do
    each=$(unit_for mount "$ROOT/srv/static-$kind")
    for file in "$UNITS/${each%.mount}"-*.mount; do
      if [ ! -f "$file" ] || ! grep -qxF "$OURS" "$file"; then continue; fi
      where=$(sed -n 's/^Where=//p' "$file")
      as_root systemctl disable --now "${file##*/}" >/dev/null 2>&1 || true
      as_root rm -f "$file"
      as_root systemctl reset-failed "${file##*/}" >/dev/null 2>&1 || true
      as_root rmdir "$where" 2>/dev/null || true
      gone=true
    done
  done
  if $gone; then
    as_root systemctl daemon-reload
    # With docker-compose.picker.yml, running containers hold these folders: a new one with the same name wouldn't
    # reach them.
    [ -d "$ROOT/srv/static-helper" ] || no_folders
  fi
}
no_folders() {
  for each in static-drives static-saves static-real static-helper; do as_root rmdir "$ROOT/srv/$each" 2>/dev/null || true; done
}

# --- the set-up page's drive list -----------------------------------------------------------------------------------
# The app runs without any rights over this computer, so it can't connect a drive. It may ask this helper, through a
# socket only its account can open. The helper is this same file, as a copy only root can change, started by systemd for
# one question at a time. It reads one line, "list" or "use ID", and nothing else can be said to it: no folder, no
# name, no option. An ID counts only when the helper finds that drive itself, among those it would offer in a terminal.
# It connects one drive, once: after that, "use" is refused until --uninstall. It never talks to Docker.
# It isn't there for good either: static-drives-off.service takes it away once a drive is connected, and 24 hours after
# it was installed in any case, also when the computer was off at that moment.

# The words that say why something didn't work go back to the page, on one line. OWED: the page asked something it may
# ask, and has no answer yet.
drive_helper() {
  case $1$2 in *[!0-9]*) exit 2 ;; esac
  OWNER=$1 GROUP=$2 DIR=/nonexistent INSTALL_DOCKER=true DOCKER=docker
  say() { :; }
  die() {
    OWED=false
    if $UNDO; then UNDO=false; disconnect_drives; fi
    printf 'sorry|%s\n' "$(printf '%s' "$*" | tr '\n|' '  ' | sed 's/run this again/try again/')"
    exit 1
  }
  asked=$(timeout 5 head -n 1) || exit 2  # whoever says nothing doesn't keep the others waiting
  connected=$(connected_drive)
  case $asked in
    list)
      OWED=true
      if [ -n "$connected" ]; then all_done "$connected"; return; fi
      look_at_drives
      if [ -n "$NO_DRIVES" ]; then echo "because|$NO_DRIVES"; fi
      printf '%s\n' "$DRIVES" | awk -F '|' '$1 == "ok" { print "ok|" $2 "|" $4 "|" $5 "|" $6 "|" $7 } $1 == "no" { print "no|" $2 "|" $6 "|" $7 }'
      echo end
      OWED=false ;;
    "use "*)
      wanted=${asked#use }
      case $wanted in ''|*[!A-Za-z0-9-]*) exit 2 ;; esac
      [ "${#wanted}" -le 64 ] || exit 2
      OWED=true
      if [ -n "$connected" ]; then  # by its ID: another drive can carry the same name
        [ "$wanted" = "$(connected_id)" ] || die "Static already keeps films on the drive $connected, and can't move them yet."
        if findmnt "$ROOT/srv/static-saves/Static" >/dev/null 2>&1; then all_done "$connected"; return; fi
      fi
      look_at_drives
      [ -z "$NO_DRIVES" ] || die "Static can't use another drive here: $NO_DRIVES."
      line=$(usable_drives | awk -F '|' -v id="$wanted" '$4 == id')
      [ -n "$line" ] || die "That drive isn't here any more, or can't be used now. Plug it in, then look at the list again."
      choose_drive "$line"
      connect_drive
      all_done "$DRIVE" ;;
    *) exit 2 ;;
  esac
}
# The answer first: what comes next waits until this process has ended.
all_done() { echo "in|$1"; echo end; OWED=false; systemctl start --no-block static-drives-off.service >/dev/null 2>&1 || true; }

# However it ends, the page gets words, and no drive stays half connected.
helper_ends() {
  code=$?
  main_shell || exit "$code"
  tidy || true
  if $OWED; then echo "sorry|Something went wrong on this computer. Try again."; fi
  exit "$code"
}

# What docker-compose.picker.yml hands to the containers. They don't start without these, helper or not.
picker_folders() {
  owner_ids
  drive_folders
  as_root mkdir -p "$ROOT/srv/static-helper"
  as_root chown 0:0 "$ROOT/srv/static-helper"
  as_root chmod 755 "$ROOT/srv/static-helper"
}

# Everything it needs, and the folders the containers hold on to. The app's account comes from here, not from a file
# that account can change later. A later run of install.sh doesn't give it more time; --offer-drives does.
install_helper() {
  for each in $HELPER_UNITS; do
    if [ -e "$UNITS/$each" ] && ! grep -qxF "$OURS" "$UNITS/$each"; then
      die "$UNITS/$each already exists and isn't Static's, so it was left alone. Run this again with --drive none."
    fi
  done
  picker_folders
  as_root mkdir -p "${HELPER_FILE%/*}"
  as_root chmod 755 "${HELPER_FILE%/*}"
  ends=
  $OFFER || ends=$(sed -n 's/^OnCalendar=//p' "$UNITS/static-drives-off.timer" 2>/dev/null) || ends=
  [ -n "$ends" ] || ends=$(date -u -d "@$(($(date +%s) + 86400))" '+%Y-%m-%d %H:%M:%S UTC')
  as_root cp "$DIR/install.sh" "$HELPER_FILE.new"
  as_root chown 0:0 "$HELPER_FILE.new"
  as_root chmod 644 "$HELPER_FILE.new"
  as_root mv "$HELPER_FILE.new" "$HELPER_FILE"
  as_root tee "$UNITS/static-drives.socket" >/dev/null <<UNIT
$OURS
[Unit]
Description=Static: the set-up page asks here which drives there are

[Socket]
ListenStream=$ROOT/srv/static-helper/drives.sock
SocketMode=0600
ExecStartPost=/bin/chown $OWNER:$GROUP $ROOT/srv/static-helper/drives.sock
Accept=yes
MaxConnections=1

[Install]
WantedBy=sockets.target
UNIT
  # Nothing here may give the service its own view of the mounts (ProtectSystem, PrivateTmp and their like do): it has
  # to close a drive where the desktop opened it.
  as_root tee "$UNITS/static-drives@.service" >/dev/null <<UNIT
$OURS
[Unit]
Description=Static: list the drives, or connect the chosen one
CollectMode=inactive-or-failed

[Service]
ExecStart=/bin/sh $HELPER_FILE --drive-helper $OWNER $GROUP
StandardInput=socket
StandardOutput=socket
StandardError=journal
Environment=LC_ALL=C PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
UMask=0022
RuntimeMaxSec=120
TasksMax=64
MemoryMax=256M
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_SYS_ADMIN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_CHOWN CAP_FOWNER CAP_SETUID CAP_SETGID
RestrictAddressFamilies=AF_UNIX AF_NETLINK
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
UNIT
  as_root tee "$UNITS/static-drives-off.service" >/dev/null <<UNIT
$OURS
[Unit]
Description=Static: take away the set-up page's drive list
CollectMode=inactive-or-failed

[Service]
Type=oneshot
ExecStart=/bin/sh $HELPER_FILE --drive-helper-off
Environment=LC_ALL=C PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX
UNIT
  # Persistent: a computer that was off at that moment does it at its next start. OnActiveSec: a clock that was wrong
  # today can't put it off for years.
  as_root tee "$UNITS/static-drives-off.timer" >/dev/null <<UNIT
$OURS
[Unit]
Description=Static: the set-up page's drive list ends after 24 hours

[Timer]
OnCalendar=$ends
OnActiveSec=1d
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  for each in $HELPER_UNITS; do as_root chmod 644 "$UNITS/$each"; done
  as_root systemctl daemon-reload
  # The end first: the list never runs without one.
  as_root systemctl enable static-drives-off.timer static-drives.socket >/dev/null 2>&1 \
    && as_root systemctl restart static-drives-off.timer && as_root systemctl restart static-drives.socket \
    || die "The set-up page's drive list couldn't be started. Run this again with --drive none to leave it out."
}

# --uninstall does this, and static-drives-off.service. /srv/static-helper stays for the containers (see no_folders).
remove_helper() {
  if ! grep -qsxF "$OURS" "$UNITS/static-drives.socket"; then return 0; fi
  for each in static-drives.socket static-drives-off.timer; do  # one by one: a missing one would keep the other
    as_root systemctl disable --now "$each" >/dev/null 2>&1 || true
  done
  # It could be connecting a drive just now: that ends by itself, within two minutes.
  tries=130
  while [ "$tries" -gt 0 ] && systemctl is-active --quiet 'static-drives@*.service'; do sleep 1; tries=$((tries - 1)); done
  as_root systemctl stop 'static-drives@*.service' >/dev/null 2>&1 || true
  as_root rm -f "$HELPER_FILE" "$ROOT/srv/static-helper/drives.sock" "$ROOT/var/lib/systemd/timers/stamp-static-drives-off.timer"
  for each in $HELPER_UNITS; do as_root rm -f "$UNITS/$each"; done  # the socket last: while it is there, this isn't done yet
  as_root rmdir "${HELPER_FILE%/*}" 2>/dev/null || true
  as_root systemctl daemon-reload
}

offer_drives() {
  is_static "$DIR" || die "There is no Static in $DIR. Say where it is with --dir PATH. Nothing was changed."
  if [ "$DOCKER" = docker ] && ! $INSTALL_DOCKER; then check_other_static; fi
  kept=$(kept_drive)
  [ -z "$kept" ] || die "This Static already keeps its films on the drive $kept, and can't move them yet. Nothing was changed."
  look_at_drives
  [ -z "$NO_DRIVES" ] || die "Static can't use another drive here: $NO_DRIVES. Nothing was changed."
  if ! uses_helper; then
    files=$(setting COMPOSE_FILE)
    say "The set-up page was left out of choosing a drive here. To change that, put this line in $DIR/.env:"
    say "  COMPOSE_FILE=${files:-docker-compose.yml}:docker-compose.picker.yml"
    die "Then run: sh $DIR/install.sh. Nothing was changed."
  fi
  [ -d "$ROOT/srv/static-helper" ] || die "Static isn't set up on this computer now. Start it with: sh $DIR/install.sh. Its set-up page offers the drives then. Nothing was changed."
  say "This lets the set-up page offer this computer's drives for 24 hours, or until one is connected (uses sudo)."
  if $DRY; then say "Nothing was changed (--dry-run)."; return; fi
  HELPER=true OFFER=true
  sudo_ready
  install_helper
  say "Done. Open Static in the browser as its administrator. If the set-up page doesn't open by itself, press"
  say "\"Run setup again\" in Settings. It offers the drives only while Static hasn't downloaded anything yet."
}

# --- looking, nothing changed ---------------------------------------------------------------------------------------

find_folder() {
  here=$(pwd -P)
  if [ -z "$DIR" ]; then
    own=
    case $0 in */install.sh|install.sh) own=$(cd "$(dirname "$0")" && pwd -P) ;; esac
    if [ -n "$own" ] && is_static "$own"; then DIR=$own
    elif is_static "$here"; then DIR=$here
    else DIR=$HOME/clearstream; fi
  fi
  case $DIR in /*) ;; *) DIR=$here/$DIR ;; esac
  if [ -d "$DIR" ]; then DIR=$(cd "$DIR" && pwd -P); fi
  if is_static "$DIR"; then GET=false
  elif [ -e "$DIR" ] && { [ ! -d "$DIR" ] || [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; }; then
    die "$DIR already exists and isn't Static. Choose another place with --dir PATH. Nothing was changed."
  else GET=true; fi
}

# Which Docker is here: sets DOCKER ("docker" or "sudo docker"), INSTALL_DOCKER and INSTALL_COMPOSE.
find_docker() {
  DOCKER=docker INSTALL_DOCKER=false INSTALL_COMPOSE=false
  if ! have docker; then
    [ "$(uname -s)" = Linux ] || die "Static needs Docker. Install Docker Desktop from https://docs.docker.com/get-started/get-docker/, open it once, then run this again."
    INSTALL_DOCKER=true
    [ "$(id -u)" -eq 0 ] || DOCKER="sudo docker"
    return
  fi
  if ! compose=$(docker compose version --short 2>/dev/null); then INSTALL_COMPOSE=true
  elif ! at_least "$MIN_COMPOSE" "$compose"; then
    die "Static needs Docker Compose $MIN_COMPOSE or newer, and this computer has $compose. Update Docker (https://docs.docker.com/engine/install/), then run this again. Nothing was changed."
  fi
  if ! problem=$(docker version --format '{{.Server.Version}}' 2>&1); then
    case $problem in
      *"permission denied"*) DOCKER="sudo docker" ;;
      *) die "Docker is installed but isn't running. Start it (on Linux: sudo systemctl start docker), then run this again. Nothing was changed." ;;
    esac
  fi
}

# Another Static on this computer: starting this one would take over its containers. Only an install made from this
# same folder, with its own Compose file, is ours to start again.
check_other_static() {
  mine="$DIR/docker-compose.yml"
  by_project=$(dock ps -aq --filter label=com.docker.compose.project=clearstream) || die "Docker didn't answer. Start it, then run this again."
  by_name=$(dock ps -aq --filter 'name=^/?clearstream-app$')
  for id in $by_project $by_name; do
    files=$(dock inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$id")
    others=$(printf '%s\n' "${files#"$mine"}" | tr ',' '\n' | grep -vxF -e "$DIR/docker-compose.drive.yml" \
      -e "$DIR/docker-compose.picker.yml" -e "$DIR/docker-compose.override.yml" | tr -d '\n') || true
    case $files:$others in
      "$mine:"|"$mine,"*:) ;;
      *) die "Another Static is already set up on this computer, so this one wasn't started. Update that one the way it was installed." ;;
    esac
  done
}

check_password_file() {
  [ -f "$PASSWORD_FILE" ] && [ -r "$PASSWORD_FILE" ] || die "Can't read the password file $PASSWORD_FILE. Nothing was changed."
  # shellcheck disable=SC2012  # one named file, and only its permission letters are read
  case $(ls -ldL "$PASSWORD_FILE" | cut -c5-10) in
    ------) ;;
    *) die "Other accounts can read $PASSWORD_FILE. Run: chmod 600 $PASSWORD_FILE. Nothing was changed." ;;
  esac
  [ "$(head -n 1 "$PASSWORD_FILE" | tr -d '\r\n' | wc -m)" -ge "$MIN_PASSWORD" ] \
    || die "The password must have $MIN_PASSWORD characters or more. Nothing was changed."
}

check_space() {
  for place in "$DIR" /var; do
    space=$(free_gb "$place")
    if [ -n "$space" ] && [ "$space" -lt "$MIN_FREE_GB" ]; then
      die "Static needs about $MIN_FREE_GB GB free, and the disk with $place has $space GB. Nothing was changed."
    fi
  done
}

ask_home() {
  [ -z "$HOME_NETWORK" ] || return 0
  HOME_NETWORK=no
  if $ASK && [ ! -e "$DIR/.env" ] && ! on_the_internet; then
    say "Should phones and TVs on your home network be able to open Static?"
    say "Yes is fine on your own Wi-Fi. Say no on a rented server or a network you share with strangers: what goes"
    say "between Static and your devices isn't encrypted."
    if ask "Home network? [y/N]" n; then HOME_NETWORK=yes; fi
    say ""
  fi
}

print_plan() {
  say "This will:"
  if $INSTALL_DOCKER; then
    say "  - install Docker: this downloads Docker's own script from https://get.docker.com and runs it as administrator"
    say "    (you can install Docker yourself first instead: https://docs.docker.com/engine/install/)"
  fi
  if $INSTALL_COMPOSE; then say "  - install Docker Compose from your system's packages (uses sudo)"; fi
  if $INSTALL_GIT; then say "  - install Git from your system's packages (uses sudo)"; fi
  if $GET; then say "  - put Static in $DIR"; else say "  - use the Static that is already in $DIR"; fi
  if [ "$DOCKER" = "sudo docker" ]; then say "  - run Docker with sudo, because this account can't use it directly"; fi
  if [ "$(id -u)" -eq 0 ] && [ -z "$(setting PUID)" ]; then
    say "  - run Static as account number 1000, not as root; PUID and PGID in .env change that"
  fi
  if $GET; then say "  - build and start Static, which takes a few minutes"; else say "  - start Static, building only what changed"; fi
  if [ -e "$DIR/.env" ]; then say "  - keep your settings file $DIR/.env as it is"
  elif [ "$HOME_NETWORK" = yes ]; then say "  - let devices on your home network open it"
  else say "  - let only this computer open it"; fi
  if [ -n "$DRIVE" ]; then
    say "  - keep films on the drive $DRIVE, in a folder called Static, and never change anything else on it"
    if $BY_SYSTEM; then say "  - use the drive where your system already connects it, $PLACE (uses sudo)"
    else say "  - connect the drive now and every time this computer starts (uses sudo)"; fi
    if [ -n "$PLACE" ] && ! $BY_SYSTEM; then
      say "  - unmount it from the desktop first: it goes away at $PLACE, and Static opens it in a place of its own"
    fi
  elif [ -n "$(kept_drive)" ]; then say "  - keep films on the drive $(kept_drive), as before"
  else
    own=$(free_gb "$DIR")
    say "  - keep films on this computer's own disk, which has ${own:-?} GB free"
    if ! $ASK && [ -n "$(usable_drives)" ]; then say "    (or on another drive, with --drive NAME: $(drive_names))"; fi
  fi
  if $HELPER; then
    say "  - add a small system service that lets the set-up page list this computer's drives and connect one you choose"
    say "    there. It removes itself once a drive is connected, or after 24 hours (uses sudo; --drive none leaves it out)"
  elif $FOLDERS; then say "  - make the folders in /srv that Static uses for its drive again (uses sudo)"; fi
  if [ -n "$PASSWORD_FILE" ]; then say "  - create the administrator's account with the password in $PASSWORD_FILE"; fi
  say "Nothing is opened to the internet."
}

# --- doing ----------------------------------------------------------------------------------------------------------

sudo_ready() {
  [ "$(id -u)" -ne 0 ] || return 0
  $INSTALL_DOCKER || $INSTALL_COMPOSE || $INSTALL_GIT || [ "$DOCKER" = "sudo docker" ] || [ -n "$DRIVE" ] || $HELPER || $FOLDERS || $REMOVE || return 0
  have sudo || die "This needs administrator rights, and sudo isn't installed. Ask the computer's administrator. Nothing was changed."
  # First without a password: `sudo -v` asks a cloud machine's account for one it never had.
  if sudo -n true 2>/dev/null; then return 0; fi
  if [ -t 0 ]; then sudo -v || die "sudo refused. Nothing was changed."
  else die "This needs sudo, which wants a password here. Run it in a terminal. Nothing was changed."; fi
}

packages() {
  if have apt-get; then
    as_root apt-get update -qq && as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
  elif have dnf; then as_root dnf install -y -q "$@"
  else return 1; fi
}

# A child of this shell can run its traps too, if a signal reaches it in its first instant. $$ is the installer's own
# number in every child as well; the parent of a new process is the shell really asking.
main_shell() { [ "$(exec sh -c 'echo "$PPID"')" = "$$" ]; }

# Only KILL always ends a child that has just started: dash and bash can lose any other signal in that instant, and the
# wait for it then never ends.
stop_dots() {
  if [ -z "${DOTS:-}" ]; then return 0; fi
  { kill -9 "$DOTS"; wait "$DOTS"; } 2>/dev/null || true
  DOTS=
}

# quietly WORDS command...: one calm line, dots while it runs, and the output only if it fails.
quietly() {
  words=$1; shift
  printf '%s' "$words"
  LOG=$(mktemp "${TMPDIR:-/tmp}/static-install.XXXXXX")
  DOTS=
  # They also stop by themselves once the installer is gone.
  if [ -t 1 ]; then ( while sleep 3 && kill -0 $$ 2>/dev/null; do printf .; done ) & DOTS=$!; fi
  code=0
  "$@" >"$LOG" 2>&1 || code=$?
  stop_dots
  if [ "$code" -ne 0 ]; then
    printf '\n\nThat did not work. The last lines were:\n' >&2
    tail -n 20 "$LOG" | without_token >&2
    printf '\nAll of it is in %s\n' "$LOG" >&2
    LOG=
    return 1
  fi
  printf ' done.\n'
  rm -f "$LOG"; LOG=
}

# The app's log holds the one-time set-up token on a new install, so no log line with it is ever shown.
without_token() { grep -vi token || true; }

tidy() {
  main_shell || return 0
  if ${UNDO:-false}; then UNDO=false; disconnect_drives; fi
  stop_dots
  if [ -n "${LOG:-}" ]; then rm -f "$LOG"; fi
  if [ -n "${SCRIPT:-}" ]; then rm -f "$SCRIPT"; fi
}

install_docker() {
  SCRIPT=$(mktemp "${TMPDIR:-/tmp}/get-docker.XXXXXX")
  if have curl; then curl -fsSL https://get.docker.com -o "$SCRIPT"
  elif have wget; then wget -qO "$SCRIPT" https://get.docker.com
  else die "Static needs curl or wget to get Docker. Install one, then run this again."; fi \
    || die "Couldn't get Docker's script from https://get.docker.com. Check the internet connection, then run this again."
  quietly "Installing Docker" as_root sh "$SCRIPT" \
    || die "Docker couldn't be installed. Follow https://docs.docker.com/engine/install/, then run this again."
  rm -f "$SCRIPT"; SCRIPT=
}

install_compose() {
  name=docker-compose-v2
  if have dnf || { have dpkg && dpkg -s docker-ce >/dev/null 2>&1; }; then name=docker-compose-plugin; fi
  quietly "Installing Docker Compose" packages "$name" \
    || die "Docker Compose couldn't be installed. Follow https://docs.docker.com/compose/install/linux/, then run this again."
}

# Only what differs from the defaults is written, and only when there is no .env yet.
write_settings() {
  web=8000 tv=8001 lines=
  running=$(dock ps -q --filter 'name=^/?clearstream-app$')
  if [ -z "$running" ]; then web=$(free_port 8000); tv=$(free_port 8001); fi
  if [ -e "$DIR/.env" ] || [ -L "$DIR/.env" ]; then
    if [ "$HOME_NETWORK" = yes ] && ! grep -q '^CLEARSTREAM_BIND=0.0.0.0' "$DIR/.env"; then
      say "Your settings file was left as it is. To let your home network open Static, add this line to $DIR/.env and run this again:"
      say "  CLEARSTREAM_BIND=0.0.0.0"
    fi
    return
  fi
  lines="CLEARSTREAM_SETUP_LINK_IN_LOG=false$NEWLINE"  # finish() shows a link of its own, that ends after an hour
  if [ "$(uname -s)" = Linux ] && [ "$(id -u)" -ne 0 ] && { [ "$(id -u)" -ne 1000 ] || [ "$(id -g)" -ne 1000 ]; }; then
    lines="${lines}PUID=$(id -u)${NEWLINE}PGID=$(id -g)${NEWLINE}"
  fi
  if [ "$HOME_NETWORK" = yes ]; then lines="${lines}CLEARSTREAM_BIND=0.0.0.0${NEWLINE}"; fi
  if [ "$web" != 8000 ]; then lines="${lines}CLEARSTREAM_PORT=$web${NEWLINE}"; say "Port 8000 is in use, so Static will use $web."; fi
  if [ "$tv" != 8001 ]; then lines="${lines}CLEARSTREAM_LAN_PORT=$tv${NEWLINE}"; fi
  if [ -n "$DRIVE" ]; then
    files=docker-compose.yml:docker-compose.drive.yml
    if [ -e "$DIR/docker-compose.override.yml" ]; then files=$files:docker-compose.override.yml; fi
    lines="${lines}COMPOSE_FILE=$files${NEWLINE}STATIC_DRIVE=$DRIVE${NEWLINE}STATIC_DRIVE_ID=$ID${NEWLINE}"
  elif $HELPER; then
    files=docker-compose.yml:docker-compose.picker.yml
    if [ -e "$DIR/docker-compose.override.yml" ]; then files=$files:docker-compose.override.yml; fi
    lines="${lines}COMPOSE_FILE=$files${NEWLINE}"
  fi
  # noclobber: a file that appeared meanwhile is never overwritten
  ( umask 077; set -C; printf '# Made by install.sh. docs/SETUP.md explains the settings.\n%s' "$lines" >"$DIR/.env" ) \
    || die "Couldn't create $DIR/.env."
}

compose() { ( cd "$DIR" && dock compose "$@" ); }

wait_until_ready() {
  printf 'Waiting for Static to be ready'
  tries=0
  until [ "$(dock inspect -f '{{.State.Health.Status}}' clearstream-app 2>/dev/null || true)" = healthy ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 60 ]; then
      printf '\n\nStatic started but did not become ready. The last lines of its log:\n' >&2
      compose logs --no-log-prefix --tail 20 app 2>&1 | without_token >&2
      die "Run this again to retry, or ask for help: https://github.com/Vladimir-0001/clearstream/discussions/categories/q-a"
    fi
    if [ -t 1 ]; then printf .; fi
    sleep 3
  done
  printf ' done.\n'
}

# Where it listens, from Docker itself: sets PORT and AT_HOME.
read_address() {
  address=$(compose port app 8000 2>/dev/null | head -n 1)
  PORT=${address##*:}; PORT=${PORT:-8000}
  AT_HOME=false
  case $address in 127.*|'[::1]'*|'') ;; *) AT_HOME=true; HOME_ADDRESS=$(home_address) ;; esac
}

needs_account() { compose exec -T app test -f /config/bootstrap-token </dev/null >/dev/null 2>&1; }

# The password goes in on standard input and the token stays inside the container, so neither shows in a process list
# or in this output.
create_account() {
  head -n 1 "$PASSWORD_FILE" | tr -d '\r\n' | compose exec -T app python -c '
import json, pathlib, sys, urllib.error, urllib.request
body = json.dumps({"bootstrap_token": pathlib.Path("/config/bootstrap-token").read_text().strip(),
                   "password": sys.stdin.read()}).encode()
ask = urllib.request.Request("http://127.0.0.1:8000/api/auth/setup", body, {"Content-Type": "application/json"})
try:
    print(json.load(urllib.request.urlopen(ask, timeout=60))["username"])
except urllib.error.HTTPError as refused:
    sys.exit("Static answered %s" % refused.code)
'
}

print_link() {
  token=$(compose exec -T app python -m app.cli setup-link </dev/null 2>/dev/null | tr -d '\r\n')
  [ -n "$token" ] || die "Static is running, but it couldn't make a set-up link. To try again: sh $DIR/install.sh --setup-link"
  say ""
  say "Create your account here. The link works once and for one hour, so keep it to yourself:"
  say ""
  if [ -n "${SSH_CONNECTION:-}" ] && ! { $AT_HOME && [ -n "$HOME_ADDRESS" ]; }; then
    # shellcheck disable=SC2086  # four fields: their address and port, this computer's address and port
    set -- $SSH_CONNECTION
    say "  1. On the computer in front of you, run:   ssh -L $PORT:localhost:$PORT $(id -un)@${3:-this-server}"
    say "  2. Keep that open, and open this there:    http://localhost:$PORT/#/setup?token=$token"
  elif [ -n "${SSH_CONNECTION:-}" ]; then
    say "  http://$HOME_ADDRESS:$PORT/#/setup?token=$token"
  else
    say "  http://localhost:$PORT/#/setup?token=$token"
    if $AT_HOME && [ -n "$HOME_ADDRESS" ]; then
      say ""
      say "Or from another device at home: http://$HOME_ADDRESS:$PORT/#/setup?token=$token"
    fi
  fi
}

finish() {
  read_address
  say ""
  say "Static is running at http://localhost:$PORT"
  if $AT_HOME && [ -n "$HOME_ADDRESS" ]; then say "On your home network: http://$HOME_ADDRESS:$PORT"; fi
  if ! needs_account; then
    say "The account already exists. Sign in there."
  elif [ -n "$PASSWORD_FILE" ]; then
    name=$(create_account) || die "Static is running, but the account couldn't be created. Run this again."
    say "The account is ready. User name: $name. The password is the one in $PASSWORD_FILE."
  elif [ -t 1 ]; then
    print_link
  else
    say "It has no account yet. The owner makes one with a link that works once. To see the link, run this in a terminal:"
    say "  sh $DIR/install.sh --setup-link"
  fi
  say ""
  say "To stop it:  cd $DIR && $DOCKER compose stop"
}

setup_link() {
  [ -t 1 ] || die "The set-up link is a secret, so it's only shown in a terminal."
  is_static "$DIR" || die "There is no Static in $DIR. Say where it is with --dir PATH."
  [ -n "$(dock ps -q --filter 'name=^/?clearstream-app$')" ] || die "Static isn't running. Run install.sh to start it."
  read_address
  needs_account || die "The account already exists. Sign in at http://localhost:$PORT"
  print_link
}

uninstall() {
  is_static "$DIR" || die "There is no Static in $DIR. Say where it is with --dir PATH. Nothing was changed."
  if [ "$DOCKER" = docker ] && ! $INSTALL_DOCKER; then check_other_static; fi
  kept=$(kept_drive)
  say "This will:"
  say "  - stop Static and remove its containers"
  say "  - disconnect Static from its drive and take away the set-up page's drive list, if it has them (uses sudo)"
  say "It keeps your account and settings in $DIR$(if [ -n "$kept" ]; then echo ", and every film on the drive $kept"; else echo ", with every film in it"; fi)."
  if $DRY; then say ""; say "Nothing was changed (--dry-run)."; return; fi
  if $ASK; then
    say ""
    ask "Go ahead? [y/N]" n || die "Nothing was changed."
  elif ! $YES; then
    say ""; say "Nothing was changed. Add --yes to go ahead."
    exit 2
  fi
  say ""
  sudo_ready
  if ! $INSTALL_DOCKER; then
    check_other_static
    # By the project's name, from a folder without a Compose file: that includes parts that are switched off in .env now.
    ( cd / && unset COMPOSE_FILE && quietly "Stopping Static" dock compose -p clearstream down ) || die "Static couldn't be stopped, so nothing else was changed."
  fi
  if have systemd-escape; then
    remove_helper
    connected=$(connected_drive)  # after the helper is gone, so it can't connect one meanwhile
    if [ -n "$connected" ]; then write_drive_id "$(connected_id)"; fi
    disconnect_drives
    no_folders
  fi
  say "Static is uninstalled. Your account and settings are still in $DIR."
  if [ -n "$kept" ]; then say "Your films are still on the drive $kept, in the folder Static. Wait a few seconds before you unplug it."; fi
  say "To start it again: sh $DIR/install.sh"
}

main() {
  HELPER=false FOLDERS=false OFFER=false OWNER='' GROUP='' UNDO=false OWED=false KEPT_ID=''
  if [ "${1:-}" = --drive-helper ] && [ $# -eq 3 ] && [ "$(id -u)" -eq 0 ]; then
    trap helper_ends EXIT
    trap 'exit 143' TERM
    drive_helper "$2" "$3"
    return
  fi
  if [ "${1:-}" = --drive-helper-off ] && [ $# -eq 1 ] && [ "$(id -u)" -eq 0 ]; then remove_helper; return; fi
  YES=false DRY=false LINK=false LIST=false REMOVE=false WANT_DRIVE='' DRIVE='' DRIVES='' DIR='' HOME_NETWORK='' PASSWORD_FILE='' HOME_ADDRESS=''
  while [ $# -gt 0 ]; do
    case $1 in
      --yes|-y) YES=true ;;
      --dry-run) DRY=true ;;
      --setup-link) LINK=true ;;
      --home-network) HOME_NETWORK=yes ;;
      --this-computer-only) HOME_NETWORK=no ;;
      --list-drives) LIST=true ;;
      --offer-drives) OFFER=true ;;
      --uninstall) REMOVE=true ;;
      --dir|--drive|--from|--account-password-file)
        [ $# -ge 2 ] || { say "$1 needs a value. See --help." >&2; exit 2; }
        case $1 in --dir) DIR=$2 ;; --drive) WANT_DRIVE=$(clean_name "$2") ;; --from) REPO=$2 ;; *) PASSWORD_FILE=$2 ;; esac
        if [ "$1" = --drive ] && [ -z "$WANT_DRIVE" ]; then say "--drive needs a drive's name. --list-drives shows them." >&2; exit 2; fi
        shift ;;
      --help|-h) usage; exit 0 ;;
      *) say "Unknown option $1. See --help." >&2; exit 2 ;;
    esac
    shift
  done
  # A person at a terminal is asked; a script, a pipe or an AI agent isn't.
  ASK=false
  if [ -t 0 ] && [ -t 1 ] && [ -z "${CI:-}" ] && ! $YES; then ASK=true; fi
  trap tidy EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  case $(uname -s) in Linux|Darwin) ;; *) die "On Windows, run this inside WSL (https://learn.microsoft.com/windows/wsl/install)." ;; esac
  if [ "$(id -u)" -eq 0 ] && [ "${SUDO_UID:-0}" -ne 0 ]; then
    die "Run this without sudo. It asks for administrator rights itself when it needs them."
  fi

  find_folder
  find_docker
  INSTALL_GIT=false
  if $LINK; then setup_link; return; fi
  if $REMOVE; then uninstall; return; fi
  if $OFFER; then offer_drives; return; fi
  if $LIST; then
    look_at_drives
    show_drives false
    if [ -n "$NO_DRIVES" ]; then say ""; say "Static can't use another drive here: $NO_DRIVES."; fi
    return
  fi
  if $GET && ! have git; then
    [ "$(uname -s)" = Linux ] || die "Static needs Git. Install it (on a Mac: xcode-select --install), then run this again."
    INSTALL_GIT=true
  fi
  if [ -n "$PASSWORD_FILE" ]; then check_password_file; fi
  if [ "$HOME_NETWORK" = yes ] && [ ! -e "$DIR/.env" ] && on_the_internet; then
    die "This looks like a computer that is directly on the internet, so --home-network is refused. Leave it out, and see docs/SETUP.md for ways to reach Static safely. Nothing was changed."
  fi
  if [ "$DOCKER" = docker ] && ! $INSTALL_DOCKER; then check_other_static; fi
  if $GET; then check_space; fi
  find_drive
  ask_home
  print_plan
  if $DRY; then say ""; say "Nothing was changed (--dry-run)."; return; fi
  if $ASK; then
    say ""
    ask "Go ahead? [Y/n]" y || die "Nothing was changed."
  elif ! $YES; then
    say ""; say "Nothing was changed. Add --yes to go ahead."
    exit 2
  fi

  say ""
  sudo_ready
  if ! $INSTALL_DOCKER; then check_other_static; fi  # before a drive is touched
  if [ -n "$DRIVE" ]; then connect_drive; write_drive_id "$ID"; fi
  if $INSTALL_DOCKER; then install_docker; check_other_static; fi
  if $INSTALL_COMPOSE; then install_compose; fi
  if $INSTALL_GIT; then quietly "Installing Git" packages git || die "Git couldn't be installed. Install it, then run this again."; fi
  if $GET; then quietly "Getting Static" git clone --depth 1 "$REPO" "$DIR" || die "Couldn't get Static. Check the internet connection, then run this again."; fi
  DIR=$(cd "$DIR" && pwd -P)  # the name Docker records, so the next run knows this install as its own
  if $HELPER; then install_helper; elif $FOLDERS; then picker_folders; fi
  write_settings
  if $GET; then doing="Building and starting Static. This takes a few minutes"; else doing="Starting Static"; fi
  quietly "$doing" compose up -d --build \
    || die "Static couldn't be started. Run this again to retry. Nothing of yours was lost."
  wait_until_ready
  finish
}

main "$@"
