// Enlarged desktop of one connected computer (opened by clicking its tile in the Screens panel).
// It follows the same screenshots the panel takes (shared "hx-screens"), so it keeps updating.

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { props, shared, closeOverlay, theme, appHome, exec } from "herdr";

const rel = (p) => {
  const h = appHome().split("\\").join("/").replace(/\/$/, "");
  const q = p.split("\\").join("/");
  return q.startsWith(h + "/") ? q.slice(h.length + 1) : q;
};
const W = 1060;

export default class HxScreensView extends View {
  init(_props, cx) {
    this.p = props() ?? {};
    this.handle = cx.focus_handle();
    this.full = null; // the sharp capture of this machine; the panel's small one shows until it arrives
    this.busy = false;
    this.grab(cx);
    cx.timer.every(3000, (cx) => { this.grab(cx); cx.notify(); });
  }

  grab(cx) {
    const name = this.p.name ?? (shared("hx-screens") ?? []).find((x) => x.path)?.name;
    if (!name || this.busy) return;
    this.busy = true;
    const dir = `${appHome()}/mods/hx-screens`;
    cx.spawn(async (cx) => {
      for (const py of ["python", "python3"]) {
        try {
          const r = await exec(py, [`${dir}/shot.py`, `${appHome()}/mods/hx-screens-data`, "--full", name], { timeout: 60000 });
          const got = JSON.parse(r.stdout.slice(r.stdout.indexOf("[")))[0];
          if (got?.path) this.full = got;
          break;
        } catch (_e) { /* try the other interpreter */ }
      }
      this.busy = false;
      cx.notify();
    });
  }

  render() {
    const t = theme();
    const small = (shared("hx-screens") ?? []).find((x) => x.path && (!this.p.name || x.name === this.p.name)) ?? null;
    const s = this.full ?? small;
    const close = () => closeOverlay(this.p.overlay);
    return v_flex().id("scr-view").size_full().p(16).gap(10).bg(t.background)
      .child(h_flex().items_center().gap(8)
        .child(div().flex_1().text_size(14).font_semibold().text_color(t.foreground).child(this.p.name ?? s?.name ?? ""))
        .child(h_flex().id("scr-close").size(26).items_center().justify_center().rounded(6).cursor_pointer()
          .hover((e) => e.bg(t.hover)).text_color(t.dim).on_click(close).child("✕")))
      .child(s ? image(rel(s.path)).w(W).h(Math.round(W * (s.h || 9) / (s.w || 16))).rounded(8)
        : div().text_size(12).text_color(t.dim).child("No screenshot yet"))
      .on_key_down((e, cx) => { if (e.key === "escape") { close(); cx.stop_propagation(); } })
      .track_focus(this.handle);
  }
}
