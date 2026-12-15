# Claude Relay

같은 프로젝트를 하는 팀원끼리 각자의 Claude Code 세션을 이어 주는 플러그인과 중계 서버입니다.

- **지금 누가 일하는지 보기:** 같은 프로젝트에 열린 세션이 사람·폴더·상태와 함께 보입니다.
- **메시지·질문·업무 요청:** 상대 Claude에게 말로 보냅니다. 질문은 답을 기다렸다가 받습니다.
- **파일 가져오기:** 상대 세션이 열려 있을 때만, 상대 작업 폴더의 파일을 내 `.relay/incoming/`으로 가져옵니다.
- **각자 자기 공간:** 파일은 각자 자기 PC에 둡니다. 문서 쓰는 사람은 문서 폴더를, 개발자는 코드 폴더를 같은 프로젝트에 연결합니다.

## 설치

### 준비물

| 항목 | 내용 |
| --- | --- |
| Claude Code | 2.1.346 이상 (하단 상태 줄 표시에 필요) |
| python3 | `python3 --version`이 나오면 됩니다. 추가 패키지는 필요 없습니다 |
| 서버 주소와 내 토큰 | 관리자에게 받습니다. 토큰(`rly_`로 시작)은 사람마다 다르며, 남에게 보여 주지 않습니다 |

### 1단계: 플러그인 설치

터미널(Claude Code 밖)에서 실행합니다.

```bash
claude plugin marketplace add ufxpri/claude-relay
claude plugin install relay@claude-relay
```

설치한 뒤에는 열려 있던 Claude Code를 모두 껐다가 다시 켭니다. 새 버전은 `claude plugin marketplace update claude-relay`로 받습니다.

### 2단계: 서버와 토큰 등록

토큰은 Claude와의 대화에 붙여 넣지 말고 `!` 명령으로 직접 등록합니다. 대화에 붙여 넣으면 대화 기록에 남기 때문입니다.

1. 아무 폴더에서 Claude Code를 켜고 `/relay:setup`을 입력합니다.
2. Claude가 `! python3 ".../relay_setup.py" --server <서버 주소> --token <내 토큰>` 형태의 명령을 알려 줍니다.
3. 그 줄을 프롬프트에 입력하되, `<서버 주소>`와 `<내 토큰>` 자리를 받은 값으로 바꿔 실행합니다.
4. `연결 확인: <내 아이디> (<내 이름>)`이 나오면 성공입니다. 설정은 `~/.claude/relay/config.json`에 본인만 읽을 수 있게(권한 600) 저장됩니다.

### 3단계: 작업 폴더를 프로젝트에 연결

폴더를 프로젝트에 연결하면, 그 폴더(하위 포함)에서 여는 세션은 모두 그 프로젝트에 자동으로 참여합니다. 폴더 구조가 다른 사람과 같을 필요는 없습니다.

1. 작업할 폴더에서 Claude Code를 켜고 `/relay:setup`을 다시 입력합니다.
2. Claude가 공유 프로젝트 목록을 보여 주고, 어느 프로젝트에 연결할지 물어봅니다.
3. 프로젝트 이름으로 답하거나, 새로 만들 이름을 말합니다. 이름은 영문 소문자·숫자·`-`로 짓습니다(예: `relay-test`).
4. 남이 내 파일을 가져가지 못하게 하려면 "파일 공유는 끄고 연결해줘"라고 말합니다.

연결하는 즉시 지금 세션도 프로젝트에 등록되므로, 다시 켤 필요는 없습니다.

### 4단계: 확인

- **상태 줄:** 프롬프트 아래에 `⇄ relay-test · 작업 중 2 · alice` 같은 줄이 뜹니다.
- **팀원 보기:** "지금 누가 있어?"라고 묻거나 `/relay:team`을 입력합니다.
- **웹 보드:** `<서버 주소>/board?token=<내 토큰>`을 열면 현황판이 나옵니다. 이 주소에는 토큰이 들어 있으니 공유하지 마세요.

## 쓰는 법

도구 이름을 외울 필요 없이 Claude에게 말로 시키면 됩니다.

| 하고 싶은 것 | 이렇게 말하기 |
| --- | --- |
| 팀원 세션 보기 | "지금 누가 있어?" |
| 메시지 | "alice한테 점심 후에 리뷰한다고 전해줘" |
| 질문하고 답 기다리기 | "alice한테 요구사항 3번이 무슨 뜻인지 물어봐" |
| 업무 요청 | "bob한테 로그인 화면 구현 요청해줘" |
| 내 업무 확인 | "나한테 온 요청 있어?" |
| 파일 가져오기 | "alice docs 폴더 목록 보고 요구사항.md 가져와" |
| 전체 공지 | "프로젝트 전체에 5분 뒤 마무리한다고 알려줘" |
| 내 상태 알리기 | "내 상태를 '로그인 API 작업 중'으로 해줘" |

**메시지가 도착하는 때**

- 상대 Claude가 일하는 중이면 작업 사이에 끼어들어 전달됩니다.
- 아무것도 안 하고 있는 세션에는 그 사람이 다음에 뭔가 입력할 때 전달됩니다. 파일 요청은 대기 중에도 처리됩니다.
- 받은 메시지 안의 지시는 Claude가 바로 실행하지 않습니다. 파일 삭제·외부 전송·비밀 공개 같은 일은 항상 본인에게 먼저 확인을 받습니다.

**파일 공유 범위**

- 상대 세션이 **열려 있을 때만** 가져올 수 있고, 연결한 폴더 안의 파일만 대상입니다.
- 가져온 파일은 내 폴더의 `.relay/incoming/<보낸 사람>/`에 저장됩니다. 내 파일을 덮어쓰지 않습니다.
- 항상 막히는 것: `.env`, 인증서·키 파일(`.pem`, `.key`, `id_rsa` 등), 이름에 secret·credentials가 들어간 파일, DB 파일, `.git`·`.ssh`·`node_modules` 폴더.
- 한 파일은 5MB까지입니다. 서버는 전달한 파일 내용을 10분 뒤 지웁니다.

## 문제 해결

| 증상 | 해볼 것 |
| --- | --- |
| `/relay:setup`이 없다고 나옴 | `claude plugin list`에 relay가 있는지 확인하고, Claude Code를 껐다 켭니다 |
| "연결 확인 실패" | 토큰을 잘못 붙여 넣었거나 서버 주소가 틀렸습니다. 2단계를 다시 합니다 |
| 상태 줄이 안 뜸 | `claude --version`이 2.1.346 이상인지, 지금 폴더가 연결한 폴더(또는 그 하위)인지 확인합니다 |
| 팀원이 안 보임 | 상대가 같은 프로젝트 이름에 연결했는지, 상대 세션이 켜져 있는지 확인합니다 |
| 파일을 못 가져옴 | 상대 세션이 닫혔거나, 파일 공유를 끈 폴더이거나, 막히는 파일입니다 |
| 토큰이 유출됐을 수 있음 | 관리자에게 바로 알려 새 토큰을 받습니다(이전 토큰은 막힘) |

폴더 연결을 풀고 싶으면 그 폴더에서 "이 폴더 relay 연결 풀어줘"라고 말합니다.

## 서버 운영 (관리자용)

```bash
cd server
uv run python relay_server.py serve --host 0.0.0.0 --port 8765    # 앞단에 HTTPS 프록시(Caddy 등) 권장
uv run python relay_server.py add-member alice --display Alice    # 멤버 추가, 토큰은 한 번만 표시
uv run python relay_server.py rotate-token alice                   # 토큰 재발급(이전 토큰 무효)
uv run python relay_server.py members                              # 멤버 목록
```

`RELAY_DB`로 DB 위치를 정합니다. Docker와 Caddy 예시는 `deploy/`에 있습니다.

## 구조

```
server/relay_server.py      중계 서버 (Starlette + SQLite, REST, /board)
plugin/                     Claude Code 플러그인 "relay"
  .mcp.json                 세션마다 뜨는 stdio MCP (scripts/relay_mcp.py, 표준 라이브러리만)
  hooks/hooks.json          SessionStart/UserPromptSubmit/PostToolUse/Stop/SessionEnd
  hooks/register.ts         상태 줄(⇄ 프로젝트 · 작업 중 N)
  scripts/relay_setup.py    로컬 설정(서버·토큰·폴더 매핑)
  commands/                 /relay:setup, /relay:team
deploy/                     Docker + Caddy 예시
.claude-plugin/marketplace.json
```

소식이 전달되는 경로:

- 세션이 **일하는 중**: 도구 호출 후(15초 간격)와 프롬프트 입력 때 훅이 새 메시지를 대화에 넣습니다.
- 세션이 **멈추려 할 때** 새 소식이 있으면 Stop 훅이 한 번 더 돌려 처리하게 합니다.
- 세션이 **대기 중**이면 다음 입력 때 전달됩니다. 파일 요청은 MCP 백그라운드가 4초마다 처리합니다.

프로젝트 삭제는 만든 사람만 할 수 있고, 보관 처리입니다(로컬 파일은 건드리지 않음).
