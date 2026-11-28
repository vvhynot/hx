// hx screens: a small screenshot of every connected computer's desktop, retaken every 10 seconds.
// shot.py (next to this file) does the capturing: this computer plus every machine hc is connected to.

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { exec, appHome, theme, window, checking, props, setShared, openOverlay } from "herdr";

// image() paths are relative to the app home
const rel = (p) => {
  const h = appHome().split("\\").join("/").replace(/\/$/, "");
  const q = p.split("\\").join("/");
  return q.startsWith(h + "/") ? q.slice(h.length + 1) : q;
};

const EVERY = 10000;
const DEFAULT_WIDTH = 296; // the panel is 340 wide minus the padding; the layout block can pass props.width

export default class HxScreens extends View {
  init(_props, cx) {
    this.shots = [];
    this.err = "";
    this.busy = false;
    this.at = null;
    this.refresh(cx);
    cx.timer.every(EVERY, (cx) => {
      if (window()?.visible === false) return;
      this.refresh(cx);
    });
  }

  refresh(cx) {
    if (this.busy || checking()) return;
    this.busy = true;
    cx.notify();
    const dir = `${appHome()}/mods/hx-screens`;
    const out = `${appHome()}/data/hx-screens`;
    cx.spawn(async (cx) => {
      let got = null;
      for (const py of ["python", "python3"]) {
        try {
          const r = await exec(py, [`${dir}/shot.py`, out], { timeout: 60000 });
          got = JSON.parse(r.stdout.slice(r.stdout.indexOf("[")));
          break;
        } catch (_e) { /* try the other interpreter */ }
      }
      if (got) { this.shots = got; setShared("hx-screens", got); this.err = ""; this.at = new Date(); }
      else this.err = "Could not take screenshots (python not found?)";
      this.busy = false;
      cx.notify();
    });
  }

  render() {
    const t = theme();
    const WIDTH = props()?.width ?? DEFAULT_WIDTH;
    const SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
    const refresh = h_flex().id("screens-refresh").size(22).flex_none().items_center().justify_center().rounded(6)
      .text_size(14).text_color(t.dim)
      .when(!this.busy, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.refresh(cx)).child("↻"))
      .when(this.busy, (el) => el.child(div().frames(SPIN, 80)));
    const zoom = (s) => openOverlay({ mod: "hx-screens-view", kind: "dialog", props: { name: s.name }, width: 1100, height: Math.round(1060 * (s.h || 9) / (s.w || 16)) + 90 });
    const tile = (s) => v_flex().id(`scr-${s.name}`).flex_none().gap(6).py(8)
      .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child(s.name))
      .child(s.path
        ? h_flex().id(`zoom-${s.name}`).w(WIDTH).flex_none().cursor_pointer().on_click((_e, cx) => zoom(s))
          .child(image(rel(s.path)).w(WIDTH).h(Math.round(WIDTH * (s.h || 9) / (s.w || 16))).rounded(6))
        : div().text_size(11).text_color(t.dim).child(
          /could not create image/.test(s.error ?? "") || /no image/.test(s.error ?? "")
            ? "No screenshot. On a Mac, allow Screen Recording for herdr-core / Terminal in System Settings."
            : s.error ?? "No screenshot"));
    return v_flex().size_full().min_h(0)
      .child(h_flex().h(36).px(14).flex_none().items_center().gap(8)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("Screens"))
        .child(div().flex_1())
        .child(refresh))
      .child(v_flex().id("hx-screens-list").flex_1().min_h(0).px(14).pb(10).gap(8).overflow_y_scrollbar()
        .children(this.shots.map(tile))
        .when(!this.shots.length && this.busy, (el) => el.child(div().text_size(11.5).text_color(t.dim).child("Taking screenshots…")))
        .when(Boolean(this.err), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(this.err))));
  }
}
