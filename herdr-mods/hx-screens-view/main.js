// Enlarged desktop of one connected computer (opened by clicking its tile in the Screens panel).
// It follows the same screenshots the panel takes (shared "hx-screens"), so it keeps updating.

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { props, shared, closeOverlay, theme, appHome } from "herdr";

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
    cx.timer.every(2000, (cx) => cx.notify());
  }

  render() {
    const t = theme();
    const s = (shared("hx-screens") ?? []).find((x) => x.path && (!this.p.name || x.name === this.p.name)) ?? null;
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
