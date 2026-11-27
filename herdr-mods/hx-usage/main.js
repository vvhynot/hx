// hx usage: per subscription account, a bar for the 5-hour window and below it one for the week.
// Claude: one bar (real numbers, the same as Claude Code's /usage).
// Antigravity: Gemini and third-party (Claude/GPT through Antigravity) bars; only `pro` has the third-party one.
// Antigravity does not expose its quota locally, so those bars say "측정 불가" until a source exists (j.agy).

import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { spaces, exec, theme, window } from "herdr";

const until = (iso, now) => {
  const m = Math.max(0, Math.round((Date.parse(iso) / 1000 - now) / 60));
  if (m >= 1440) return `${Math.floor(m / 1440)}일 ${Math.round((m % 1440) / 60)}시간 후`;
  return m >= 60 ? `${Math.floor(m / 60)}시간 ${m % 60}분 후` : `${m}분 후`;
};

export default class HxUsage extends View {
  init(_props, cx) {
    this.data = null;
    this.err = "";
    this.busy = false;
    this.refresh(cx);
    cx.timer.every(60000, (cx) => {
      if (window()?.visible === false) return;
      this.refresh(cx);
    });
  }

  refresh(cx) {
    if (this.busy) return;
    this.busy = true;
    const repos = spaces().filter((s) => /^hx ·/.test(s.name) && s.folder);
    cx.spawn(async (cx) => {
      const errs = [];
      let data = null;
      // This computer's own accounts first (the app on a Mac reads the Mac's accounts, on Windows the PC's);
      // the hx spaces below are the fallback and where the leader's usage comes from.
      let local = null;
      for (const [cmd, args] of [["cmd", ["/c", "hx", "accounts", "--json"]], ["hx", ["accounts", "--json"]]]) {
        try {
          const r = await exec(cmd, args, { timeout: 30000 });
          local = JSON.parse(r.stdout.slice(r.stdout.indexOf("{")));
          break;
        } catch (_e) { /* wrong shell for this OS: try the other */ }
      }
      for (const sp of repos) {
        try {
          const win = /^[A-Za-z]:/.test(sp.folder);
          const r = await exec(win ? "cmd" : "hx", win ? ["/c", "hx", "-C", sp.folder, "accounts", "--json"] : ["-C", sp.folder, "accounts", "--json"],
            { timeout: 30000, on: sp.machine ?? null });
          data = JSON.parse(r.stdout.slice(r.stdout.indexOf("{")));
          break; // the accounts are the same for every repo
        } catch (e) {
          errs.push(`${sp.name}: ${String(e).slice(0, 70)}`);
        }
      }
      if (local) data = { ...(data ?? local), accounts: local.accounts, now: local.now };
      if (data) this.data = data;
      this.err = data ? "" : errs.join(" | ") || "hx 스페이스가 없어요";
      this.busy = false;
      cx.notify();
    });
  }

  render() {
    const t = theme();
    const d = this.data;

    // one labelled bar: pct = null → not measurable
    const bar = (key, label, pct, note) => {
      const p = pct == null ? 0 : Math.max(0, Math.min(100, pct));
      const color = pct == null ? t.dim : p >= 90 ? t.blocked : p >= 70 ? (t.done ?? t.accent) : t.accent;
      return v_flex().id(key).gap(3)
        .child(h_flex().items_center().gap(6)
          .child(div().flex_1().text_size(11).text_color(t.foreground).child(label))
          .child(div().text_size(11).font_semibold().text_color(pct == null ? t.dim : color).child(pct == null ? "측정 불가" : `${Math.round(p)}%`)))
        .child(h_flex().h(7).w_full().rounded(4).overflow_hidden().bg(t.input)
          .child(div().h_full().flex_basis(0).flex_grow(p).min_w(0).bg(color))
          .child(div().h_full().flex_basis(0).flex_grow(100 - p).min_w(0)))
        .when(Boolean(note), (el) => el.child(div().text_size(10).text_color(t.dim).child(note)));
    };
    const section = (key, title, bars) => v_flex().id(key).gap(7)
      .child(div().text_size(10.5).font_semibold().text_color(t.dim).child(title)).children(bars);

    const cards = [];
    for (const a of d?.accounts ?? []) {
      const plan = a.plan || a.usage?.plan || "";
      const head = h_flex().items_center().gap(8)
        .child(div().flex_1().min_w(0).truncate().text_size(12.5).font_semibold().text_color(t.foreground).child(`${a.name} · ${a.label || "—"}`))
        .child(div().flex_none().text_size(10.5).text_color(t.dim).child(`${a.kind === "claude" ? "Claude" : "Antigravity"}${plan ? " " + plan : ""}`));
      let five, week;
      if (a.kind === "claude") {
        const u = a.usage;
        five = [bar(`${a.name}-5`, "Claude", u?.h5.pct ?? null, u ? `${until(u.h5.resets_at, d.now)} 초기화` : null)];
        week = [bar(`${a.name}-w`, "Claude", u?.week.pct ?? null, u ? `${until(u.week.resets_at, d.now)} 초기화` : null)];
      } else {
        // third-party models only exist on the pro plan
        const kinds = a.plan === "pro" ? [["gem", "Gemini"], ["tp", "서드파티"]] : [["gem", "Gemini"]];
        const g = a.agy ?? {};
        const why = { "not signed in": "로그인 필요", "token expired": "토큰 만료 (워커가 돌면 갱신)" }[g.error] ?? g.error;
        five = kinds.map(([k, l]) => bar(`${a.name}-5-${k}`, l, g[k]?.h5 ?? null,
          g.error ? why : g[k]?.resets_at ? `${until(g[k].resets_at, d.now)} 초기화` : null));
        // Antigravity's quota API only reports the rolling 5h window
        week = kinds.map(([k, l]) => bar(`${a.name}-w-${k}`, l, null, "주간 한도는 조회 불가"));
      }
      cards.push(v_flex().id(`card-${a.name}`).flex_none().p(12).gap(10).rounded(8).bg(t.raised).border_1().border_color(t.input)
        .child(head)
        .child(section(`${a.name}-s5`, "5시간", five))
        .child(section(`${a.name}-sw`, "주간", week)));
    }
    const ld = d?.leader;
    return v_flex().size_full().min_h(0)
      .child(h_flex().h(36).px(14).flex_none().items_center().gap(8)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("Usage"))
        .child(div().flex_1())
        .child(div().text_size(10.5).text_color(t.dim).child("1분마다 갱신")))
      .child(v_flex().id("hx-usage-list").flex_1().min_h(0).px(10).pb(10).gap(8).overflow_y_scrollbar()
        .children(cards)
        .when(Boolean(ld), (el) => el.child(div().text_size(10.5).text_color(t.dim)
          .child(`리더(${ld.model ?? "opus"}) 최근 5시간 ${(ld.h5.tokens / 1e6).toFixed(1)}M 토큰 · 24시간 ${(ld.h24.tokens / 1e6).toFixed(1)}M`)))
        .when(Boolean(this.err), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(this.err))));
  }
}
