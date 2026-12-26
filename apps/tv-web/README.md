# Clearstream for LG and Samsung TVs

A TV app built with plain web code. The same app also opens in a TV’s own browser at `/tv/` on your server.

## Before you start

The TV has to reach your server. With a plain `http://` address on your home network, set
`CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN=true` in `.env`. Passwords then travel unencrypted on that network, so use it only on
one you trust. See [Open it](../../docs/SETUP.md#3-open-it).

## Build

You need Node.js 18 or newer. From the folder you cloned:

```sh
cd apps/tv-web
npm install
npm test
```

## Install on an LG TV (webOS)

1. Create a free [LG developer account](https://webostv.developer.lge.com/).
2. On the TV, install **Developer Mode** from the LG Content Store. Sign in, then turn on **Dev Mode Status** and
   **Key Server**.
3. On your computer, install LG’s tools and build the app:

   ```sh
   npm install --prefix ~/.cache/clearstream-apps/tv-web/tools @webos-tools/cli
   export PATH="$HOME/.cache/clearstream-apps/tv-web/tools/node_modules/.bin:$PATH"
   sh tools/package-webos.sh
   ```

4. Add the TV with `ares-setup-device`. Name it `tv`, with the TV’s address, port `9922` and user `prisoner`.
5. Install and open it:

   ```sh
   ares-novacom --device tv --getkey
   ares-install --device tv dist/com.clearstream.tv_0.1.0_all.ipk
   ares-launch --device tv com.clearstream.tv
   ```

LG removes the app when the Developer Mode session runs out. Open **Developer Mode** on the TV and extend it before then.

## Install on a Samsung TV (Tizen)

1. On the TV, open **Apps** and press **1 2 3 4 5**. Turn on **Developer mode**, enter your computer’s address and
   restart the TV.
2. Install [Tizen Studio](https://developer.tizen.org/development/tizen-studio/download) with the Samsung TV and
   Samsung Certificate extensions.
3. Run `sdb connect TV_ADDRESS`, then create a Samsung certificate profile named `clearstream` for that TV.
4. Build and install:

   ```sh
   PROFILE=clearstream TIZEN=~/tizen-studio/tools/ide/bin/tizen sh tools/package-tizen.sh
   ~/tizen-studio/tools/ide/bin/tizen install -n dist/Clearstream.wgt -t DEVICE_NAME
   ```

`sdb devices` shows the device name.
