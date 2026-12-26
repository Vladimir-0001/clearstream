# Clearstream for Roku

A Roku channel in BrightScript and SceneGraph. **It has run only in an emulator, never on a real Roku.** If you try it,
please [tell us what happened](https://github.com/Vladimir-0001/clearstream/issues/new?template=device.yml).

## Build, test, sideload

You need Node.js. From the folder you cloned:

```sh
cd apps/roku
npm install --prefix ~/.cache/clearstream-apps/roku/tools brighterscript @rokucommunity/bslint roku-deploy brs-node
scripts/test.sh
scripts/build.sh
```

The channel is `out/clearstream-roku.zip`. To put it on a Roku:

1. On the Roku remote, press **Home** three times, **Up** twice, then **Right, Left, Right, Left, Right**.
2. Turn on the developer settings and choose a password.
3. On your computer, open `http://ROKU_ADDRESS`. Sign in as `rokudev` with that password.
4. Upload the zip and choose **Install**.

With a plain `http://` server address, set `CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN=true` in the server’s `.env`. Passwords
then travel unencrypted on your home network, so use it only on one you trust.

To read the channel’s log, run `telnet ROKU_ADDRESS 8085`.
