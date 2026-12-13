# UI refresh review

Based on the public production snapshot `8c2c28255be8144b6c9ea9c4ab1f0100ba1b61c2`
from the December 12, 2026 release.

The update keeps Clearstream's dark background and aqua-to-sky identity, with
consistent navy surfaces, brighter secondary text, clearer selected controls,
and more legible fallback artwork across the clients.

| Area | Changes |
| --- | --- |
| Web home and browsing | Tighter hero spacing, visible shelf arrows above the posters, stronger captions, artwork fallbacks, selected filters and count badges |
| Phone web | Home actions fit at 320 px; the resume card is compact; selected navigation is clearer |
| Titles and playback | Updated title fallback artwork, selected menu options and central play control |
| Settings | Subtitle choices stay inside narrow panels with 44 px targets; delayed Smart Auto-get content reserves enough space to keep Library health still |
| Web sign-in and desktop connection | Matching backgrounds and cards, responsive fields and buttons, clearer labels |
| React Native mobile shell | Shared palette; scrollable connection, offline and server screens; larger remove controls; clear selected server and tab |
| Android and Android TV | Shared colors, typography, artwork fallbacks, button sizing, input outlines and player focus |
| TV web and launcher | Improved text contrast and selected states, retained white focus rings, smaller focus scaling and reduced-motion support |
| Roku | Consistent colors and captions, bounded progress bars, more room for title text, episode rows kept inside the screen |

## Validation

- Three new browser regressions failed on the base and passed after the update:
  narrow Settings choices, phone hero actions and visible working shelf arrows.
- The existing Settings layout-stability regression failed on the base. It now
  covers 320, 390 and 1280 px, including enabled, disabled and failed responses.
- Player geometry checks passed for 64 combinations of screen size, pointer,
  media type, resume state and safe-area padding. Subtitle clearance passed too.
- Other browser checks covered title sheets, TV linking, picture-in-picture,
  diagnostics, downloads, menus and responsive layout. Visual inspection used
  generated sample content at 320, 390 and 1280 px.
- React Native TypeScript checking and all 53 mobile tests passed.
- Desktop and TV web tests passed: 456 passes and five existing skips.
- Roku compilation and linting passed; offline unit checks passed all 359 cases.
- JavaScript syntax, whitespace and the public source-boundary scan passed.

## Remaining validation

The entire browser suite is not certified green. Three focused failures also
reproduced against the unchanged release in the same Chromium environment:

- `d32_player_details_browser.cjs`: touch simulation counted an extra play/pause.
- `d32_ui_sheet_browser.cjs`, G3: emulated touch did not retain the expected hover.
- `d34_grain_seam.cjs`: the phone image exceeded the grain-transition threshold.

Some concurrent browser runs timed out. The responsive player matrix passed
when rerun separately. The title-sheet late-response test now waits for fonts
before recording its initial geometry, keeping font loading out of the measured
response-induced shift.

Android compilation could not resolve the Android Gradle plugin through this
environment's network proxy. The Android changes still need a successful build.
The native mobile, Android, desktop and television changes need device review;
the checks above do not establish physical-device playback or accessibility.
Roku API checks were skipped because no live server was supplied.

## Applying the change

This repository is a public release export. Accepted changes must also be applied
to the maintainers' working repository before the next release sync, as described
in `GOVERNANCE.md`. This review does not publish a release or update an installation.
