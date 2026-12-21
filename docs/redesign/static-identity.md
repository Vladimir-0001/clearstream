# Static · identity and colour proposal

![Static wordmark, icon and two treatments of the same episode card](static-identity.png)

**The owner selected Off Air.** The five bars on the curved screen echo a
broadcast test card. Fine grain and scan lines give the large icon the texture
of an analogue screen. The bar colours stay inside the artwork. The episode
card on the right shows a proposed palette, still awaiting approval. Runtime
colours and the warm Play button stay as they are.

## The icon and lettering

At 32 px and below, four bars and a white calibration block sit on a 16 px
grid. Removing the grain, glow and scan lines leaves a clear boundary between
each pair of colours. The web and TV tabs share this drawing with the small
Windows icons. The TV launcher uses the full drawing. Android TV and Roku
show it above the wordmark, with the bars fading into the background.

The wordmark retains the narrow break in its **S** and the warm Play button
colour. Its paths fit the existing 7.6 to 1 header space, load no font and add
no animation. In copy and screen-reader labels the name is **Static**.

## Proposed palette

Keep the poster's soft light behind the active card and the existing grain on
the background. A small amount of blue in the dark areas keeps the image cool
beside the warm type. Let the film supply the saturated colour. Keep focus
rings solid, with a white ring on TV. Preserve the difference between green
for a new episode and blue for a link. Pair each with its existing words or icon.

The largest readability gain is the time left on a raised card. On the lightest
web surface the quiet text rises from **3.89 to 6.31**. The proposal also
addresses the low contrast of TV hints, mobile placeholders and white labels
on red buttons.

| Web token | Current | Proposed |
| --- | ---: | ---: |
| `--bg` | #0a0a0c | #0c0b0c |
| `--bg-elevated` | #121216 | #141315 |
| `--surface` | #17171c | #1b1a1b |
| `--surface-2` | #1f1f26 | #232224 |
| `--surface-3` | #2a2a33 | #2d2b2d |
| `--text` | #f5f5f7 | #f7f4ed |
| `--text-2` | #b4b4be | #c7c2ba |
| `--text-3` | #85858f | #b2ada7 |
| `--brand-aqua` | #5eead4 | #b7ddd2 |
| `--brand-sky` | #38bdf8 | #a6c9db |
| `--accent` | #38bdf8 | #a6c9db |
| `--gold` | #f5c451 | #e7c788 |
| `--success` | #4ade80 | #a6d6b1 |
| `--warning` | #fbbf24 | #f1c27c |
| `--danger` | #f87171 | #ff9b91 |

### Text on the five web backgrounds

Each cell gives the **current / proposed** contrast ratio to one. The desktop connection
window uses the same web colours for its three surfaces. The mark uses the Play fill.

| Foreground | bg | bg-elevated | surface | surface-2 | surface-3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `--text` | 18.17 / 17.89 | 17.16 / 16.86 | 16.40 / 15.80 | 15.04 / 14.42 | 13.05 / 12.79 |
| `--text-2` | 9.62 / 11.09 | 9.09 / 10.46 | 8.69 / 9.80 | 7.96 / 8.94 | 6.91 / 7.93 |
| `--text-3` | 5.42 / 8.82 | 5.12 / 8.32 | 4.89 / 7.79 | 4.48 / 7.11 | 3.89 / 6.31 |
| `--brand-aqua` | 13.37 / 13.37 | 12.63 / 12.60 | 12.07 / 11.81 | 11.07 / 10.78 | 9.61 / 9.56 |
| `--brand-sky` | 9.23 / 11.23 | 8.72 / 10.58 | 8.34 / 9.91 | 7.64 / 9.05 | 6.63 / 8.03 |
| `--gold` | 12.15 / 12.09 | 11.48 / 11.40 | 10.97 / 10.68 | 10.06 / 9.75 | 8.73 / 8.64 |
| `--success` | 11.35 / 12.05 | 10.72 / 11.36 | 10.25 / 10.64 | 9.40 / 9.71 | 8.16 / 8.61 |
| `--warning` | 11.85 / 11.93 | 11.19 / 11.24 | 10.70 / 10.53 | 9.81 / 9.62 | 8.51 / 8.53 |
| `--danger` | 7.15 / 9.68 | 6.76 / 9.13 | 6.46 / 8.55 | 5.92 / 7.81 | 5.14 / 6.92 |
| Wordmark | 19.02 / 18.90 | 17.97 / 17.81 | 17.18 / 16.69 | 15.75 / 15.23 | 13.67 / 13.51 |

### TV and native surfaces

The TV launcher shares the TV background. Map native backgrounds to the nearest
web surface and use the same proposed text levels across clients. Each cell again
shows current / proposed. The mobile field uses its own placeholder today.

| Surface | Current / proposed | Primary | Secondary | Quiet or hint |
| --- | ---: | ---: | ---: | ---: |
| TV background | #0b0b0f / #0c0b0c | 17.90 / 17.89 | 8.17 / 11.09 | 3.80 / 8.82 |
| TV panel | #16161d / #1b1a1b | 16.40 / 15.80 | 7.49 / 9.80 | 3.48 / 7.79 |
| TV raised | #20202a / #232224 | 14.70 / 14.42 | 6.71 / 8.94 | 3.12 / 7.11 |
| Roku Home | #0b0b0f / #0c0b0c | 19.64 / 17.89 | 12.81 / 11.09 | 9.13 / 8.82 |
| Roku sign-in panel | #15151c / #1b1a1b | 18.17 / 15.80 | 9.23 / 9.80 | — |
| Android ink | #0b0b0f / #0c0b0c | 17.87 / 17.89 | 7.66 / 11.09 | — |
| Android surface | #15151c / #1b1a1b | 16.53 / 15.80 | 7.09 / 9.80 | — |
| Android raised | #1f1f28 / #232224 | 14.87 / 14.42 | 6.38 / 8.94 | — |
| Mobile connection | #0a0a0c / #0c0b0c | 18.28 / 17.89 | 9.11 / 11.09 | — |
| Mobile field | #191b20 / #1b1a1b | 15.92 / 15.80 | 7.93 / 9.80 | 2.83 / 7.79 |

### Controls and overlays

| Use | Current ink on fill | Proposed ink on fill | Current / proposed |
| --- | ---: | ---: | ---: |
| Play | #171411 on #fffaf1 | #171411 on #fffaf1 | 17.65 / 17.65 |
| Primary | #0a0a0c on #f5f5f7 | #0c0b0c on #f7f4ed | 18.17 / 17.89 |
| Primary hover | #0a0a0c on #dcdce2 | #0c0b0c on #dfdbd5 | 14.49 / 14.25 |
| Delete | #ffffff on #dc4c4c | #ffffff on #af423e | 4.05 / 5.72 |
| Delete hover | #ffffff on #c43d3d | #ffffff on #973833 | 5.14 / 7.17 |
| Mobile connect | #09271f on #71e7cf | #171411 on #fffaf1 | 10.62 / 17.65 |
| TV focus | #0b0b0f on #f4f4f7 | #171411 on #fffaf1 | 17.90 / 17.65 |
| Selected | #38bdf8 on #2c3f4f | #a6c9db on #3e4145 | 5.08 / 5.86 |
| Error | #f87171 on #43333a | #ff9b91 on #463839 | 4.28 / 5.49 |
| Glow | #38bdf8 on #2c4354 | #a6c9db on #42464b | 4.81 / 5.43 |
| Secondary button | #f5f5f7 on #3f3f47 | #f7f4ed on #424042 | 9.58 / 9.35 |
| Secondary hover | #f5f5f7 on #4c4c54 | #f7f4ed on #4f4d4f | 7.81 / 7.63 |
| Launcher action, aqua | #06221f on #5eead4 | #171411 on #b7ddd2 | 11.30 / 12.48 |
| Launcher action, sky | #06221f on #38bdf8 | #171411 on #a6c9db | 7.80 / 10.48 |
| Roku focus | #0b0b0f on #5eead4 | #171411 on #b7ddd2 | 13.28 / 12.48 |
| Launcher focus | #0b0b0f on #ffffff | #171411 on #fffaf1 | 19.64 / 17.65 |

The last two launcher action rows measure the ends of the gradient. Accent
uses the sky value. Selected, error and glow use sky at 14%, danger at 12%
and sky at 17% over the lightest solid surface. Secondary and hover use white
at 10% and 16%. Borders keep their current 8% and 16% white. On tinted fills
use the paired ink in the table, with primary text for any additional copy.

Ratios use linear sRGB relative luminance, adding 0.05 to both values and
dividing the lighter by the darker. The target is at least 4.5 to 1 for
ordinary text. These are solid swatches and single-layer composites. Artwork,
moving video, translucency and stacked glows need their own pixel checks before
shipping a palette. Keep the existing scrims and run the white, yellow, dark
and scrolled hero cases in the top bar test.

## Build and verify

From the project directory with Node and FFmpeg built with the librsvg decoder,
run `node scripts/static-identity.cjs`. The inputs are the [wordmark](../../app/static/brand/wordmark.svg),
[app icon](../../app/static/brand/mark.svg) and [favicon](../../app/static/favicon.svg).
The script writes only the web sprite and the existing platform artwork paths.
Use `node scripts/static-identity.cjs --check` to compare bytes with a build on
the same rendering toolchain. No browser, server, network or device is needed.

- The browser uses the inline wordmark and the 180 px touch icon. The 11
  portrait launch images follow the pixel ratios and sizes in the web page.
  Existing iOS shortcuts can retain their cached artwork. The web manifest
  intentionally has no icon list to keep desktop install behaviour unchanged.
  iOS reads the touch icon directly. Native manifests keep their existing paths.
- Expo and desktop get opaque 1024 px squares. Windows gets ten sizes from 16
  to 256 px in the ICO. The native mobile header uses a 501 × 66 transparent wordmark.
- Android gets a 192 px icon, a transparent 432 px adaptive foreground, a
  320 × 180 banner and 608 × 80 lettering. Android supplies the adaptive background.
- webOS uses 80 and 130 px icons. Tizen uses 512 px. Their shared splash is
  1920 × 1080. Roku gets 540 × 405, 336 × 210 and 108 × 69 channel art, a
  456 × 60 wordmark, and 1080p and 720p splashes.

Ship with the name change through normal builds. No palette rollout, device
installation, listing change or cache reset is required.

## Validation

On the #663 base, the Off Air rebuild reproduced every generated file byte for
byte. All wordmark files and launch images matched the previous revision.
The 86 Node checks included `tests/static_identity.cjs`, which inspects the
actual bar colours and calibration block in the 16, 20, 24 and 32 px ICO
layers. The 16 and 32 px favicon renders matched the corresponding ICO
layers. The 63 Python checks covered startup images, the worker, served
assets and budgets. Ruff passed on the TV artwork tool.

Both clients passed gzip and Brotli alone and together with #665 at
`7404ddfe`. TV JavaScript had 5 bytes of gzip headroom in both builds and
70 and 59 bytes of Brotli headroom respectively. The merge desk handles
the browser check in `tests/d34_topbar.cjs` against real hero artwork.

### Round 3 · Search on glass

On the white hero the desk measured 4.25 to 1 at a background of about
41. This matches the collapsed search icon's `--text-3`. At that same pixel,
the `--text-2` used by Downloads gives about 7.55 to 1. Search now uses
that colour only while collapsed on a bar up to 960 px wide. The expanded
field, wordmark, glass tint and palette tokens stay unchanged.

Run `LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_topbar.cjs` at the
merge desk. The test now identifies each icon and checks for console errors
on all four backgrounds. Its minimum is still 4.5 to 1. On the cf7ce385
release image the updated stylesheet measured 24,786 bytes gzip and 20,938
bytes Brotli against the original 25,313 and 21,252 byte limits.
