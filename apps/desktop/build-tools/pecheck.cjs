'use strict';
// Reads a built Windows exe's resources (icon group, version details) with resedit, which electron-builder already
// installs, and says whether its icon's images are exactly build/icon.ico's. Day 21 (README "Day 21").
// Usage, from apps/desktop: node build-tools/pecheck.cjs node_modules build/icon.ico dist/win-unpacked/Clearstream.exe ...
const fs = require('node:fs');
const crypto = require('node:crypto');
const [mods, icoPath, ...exes] = process.argv.slice(2);
const ResEdit = require(require.resolve('resedit', { paths: [mods] }));
const sha = (b) => crypto.createHash('sha256').update(Buffer.from(b)).digest('hex').slice(0, 12);
const ico = ResEdit.Data.IconFile.from(fs.readFileSync(icoPath));
const want = ico.icons.map((i) => sha(i.data.isRaw() ? i.data.bin : i.data.generate())).sort();
const out = {};
for (const file of exes) {
  const exe = ResEdit.NtExecutable.from(fs.readFileSync(file), { ignoreCert: true });
  const res = ResEdit.NtExecutableResource.from(exe);
  const groups = ResEdit.Resource.IconGroupEntry.fromEntries(res.entries);
  const g = groups.find((x) => x.id === 1) || groups[0];
  let iconInfo = null;
  if (g) {
    const icons = g.getIconItemsFromEntries(res.entries).map((it) => sha(it.isRaw() ? it.bin : it.generate()));
    const sizes = g.icons.map((i) => `${i.width || 256}`);
    iconInfo = { group: g.id, count: g.icons.length, sizes: sizes.join(','), matchesIco: JSON.stringify([...icons].sort()) === JSON.stringify(want) };
  }
  const vi = ResEdit.Resource.VersionInfo.fromEntries(res.entries)[0];
  const lang = vi?.getAllLanguagesForStringValues()[0];
  const strings = lang ? vi.getStringValues(lang) : {};
  const fv = vi?.fixedInfo;
  out[file] = {
    icon: iconInfo,
    strings: Object.fromEntries(['FileDescription', 'ProductName', 'CompanyName', 'LegalCopyright', 'FileVersion', 'ProductVersion', 'OriginalFilename'].filter((k) => strings[k] != null).map((k) => [k, strings[k]])),
    fixedFileVersion: fv ? [fv.fileVersionMS >>> 16, fv.fileVersionMS & 0xffff, fv.fileVersionLS >>> 16, fv.fileVersionLS & 0xffff].join('.') : null,
  };
}
console.log(JSON.stringify({ icoEntries: want.length, files: out }, null, 2));
