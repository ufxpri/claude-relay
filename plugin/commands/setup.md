---
description: Claude Relay 서버 연결과 폴더→프로젝트 매핑 설정 방법 안내
---
Claude Relay 설정을 도와줘. 먼저 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/relay_setup.py" --show`를 실행해서 현재 상태를 보여 줘.

- 서버나 토큰이 없으면: 토큰은 대화에 붙여 넣지 말고, 사용자가 직접 프롬프트에서
  `! python3 "${CLAUDE_PLUGIN_ROOT}/scripts/relay_setup.py" --server <서버 주소> --token <내 토큰>`
  을 실행하도록 정확한 명령(플러그인 경로를 실제 값으로 풀어서)을 안내해.
- 연결돼 있으면 relay 도구 list_projects로 공유 프로젝트를 보여 주고, 지금 폴더를 어느 프로젝트에 연결할지(또는 새로 만들지) 물어본 뒤 bind_directory / create_project를 써.
$ARGUMENTS
