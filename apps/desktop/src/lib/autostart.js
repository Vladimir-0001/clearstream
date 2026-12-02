'use strict';
// "Open at login". Windows and macOS use Electron's login items. Linux has no such API, so the app
// writes a freedesktop autostart entry (~/.config/autostart/clearstream.desktop).

function desktopEntry(execPath, { hidden = false } = {}) {
  // Desktop Entry Exec quoting: wrap in double quotes, escape ", `, $ and \.
  const quoted = `"${String(execPath).replace(/(["`$\\])/g, '\\$1')}"`;
  return [
    '[Desktop Entry]',
    'Type=Application',
    'Name=Clearstream',
    'Comment=Your Clearstream library',
    `Exec=${quoted}${hidden ? ' --hidden' : ''}`,
    'Icon=clearstream',
    'Terminal=false',
    'X-GNOME-Autostart-enabled=true',
    '',
  ].join('\n');
}

// The program to start: the AppImage file when running from one (its mount path changes every run).
function linuxExec(env, execPath) {
  return env.APPIMAGE || execPath;
}

module.exports = { desktopEntry, linuxExec };
