#!/bin/bash
# Rehearsal driver for docs/SERVER-MOVE.md, run as root inside the rehearsal VM.
# OLD-sim = /srv/old (system disk), NEW-sim = /srv/new (second disk, the "fast drive"). LAN_IP stand-in 10.99.0.11
# moves between dummy interfaces old0 -> new0. One Docker daemon serves both, so NEW gets a container-name override.
# Usage: rehearse.sh STEP...   (prep, 7.0 ... 7.7, edit, 8, check8, reset)   Each step prints "STEP name secs result".
set -euo pipefail
OLD=/srv/old NEW=/srv/new MV=/root/move LAN=10.99.0.11 PORT=8002
DB=clearstream.sqlite3 MC="python3 /root/move_check.py"
mkdir -p $MV; chmod 700 $MV
t0=0; begin(){ mkdir -p $MV; chmod 700 $MV; t0=$(date +%s.%N); }
done_(){ printf 'STEP %-6s %6.1fs %s\n' "$1" "$(echo "$(date +%s.%N) - $t0" | bc)" "$2"; }
health(){ for _ in $(seq 1 60); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$1" 2>/dev/null)" = healthy ] && return 0; sleep 2; done; return 1; }
count_files(){ find "$1" -xdev -type f ! -name .clearstream-library | wc -l; }

for step in "$@"; do case $step in
prep)  # synthetic qBittorrent state + a VPN stand-in on OLD (not part of the doc; the rehearsal has no VPN key)
  begin; Q=$OLD/vols/config/qbittorrent/qBittorrent/data/BT_backup; mkdir -p $Q  # production's nested layout
  python3 - $OLD/downloads $Q <<'EOF'
import hashlib, os, sys
root, out = sys.argv[1], sys.argv[2]
def be(x):
    if isinstance(x, int): return b"i%de" % x
    if isinstance(x, str): x = x.encode()
    if isinstance(x, bytes): return b"%d:%s" % (len(x), x)
    if isinstance(x, dict): return b"d" + b"".join(be(k) + be(v) for k, v in sorted(x.items())) + b"e"
names = [n for n in sorted(os.listdir(root)) if not n.startswith(".")]
for n in names + ["Left on the old box only"]:
    h = hashlib.sha1(n.encode()).hexdigest()
    open(f"{out}/{h}.fastresume", "wb").write(be({"qBt-savePath": "/downloads", "qBt-name": n}))
print(len(names) + 1)
EOF
  echo "[Preferences]" > $OLD/vols/config/qbittorrent/qBittorrent.conf; chown -R 1000:1000 $OLD/vols/config/qbittorrent
  docker rm -f old-vpn-stub >/dev/null 2>&1 || true
  docker run -d --name old-vpn-stub --restart unless-stopped --network none --entrypoint sleep clearstream-nas:local infinity >/dev/null
  done_ prep "torrents=$(ls $Q | wc -l) vpn-stub=up" ;;
7.0)  # NEW: folders, compose + .env from OLD (paths edited), image already loaded, config check
  begin; mkdir -p $NEW/prod $NEW/vols/config/clearstream $NEW/vols/data $NEW/vols/cache/clearstream $NEW/downloads
  install -m 600 $OLD/prod/.env $NEW/prod/.env; sed -i "s#/srv/old/#/srv/new/#; s#^COMPOSE_PROJECT_NAME=old#COMPOSE_PROJECT_NAME=new#" $NEW/prod/.env
  cp $OLD/prod/docker-compose.yml $NEW/prod/
  echo "CLEARSTREAM_EDGE_SUBNET=172.31.241.0/28  # rehearsal only: one daemon, two projects" >> $NEW/prod/.env
  printf 'services:\n  app:\n    container_name: clearstream-app-new\n' > $NEW/prod/docker-compose.override.yml
  chown -R 1000:1000 $NEW/vols $NEW/downloads
  (cd $NEW/prod && docker compose config -q); docker image inspect clearstream-nas:local >/dev/null
  done_ 7.0 "config-ok image-ok" ;;
7.1|7.2)  # bulk copy, then delta copy of the recent titles
  begin; rm -f $MV/b.sqlite3; sqlite3 $OLD/vols/data/$DB ".backup $MV/b.sqlite3"
  $MC recent $MV/b.sqlite3 $MV/recent.tsv --days 21 >$MV/recent.json
  cut -f4 $MV/recent.tsv > $MV/files.txt
  rsync -a --files-from=$MV/files.txt $OLD/downloads/ $NEW/downloads/
  want=$(wc -l < $MV/files.txt); got=$(count_files $NEW/downloads)
  wb=$(cut -f4 $MV/recent.tsv | (cd $OLD/downloads && xargs -d '\n' stat -c %s) | paste -sd+ | bc)
  gb=$(cut -f4 $MV/recent.tsv | (cd $NEW/downloads && xargs -d '\n' stat -c %s) | paste -sd+ | bc)
  test ! -e $NEW/downloads/.clearstream-library
  done_ "$step" "files list=$want new=$got bytes_match=$([ "$wb" = "$gb" ] && echo yes || echo NO) marker_absent=yes" ;;
7.3)  # VPN side off on OLD (stand-in)
  begin; docker update --restart=no old-vpn-stub >/dev/null; docker stop -t 10 old-vpn-stub >/dev/null
  done_ 7.3 "vpn=$(docker inspect -f '{{.State.Status}}/{{.HostConfig.RestartPolicy.Name}}' old-vpn-stub)" ;;
7.4)  # app off on OLD, database and the rest of the data across
  begin; (cd $OLD/prod && docker compose stop app >/dev/null 2>&1); docker update --restart=no clearstream-app >/dev/null
  rm -f $MV/final.sqlite3; bk=$($MC backup $OLD/vols/data/$DB $MV/final.sqlite3)
  ic=$(echo "$bk" | python3 -c 'import json,sys; print(json.load(sys.stdin)["integrity"])')
  install -o 1000 -g 1000 -m 600 $MV/final.sqlite3 $NEW/vols/data/$DB
  cp -p $MV/final.sqlite3 $MV/final-untouched.sqlite3; cp -p $MV/final.sqlite3 $NEW/vols/data/premove-untouched.sqlite3
  sa=$(sha256sum < $MV/final.sqlite3); sb=$(sha256sum < $NEW/vols/data/$DB)
  rsync -a --exclude="/$DB" --exclude="/$DB-wal" --exclude="/$DB-shm" $OLD/vols/data/ $NEW/vols/data/
  rsync -a $OLD/vols/config/clearstream/ $NEW/vols/config/clearstream/
  $MC qbit-pick $OLD/vols/config/qbittorrent $NEW/downloads $MV/keep-files.txt >$MV/qbit.json
  rsync -a --exclude='BT_backup/' $OLD/vols/config/qbittorrent/ $NEW/vols/config/qbittorrent/
  rsync -a --files-from=$MV/keep-files.txt $OLD/vols/config/qbittorrent/ $NEW/vols/config/qbittorrent/
  qn=$(find $NEW/vols/config/qbittorrent -xdev -name '*.fastresume' | wc -l)
  rsync -a --files-from=$MV/files.txt $OLD/downloads/ $NEW/downloads/
  co=$($MC counts $MV/final.sqlite3); cn=$($MC counts $NEW/vols/data/$DB)
  play=$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://$LAN:$PORT/readyz || true)
  done_ 7.4 "integrity=$ic sha_match=$([ "$sa" = "$sb" ] && echo yes || echo NO) counts_match=$([ "$co" = "$cn" ] && echo yes || echo NO) qbit=$(cat $MV/qbit.json) resume_on_new=$qn old_answers=$play"
  echo "$co" > $MV/counts-7.4.json ;;
7.5)  # LAN_IP moves
  begin; ip addr del $LAN/24 dev old0; ip addr add $LAN/24 dev new0
  done_ 7.5 "$(ip -br addr show | awk '/10\.99\.0\.4/{print $1}')" ;;
7.6)  # start on NEW
  begin; (cd $NEW/prod && docker compose up -d init app >/dev/null 2>&1); health clearstream-app-new
  r=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/readyz); l=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://$LAN:$PORT/readyz)
  done_ 7.6 "healthy readyz=$r lan=$l" ;;
7.7)  # after the first scan
  begin; for _ in $(seq 1 60); do docker logs clearstream-app-new 2>&1 | grep -q 'media index scan' && break; sleep 2; done
  scan=$(docker logs clearstream-app-new 2>&1 | grep 'media index scan' | tail -1 | grep -oE '"(scanned|upserted|removed|held|status)": [0-9a-z"]+' | tr '\n' ' ')
  rm -f $MV/after.sqlite3; sqlite3 $NEW/vols/data/$DB ".backup $MV/after.sqlite3"
  ok=$(python3 - $MV/counts-7.4.json <<EOF
import json,subprocess,sys
a=json.load(open(sys.argv[1])); b=json.loads(subprocess.check_output(["python3","/root/move_check.py","counts","$MV/after.sqlite3"]))
low=[k for k in ("media","user_playback","user_tracks","media_intro","user_watchlist","media_finished") if b.get(k,0)<a.get(k,0)]
print("not-lower" if not low else "LOWER:"+",".join(low))
EOF
)
  mk=$(docker logs clearstream-app-new 2>&1 | grep -c 'marker' || true)
  done_ 7.7 "scan[$scan] counts=$ok marker_log_lines=$mk" ;;
edit)  # stand-in for life on NEW: one progress change and one new download
  begin; sqlite3 $NEW/vols/data/$DB "PRAGMA busy_timeout=5000; UPDATE user_playback SET position = position + 1234 WHERE rowid = (SELECT min(rowid) FROM user_playback)"
  sqlite3 $NEW/vols/data/$DB "SELECT position FROM user_playback WHERE rowid = (SELECT min(rowid) FROM user_playback)" > $MV/edit-pos.txt
  mkdir -p "$NEW/downloads/Rehearsal Download (2026)"; cp /root/clip.mkv "$NEW/downloads/Rehearsal Download (2026)/Rehearsal Download (2026).mkv"
  chown -R 1000:1000 "$NEW/downloads/Rehearsal Download (2026)"
  done_ edit "pos=$(cat $MV/edit-pos.txt) new-file=yes" ;;
8)  # the way back
  begin; (cd $NEW/prod && docker compose stop app >/dev/null 2>&1); docker update --restart=no clearstream-app-new >/dev/null
  rm -f $MV/back.sqlite3; sqlite3 $NEW/vols/data/$DB ".backup $MV/back.sqlite3"; ic=$(sqlite3 $MV/back.sqlite3 "PRAGMA integrity_check")
  # Q8 step 2: the old database, -wal and -shm move aside together under one dated name; nothing is deleted
  T=before-wayback-$(date +%Y%m%d-%H%M%S); echo "$T" > $MV/wayback-tag
  for s in "" -wal -shm; do if [ -e $OLD/vols/data/$DB$s ]; then mv -n $OLD/vols/data/$DB$s $OLD/vols/data/$DB.$T$s; fi; done
  left=$(ls $OLD/vols/data | grep -cxE "$DB(-wal|-shm)?" || true); aside=$(ls $OLD/vols/data | grep -cF "$DB.$T" || true)
  old_ok=$(sqlite3 "file:$OLD/vols/data/$DB.$T?mode=ro" "PRAGMA quick_check" 2>&1 | head -1)
  install -o 1000 -g 1000 -m 600 $MV/back.sqlite3 $OLD/vols/data/$DB
  rsync -a --ignore-existing --exclude=/.clearstream-library $NEW/downloads/ $OLD/downloads/
  ip addr del $LAN/24 dev new0; ip addr add $LAN/24 dev old0
  docker update --restart=unless-stopped old-vpn-stub clearstream-app >/dev/null; docker start old-vpn-stub >/dev/null
  (cd $OLD/prod && docker compose up -d init app >/dev/null 2>&1); health clearstream-app
  l=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://$LAN:$PORT/readyz)
  done_ 8 "integrity=$ic lan=$l left_before_copy=$left aside=$aside aside_opens=$old_ok" ;;
check8)  # after OLD's first scan: progress made on NEW and the new download survive
  begin; sleep 5; for _ in $(seq 1 60); do docker logs --since 2m clearstream-app 2>&1 | grep -q 'media index scan' && break; sleep 2; done
  scan=$(docker logs --since 2m clearstream-app 2>&1 | grep 'media index scan' | tail -1 | grep -oE '"(scanned|upserted|removed)": [0-9]+' | tr '\n' ' ')
  pos=$(sqlite3 "file:$OLD/vols/data/$DB?mode=ro" "SELECT position FROM user_playback WHERE rowid = (SELECT min(rowid) FROM user_playback)")
  nd=$(sqlite3 "file:$OLD/vols/data/$DB?mode=ro" "SELECT count(*) FROM media WHERE rel_path LIKE 'Rehearsal Download%'")
  done_ check8 "scan[$scan] progress_kept=$([ "$pos" = "$(cat $MV/edit-pos.txt)" ] && echo yes || echo NO) new_download_row=$nd" ;;
reset)  # back to the start: OLD running with the snapshot, NEW empty (only paths this script made)
  begin; (cd $NEW/prod 2>/dev/null && docker compose down >/dev/null 2>&1) || true
  (cd $OLD/prod && docker compose down >/dev/null 2>&1); docker rm -f old-vpn-stub >/dev/null 2>&1 || true
  ip addr flush dev new0; ip addr flush dev old0; ip addr add $LAN/24 dev old0
  if [ -s $MV/wayback-tag ]; then T=$(cat $MV/wayback-tag); for s in "" -wal -shm; do rm -f $OLD/vols/data/$DB.$T$s; done; fi
  rm -rf $NEW/prod $NEW/vols $NEW/downloads "$OLD/downloads/Rehearsal Download (2026)" $MV
  rm -f $OLD/vols/data/$DB-wal $OLD/vols/data/$DB-shm $OLD/vols/data/premove-$DB
  install -o 1000 -g 1000 -m 600 /root/snapshot.sqlite3 $OLD/vols/data/$DB
  (cd $OLD/prod && docker compose up -d init app >/dev/null 2>&1); health clearstream-app
  done_ reset "old=up new=empty" ;;
*) echo "unknown step $step" >&2; exit 2 ;;
esac; done
