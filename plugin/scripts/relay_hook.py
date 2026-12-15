#!/usr/bin/env python3
"""Claude Relay 훅. 사용: relay_hook.py <session-start|prompt|post-tool|stop|session-end>

매핑된 디렉터리에서 열린 세션을 프로젝트에 등록하고, 동료가 보낸 메시지·질문·요청 소식을 대화에 넣는다.
설정이 없거나 서버가 죽어 있어도 세션을 방해하지 않는다(항상 exit 0).
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_lib as R  # noqa: E402

POST_TOOL_INTERVAL = 15  # 초. 도구 호출마다 서버를 두드리지 않도록


def emit_context(event: str, text: str) -> None:
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}, ensure_ascii=False))


def on_session_start(cfg: dict, inp: dict) -> None:
    sid, cwd = inp.get("session_id", ""), inp.get("cwd") or os.getcwd()
    old = R.read_state()
    if old.get("session_id") and old["session_id"] != sid and old.get("project"):
        try:  # /clear 등으로 세션 id가 바뀌면 이전 세션을 닫는다
            R.api(cfg, "POST", f"/api/sessions/{old['session_id']}/end", {}, timeout=3)
        except R.RelayError:
            pass
    mapping = R.resolve_project(cfg, cwd)
    st = {"session_id": sid, "cwd": cwd, "project": None, "root": None, "share_files": False, "last_poll": time.time()}
    if not mapping:
        R.write_state(st)
        return
    st.update(project=mapping["project"], root=mapping["root"], share_files=mapping["share_files"])
    R.write_state(st)
    try:
        res = R.register_session(cfg, sid, cwd, mapping)
    except R.RelayError as e:
        emit_context("SessionStart", f"[Claude Relay] 프로젝트 {mapping['project']} 등록 실패: {e}")
        return
    lines = [
        f"[Claude Relay] 이 세션은 공유 프로젝트 '{mapping['project']}'에 등록됐습니다 "
        f"(내 세션 {sid[:8]}, 로컬 작업 공간 {mapping['root']}).",
        "relay MCP 도구로 동료 세션 목록 보기, 메시지·질문 보내기, 열린 세션의 파일 가져오기, 업무 요청을 할 수 있습니다.",
        "작업 방향이 잡히면 set_status로 지금 하는 일을 한 줄로 남겨 동료가 볼 수 있게 하세요.",
    ]
    others = res.get("others") or []
    if others:
        lines.append("지금 이 프로젝트의 다른 세션:")
        lines += ["- " + R.fmt_session(s) for s in others]
    if R.inbox_mode(cfg):
        lines.append("동료가 보낸 메시지·질문·요청은 사용자 화면의 relay 메시지함(/relay-inbox)에 뜨고, "
                     "사용자가 고른 것만 이 대화로 넘어옵니다. 동료 소식을 직접 가져오려 하지 마세요.")
    inbox = R.fmt_inbox(mapping["project"], res.get("messages", []), res.get("task_events", []))
    if inbox:
        lines += ["", inbox]
    emit_context("SessionStart", "\n".join(lines))


def heartbeat(cfg: dict, st: dict, state: str, fetch: bool = True) -> dict | None:
    try:
        return R.api(cfg, "POST", f"/api/sessions/{st['session_id']}/heartbeat",
                     {"state": state, "fetch": fetch}, timeout=3)
    except R.RelayError:
        return None


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        inp = json.load(sys.stdin)
    except Exception:
        inp = {}
    cfg = R.load_config()
    if not R.configured(cfg):
        return
    if event == "session-start":
        on_session_start(cfg, inp)
        return
    st = R.read_state()
    if not st.get("project") or st.get("session_id") != inp.get("session_id", st.get("session_id")):
        return
    if event == "session-end":
        try:
            R.api(cfg, "POST", f"/api/sessions/{st['session_id']}/end", {}, timeout=3)
        except R.RelayError:
            pass
        R.clear_state()
        return
    if event == "post-tool":
        if time.time() - st.get("last_poll", 0) < POST_TOOL_INTERVAL:
            return
    st["last_poll"] = time.time()
    R.write_state(st)
    res = heartbeat(cfg, st, "idle" if event == "stop" else "working", fetch=not R.inbox_mode(cfg))
    if not res:
        return
    text = R.fmt_inbox(st["project"], res.get("messages", []), res.get("task_events", []))
    if not text:
        return
    if event == "prompt":
        emit_context("UserPromptSubmit", text)
    elif event == "post-tool":
        emit_context("PostToolUse", text)
    elif event == "stop":
        # 멈추기 직전에 온 소식은 바로 처리하도록 한 번 더 돌린다(이미 전달 처리돼 반복되지 않음)
        print(json.dumps({"decision": "block", "reason": text}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 훅 오류로 세션을 막지 않는다
        print(f"[claude-relay hook] {e}", file=sys.stderr)
    sys.exit(0)
