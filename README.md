# hx

[herdr](https://herdr.dev) 위에서 **리더(Claude Code · Opus) 1명 + 워커 여러 명**으로 코딩 작업을 자동으로 돌리는 하네스.
리더가 계획을 세워 이슈로 올리고, 워커가 태스크별 git 워크트리에서 작업하고, 리더가 리뷰해서 승인(PR/머지)하거나 반려한다.
워커는 Antigravity(agy), Claude Code, Codex, OpenCode, pi 중 어떤 에이전트 계정으로든 돌 수 있다.

## 1. 설치 (컴퓨터마다 한 번)
필요한 것: Python 3.9+, git, [herdr](https://herdr.dev), [Claude Code](https://claude.ai/code)(리더), `gh`(팀 모드), 워커로 쓸 에이전트 CLI.

```bash
git clone https://github.com/vvhynot/hx ~/Developer/hx   # private 저장소 — gh auth login 먼저
~/Developer/hx/install.sh          # ~/.local/bin/hx 링크 + ~/.hx 준비 (Windows: install.ps1)
brew install herdr gh              # macOS
gh auth login
```
업데이트는 `git -C ~/Developer/hx pull` 이면 끝 (돌고 있는 배정기는 쉬는 틈에 새 코드로 재시작한다).

### Windows 참고
PowerShell에서 아래처럼 설치한다 (Windows Terminal 권장).
```powershell
git clone https://github.com/vvhynot/hx "$HOME\Developer\hx"   # PowerShell은 따옴표 안의 ~를 펼쳐 주지 않아서 $HOME을 쓴다
powershell -ExecutionPolicy Bypass -File "$HOME\Developer\hx\install.ps1"   # hx.cmd + ~\.hx 준비, PATH 등록
powershell -ExecutionPolicy Bypass -c "irm https://herdr.dev/install.ps1 | iex"   # herdr CLI
```
- **herdr는 CLI를 설치해야 한다.** herdr.dev 첫 화면의 Windows 명령은 별개 제품인 데스크톱 앱(`herdr-app.exe`, `hc.exe`)이라 `herdr server`가 없다. 설치 후 새 터미널에서 `herdr --version`이 나오는지 확인한다.
- `hx`는 PowerShell/cmd에서 실행한다 (`~\.local\bin\hx.cmd`). Git Bash에는 같은 이름의 셸 스크립트가 따로 있을 수 있어서 옛 사본이 돌 수 있다.
- **agy 계정은 계정마다 로그인이 따로 저장된다.** agy는 토큰을 Windows 자격 증명 관리자의 항목 하나(`gemini:antigravity`)에 넣는데, 이건 `HOME`을 바꿔도 모든 계정이 같이 쓴다. 그래서 hx가 Windows에서 agy를 띄울 때 SSH 환경변수를 줘서, agy가 키링을 건너뛰고 `~\.hx\accounts\accN\home` 아래 파일에 토큰을 저장하게 한다.
  - 이 모드에서는 로그인 때 브라우저가 자동으로 안 열리고 URL을 열어 코드를 붙여넣으라고 할 수 있다.
  - 토큰이 평문 파일로 저장되므로 `~\.hx\accounts` 폴더를 다른 사람과 공유하지 않는다.
  - 이 방식을 넣기 전에 만든 agy 계정은 모두 같은 로그인을 읽고 있으니 `hx auth login accN`으로 한 번씩 다시 로그인한다 (계정 선택 화면에서 원하는 Google 계정을 직접 고른다).
- herdr의 `terminal attach`는 Windows에서 지원되지 않는다.

## 2. 워커 계정 추가
opencode의 `auth login`이나 pi의 `/login`처럼 **어떤 서비스 계정인지 고르고 → 로그인**하면 된다.
```bash
hx auth add            # 일반 터미널에서 (Claude Code의 ! 로는 안 됨 — 입력/브라우저 로그인이 필요)
```
```
Add a worker account — select provider  ↑↓ move · type to search · enter select · esc cancel
  search:
❯ Google · Antigravity          Google account — Gemini 4, Claude 4.6, GPT-OSS · via agy
  Anthropic · Claude Pro/Max    subscription sign-in · via claude
  Anthropic · API key           console.anthropic.com key · via claude
  OpenAI · ChatGPT Plus/Pro     subscription sign-in (Codex) · via pi
  OpenAI · API key              platform.openai.com key · via pi
  GitHub Copilot                subscription sign-in · via pi
  xAI · Grok subscription       subscription sign-in · via pi
  Kimi Code                     subscription sign-in · via pi
  OpenRouter                    sign-in · via pi
  Other API key                 Gemini API, DeepSeek, Mistral, Groq, … · via pi
  Other providers via OpenCode  OpenCode's own provider list · needs opencode
```
1. 서비스를 고른다 (화살표 또는 글자를 쳐서 검색).
2. 어떤 CLI로 돌릴지는 hx가 정한다 — 설치된 것 중 첫 번째 (예: OpenAI는 codex가 있으면 codex, 없으면 pi). 하나도 없으면 설치 명령을 보여주고 바로 설치할지 묻는다.
3. 로그인: 구독 계정은 그 CLI의 브라우저 로그인 화면이 바로 열린다 (pi는 `/login <서비스>`까지 hx가 입력해 준다). API 키는 화면에 보이지 않게 입력받아 그 계정 폴더에만 저장한다.
4. 실제 요청으로 테스트하고, 어느 난이도(tier)에 쓸지 고른다 (pi는 그 서비스의 모델 목록에서 고른다).

- 한 번 로그인하면 계속 유지된다. 계정마다 로그인 정보가 `~/.hx/accounts/accN/`에 따로 있어서 같은 서비스 계정 여러 개를 같이 쓸 수 있다.
- `hx auth status` — 계정별 서비스와 로그인 상태
- 비대화형: `hx auth add --provider anthropic --label me@example.com --tiers hard,normal`
  (API 키는 `HX_API_KEY=... hx auth add --provider api-key --pi-provider deepseek`, 실행할 CLI 지정은 `--via pi`)
- 기타: `hx auth login acc2`(다시 로그인 / 새 키) · `hx auth test acc2`(실제 요청 테스트) · `hx auth logout acc2` ·
  `hx auth remove acc2`(휴지통으로) · `hx auth renumber`(acc2, acc3 → acc1, acc2로 당기기)

## 3. 평소 사용 흐름
```bash
cd ~/내프로젝트               # git 저장소, GitHub 리모트 origin 필요 (팀 모드)
hx up "하고 싶은 일"          # herdr에 리더가 뜨고 알아서 진행
herdr                         # 화면 보기 (빠져나오기: ctrl+b 다음 d — 팀은 계속 돌아감)
```
herdr 사이드바:
```
▾ hx · 내프로젝트            ← 리더 (Claude Opus)
   ├ T-005 · w1 · 4-hydrogen-high   ← 태스크마다 하위 워크스페이스 (그 태스크의 워크트리)
   ├ T-006 · w2 · opus-4-6-thinking
   └ T-004 · review
```
- `hx up`은 리더와 백그라운드 **배정기**(`hx dispatch`)를 띄운다. 배정기가 대기 중인 태스크를 워커 슬롯(w1..wN)에 나눠 주고, 태스크마다 리더 아래 하위 워크스페이스를 열어 그 안에서 에이전트를 돌린다.
- 하위 워크스페이스는 태스크가 머지/취소되면 닫힌다. 반려되면 같은 워크스페이스에서 다시 작업한다.
- 목표를 주면 리더가 새 대화로 시작하고, 목표 없이 `hx up`만 하면 리더가 **자기 이전 대화**를 이어서 연다.
- 동시 작업 수는 config의 `workers` (이번 세션만 바꾸려면 `hx up --workers 2`).

이후 사용자가 할 일은 두 가지뿐이다.
1. **리더 창에서 대화**: 방향을 바꾸거나, 질문에 답하거나, 추가 요청을 한다.
2. **GitHub에서 PR 머지** (팀 모드): PR이 머지되면 그걸 기다리던 다음 작업이 자동으로 시작된다. (5분마다 확인, 바로 확인은 `hx sync`)

재부팅 등으로 창이 비었으면 다시 `hx up`. 같은 저장소의 hx 워크스페이스가 있으면 재사용하고 꺼진 것만 다시 띄운다.
끝낼 때는 `hx down` — 하위 워크스페이스까지 닫히고, 돌던 태스크는 대기열로 돌아갔다가 다음 `hx up`에서 이어진다.

## 4. 자동으로 진행되는 것
```
목표 → 리더(Opus)가 장기 계획을 세워 에픽 이슈 작성
     → 세부 작업을 하위 이슈로 작성 (지금 할 일은 대기열, 나중 일은 backlog)
     → 배정기가 워커 슬롯에 배정 → 태스크별 하위 워크스페이스에서 에이전트가 작업
     → 리더가 diff를 보고 테스트를 돌려서 리뷰
        ├ 부족함 → 반려 + 피드백 (필요하면 난이도를 올려서 재작업)
        └ 통과   → 팀 모드: PR 생성 / 솔로 모드: 바로 머지 + push
```

## 5. 모드 (저장소별로 저장됨)
```bash
hx mode          # 현재 모드 보기
hx mode team     # 기본값: 승인하면 PR 생성, 머지는 사용자가
hx mode solo     # 승인하면 바로 main에 머지 + push + 이슈 닫기 (GitHub 없어도 됨)
```

## 6. 상황 보기
| 명령 | 내용 |
|---|---|
| `hx status` | 배정기, 워커 슬롯, 태스크 현황, 계정 사용량 |
| `hx ls` / `hx ls --all` | 태스크 목록 (`--all`은 끝난 것까지) |
| `hx epic show` | 에픽별 하위 태스크 진행 상황 |
| `hx show T-003` | 스펙, 반려 이력, 워커 보고서 |
| `hx diff T-003` | 변경 내용 |
| `hx log T-003 -f` | 워커 로그를 실시간으로 보기 |
| `hx peek T-003` / `hx peek w2` / `hx peek leader` | 화면 엿보기 (herdr에 붙지 않고) |
| `hx accounts` | 계정별 사용량과 쿨다운 상태 |
| `hx leader-mode` | 리더 모드: Gemini 리더(primary) / 쿼터 소진 시 대신 도는 Claude 리더(fallback) |
| `hx models --refresh` | 등급별 모델 순서와 지금 쓸 수 있는지 |

## 7. 직접 개입할 때 (평소엔 리더가 함)
```bash
hx new "제목" -t hard|normal|easy [-m 모델] [-e 에픽번호] [-a T-001] [--backlog] -s "설명"
hx new -i 34 -t normal             # 이미 있는 GitHub 이슈 #34를 태스크로
hx start T-005                     # backlog를 대기열로
hx approve T-003                   # 승인 (팀: PR / 솔로: 머지)
hx approve T-003 --partial         # 이슈 일부만 다룬 태스크: "Part of #N", 이슈는 열어 둠
hx reject T-003 "고칠 점" -t hard  # 반려 + 난이도 올리기
hx retry T-003 / hx cancel T-003 --clean
hx sync                            # PR 머지 여부 바로 확인
```

## 8. 모델 규칙 (`~/.hx/config.json`의 `tiers`)
앞 모델의 쿼터가 **모든 계정에서** 떨어지면 다음 모델로 넘어간다. 그 에이전트 계정이 없거나 agy가 제공하지 않는 모델은 건너뛴다.

| 난이도 | 기본 순서 | 이유 |
|---|---|---|
| hard | Claude Opus 5.5 High → Gemini 4 Carbon High → Claude Opus 5.6 (Claude 구독) → Gemini 4 Neon High → Hydrogen XHigh | 코딩 최상위 두 모델(Opus 5.5 ≈ Carbon)을 서로 다른 할당량(Antigravity Claude / Antigravity Gemini / Claude 구독)으로 번갈아 둬서 어려운 작업이 오래 이어지게 |
| normal | Gemini Helium High → Gemini 4 Hydrogen High → Claude Sonnet 5.6 Medium (Claude 구독, `claude:sonnet@medium`) → Claude Sonnet 5.5 Medium (Antigravity Pro) | Helium이 Hydrogen보다 싸고 좋아서 Plus/Free 계정에서 먼저 쓰고, 할당량이 떨어지면 Hydrogen, 그다음 Claude로 |
| easy | Gemini Helium Low → Gemini 4 Hydrogen Low → Claude Haiku 5.5 (Claude 구독) | 짧고 기계적인 작업 |
| research | Gemini Helium High → Helium Medium → Hydrogen High → Claude Sonnet (Claude 구독) | 조사·문헌·로그 분석 같은 읽기 작업. 리더 할당량을 아끼려고 워커(Helium)에게 맡기고, 결과는 `docs/research/<주제>.md` 와 5줄 요약으로 받는다 |

### 플랜 (계정마다 쓸 수 있는 모델)
Antigravity는 플랜마다 모델이 다르다 (2026-11-30부터 Free/Plus는 Hydrogen만, Pro는 Neon·Carbon·Hydrogen + Claude 5.5; 2026-12에 Helium이 추가돼 Plus에서도 쓸 수 있다).
```bash
hx auth plan                 # 플랜과 계정별 지정 보기
hx auth plan acc1 plus       # free / plus: gemini-helium-*, gemini-4-hydrogen-* (rank 1 / 2)
hx auth plan acc3 pro        # pro: Carbon·Neon·Claude (rank 3) — Helium·Hydrogen은 Plus 계정에 맡긴다
```
- 계정이 쓸 수 있는 모델 = agy가 그 계정에 주는 목록 ∩ 플랜이 허용하는 패턴. 플랜은 config의 `plans`에서 고친다.
- 여러 계정이 같은 모델을 쓸 수 있으면 **rank가 낮은 플랜부터** 쓴다. 그래서 Helium·Hydrogen은 무료 계정들이 먼저 맡고,
  유료 계정은 무료 계정들의 할당량이 모두 떨어졌을 때만 이 모델들을 맡는다 — 유료 할당량은 Carbon/Neon/Claude 5.5용으로 남는다.
- Claude 구독(`claude:opus`, `claude:sonnet`)은 config `claude_aliases`로 최신 ID(지금 `claude-opus-5-6`, `claude-sonnet-5-6`)를 직접 넘긴다 — Claude Code의 `opus`/`sonnet` 별칭이 새 모델을 늦게 따라가서. 새 모델이 나오면 여기만 바꾸면 된다. Antigravity에는 아직 Claude 5.5만 있다.
- Claude 모델은 Gemini와 할당량이 따로라서, 유료 계정의 Claude 5.5는 Gemini 할당량과 별개로 쓸 수 있다.
- `hx auth add`에서도 플랜을 묻는다 (`--plan pro`).

- 모두 막히면 비상용 `fallback_models`(Claude 구독의 Sonnet).
- Claude Pro 구독에는 Fable이 포함되지 않는다 (추가 크레딧 필요). Fable을 쓸 수 있는 계정이면 hard 맨 앞에 `claude:fable`을 넣으면 된다.
- 모델 이름: 그냥 쓰면 Antigravity 모델, 다른 에이전트는 `에이전트:모델` — `claude:opus`, `claude:sonnet`, `codex:default`,
  `opencode:anthropic/claude-sonnet-4-6`, `pi:default` (`default` = 그 CLI의 기본 모델). Claude Code는 `claude:sonnet@medium`처럼 `@`로 effort를 붙인다. Claude Code 계정의 `opus`/`sonnet`은 항상 최신 모델로 연결된다.
- `hx auth add`로 Claude/Codex 등 계정을 추가하면 어느 등급에 넣을지 물어본다 (맨 뒤에 추가 — 순서는 config에서 바꾼다).
- 계정은 **지금 실행 중인 작업 수 → 모델 계열별 사용량 → 총 사용량** 순으로 적게 쓴 쪽을 골라서 고르게 쓴다.
- 쿼터가 떨어지면 그 계정의 해당 모델 계열만 30분 쉬고, 다른 계정으로 바로 넘어간다. 서버가 바쁘면(503) 잠시 뒤 재시도한다.

## 9. 문제가 생겼을 때
| 증상 | 해결 |
|---|---|
| `hx auth status`에 `⚠ blocked` | `hx auth test accN` → 출력된 링크/안내대로 계정 인증 → 다시 실행 |
| 태스크가 `failed` | `hx show T-00X`로 원인 확인 후 `hx retry` |
| PR이 머지됐는데 다음 작업이 안 움직임 | `hx sync` |
| `hx status`에 dispatcher not running | `hx up` (리더는 그대로 두고 배정기만 다시 띄운다) |
| 배정기 기록 | `<저장소>/.hx/logs/dispatch.log` |

## 10. 파일 위치
- 코드: 이 저장소 (`hx.py`, 리더 지침 `leader.md`). `~/.local/bin/hx`가 `hx.py`를 가리킨다.
- 설정: `~/.hx/config.json` — 처음 실행 때 만들어진다. 예시는 [`config.example.json`](config.example.json).
- 리더 지침을 이 컴퓨터에서만 바꾸려면 `~/.hx/leader.md`를 만들면 그게 우선한다.
- 계정 로그인: `~/.hx/accounts/accN/` (**절대 저장소에 넣지 말 것**) · 사용량: `~/.hx/state/`
- 저장소별 상태: `<저장소>/.hx/` (git에서 자동 제외)
- 잠자기 방지: 배정기가 떠 있는 동안 맥이 잠들지 않음 (`caffeinate`). 끄려면 `"prevent_sleep": false`.
- 리더에게 가는 `[hx]` 알림: 리더가 승인 대화상자에 멈춰 있으면 `.hx/leader_queue.json`에 쌓였다가 풀리면 전달된다.
- 리더 폴백 (`leader_agent: "agy"`일 때): 리더 계정의 Gemini 쿼터(5시간 또는 주간)가 바닥나면 배정기가 리더 창의 리더를 `leader_fallback`의 Claude 리더(기본 acc1 · claude-opus-5-6)로 바꿔 띄우고, 쿼터가 리셋되거나 두 창 모두 `resume_below_pct`(90%) 아래로 내려가면 Gemini 리더로 되돌린다(최소 10분 간격). 상태는 `.hx/leader_mode.json`, 확인은 `hx leader-mode`, 강제 전환은 `hx leader --mode fallback|primary` (`--mode auto`까지 유지). 전환 순간 리더가 하던 턴은 끊긴다.
- 빌드 캐시 정리 (`cache_janitor`, 기본 켜짐): 배정기가 10분마다 백그라운드에서 `.hx/wt`를 정리한다. 머지·취소된 태스크의 워크트리는 통째로 지우고(취소인데 커밋 안 된 변경이 있으면 워크트리는 두고 캐시만), `review`/`failed`/`pr`로 `keep_hours`(6시간) 넘게 지난 태스크와 git에 등록되지 않은 디렉터리는 빌드 출력(`target/`, `build/`)만 지운다. running/queued/backlog 태스크와 러너가 살아 있는 워크트리는 건드리지 않는다. 바로 확인/실행: `hx gc --dry-run` / `hx gc`. 끄려면 `"cache_janitor": {"enabled": false}`.
- 임시 폴더의 빌드 출력도 정리한다: 에이전트가 임시 폴더(`<temp>/claude`)에 남긴 cargo 출력 중 `scratch_hours`(2시간) 동안 쓰지 않은 것. cargo가 남긴 표식(`CACHEDIR.TAG`, `.rustc_info.json`)이 있는 폴더만 지우고 소스와 결과는 둔다. 드라이브 여유가 `min_free_gb`(60) 아래면 두 시간 모두 1시간으로 줄어든다.
- 부하 조절 (`load_guard`): 1분 평균 CPU가 `max_cpu`(85%)를 넘거나, 남은 메모리가 `min_free_ram_gb`(3), 남은 디스크가 `min_free_disk_gb`(20)보다 적으면 새 태스크를 시작하지 않는다. 돌고 있는 태스크는 그대로 둔다. 시작 간격은 `start_gap_sec`(20초). 0이면 그 제한을 끈다.
- 워커 환경 (`worker_env`): 모든 워커에 넣을 환경 변수. Rust 저장소라면 `{"CARGO_INCREMENTAL": "0", "CARGO_PROFILE_DEV_DEBUG": "0", "CARGO_BUILD_JOBS": "3"}`처럼 두면 워크트리마다 생기는 증분 캐시와 디버그 정보를 안 써서 SSD 쓰기가 크게 준다. 워커 프롬프트에도 이 값을 알린다.
- 낮은 우선순위 (`worker_low_priority`, 기본 켜짐): 워커와 그 빌드는 보통보다 낮은 우선순위로 돌아 화면 작업이 느려지지 않는다.
- 컴파일 결과 공유 (`sccache`, 기본 꺼짐): `true`나 캐시 크기(`"20G"`)를 주면 워커들이 이미 컴파일한 외부 라이브러리를 다시 쓴다. `sccache`가 설치돼 있어야 하고 서버는 디스패처가 띄운다. 새 worktree의 첫 빌드가 약 25% 빨라졌다.
- 워커 CPU 몫 (`worker_cpu_share`, 기본 100 = 제한 없음, Windows): 워커와 그 빌드·테스트가 함께 쓸 수 있는 논리 프로세서의 비율(%). 앞쪽 프로세서(빠른 코어)는 화면 작업용으로 비워 둔다. `load_guard`는 새 태스크만 막지만 이 값은 돌고 있는 빌드도 묶어 CPU가 100%로 붙지 않게 한다. `worker_cpu_fast_first`를 켜면 반대로 워커가 앞쪽(빠른 코어)을 쓰고 뒤쪽(느린 코어)을 비워 둔다. 빠른 코어와 느린 코어가 섞인 CPU에서 빌드가 크게 빨라진다. 비율은 느린 코어까지 넓혀도 된다(예: i9-13950HX는 88 = 32개 중 28개). Windows는 우선순위 낮은 작업을 느린 코어로만 몰아넣는데, 디스패처가 워커 프로세스에 그러지 말라고 표시해서 빠른 코어부터 채운다.
- 끝난 태스크 터미널 닫기 (`close_task_terminals`, 기본 켜짐): 태스크가 머지·취소·닫힘(`merged`/`cancelled`/`closed`)이 되면(`hx approve`, `hx cancel`, PR 머지 감지) 그 태스크의 워커 터미널(`<저장소>-t-NNN`)과 에이전트 터미널(`<저장소>-t-NNN-agy`)을 `hc kill` + `hc rm`으로 닫아 탭이 쌓이지 않게 한다. 배정기도 10분마다 이 저장소의 태스크 터미널 중 태스크가 끝났거나 없는 것을 정리한다. running/queued/review/failed/pr 태스크, 러너가 살아 있는 태스크, 리더 터미널은 건드리지 않는다. 끄려면 `"close_task_terminals": false`.
- `"shared_cargo_target": true`면 워커들의 cargo가 저장소당 하나인 `.hx/cargo-target`을 같이 쓴다(`CARGO_TARGET_DIR`가 이미 있으면 그대로). 디스크는 아끼지만 동시 빌드가 잠금으로 줄을 서므로 기본은 꺼짐.
- herdr 세션: 기본 세션을 쓴다. 따로 쓰려면 `"herdr_session": "hx"` → 보기는 `herdr --session hx`.

## 11. 여러 컴퓨터 (`--on`)
config의 `machines`에 SSH로 닿는 컴퓨터를 적어 두면 어느 쪽에서든 다른 컴퓨터에 팀을 띄우고 조작한다.
```bash
hx machines                          # 목록
hx --on win up "목표"                # 지금 폴더와 같은 이름의 저장소를 그 컴퓨터의 repos_root 아래에서 실행
hx --on mac status
herdr --remote <ssh 호스트>          # 그 컴퓨터의 팀 화면 보기
hx machines --push                   # git 없이 코드를 복사하고 싶을 때 (보통은 각 컴퓨터에서 git pull)
```
- 각 컴퓨터는 자기 계정 로그인, 설정, 사용량 기록을 따로 가진다. 저장소는 양쪽에 각각 클론돼 있어야 한다.
- macOS의 herdr 서버는 Mac에서 직접 켜 두는 게 좋다. SSH로 켜면 키체인에 저장된 로그인이 그 서버의 워커에서 안 될 수 있다.

## 12. herdr 데스크톱 앱 백엔드 (`hc`)
herdr 데스크톱 앱(herdr-app + herdr-core의 `hc`)을 쓰면 리더와 워커가 앱 사이드바에 바로 뜬다. 독립 실행형 herdr CLI(TUI)와는 서버가 달라서 `hx`가 어느 쪽에 띄울지 고른다.
```jsonc
// ~/.hx/config.json
"mux": "auto"     // auto(기본) | hc | herdr
```
- `auto`: 이 저장소의 살아 있는 세션이 쓰던 백엔드를 그대로 쓰고, 없으면 앱이 떠 있을 때 `hc`, 아니면 `herdr`.
- 한 번만 바꾸려면 `hx up --mux hc|herdr "목표"`. 이미 열린 세션은 그대로 남는다 (옮기려면 `hx down` 후 다시 `hx up`).
- `hc`·`herdr-app`이 PATH에 없으면 `"hc_path"`, `"herdr_app_path"`로 지정한다 (Windows는 `%LOCALAPPDATA%\Programs\herdr-core`/`herdr-app`을 자동으로 찾는다).

앱에서 보이는 모습
```
Space  hx · <repo>
  ├ 탭 leader                      ← 터미널 이름 <repo>-leader (Claude Code)
  ├ 탭 T-005 · w1 · hydrogen-low   ← 태스크마다 탭, 터미널 이름 <repo>-t-005 (워크트리에서 실행)
  └ 탭 T-004 · review
```
- 리더와 태스크 터미널은 `hc run --no-parent --outlive-parent`로 띄워서, `hx`를 실행한 터미널이 닫혀도 계속 돈다. 탭에서 직접 입력해도 된다.
- 태스크가 머지/취소되면 그 탭이 닫히고, `hx down`은 Space와 터미널(기록 포함)을 정리한다.
- `.hx/session.json`은 `"mux": "hc"`, `workspace`=Space id, `leader_pane`=hc 터미널 주소(`t7`)를 저장한다.
- `hx peek`는 `hc read`로, 리더에게 가는 `[hx]` 메시지는 `hc send`로 보낸다 (Claude가 떠 있고 확인 창이 없을 때만 전달하고, 아니면 큐에 쌓아 둔다).
- 패널 안 명령은 hc 코어의 환경에서 돌기 때문에 PATH에 의존하지 않고 이 `hx.py`를 파이썬으로 직접 실행한다 (Windows).
- 앱에는 알림 API가 없어서 OS 알림 대신 리더에게 메시지만 전달한다. 같은 폴더 이름의 저장소가 둘이면 터미널 이름에 짧은 해시가 붙는다.
- 앱 창이 닫혀 있으면 `hx up --mux hc`는 안내를 내고 멈춘다. 먼저 `herdr-app`을 연다.
- **Antigravity 워커를 Agents 목록에 띄우기 (실험)**: 앱은 agy가 대화형일 때만 에이전트로 인식하고 `agy -p`는 인식하지 못한다. `"agy_interactive": true`(config 또는 `<repo>/.hx/settings.json`)로 켜면 `hc` 백엔드에서 Antigravity 워커를 대화형 agy로 태스크 터미널의 하위 터미널에 띄워서, 앱이 그 태스크 탭의 서브에이전트(Antigravity)로 보여 준다.
  - 완료는 에이전트의 턴이 끝난 것으로 판단하고(상태 `done`), 보고서는 에이전트가 쓰는 `.hx/reports/T-xxx-aN.md`에서 읽는다 (없으면 화면 텍스트). 끝나면 Ctrl+C 두 번으로 agy를 종료한다. 계정별 환경변수는 `.hx/agent/`의 실행 스크립트로 전달된다.
  - 쿼터·계정 오류는 `agy -p`의 `AGY_ERROR`가 없어서 화면 텍스트(`quota_patterns` 등)로 추정한다. 터미널을 못 띄우면 자동으로 `agy -p`로 돌아간다. Claude 워커(`claude -p`)는 아직 해당 없음.
- 메시지에 붙는 `<hc from=…>` 태그가 거슬리면 `~/.config/herdr-core/config.toml`에 `notes = false`.

## 13. Claude Code 스킬 (`hx-team`)
Claude Code가 이 팀을 `hx` CLI로 조종하게 하는 스킬이 [`skills/hx-team/`](skills/hx-team/SKILL.md)에 있다 (상태 확인, 태스크 만들기, 리뷰·승인·반려, 계정 점검).
`hx up`·`hx approve`처럼 할당량을 쓰거나 PR/머지가 일어나는 일은 사용자에게 먼저 확인하고, 모드는 바꾸지 않는다.
```bash
# macOS / Linux
mkdir -p ~/.claude/skills && ln -s ~/Developer/hx/skills/hx-team ~/.claude/skills/hx-team
# Windows (PowerShell)
Copy-Item -Recurse "$HOME\Developer\hx\skills\hx-team" "$HOME\.claude\skills\hx-team"
```
Windows는 심볼릭 링크 권한 때문에 복사를 권장한다 (업데이트 후 다시 복사).

## 14. herdr 앱의 "Decisions" 블록 (결정 대기 알림)
리더·워커가 작업하다 사용자 판단을 기다리는 일이 화면 아래로 묻히지 않도록, 앱 사이드바의 Agents 위에 **Decisions** 블록을 띄운다 ([`herdr-mods/`](herdr-mods)).
- 올라오는 것: 선택지 질문 중인 에이전트(blocked), 턴을 끝내고 아직 안 본 에이전트(done, 일반 텍스트로 질문한 리더 포함), `hx` 태스크의 `review`·`pr`·`failed`.
- 행을 누르면 창이 열린다. 태스크는 작업 보고를 보여주고 [리뷰 요청] [승인 확정] [반려] [재시도] [취소] [병합 확정] [코멘트 보내기]를 제공한다. 입력칸의 글은 결정과 함께, 또는 코멘트만 리더에게 간다. 에이전트는 마지막 화면을 보며 바로 답장할 수 있다.
- 버튼은 `hx`를 직접 실행하지 않고 **리더에게 메시지**를 보낸다. 승인·병합은 리더가 한다.
- `hx · <repo>` 스페이스를 20초마다 `hx ls`로 읽는다. 다른 컴퓨터의 스페이스(원격 머신)도 읽는다.
```bash
python herdr-mods/install.py          # herdr 앱 창을 연 채로. mods 복사 + hx-main 레이아웃 생성·전환
```
앱 창은 **그 컴퓨터의** `~/.config/herdr-app`을 읽으므로, 창을 여는 컴퓨터마다 한 번씩 실행한다 (`Ctrl+Shift+L`로 원래 레이아웃 `main`과 전환).

### Usage 탭 (계정별 사용량)

오른쪽 패널에 계정마다 5시간 / 주간 사용량 막대가 나옵니다 (`install.py`가 같이 설치, `hx accounts --json`이 데이터).
Claude 계정은 실제 사용률(Claude Code의 `/usage`와 같은 값)이고, Antigravity는 한도를 읽을 수 없으면 "측정 불가"입니다.

### 자동 병합 (`auto_merge`)

`~/.hx/config.json`에 `"auto_merge": true`를 넣으면 team 모드에서도 `hx approve`가 PR을 연 직후 스쿼시 병합까지 합니다
(충돌 등으로 실패하면 PR만 열어 둠). 한 번만 건너뛰려면 `hx approve T-0XX --no-merge`. 기본값은 꺼짐입니다.
