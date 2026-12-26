# Playback

Static sends a film as it is whenever your device can play it. When it can’t, the server converts the film while you
watch.

## Graphics cards

You don’t need one. The processor does the conversion when there’s no supported card.

Static can use an **NVIDIA** card. When it starts, it tries a short test conversion, and uses the card only if that
works.

To share the card on Ubuntu or Debian (64-bit Intel or AMD), with NVIDIA’s driver already installed:

1. In the Static folder, run `deployment/gpu/install-nvidia-libs.sh`. It copies five driver files and prints the
   folder it put them in. Run it again after each driver update.
2. Add two lines to `.env`, with that folder in the second one:

   ```sh
   COMPOSE_FILE=docker-compose.yml:deployment/gpu/docker-compose.gpu.yml
   NVIDIA_LIBS=the folder it printed
   ```

3. Run `docker compose up -d`.

If the app then doesn’t start, the card isn’t ready on this machine: remove the two lines and run the last step again.

| Setting in `.env` | What it does |
| --- | --- |
| `CLEARSTREAM_GPU=off` | Always use the processor |
| `CLEARSTREAM_GPU_MAX_SESSIONS=4` | How many films the card converts at once (4 unless you change it) |

## Seek previews

Drag along the seek bar and a small picture shows where you’ll land. Static makes these once per film, in the
background, at one picture every 10 seconds. A two-hour film takes about 5 to 7 MB. They appear in web browsers
and in the LG, Samsung, Android TV and Fire TV apps.

## Next episode

When the closing credits begin, an **Up next** card appears. Choose **Play now**, or **Keep watching** to stay with the
credits. If you do nothing, the next episode starts after 15 seconds.

## Player statistics

Press **I** while a film plays to see how it’s being sent. Press **I** or **Esc** to close it. On a touch screen, tap
**Options** five times quickly. **Copy** puts the figures on your clipboard, which helps when you
[report slow playback](https://github.com/Vladimir-0001/clearstream/issues/new?template=slow.yml).
