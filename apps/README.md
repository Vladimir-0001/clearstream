# Device apps

Static works in any modern web browser, so you don’t need an app. These add a home-screen icon, a remote-friendly
layout or the device’s own player. You build them yourself: ready-made downloads aren’t published.

| App | Runs on |
| --- | --- |
| [Android](android/README.md) | Android phones and tablets, Android TV, Google TV, Fire TV |
| [TV](tv-web/README.md) | LG (webOS) and Samsung (Tizen) TVs |
| [Roku](roku/README.md) | Roku. Tested in an emulator only, never on a real Roku |
| [Desktop](desktop/README.md) | Windows, macOS and Linux |
| [iPhone and iPad](../mobile/README.md) | iOS and iPadOS |

Every app asks for your server’s address the first time, then for your account. At home, use an ordinary
account, not `admin` ([why](../docs/SETUP.md#3-open-it)). On a TV you can
[sign in with a code](../docs/DEVICE-SIGNIN.md) from your phone.

The device has to be able to reach your server. See [Open it](../docs/SETUP.md#3-open-it) for your home network and
[Watch away from home](../docs/CONNECTORS.md) for elsewhere.

The apps are still named Clearstream on the device.
