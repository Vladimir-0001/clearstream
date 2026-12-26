# Clearstream for desktop

Your server’s website in its own window, built with Electron. It hasn’t been confirmed on Windows yet.

## Install

You need Node.js 20 or newer. From the folder you cloned:

```sh
cd apps/desktop
npm install
npm start
```

If Electron didn’t download itself, run `node node_modules/electron/install.js` first.

To make an app you can keep, build it on the system you’ll use:

| System | Command | Result in `dist/` |
| --- | --- | --- |
| Linux | `npm run dist:linux` | `Clearstream-0.2.0-linux-x86_64.AppImage` |
| Windows | `npm run dist:win` | A portable app and a zip |
| Windows | `npm run dist:win-installer` | An installer |
| macOS | `npm run dist:mac` | A Mac app |

Type your server’s address the first time, then sign in.

## The first time you open it

These builds aren’t signed, so your system may warn you.

- **Windows:** choose **More info → Run anyway**.
- **macOS:** right-click the app and choose **Open**. On newer versions, use **System Settings → Privacy & Security →
  Open Anyway**.
- **Linux:** make the AppImage executable with `chmod +x`. If it says FUSE is missing, install `libfuse2`
  (`libfuse2t64` on Ubuntu 24.04), or run it with `--appimage-extract-and-run`.
