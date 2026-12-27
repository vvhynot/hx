// For model services that answer one request at a time per key (Coralbricks: 429 concurrency_limit).
// Several pi runs of this account share the key: each request waits here for its turn and gives
// the turn back when the answer is complete, so another run can think while this one builds or tests.
// hx loads this file into every pi worker (`pi -e`); HX_ONE_REQUEST_HOSTS names the services (config:
// pi_one_request_hosts). The queue is per account: its lock lies in the account's PI_CODING_AGENT_DIR.
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";

const HOSTS = (process.env.HX_ONE_REQUEST_HOSTS ?? "").split(",").filter(Boolean);
const DIR = process.env.PI_CODING_AGENT_DIR ?? "";
const LOCK = path.join(DIR, "request.lock");
const WAITING = path.join(DIR, "request.waiting"); // pid of a run that waits for its turn, touched while it waits
const LOG = path.join(path.dirname(LOCK), "requests.log"); // times and token counts only, never contents
const STALE_MS = 10 * 60_000; // a holder that got no data for so long has lost its answer
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function tryTake(id: string): boolean {
  try {
    fs.writeFileSync(LOCK, id, { flag: "wx" });
    return true;
  } catch (e: any) {
    // Windows: EPERM / EBUSY while another run is just deleting the file
    if (!["EEXIST", "EPERM", "EBUSY", "EACCES"].includes(e.code)) throw e;
  }
  try {
    const held = fs.readFileSync(LOCK, "utf8");
    const age = Date.now() - fs.statSync(LOCK).mtimeMs;
    const pid = Number(held.split(" ")[0]);
    let alive = true;
    try {
      if (pid) process.kill(pid, 0);
      else alive = age < 2000; // just being written
    } catch (e: any) {
      alive = e.code === "EPERM";
    }
    if ((!alive || age > STALE_MS) && fs.readFileSync(LOCK, "utf8") === held) fs.unlinkSync(LOCK);
  } catch {
    // the holder has just given it back
  }
  return false;
}

function othersWait(): boolean {
  try {
    return Date.now() - fs.statSync(WAITING).mtimeMs < 1500 && fs.readFileSync(WAITING, "utf8") !== String(process.pid);
  } catch {
    return false;
  }
}

function giveBack(id: string) {
  // Windows can refuse for a moment (another run or a virus scanner reads the file); a lock left behind would
  // stop everybody until it is stale
  for (let i = 0; i < 20; i++) {
    try {
      if (fs.readFileSync(LOCK, "utf8") === id) fs.unlinkSync(LOCK);
      return;
    } catch (e: any) {
      if (e.code === "ENOENT") return;
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
    }
  }
}

export default function () {
  const g = globalThis as any;
  if (g.__oneRequest || !DIR || !HOSTS.length) return;
  g.__oneRequest = true;
  // Renaming the process (process.title = "pi") makes macOS put it into the background class: it and every build it
  // starts then run on the slow cores only (a build of 80 s took 24 minutes). Take it out again; `nice 5` of hx stays.
  if (process.platform === "darwin") spawnSync("/usr/sbin/taskpolicy", ["-B", "-p", String(process.pid)]);
  const real: typeof fetch = globalThis.fetch.bind(globalThis);
  let count = 0;
  let lastTurn = 0; // when this run had its last turn

  globalThis.fetch = (async (input: any, init?: any) => {
    const url = String(input?.url ?? input);
    if (!HOSTS.some((h) => url.includes(h))) return real(input, init);
    const signal: AbortSignal | undefined = init?.signal ?? input?.signal;
    const id = `${process.pid} ${++count} ${Date.now()}`;
    const asked = Date.now();
    let began = asked;
    let tail = "";
    const dec = new TextDecoder();
    let noted = false;
    const note = (end: string) => {
      if (noted) return; // the reader may cancel a stream that is complete already
      noted = true;
      const last = (re: RegExp) => [...tail.matchAll(re)].pop()?.[1] ?? "-";
      const line = [new Date().toISOString(), process.pid, `wait=${began - asked}`, `took=${Date.now() - began}`, end,
        `finish=${last(/"finish_reason":\s*"(\w+)"/g)}`, `out=${last(/"completion_tokens":\s*(\d+)/g)}`,
        `in=${last(/"prompt_tokens":\s*(\d+)/g)}`].join(" ");
      try {
        fs.appendFileSync(LOG, line + "\n");
      } catch {}
    };
    for (let round = 0; ; round++) {
      // a run whose tools take no time would get every turn: let one that waits go first
      const yieldUntil = Date.now() - lastTurn < 3000 && othersWait() ? Date.now() + 700 : 0;
      while (Date.now() < yieldUntil || !tryTake(id)) {
        signal?.throwIfAborted();
        if (Date.now() >= yieldUntil) {
          try {
            fs.writeFileSync(WAITING, String(process.pid));
          } catch {}
        }
        await sleep(150 + Math.random() * 200);
      }
      began = Date.now();
      let res: Response;
      try {
        signal?.throwIfAborted();
        res = await real(input, init);
      } catch (e) {
        giveBack(id);
        throw e;
      }
      if (res.status === 429 && round < 60) {
        const text = await res.text().catch(() => "");
        giveBack(id);
        if (text.includes("concurrency_limit")) {
          await sleep(2000 + Math.random() * 2000); // someone outside this queue uses the key
          continue;
        }
        return new Response(text, { status: res.status, statusText: res.statusText, headers: res.headers });
      }
      if (!res.body) {
        giveBack(id);
        return res;
      }
      const reader = res.body.getReader();
      let touched = Date.now();
      const body = new ReadableStream({
        async pull(c) {
          try {
            const { done, value } = await reader.read();
            if (done) {
              giveBack(id);
              lastTurn = Date.now();
              note("done");
              try {
                c.close();
              } catch {} // the reader has cancelled it
              return;
            }
            if (Date.now() - touched > 30_000) {
              touched = Date.now();
              try {
                fs.utimesSync(LOCK, new Date(), new Date());
              } catch {}
            }
            tail = (tail + dec.decode(value, { stream: true })).slice(-6000);
            c.enqueue(value);
          } catch (e) {
            giveBack(id);
            note("broken");
            c.error(e);
          }
        },
        async cancel(reason) {
          await reader.cancel(reason).catch(() => {});
          giveBack(id);
          lastTurn = Date.now();
          note("cancelled");
        },
      });
      return new Response(body, { status: res.status, statusText: res.statusText, headers: res.headers });
    }
  }) as typeof fetch;
  process.on("exit", () => {
    try {
      if (fs.readFileSync(LOCK, "utf8").startsWith(`${process.pid} `)) fs.unlinkSync(LOCK);
    } catch {}
  });
}
