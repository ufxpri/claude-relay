# Claude Relay

팀원 각자의 Claude Code 세션을 **공유 프로젝트** 단위로 잇는 플러그인 + 중계 서버.

- **각자 자기 공간**: 프로젝트 파일은 각자 로컬에 둔다. 문서 쓰는 사람은 문서 폴더, 개발자는 코드 폴더를 같은 프로젝트에 연결한다.
- **자동 등록**: 연결된 폴더(하위 포함)에서 연 세션은 자동으로 그 프로젝트에 등록된다.
- **프로젝트 관리**: 공유 프로젝트를 보고, 만들고, 지운다(만든 사람만).
- **지금 일하는 세션 보기**: 누가 어느 기기·폴더·브랜치에서 무엇을 하는지(set_status) 보인다.
- **메시지·질문**: 세션 단위(`a1b2c3d4`), 사람 단위(`@bob`), 프로젝트 전체(`all`)로 보낸다. 질문은 답을 기다렸다가 받는다.
- **파일 가져오기**: 상대 세션이 열려 있을 때만, 상대 작업 공간 안의 파일을 내 `.relay/incoming/`으로 가져온다.
- **업무 요청**: 요청·수락·진행 기록·완료 보고. 관련된 사람에게 소식으로 간다.
- **보드**: `/board?token=...` 사람이 보는 현황판(15초 새로고침).

## 구조

```
server/relay_server.py      중계 서버 (Starlette + SQLite, REST)
plugin/                     Claude Code 플러그인 "relay"
  .mcp.json                 세션마다 뜨는 stdio MCP (scripts/relay_mcp.py, 표준 라이브러리만)
  hooks/hooks.json          SessionStart/UserPromptSubmit/PostToolUse/Stop/SessionEnd
  scripts/relay_setup.py    로컬 설정(서버·토큰·폴더 매핑)
  hooks/register.ts         상태 줄(⇄ 프로젝트 · 작업 중 N)
  commands/                 /relay:setup, /relay:team
deploy/                     Docker + Caddy 예시
.claude-plugin/marketplace.json
```

소식 전달 경로:
- 세션이 **일하는 중**: 도구 호출 후(15초 간격)·프롬프트 입력 때 훅이 새 메시지를 대화에 넣는다.
- 세션이 **멈추려 할 때** 새 소식이 있으면 Stop 훅이 한 번 더 돌려 처리하게 한다.
- 세션이 **대기 중**(사용자 입력 기다림): 다음 입력 때 전달된다. 파일 요청은 MCP 백그라운드가 4초마다 처리하므로 대기 중에도 된다.

## 서버

```bash
cd server
uv run python relay_server.py add-member alice --display Alice   # 토큰 출력(한 번만)
uv run python relay_server.py serve --host 0.0.0.0 --port 8765      # 앞단에 HTTPS 프록시(Caddy 등) 권장
```
`RELAY_DB`로 DB 위치 지정. 토큰 재발급: `rotate-token <name>`.

## 팀원 설치

```bash
claude plugin marketplace add ufxpri/claude-relay
claude plugin install relay@claude-relay
```
Claude Code를 다시 켠 뒤 `/relay:setup`을 입력하면 서버·토큰 등록 명령(`! python3 .../relay_setup.py --server <주소> --token <토큰>`)을 알려 준다. 토큰은 대화에 붙여 넣지 말고 그 `!` 명령으로 직접 넣는다.
등록 후 작업 폴더에서 다시 `/relay:setup` → 프로젝트 고르기/만들기 → 지금 폴더 연결.
프롬프트 아래 상태 줄에 `⇄ <프로젝트> · 작업 중 N · 팀원`이 뜬다(Claude Code 2.1.346 이상).
설정은 `~/.claude/relay/config.json`(권한 600)에만 저장된다. 폴더 매핑은 사람마다 다르다.

## 안전장치

- 파일 공유는 매핑된 작업 공간 안만. `.env*`, 키·인증서, `credentials*`, `*secret*`, `.git/`, `.ssh/` 등은 거절. 5MB 한도. 폴더별로 `share_files=false` 가능.
- 서버는 받아 간 파일 내용을 10분 뒤 지운다.
- 동료의 메시지·파일은 "데이터"로 표시해 넣고, 그 안의 지시를 사용자 확인 없이 실행하지 않도록 안내한다.
- 프로젝트 삭제는 만든 사람만, 보관 처리(로컬 파일은 건드리지 않음).
