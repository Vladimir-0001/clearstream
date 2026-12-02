#!/bin/sh
# Synthetic test library for tools/local-server.sh (ffmpeg, about 240 MB):
#  - a 4-minute "Night of the Living Dead (1968)" MKV: H.264, two AC-3 tracks (English, French), an SRT subtitle;
#  - a 3-minute "Carnival of Souls (1962)" MP4;
#  - "Hallowmark" S01E01-E03 (2.5 minutes each), so metadata, seasons and next episode can be tested.
# Real titles so the catalog supplies artwork; the pictures are test patterns.
set -eu
MEDIA="${MEDIA:-$HOME/.cache/clearstream-apps/tv-web/run/media}"
FF="nice -n 19 ionice -c3 ffmpeg -nostdin -y -loglevel error"
mkdir -p "$MEDIA/Films/Night of the Living Dead (1968)" "$MEDIA/Films/Carnival of Souls (1962)" "$MEDIA/Series/Hallowmark/Season 1"
SRT="$(mktemp)"
printf '1\n00:00:01,000 --> 00:00:30,000\nSynthetic subtitle line one\n\n2\n00:00:30,000 --> 00:03:50,000\nThey'"'"'re coming to get you, Barbara\n' > "$SRT"
$FF -f lavfi -i testsrc2=size=1280x720:rate=24 -f lavfi -i sine=frequency=440:sample_rate=48000 \
  -f lavfi -i sine=frequency=660:sample_rate=48000 -i "$SRT" -t 240 -map 0:v -map 1:a -map 2:a -map 3:s \
  -c:v libx264 -preset veryfast -g 48 -pix_fmt yuv420p -c:a ac3 -b:a 128k -c:s srt \
  -metadata:s:a:0 language=eng -metadata:s:a:0 title=English -metadata:s:a:1 language=fra -metadata:s:a:1 title=Français \
  -metadata:s:s:0 language=eng "$MEDIA/Films/Night of the Living Dead (1968)/Night.of.the.Living.Dead.1968.720p.mkv"
rm -f "$SRT"
$FF -f lavfi -i testsrc=size=1280x720:rate=24 -f lavfi -i sine=frequency=300:sample_rate=48000 -t 180 \
  -c:v libx264 -preset veryfast -g 48 -pix_fmt yuv420p -c:a aac -movflags +faststart \
  "$MEDIA/Films/Carnival of Souls (1962)/Carnival.of.Souls.1962.mp4"
for e in 1 2 3; do
  $FF -f lavfi -i testsrc2=size=1280x720:rate=24 -f lavfi -i "sine=frequency=$((200 + e * 100)):sample_rate=48000" -t 150 \
    -c:v libx264 -preset veryfast -g 48 -pix_fmt yuv420p -c:a aac -movflags +faststart \
    "$MEDIA/Series/Hallowmark/Season 1/Hallowmark.2022.S01E0$e.720p.mp4"
done
du -sh "$MEDIA"
