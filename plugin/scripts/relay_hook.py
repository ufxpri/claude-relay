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
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_lib as R  # noqa: E402

POST_TOOL_INTERVAL = 15  # 초. 도구 호출마다 서버를 두드리지 않도록
CARD_NUDGE = 45 * 60      # 카드 요약이 이보다 오래되면 프롬프트 때 한 번 일러 준다
RECENT_MAX = 30
FILE_KEYS = ("file_path", "notebook_path", "path")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def start_turn(st: dict, inp: dict) -> None:
    head = R.git_head(st["root"]) if st.get("root") else ""
    st["turn"] = {"prompt": str(inp.get("prompt") or "")[:500], "at": time.time(), "edits": [], "head": head}


def finish_turn(st: dict) -> None:
    """한 번의 작업(프롬프트→멈춤)에서 파일을 고쳤거나 커밋했으면 작업 기록 초안을 내 PC에 남긴다."""
    turn = st.pop("turn", None)
    if not turn or not st.get("root"):
        return
    commits = R.git_commits_after(st["root"], turn.get("head", ""))
    if not turn["edits"] and not commits:
        return
    drafts = R.load_drafts()
    drafts.append({
        "id": f"d{int(time.time() * 1000)}", "project": st["project"], "session_id": st["session_id"],
        "at": datetime.now().astimezone().isoformat(timespec="seconds"), "prompt": turn["prompt"], "files": turn["edits"], "commits": commits,
    })
    R.save_drafts(drafts)


def record_tool(st: dict, inp: dict) -> bool:
    """이 세션이 읽고 고친 파일(작업 공간 안, 공유 가능한 것만)과 플랜 모드 계획을 state에 모은다. 바뀌면 True."""
    name, ti = inp.get("tool_name", ""), inp.get("tool_input") or {}
    if name == "ExitPlanMode" and isinstance(ti.get("plan"), str):
        st["plan"] = ti["plan"]
        return True
    root = st.get("root")
    if not root:
        return False
    for k in FILE_KEYS:
        v = ti.get(k)
        if not isinstance(v, str) or not v:
            continue
        p = os.path.realpath(v if os.path.isabs(v) else os.path.join(st.get("cwd") or root, v))
        if not p.startswith(root.rstrip("/") + "/") or not os.path.isfile(p):
            continue
        rel = os.path.relpath(p, root)
        if R.is_denied(rel):
            continue
        turn = st.get("turn")
        if name in EDIT_TOOLS and turn is not None and rel not in turn["edits"]:
            turn["edits"].append(rel)
        recent = [r for r in st.get("recent_files", []) if r != rel]
        st["recent_files"] = [rel, *recent][:RECENT_MAX]
        st["recent_dirty"] = True
        return True
    return False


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
    lines.append("작업 방향이 잡히면 relay 도구 update_card로 2~3줄 요약(무엇을·어느 부분을·무엇에 답할 수 있는지)을 남기세요. "
                 "동료가 누구에게 물을지 고를 때 이 카드를 봅니다. 누구에게 물을지 모를 때는 who_knows를 쓰세요.")
    entry = R.mapping_entry(cfg.get("projects", {}).get(mapping["root"], {}))
    if mapping["share_files"] and "share_docs" not in entry:
        docs = R.find_docs(mapping["root"])
        if docs:
            lines.append("이 작업 공간에 계획 문서가 있습니다(" + ", ".join(docs) + "). 공유 여부를 아직 정하지 않았으니, "
                         "적당한 때 사용자에게 '동료가 볼 수 있게 세션 카드에 공유할지' 한 번 물어보고 "
                         "set_doc_sharing(enabled=...)로 정하세요. 정하기 전에는 공유되지 않습니다.")
    if R.inbox_mode(cfg):
        lines.append("동료가 보낸 메시지·질문·요청은 사용자 화면의 relay 메시지함(/relay-inbox)에 뜨고, "
                     "사용자가 고른 것만 이 대화로 넘어옵니다. 동료 소식을 직접 가져오려 하지 마세요.")
    inbox = R.fmt_inbox(mapping["project"], res.get("messages", []), res.get("task_events", []))
    if inbox:
        lines += ["", inbox]
    emit_context("SessionStart", "\n".join(lines))


def heartbeat(cfg: dict, st: dict, state: str, fetch: bool = True, extra: dict | None = None) -> dict | None:
    try:
        return R.api(cfg, "POST", f"/api/sessions/{st['session_id']}/heartbeat",
                     {"state": state, "fetch": fetch, **(extra or {})}, timeout=3)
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
    if event == "prompt":
        start_turn(st, inp)
    elif event == "stop":
        finish_turn(st)
    if event == "post-tool":
        if record_tool(st, inp):
            R.write_state(st)
        if time.time() - st.get("last_poll", 0) < POST_TOOL_INTERVAL:
            return
    st["last_poll"] = time.time()
    extra = {}
    if st.pop("recent_dirty", False):
        extra["recent_files"] = st.get("recent_files", [])
    R.write_state(st)
    res = heartbeat(cfg, st, "idle" if event == "stop" else "working", fetch=not R.inbox_mode(cfg), extra=extra)
    if not res:
        return
    text = R.fmt_inbox(st["project"], res.get("messages", []), res.get("task_events", []))
    if event == "prompt" and time.time() - max(st.get("card_at", 0), st.get("card_nudge", 0)) > CARD_NUDGE:
        st["card_nudge"] = time.time()
        R.write_state(st)
        nudge = ("[Claude Relay] 세션 카드 요약이 비었거나 오래됐습니다. 이번 작업의 방향이 잡히면 "
                 "update_card로 2~3줄 갱신하세요(이미 맞으면 그대로 두세요).")
        text = f"{text}\n\n{nudge}" if text else nudge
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
