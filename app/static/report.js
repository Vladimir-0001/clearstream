// Day 39 (docs/OPERATIONS.md "Report a problem"): Settings -> About -> Report a problem, loaded on the press (settings.js
// report), so nobody downloads it until then. It copies a short report (the server's /api/system/report and this
// browser's own details: no name, title, path or address) and opens a new issue with it filled in, so a stranger's bug
// report arrives with what's needed to fix it. Only the administrator has the button.
export function reportText(r, env) {
  const lines = [
    `Static ${r.version} (app ${r.release || "?"}), Python ${r.python}, ${r.os} ${r.arch}${r.container ? ", in a container" : ""}`,
    `Up ${r.uptime_hours} h · downloads ${r.downloads} · sources failing ${r.sources_failing}/${r.sources_checked} · media folders ${r.media_folders} · log file ${r.log_file}`,
    `Browser: ${env.ua}`,
    `Screen ${env.screen} · window ${env.viewport} · ${env.standalone ? "installed app" : "browser tab"} · ${env.touch ? "touch" : "no touch"}`,
  ];
  const errs = (r.recent_errors || []).slice(0, 15);
  lines.push(errs.length ? "Recent server errors (24 h):" : "No server errors in the last 24 h.");
  for (const e of errs) lines.push(`- ${e.count}× ${e.level} ${e.logger} ${e.where}${e.error ? ` ${e.error}` : ""} (last ${e.last_seen})`);
  return lines.join("\n");
}

export default async function send({ api, toast }, tab) {
  try {
    const r = await api("/api/system/report");
    if (!r.issues_url) throw new Error("Problem reports are switched off on this server.");
    const text = reportText(r, {
      ua: navigator.userAgent,
      screen: `${screen.width}×${screen.height}@${devicePixelRatio || 1}x`,
      viewport: `${innerWidth}×${innerHeight}`,
      standalone: matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
      touch: navigator.maxTouchPoints > 0,
    });
    await navigator.clipboard?.writeText(text).catch(() => {});
    const url = `${r.issues_url}?template=bug.yml&diagnostics=${encodeURIComponent(text.slice(0, 2500))}`;
    if (tab) { tab.opener = null; tab.location.href = url; } else location.assign(url);
    toast("Report copied. Tell us what happened on the page that opened.", "success");
  } catch (ex) {
    tab?.close();
    toast(ex.message, "error");
  }
}
