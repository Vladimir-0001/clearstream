// Binge-ahead's offer (day 38; docs/GET-AND-PLAY.md "Binge-ahead"). Lazy: smart.js imports it on a series sheet when the
// server says this account watches the show and was never asked (``binge``). Its own opt-in, apart from openings. Once
// only: showing it records "not now" (an answer of its own brings nothing back), and Yes turns it on with the rights
// acknowledgement. It says what it does, about how much space, and how to turn it off.
export default function offer(box, { h, api, toast }) {
  const put = (on) => api("/api/ready-ahead/binge", { method: "PUT", json: { on, attest_rights: on } });
  const seen = put(false).catch(() => {});
  const card = h("div", { class: "smart-row" },
    h("p", {}, "Have the next episode ready before this one ends?"),
    h("p", { class: "muted small" }, "While you watch, the next episode downloads, so it plays at once. It uses about one episode of space (usually 1–4 GB). Only for shows you have the right to download. Turn it off any time in Settings."),
    h("div", { class: "smart-ask" },
      h("button", { class: "btn btn-primary btn-sm", type: "button", onclick: (e) => {
        e.target.disabled = true;
        seen.then(() => put(true)).then(() => card.replaceChildren(h("p", { class: "muted small", role: "status" }, "On. Turn it off any time in Settings.")),
          (ex) => { e.target.disabled = false; toast(ex.message, "error"); });
      } }, "Yes"),
      h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => card.remove() }, "Not now")));
  box.after(card);
}
