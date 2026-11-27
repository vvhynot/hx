// What to do about one hx-inbox item: read what it is about, answer it, or send a decision to the leader.
// Decisions on tasks go to the leader as a message; the leader runs hx approve / merge itself.
// props: { kind: "task" | "agent", ... }  (see hx-inbox/main.js)

import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { run, props, closeOverlay, theme, exec, hc, notify } from "herdr";

const STATUS_TAG = { review: "승인 대기", pr: "PR 병합 대기", failed: "실패" };

export default class HxInboxAct extends View {
  init(_props, cx) {
    this.p = props() ?? {};
    this.body = ["불러오는 중…"];
    this.msg = "";
    this.sending = false;
    this.text = "";
    this.input = InputState.new({ value: "" });
    this.input.on("change", (_e, cx) => { this.text = this.input.value(); cx.notify(); });
    this.input.on("submit", (_e, cx) => this.submitText(cx));
    this.focused = false;
    this.input.on("focus", (_e, cx) => { this.focused = true; cx.notify(); });
    this.input.on("blur", (_e, cx) => { this.focused = false; cx.notify(); });
    this.handle = cx.focus_handle();
    this.load(cx);
  }

  load(cx) {
    const p = this.p;
    cx.spawn(async (cx) => {
      try {
        let out;
        if (p.kind === "task") {
          const win = /^[A-Za-z]:[\\/]/.test(p.folder ?? "");
          const r = await exec(win ? "cmd" : "hx", win ? ["/c", "hx", "-C", p.folder, "show", p.id] : ["-C", p.folder, "show", p.id],
            { timeout: 25000, on: p.machine ?? null });
          out = r.stdout;
        } else {
          const r = await hc(["read", "--lines", "40", p.address]);
          out = r.stdout;
        }
        const lines = out.replace(/\x1b\[[0-9;]*m/g, "").split(/\r?\n/);
        while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
        // the end of a screen is what matters; a task report is read from the top
        this.body = p.kind === "task" ? lines.slice(0, 60) : lines.slice(-30);
      } catch (e) {
        this.body = ["내용을 불러오지 못했어요: " + String(e)];
      }
      cx.notify();
    });
  }

  // Types `text` into a terminal (the leader, or the agent that is waiting) and closes.
  send(address, text, cx, done = "전달했어요") {
    if (this.sending || !text.trim()) return;
    this.sending = true;
    this.msg = "보내는 중… (입력 중인 초안이 있으면 끝날 때까지 기다려요)";
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await hc(["send", address, text]);
        if (r.code === 0) {
          notify({ title: done, body: text.slice(0, 80), level: "success" });
          closeOverlay(this.p.overlay);
          return;
        }
        this.msg = "보내지 못했어요: " + (r.stderr || r.stdout).slice(0, 120);
      } catch (e) {
        this.msg = "보내지 못했어요: " + String(e);
      }
      this.sending = false;
      cx.notify();
    });
  }

  submitText(cx) {
    const p = this.p;
    if (p.kind === "agent") return this.send(p.address, this.text, cx, "답장했어요");
    return this.reject(cx);
  }

  // A decision to the leader; whatever the person typed in the box goes along as a note.
  leader(cx, text, done) {
    if (!this.p.leader) { this.msg = "이 스페이스에서 리더를 찾지 못했어요"; cx.notify(); return; }
    const note = this.text.trim();
    this.send(this.p.leader, note ? `${text} 코멘트: ${note}` : text, cx, done ?? "리더에게 전달했어요");
  }

  // Only a comment, no decision.
  comment(cx) {
    const note = this.text.trim();
    if (!note) { this.msg = "보낼 코멘트를 입력해 주세요"; cx.notify(); return; }
    if (!this.p.leader) { this.msg = "이 스페이스에서 리더를 찾지 못했어요"; cx.notify(); return; }
    this.send(this.p.leader, `[사용자] ${this.p.id} 코멘트: ${note}`, cx, "코멘트를 리더에게 전달했어요");
  }

  reject(cx) {
    const p = this.p;
    if (!this.text.trim()) { this.msg = "반려 사유나 피드백을 입력해 주세요"; cx.notify(); return; }
    this.send(p.leader, `[사용자] ${p.id} 반려. 피드백: ${this.text.trim()}`, cx, "반려 의견을 리더에게 전달했어요");
  }

  go() {
    const p = this.p;
    closeOverlay(p.overlay);
    if (p.kind === "agent") run("pane.focus", { pane: p.pane });
    else run("space.select", { id: p.space });
  }

  key(e, cx) {
    if (e.key === "escape") { closeOverlay(this.p.overlay); cx.stop_propagation(); }
  }

  render() {
    const t = theme();
    const p = this.p;
    const button = (id, text, kind, action, disabled = false) => {
      const primary = kind === "primary", danger = kind === "danger";
      const color = danger ? t.blocked : t.foreground;
      return h_flex().id(id).h(32).px(14).items_center().rounded(8).flex_none()
        .border_1().border_color(primary ? t.solid : danger ? t.blocked : t.input)
        .bg(primary ? t.solid : t.raised).text_color(primary ? t.solid_foreground : color)
        .text_size(12.5).font_medium().when(disabled || this.sending, (el) => el.opacity(0.45))
        .when(!disabled && !this.sending, (el) => el.cursor_pointer().hover((s) => s.opacity(0.88)).on_click((_e, cx) => action(cx)))
        .child(text);
    };

    const isTask = p.kind === "task";
    const tag = isTask ? STATUS_TAG[p.status] ?? p.status : p.status === "blocked" ? "질문 대기" : "답변 확인 필요";
    const title = (isTask ? `${p.id}  ${p.title}` : p.name) ?? "";

    // ---- actions per kind
    let actions = [], hint = null, placeholder = null;
    if (isTask) {
      const review = button("a-review", "리뷰 요청", "plain", (cx) => this.leader(cx,
        `[사용자] ${p.id} 리뷰해줘. diff를 확인하고 빌드·테스트를 돌려서 문제없으면 내 승인 없이 승인·병합까지 진행하고, 문제가 있으면 반려하거나 나에게 물어봐.`, "리뷰를 요청했어요"));
      if (p.status === "review") {
        actions = [review,
          button("a-approve", "승인 확정", "primary", (cx) => this.leader(cx,
            `[사용자] ${p.id} 승인 확정. 리뷰 규칙대로 네가 hx approve 하고 병합까지 진행해.`, "승인을 리더에게 전달했어요")),
          button("a-reject", "반려", "danger", (cx) => this.reject(cx))];
        hint = "리더가 리뷰 후 스스로 승인·병합합니다. 아래 입력칸의 글은 [반려]면 피드백, [승인 확정]이면 코멘트로 함께 가고, [코멘트 보내기]는 결정 없이 의견만 보냅니다.";
      } else if (p.status === "pr") {
        actions = [review, button("a-merge", "병합 확정", "primary", (cx) => this.leader(cx,
          `[사용자] ${p.id} PR 병합 확정. 진행해.`, "병합을 리더에게 전달했어요"))];
      } else {
        actions = [
          button("a-retry", "재시도", "primary", (cx) => this.leader(cx,
            `[사용자] ${p.id} 재시도해줘. 실패 원인을 보고 필요하면 접근을 바꿔서.`, "재시도를 요청했어요")),
          button("a-cancel", "취소", "danger", (cx) => this.leader(cx,
            `[사용자] ${p.id} 취소해줘.`, "취소를 요청했어요"))];
      }
      // every task kind takes a comment, with the decision or on its own
      placeholder = "리더에게 코멘트 (선택)";
      actions.unshift(button("a-comment", "코멘트 보내기", "plain", (cx) => this.comment(cx), !this.text.trim()));
    } else if (p.status === "blocked") {
      hint = "선택지 질문은 터미널에서 직접 골라야 해요. 이동해서 답해 주세요.";
    } else {
      placeholder = "답장 (Enter로 보내기)";
      actions = ["응, 진행해", "확정", "잠깐 멈춰줘"].map((q, i) =>
        button(`q-${i}`, q, "plain", (cx) => this.send(p.address, q, cx, "답장했어요")));
    }

    const hasInput = Boolean(placeholder);
    const bodyLines = this.body.map((l, i) => div().id(`l-${i}`).text_size(11.5).text_color(t.foreground).whitespace_nowrap().child(l.length ? l : " "));

    return v_flex().id("hx-act").track_focus(this.handle).on_key_down((e, cx) => this.key(e, cx))
      .w_full().h_full().min_h(0).p(18).gap(10).bg(t.popover).text_color(t.foreground)
      .child(h_flex().items_center().gap(8)
        .child(div().flex_none().px(7).h(18).rounded(5).flex().items_center().text_size(10.5).font_semibold()
          .bg(t.blocked + "26").text_color(t.blocked).child(tag))
        .child(div().flex_1().min_w(0).truncate().text_size(14).font_semibold().child(title))
        .child(div().text_size(11).text_color(t.dim).child("Esc")))
      .child(div().text_size(11).text_color(t.dim).child(isTask ? `${p.repo} · 작업 보고` : "터미널 마지막 화면"))
      .child(v_flex().id("hx-act-body").flex_1().min_h(0).p(10).rounded(8).bg(t.background).border_1().border_color(t.input)
        .overflow_y_scrollbar().children(bodyLines))
      .when(hasInput, (el) => el.child(Input.new(this.input).h(36).px(10).rounded(9).border_1()
        .border_color(this.focused ? t.accent : t.input).bg(t.background).text_size(12.8).text_color(t.foreground)))
      .when(Boolean(hint), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(hint)))
      .when(Boolean(this.msg), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(this.msg)))
      .child(h_flex().gap(8).items_center()
        .child(button("a-go", p.kind === "agent" ? "이동" : "스페이스로 이동", p.status === "blocked" ? "primary" : "plain", () => this.go()))
        .child(div().flex_1())
        .children(actions)
        .when(p.kind === "agent" && p.status !== "blocked" && this.text.trim(), (el) =>
          el.child(button("a-send", "보내기", "primary", (cx) => this.submitText(cx)))));
  }
}
