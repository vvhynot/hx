// hx screens: a small screenshot of every connected computer's desktop, retaken every 10 seconds.
// shot.py (next to this file) does the capturing: this computer plus every machine hc is connected to.

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { exec, appHome, theme, window, checking, setShared, openOverlay } from "herdr";

// image() paths are relative to the app home
const rel = (p) => {
  const h = appHome().split("\\").join("/").replace(/\/$/, "");
  const q = p.split("\\").join("/");
  return q.startsWith(h + "/") ? q.slice(h.length + 1) : q;
};

const EVERY = 10000;

// VNC Connect: reaches the other computer over Tailscale (both machines are on the same tailnet).
// On a Mac, Screen Sharing handles vnc:// links; on Windows a viewer is started (TightVNC) or the vnc:// handler.
const VNC = { win4090: "100.70.129.23", mac: "100.103.236.9" };
function vncConnect() {
  const mac = window()?.platform === "macos";
  if (mac) return exec("open", [`vnc://${VNC.win4090}`]).catch(() => {});
  // Windows: start the TightVNC viewer directly (no shell, so no quoting trouble)
  return exec("C:/Program Files/TightVNC/tvnviewer.exe", [VNC.mac, "-scale=auto"]).catch(() => exec("explorer.exe", [`vnc://${VNC.mac}`]).catch(() => {}));
}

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
    const out = `${appHome()}/mods/hx-screens-data`;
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
    const SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
    const refresh = h_flex().id("screens-refresh").size(22).flex_none().items_center().justify_center().rounded(6)
      .text_size(14).text_color(t.dim)
      .when(!this.busy, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.refresh(cx)).child("↻"))
      .when(this.busy, (el) => el.child(div().frames(SPIN, 80)));
    const zoom = (s) => openOverlay({ mod: "hx-screens-view", kind: "dialog", props: { name: s.name }, width: 1100, height: Math.round(1060 * (s.h || 9) / (s.w || 16)) + 90 });
    // each screen fills its share of the block and follows it when the block is resized:
    // GPUI draws an image "contain", so it keeps its aspect ratio inside whatever box it gets
    const tile = (s) => v_flex().id(`scr-${s.name}`).flex_1().min_h(0).w_full().gap(6).py(6)
      .when(this.shots.length > 1, (el) => el.child(div().flex_none().text_size(12.5).font_semibold().text_color(t.foreground).child(s.name)))
      .child(s.path
        ? h_flex().id(`zoom-${s.name}`).flex_1().min_h(0).w_full().cursor_pointer().on_click((_e, cx) => zoom(s))
          .child(image(rel(s.path)).size_full().rounded(6))
        : div().text_size(11).text_color(t.dim).child(
          /could not create image/.test(s.error ?? "") || /no image/.test(s.error ?? "")
            ? "No screenshot. On a Mac, allow Screen Recording for herdr-core / Terminal in System Settings."
            : s.error ?? "No screenshot"));
    return v_flex().size_full().min_h(0)
      .child(h_flex().h(36).px(14).flex_none().items_center().gap(8)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("Screens"))
        .child(div().flex_1())
        .child(refresh))
      .child(v_flex().id("hx-screens-list").flex_1().min_h(0).px(14).pb(10).gap(8)
        .children(this.shots.map(tile))
        .when(!this.shots.length && this.busy, (el) => el.child(div().text_size(11.5).text_color(t.dim).child("Taking screenshots…")))
        .when(Boolean(this.err), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(this.err))))
      .child(h_flex().flex_none().px(14).pb(12).child(
        h_flex().id("vnc-connect").w_full().h(30).items_center().justify_center().rounded(6).gap(6)
          .bg(t.hover).text_size(12).font_semibold().text_color(t.foreground)
          .cursor_pointer().hover((st) => st.bg(t.border))
          .on_click(() => { vncConnect(); })
          .child("VNC Connect")));
  }
}
