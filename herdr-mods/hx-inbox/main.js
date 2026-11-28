// hx inbox: what is waiting for a decision from the person, above the Agents list.
//  - agents that are blocked (asking something, stuck at a dialog)
//  - hx tasks in `review` (approve / reject), `pr` (merge the PR) or `failed` (retry / cancel)
// Clicking a row goes to that agent or hx space.

import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { agents, spaces, run, exec, hc, theme, window, openOverlay } from "herdr";

const open = (p) => openOverlay({ mod: "hx-inbox-act", kind: "dialog", props: p, width: 640, height: 520 });

const SHOW_FAILED_TASKS = false;
const TASK_LABEL = { review: "승인 대기", pr: "PR 병합 대기", failed: "실패 · 재시도?" };
const TASK_COLOR = { review: "blocked", pr: "done", failed: "blocked" };

export default class HxInbox extends View {
  init(_props, cx) {
    this.tasks = [];
    this.ask = new Set();
    this.busy = false;
    this.refresh(cx);
    cx.timer.every(20000, (cx) => {
      if (window()?.visible === false) return;
      this.refresh(cx);
    });
  }

  // `hx ls` of every "hx · …" space's repo, parsed for the states that need the person.
  refresh(cx) {
    if (this.busy) return;
    this.busy = true;
    // every "hx · …" space, on this computer or on another machine the window is connected to
    const repos = spaces().filter((s) => /^hx ·/.test(s.name) && s.folder);
    cx.spawn(async (cx) => {
      try {
        const found = [];
        // Tasks never need the person: the leader reviews, merges and retries failures itself.
        // Flip to true to list `failed` tasks again.
        for (const sp of SHOW_FAILED_TASKS ? repos : []) {
          // run where the repo lives; a Windows folder (C:\…) needs cmd for hx.cmd
          const win = /^[A-Za-z]:[\\/]/.test(sp.folder);
          const r = await exec(win ? "cmd" : "hx", win ? ["/c", "hx", "-C", sp.folder, "ls"] : ["-C", sp.folder, "ls"],
            { timeout: 25000, on: sp.machine ?? null });
          for (const line of r.stdout.split(/\r?\n/)) {
            // review / pr are the leader's to review and merge; only a failed task needs the person
            const m = line.match(/^(T-\d+)\s+(failed)\s+(.*)$/);
            if (!m) continue;
            const title = (m[3].match(/#\d+\s+(?:PR#\d+\s+)?(.*)$/)?.[1] ?? m[3]).trim();
            found.push({ id: m[1], status: m[2], title, space: sp.id, folder: sp.folder, machine: sp.machine ?? null,
              repo: sp.name.replace(/^hx · /, "") });
          }
        }
        this.tasks = found;
        // A finished agent only counts when its last words ask the person something; a plain "done" report
        // is not a decision. Only leaders in hx spaces are looked at (not other Claude sessions).
        const hxSpaces = new Set(repos.map((s) => s.id));
        const ask = new Set();
        for (const a of agents().filter((x) => x.status === "done" && hxSpaces.has(x.space))) {
          const r = await hc(["read", "--lines", "30", a.address]);
          const tail = r.stdout.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
            .filter((l) => !/auto mode|shells?\b|esc to|Update installed|─{3,}/.test(l)).slice(-10).join("\n");
          if (/[?？]|까요|인가요|할까|될까|괜찮을까|어떻게 할/.test(tail)) ask.add(a.address);
        }
        this.ask = ask;
      } catch (_e) {
        // hx not reachable this time: keep showing the last result
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
  }

  render() {
    const t = theme();
    // blocked: asking through a dialog. done + this.ask: finished its turn with a question in plain text
    // (see refresh); it turns idle (and leaves here) once the person looks.
    const waiting = agents().filter((a) => a.status === "blocked" || (a.status === "done" && this.ask.has(a.address)));
    const items = [
      ...waiting.map((a) => ({
        key: `ag-${a.address}`, color: a.status === "blocked" ? t.blocked : t.done ?? t.blocked,
        tag: a.status === "blocked" ? "질문 대기" : "답변 확인 필요",
        text: a.space_name + (a.tab_name && !/^\d+$/.test(a.tab_name) ? ` · ${a.tab_name}` : ""),
        go: () => open({
          kind: "agent", address: a.address, pane: a.pane, status: a.status,
          name: a.space_name + (a.tab_name && !/^\d+$/.test(a.tab_name) ? ` · ${a.tab_name}` : ""),
        }),
      })),
      ...this.tasks.map((k) => ({
        key: `${k.space}-${k.id}`, color: t[TASK_COLOR[k.status]] ?? t.blocked, tag: TASK_LABEL[k.status],
        text: `${k.repo} ${k.id} ${k.title}`,
        // the leader of that space gets the decision: its agent tab, else the first agent there
        go: () => {
          const here = agents().filter((a) => a.space === k.space);
          const lead = here.find((a) => a.tab_name === "leader") ?? here[0];
          open({ kind: "task", ...k, leader: lead?.address ?? null });
        },
      })),
    ];
    const n = items.length;
    const head = h_flex().h(30).px(14).flex_none().items_center().gap(8)
      .child(div().text_size(11).font_semibold().text_color(t.dim).child("Decisions"))
      .child(div().flex_none().px(6).h(16).rounded(8).flex().items_center().text_size(10.5).font_bold()
        .bg(n ? t.blocked + "33" : t.dim + "22").text_color(n ? t.blocked : t.dim).child(String(n)));
    const rows = items.map((it) => h_flex().id(it.key).h(40).flex_none().px(8).rounded(8).items_center().gap(8)
      .cursor_pointer().hover((s) => s.bg(t.hover)).on_click(it.go)
      .child(div().size(7).flex_none().rounded(4).bg(it.color))
      .child(v_flex().flex_1().min_w(0)
        .child(div().text_size(10.5).font_semibold().text_color(it.color).child(it.tag))
        .child(div().text_size(12).truncate().text_color(t.foreground).child(it.text))));
    return v_flex().size_full().min_h(0).border_t(1).border_color(t.border)
      .child(head)
      .child(n
        ? v_flex().id("hx-inbox-list").flex_1().min_h(0).px(8).overflow_y_scrollbar().children(rows)
        : div().px(14).text_size(12).text_color(t.dim).child("결정할 일이 없어요"));
  }
}
