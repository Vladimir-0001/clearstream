# Third-party notices

Clearstream application code retains the [MIT license](LICENSE). This does not
relicense its bundled libraries, fonts, container OS, or FFmpeg.

* **hls.js**, Dailymotion and contributors: **Apache-2.0**, with additional notices
  for derived code in `app/static/vendor/hls.LICENSE` and the matching TV copy.
  Earlier README attribution as BSD-2-Clause was incorrect. Preserve those files.
* **Inter**, Rasmus Andersson and contributors: **SIL OFL-1.1**. Font files are
  accompanied by `app/static/fonts/Inter-LICENSE.txt` and the TV equivalent.
* The Clearstream wordmark is rendered outline artwork derived from **Fira Sans
  Compressed**. Fira's font software is OFL-1.1; see `licenses/Fira-LICENSE.txt`.
  No Fira font binary is shipped. The OFL permits logo artwork; the artwork does
  not relicense the font or imply trademark clearance for Clearstream.
* **FFmpeg** is installed from Debian by the Dockerfile. The Debian build enables
  GPL components including libx264; do not label the whole image MIT or LGPL-only.
  `/usr/share/doc/*/copyright` in the image provides package notices. The binary
  build configuration and complete package versions must accompany a binary
  release. A publisher must supply the corresponding sources and any required
  notices for the exact FFmpeg, codec libraries and OS packages distributed.
  This source release builds locally; no prebuilt redistributable image is offered.
* Python runtime versions and download hashes are in `requirements.lock`. Exact
  license texts remain in the installed distributions.
* Test media is generated at test time. No films, posters, downloaded subtitles,
  user records or third-party media are bundled.
* **libtorrent 2.0.11**, Arvid Norberg and contributors, is installed only by the
  optional Riptide image. Its BSD-3-Clause license and additional component notices
  are preserved in `licenses/libtorrent-LICENSE.txt`. The Python wheel also links
  Boost/OpenSSL components; inspect its exact installed notices before binary
  redistribution. The engine image must retain those notices and OS notices.
* **Gradle wrapper** is the one bundled build-tool JAR. Its Apache-2.0 license is
  extracted unchanged to `licenses/Gradle-Wrapper-LICENSE.txt` and remains inside
  the JAR. The Gradle distribution URL/checksum are pinned in its properties file.
  Android dependencies (AndroidX/Media3, Kotlin, OkHttp, Coil and testing libraries)
  are fetched during local builds; preserve their exact dependency notices in APK
  distributions. The build merges common license resources rather than deleting them.
* **Electron** is MIT with bundled Chromium/Node and many other components. Its
  primary license is in `licenses/Electron-LICENSE.txt`; native binaries must also
  include the runtime's `LICENSES.chromium.html` and exact component notices.
  **Expo** is MIT (`licenses/Expo-LICENSE.txt`); React Native and its dependencies
  retain their own notices. No Electron, Expo or React Native runtime binary is
  vendored in this source tree.
* Client lockfiles retain version, integrity and declared licenses. They include
  MPL-2.0 packages, CC-BY-4.0 data and dual-license packages; this is not an
  assertion that every client dependency is MIT or that a packaged binary has been
  cleared.
  Roku's compiler/emulator dependencies are local build/test tools; the
  `brs-node` cookie patch is explicitly marked as a local test-only modification.
* **qBittorrent** (GPL-2.0-or-later with its linking exception) and **Gluetun** are
  optional third-party container downloads, not vendored application source.
  Their publishers' image notices and corresponding-source requirements remain
  applicable if you redistribute those images. Pinning a digest is not clearance.

References: [FFmpeg legal guidance](https://ffmpeg.org/legal.html),
[OFL FAQ](https://openfontlicense.org/ofl-faq/),
[Fira upstream license](https://github.com/mozilla/Fira/blob/master/LICENSE).
