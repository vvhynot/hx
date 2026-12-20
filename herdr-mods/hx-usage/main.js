// hx usage: the 5-hour limits of acc1..acc4 in one block, the weekly limits of acc1..acc4 in another.
// Claude (acc4): Claude Code's own /usage numbers. Antigravity: Cloud Code quota (hx accounts --json → agy).
// Pro: Gemini + third-party (Claude/GPT) bars. Other plans: one bar for everything.
//   weekly of a non-Pro plan = the cap closest to being reached (the API doesn't split it).

import { View, div, svg, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { spaces, exec, theme, window } from "herdr";

const until = (iso, now) => {
  const m = Math.max(0, Math.round((Date.parse(iso) / 1000 - now) / 60));
  if (m >= 1440) return `${Math.floor(m / 1440)}d ${Math.round((m % 1440) / 60)}h`;
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
};
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1).toLowerCase() : "");

// the leader runs on one computer; another computer only has an old copy of its login, so prefer a fresh value
const fresh = (u) => u && !u.stale && !u.error;
const pickLeader = (a, b) => (fresh(b) ? b : fresh(a) ? a : b ?? a);

// a Coralbricks API key (pi provider "coralbricks"): shown with its own logo instead of pi's
const isCoral = (a) => a.kind === "pi" &&
  (/coral/i.test(a.label ?? "") || Object.keys(a.families ?? {}).some((f) => f.includes("coralbricks/")));

const REFRESH_MS = 5 * 60 * 1000; // automatic refresh; the ↻ button refreshes right away

export default class HxUsage extends View {
  init(_props, cx) {
    this.data = null;
    this.err = "";
    this.busy = false;
    this.lastAt = 0; // ms of the last finished refresh (shown as "Updated HH:MM")
    this.refresh(cx);
    // check often, refresh once REFRESH_MS has passed: a tick skipped while the window was hidden
    // is made up as soon as it is visible again instead of waiting another full interval
    cx.timer.every(15000, (cx) => {
      if (window()?.visible === false) return;
      if (Date.now() - this.lastAt >= REFRESH_MS) this.refresh(cx);
      else cx.notify(); // keeps the "Updated …" age current
    });
  }

  // fresh: the refresh button; skips hx's 60s cache.
  refresh(cx, fresh = false) {
    if (this.busy) return;
    this.busy = true;
    cx.notify(); // the spinner
    const repos = spaces().filter((s) => /^hx ·/.test(s.name) && s.folder);
    const extra = fresh ? ["--fresh"] : [];
    cx.spawn(async (cx) => {
     try {
      const errs = [];
      let data = null;
      // This computer's own accounts first (the app on a Mac reads the Mac's accounts, on Windows the PC's);
      // the hx spaces below are the fallback and where the leader's usage comes from.
      let local = null;
      for (const [cmd, args] of [["cmd", ["/c", "hx", "accounts", "--json", ...extra]], ["hx", ["accounts", "--json", ...extra]]]) {
        try {
          const r = await exec(cmd, args, { timeout: 30000 });
          local = JSON.parse(r.stdout.slice(r.stdout.indexOf("{")));
          break;
        } catch (_e) { /* wrong shell for this OS: try the other */ }
      }
      for (const sp of repos) {
        try {
          const win = /^[A-Za-z]:/.test(sp.folder);
          const r = await exec(win ? "cmd" : "hx", win ? ["/c", "hx", "-C", sp.folder, "accounts", "--json", ...extra] : ["-C", sp.folder, "accounts", "--json", ...extra],
            { timeout: 30000, on: sp.machine ?? null });
          data = JSON.parse(r.stdout.slice(r.stdout.indexOf("{")));
          break; // the accounts are the same for every repo
        } catch (e) {
          errs.push(`${sp.name}: ${String(e).slice(0, 70)}`);
        }
      }
      if (local) {
        // the same accounts are signed in on every computer: where this computer's copy of a login is old
        // (a Claude token only renews when that CLI runs here) use the other computer's fresh numbers
        const old = (u) => !u || u.stale || u.error;
        const accounts = local.accounts.map((acc) => {
          // same name is not enough: the computers can number their accounts differently (acc4 = an API key on
          // the Mac, an Antigravity login on the PC), and borrowing across kinds shows another account's limits
          const other = data?.accounts?.find((x) => x.name === acc.name && x.kind === acc.kind);
          if (!other) return acc;
          if (acc.kind === "claude" && old(acc.usage) && !old(other.usage)) return { ...acc, usage: other.usage };
          if (acc.kind !== "claude" && old(acc.agy) && !old(other.agy)) return { ...acc, agy: other.agy };
          return acc;
        });
        data = { ...(data ?? local), accounts, now: local.now,
                 leader_claude: local.leader_agent === "agy" ? null : pickLeader(local.leader_claude, data?.leader_claude),
                 leader_agent: local.leader_agent, leader_account: local.leader_account,
                 // the leader mode is per repo: the hx space's answer knows it, a plain `hx accounts` may not
                 leader_mode: data?.leader_mode ?? local.leader_mode,
                 leader_effective: data?.leader_effective ?? local.leader_effective,
                 leader_label: data?.leader_label ?? local.leader_label };
      }
      if (data) this.data = data;
      this.err = data ? "" : errs.join(" | ") || "No hx space found";
     } catch (e) {
      this.err = `Refresh failed: ${String(e).slice(0, 80)}`;
     } finally {
      this.busy = false;
      this.lastAt = Date.now();
      cx.notify();
     }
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
          .child(div().flex_1().text_size(11).text_color(t.dim).child(label))
          .child(div().text_size(11).font_semibold().text_color(color).child(pct == null ? "N/A" : `${Math.round(p)}%`)))
        .child(h_flex().h(7).w_full().rounded(4).overflow_hidden().bg(t.input)
          .child(div().h_full().flex_basis(0).flex_grow(p).min_w(0).bg(color))
          .child(div().h_full().flex_basis(0).flex_grow(100 - p).min_w(0)))
        .when(Boolean(note), (el) => el.child(div().text_size(10).text_color(t.dim).child(note)));
    };
    const reset = (iso) => (iso ? `Resets in ${until(iso, d.now)}` : null);

    // the bars of one account for one window ("h5" | "week")
    const bars = (a, win) => {
      const k = `${a.name}-${win}`;
      if (a.kind === "claude") {
        const u = a.usage?.[win];
        const note = a.usage?.error === "token expired" ? "Token expired (renews when it runs)"
          : u ? (a.usage.stale ? ["Previous value", reset(u.resets_at)].filter(Boolean).join(" · ") : reset(u.resets_at)) : "Lookup failed";
        // fallback leader (Gemini leader out of quota): it runs on this Claude account
        const fbLead = d?.leader_mode === "fallback" && d?.leader_effective?.account === a.name;
        return [bar(k, fbLead ? `Leader (fallback): ${d.leader_label}` : "Claude", u?.pct ?? null, note)];
      }
      // an API-key account (pi) is billed per call: it has no 5-hour or weekly cap to show
      if (a.kind === "pi") return [div().id(k).text_size(10).text_color(t.dim).child("API key · no limit")];
      const g = a.agy ?? {};
      if (g.error) {
        const why = { "not signed in": "Not signed in", "token expired": "Token expired (renews when it runs)" }[g.error] ?? g.error;
        return [bar(k, "Antigravity", null, why)];
      }
      // every Antigravity plan reports Gemini and Claude/GPT (third-party) separately, each with a 5h and a weekly cap
      const at = (f) => (win === "h5" ? g[f]?.h5 : g[f]?.week) ?? null;
      const rs = (f) => {
        const r = reset(win === "h5" ? g[f]?.resets_at : g[f]?.week_resets_at);
        return g.stale || g[f]?.carried?.includes(win) ? ["Previous value", r].filter(Boolean).join(" · ") : r;
      };
      // with a Gemini leader, the Gemini quota of its account belongs to the leader and the third-party one to workers
      const lead = d?.leader_account === a.name && d?.leader_mode !== "fallback";
      // Plus plans offer Gemini only: a Third-party bar there would just sit at 0%
      const gem = bar(`${k}-gem`, lead ? "Gemini · leader" : "Gemini", at("gem"), rs("gem"));
      const tp = bar(`${k}-tp`, lead ? "Third-party · workers" : "Third-party", at("tp"), rs("tp"));
      // a window the service never reported has nothing to show: no "N/A" bar
      return [gem, ...(a.third_party === false ? [] : [tp])].filter((_, i) => at(i === 0 ? "gem" : "tp") != null);
    };

    // acc1..acc4, then the leader: the Claude login it runs under (real 5h / weekly %)
    const rowsOf = () => [
      ...(d?.leader_claude ? [{ name: "leader", kind: "claude", plan: d.leader_claude.plan, usage: d.leader_claude }] : []),
      ...(d?.accounts ?? [])];

    const block = (win, title) => v_flex().id(`blk-${win}`).flex_none().py(12).gap(12)
      .child(div().text_size(11.5).font_semibold().text_color(t.dim).child(title))
      .children(rowsOf().map((a) => {
        // Claude rows: show the subscription ("Pro", "Max"), not hx's internal plan name ("claude-pro")
        const plan = cap(a.kind === "claude" ? (a.usage?.plan || a.plan || "") : (a.plan || a.usage?.plan || ""));
        return v_flex().id(`row-${win}-${a.name}`).gap(6)
          .child(h_flex().items_center().gap(8)
            .child(a.kind === "claude" ? svg("icons/claude.svg").size(14).flex_none().text_color("#D97757")
              : isCoral(a) ? image("mods/hx-usage/coralbricks.png").w(14).h(14).flex_none()
              : a.kind === "pi" ? svg("icons/pi.svg").size(14).flex_none().text_color(t.foreground)
              : image("icons/antigravity.svg").w(14).h(14).flex_none()) // full colour: keeps its gradient
            .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child(a.name.toUpperCase()))
            .child(div().flex_1())
            .child(div().text_size(10.5).font_semibold().text_color(t.dim).child(plan)))
          .children(bars(a, win));
      }));

    const SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
    // refresh button; while a fetch runs it turns into a spinner
    const refresh = h_flex().id("usage-refresh").size(22).flex_none().items_center().justify_center().rounded(6)
      .text_size(14).text_color(t.dim)
      .when(!this.busy, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => this.refresh(cx, true))
        .child("↻"))
      .when(this.busy, (el) => el.child(div().frames(SPIN, 80)));

    return v_flex().size_full().min_h(0).border_t(1).border_color(t.border)
      .child(h_flex().h(36).px(14).flex_none().items_center().gap(8)
        .child(div().text_size(11).font_semibold().text_color(t.dim).child("Usage"))
        .child(div().flex_1())
        .when(this.lastAt > 0, (el) => el.child(div().text_size(10).text_color(t.dim)
          .child(`Updated ${new Date(this.lastAt).toTimeString().slice(0, 5)}`)))
        .child(refresh))
      .child(v_flex().id("hx-usage-list").flex_1().min_h(0).px(14).pb(10).gap(8).overflow_y_scrollbar()
        .when(Boolean(d), (el) => el.child(block("h5", "5-hour limit")).child(block("week", "Weekly limit")))
        .when(!d && this.busy, (el) => el.child(div().text_size(11.5).text_color(t.dim).child("Loading usage…")))
        .when(Boolean(this.err), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(this.err))));
  }
}
