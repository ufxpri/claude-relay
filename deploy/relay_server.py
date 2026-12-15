"""Claude Relay 서버 — 팀원들의 Claude Code 세션을 프로젝트 단위로 잇는 허브.

- 프로젝트: 생성·목록·삭제(보관)
- 세션: 플러그인 훅이 등록·하트비트·종료를 알림 → 프로젝트 안에서 지금 일하는 세션이 보임
- 메시지: 세션/멤버/프로젝트 전체에게 메시지·질문을 보내고 답을 받음
- 요청(tasks): 프로젝트 안의 업무 요청과 진행 기록
- /board: 사람이 보는 현황판

인증: 멤버별 토큰 (Authorization: Bearer <token>, 보드는 ?token=)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

DB_PATH = os.environ.get("RELAY_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.db"))

OPEN_WINDOW = timedelta(seconds=45)       # MCP 생존 신호가 이 안에 있으면 세션이 열려 있음
FILE_REQ_TTL = timedelta(seconds=90)      # 대상 세션이 이 안에 응답 안 하면 만료
MAX_FILE_B64 = 8 * 1024 * 1024
WORKING_WINDOW = timedelta(minutes=5)     # 이 안에 하트비트가 있고 state=working이면 '작업 중'
ALIVE_WINDOW = timedelta(hours=12)        # 이보다 오래 소식 없으면 목록에서 뺌
TASK_STATUSES = ("open", "claimed", "in_progress", "blocked", "review", "done", "cancelled")
TASK_ACTIVE = ("open", "claimed", "in_progress", "blocked", "review")
PRIORITIES = ("low", "normal", "high", "urgent")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
  name TEXT PRIMARY KEY, display TEXT NOT NULL, token TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  name TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL,
  created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, member TEXT NOT NULL, project TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '',
  host TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'working',
  status_text TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL, last_seen TEXT NOT NULL, ended_at TEXT,
  alive_at TEXT                                  -- 플러그인 MCP 프로세스의 생존 신호(세션 열림)
);
CREATE TABLE IF NOT EXISTS file_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL,
  from_member TEXT NOT NULL, from_session TEXT, target_session TEXT NOT NULL,
  kind TEXT NOT NULL,                            -- file | list
  path TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | error | expired
  content TEXT, size INTEGER, error TEXT, created_at TEXT NOT NULL, done_at TEXT, picked_at TEXT
);
CREATE INDEX IF NOT EXISTS sessions_project ON sessions(project);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL,
  from_member TEXT NOT NULL, from_session TEXT,
  to_session TEXT, to_member TEXT,            -- 둘 다 NULL이면 프로젝트 전체
  kind TEXT NOT NULL,                          -- message | question | answer
  body TEXT NOT NULL, reply_to INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (            -- 세션 소개 카드: 누구에게 물을지 고르는 데 쓴다
  session_id TEXT PRIMARY KEY, member TEXT NOT NULL, project TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '', summary_at TEXT,
  recent_files TEXT NOT NULL DEFAULT '[]',     -- 이 세션에서 읽고 고친 파일(경로만)
  tree TEXT NOT NULL DEFAULT '{}',             -- 작업 공간 구조 요약
  docs TEXT NOT NULL DEFAULT '[]',             -- 공유에 동의한 계획 문서 [{path, text, truncated, redacted}]
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worklog (          -- 사용자가 골라서 올린 작업 내역
  id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, member TEXT NOT NULL, session_id TEXT,
  text TEXT NOT NULL, files TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS worklog_pm ON worklog(project, member, id);
CREATE TABLE IF NOT EXISTS event_acks (      -- 메시지함에서 처리한 요청 소식(멤버별)
  member TEXT NOT NULL, event_id INTEGER NOT NULL, PRIMARY KEY (member, event_id)
);
CREATE TABLE IF NOT EXISTS deliveries (
  message_id INTEGER NOT NULL, session_id TEXT NOT NULL, delivered_at TEXT NOT NULL,
  PRIMARY KEY (message_id, session_id)
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
  requester TEXT NOT NULL, assignee TEXT, status TEXT NOT NULL DEFAULT 'open',
  priority TEXT NOT NULL DEFAULT 'normal', due TEXT, result TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, author TEXT NOT NULL,
  kind TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cursors (member TEXT PRIMARY KEY, last_event_id INTEGER NOT NULL DEFAULT 0);
"""


class ApiError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ helpers

def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def now() -> str:
    return now_dt().isoformat(timespec="seconds")


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def db() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db() -> None:
    with closing(db()) as c:
        c.executescript(SCHEMA)
        c.commit()


def token_of(req: Request) -> str | None:
    a = req.headers.get("authorization", "")
    if a.lower().startswith("bearer "):
        return a[7:].strip()
    return req.query_params.get("token")


def auth(c: sqlite3.Connection, req: Request) -> str:
    t = token_of(req)
    row = c.execute("SELECT name FROM members WHERE token=?", (t,)).fetchone() if t else None
    if row is None:
        raise ApiError("unauthorized", 401)
    return row["name"]


def project_row(c, name: str, allow_archived: bool = False) -> sqlite3.Row:
    p = c.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
    if p is None or (p["archived_at"] and not allow_archived):
        raise ApiError(f"프로젝트 '{name}'가 없습니다.", 404)
    return p


def session_row(c, sid: str) -> sqlite3.Row:
    s = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if s is None:
        raise ApiError(f"세션 {sid[:8]}가 없습니다.", 404)
    return s


def own_session(c, me: str, sid: str) -> sqlite3.Row:
    s = session_row(c, sid)
    if s["member"] != me:
        raise ApiError("내 세션이 아닙니다.", 403)
    return s


def resolve_session_prefix(c, project: str, prefix: str) -> sqlite3.Row:
    rows = c.execute(
        "SELECT * FROM sessions WHERE project=? AND id LIKE ? AND ended_at IS NULL", (project, prefix + "%")
    ).fetchall()
    if not rows:
        raise ApiError(f"프로젝트 {project}에 {prefix}로 시작하는 살아 있는 세션이 없습니다.", 404)
    if len(rows) > 1:
        raise ApiError(f"{prefix}로 시작하는 세션이 여럿입니다. 더 길게 적어 주세요.")
    return rows[0]


def session_view(s: sqlite3.Row) -> dict:
    last = parse(s["last_seen"])
    if s["alive_at"] and parse(s["alive_at"]) > last:
        last = parse(s["alive_at"])
    age = now_dt() - parse(s["last_seen"])
    is_open = bool(s["alive_at"]) and now_dt() - parse(s["alive_at"]) < OPEN_WINDOW and not s["ended_at"]
    if s["ended_at"]:
        presence = "ended"
    elif s["state"] == "working" and age < WORKING_WINDOW:
        presence = "working"
    elif is_open or age < timedelta(hours=2):
        presence = "idle"
    else:
        presence = "away"
    return {
        "id": s["id"], "short": s["id"][:8], "member": s["member"], "project": s["project"],
        "host": s["host"], "cwd": s["cwd"], "branch": s["branch"], "status_text": s["status_text"],
        "presence": presence, "open": is_open, "started_at": s["started_at"], "last_seen": s["last_seen"],
        "idle_minutes": int(age.total_seconds() // 60),
    }


def live_sessions(c, project: str) -> list[dict]:
    cutoff = (now_dt() - ALIVE_WINDOW).isoformat(timespec="seconds")
    rows = c.execute(
        "SELECT * FROM sessions WHERE project=? AND ended_at IS NULL AND MAX(last_seen, COALESCE(alive_at,'')) > ?"
        " ORDER BY last_seen DESC",
        (project, cutoff),
    ).fetchall()
    return [session_view(r) for r in rows]


def msg_view(m: sqlite3.Row) -> dict:
    d = dict(m)
    d["from_short"] = (m["from_session"] or "")[:8]
    return d


def pending_messages(c, s: sqlite3.Row, mark: bool) -> list[dict]:
    """세션 s에 아직 전달 안 된 메시지.
    - to_session = s
    - to_member = s의 멤버 (같은 프로젝트) — 그 멤버의 세션 중 먼저 받는 하나에만
    - 프로젝트 전체 — s가 시작된 뒤 온 것, 자기가 보낸 건 제외
    """
    rows = c.execute(
        """
        SELECT m.* FROM messages m
        WHERE m.project = ? AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id=m.id AND d.session_id=?)
          AND (
            m.to_session = ?
            OR (m.to_session IS NULL AND m.to_member = ?
                AND NOT EXISTS (SELECT 1 FROM deliveries d2 WHERE d2.message_id = m.id))
            OR (m.to_session IS NULL AND m.to_member IS NULL AND m.created_at >= ?
                AND COALESCE(m.from_session,'') != ?)
          )
        ORDER BY m.id
        """,
        (s["project"], s["id"], s["id"], s["member"], s["started_at"], s["id"]),
    ).fetchall()
    if mark and rows:
        ts = now()
        c.executemany(
            "INSERT OR IGNORE INTO deliveries(message_id, session_id, delivered_at) VALUES (?,?,?)",
            [(r["id"], s["id"], ts) for r in rows],
        )
    return [msg_view(r) for r in rows]


def task_events_for(c, me: str, project: str, mark: bool) -> list[dict]:
    cur = c.execute("SELECT last_event_id FROM cursors WHERE member=?", (me,)).fetchone()
    after = cur["last_event_id"] if cur else 0
    rows = c.execute(
        """
        SELECT e.*, t.title, t.project FROM task_events e JOIN tasks t ON t.id=e.task_id
        WHERE e.id > ? AND e.author != ? AND t.project = ?
          AND (t.requester=? OR t.assignee=? OR (t.assignee IS NULL AND e.kind='created'))
          AND NOT EXISTS (SELECT 1 FROM event_acks a WHERE a.member=? AND a.event_id=e.id)
        ORDER BY e.id
        """,
        (after, me, project, me, me, me),
    ).fetchall()
    if mark and rows:
        c.execute(
            "INSERT INTO cursors(member,last_event_id) VALUES(?,?) "
            "ON CONFLICT(member) DO UPDATE SET last_event_id=MAX(last_event_id, excluded.last_event_id)",
            (me, rows[-1]["id"]),
        )
    return [dict(r) for r in rows]


def task_row(c, tid: int) -> sqlite3.Row:
    t = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if t is None:
        raise ApiError(f"요청 #{tid}가 없습니다.", 404)
    return t


def add_task_event(c, tid: int, author: str, kind: str, body: str = "") -> None:
    ts = now()
    c.execute("INSERT INTO task_events(task_id,author,kind,body,created_at) VALUES (?,?,?,?,?)", (tid, author, kind, body, ts))
    c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (ts, tid))


def require_member(c, name: str) -> None:
    if not c.execute("SELECT 1 FROM members WHERE name=?", (name,)).fetchone():
        names = ", ".join(r["name"] for r in c.execute("SELECT name FROM members ORDER BY name"))
        raise ApiError(f"멤버 '{name}'가 없습니다. 멤버: {names}")


# ------------------------------------------------------------------ endpoint plumbing

def endpoint(fn):
    async def handler(req: Request):
        body = {}
        if req.method in ("POST", "PUT", "PATCH"):
            try:
                body = await req.json()
            except Exception:
                body = {}
        try:
            with closing(db()) as c:
                me = auth(c, req)
                out = fn(c, me, req, body)
                c.commit()
            return JSONResponse(out)
        except ApiError as e:
            return JSONResponse({"error": str(e)}, status_code=e.status)
    return handler


def need(body: dict, key: str) -> str:
    v = body.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise ApiError(f"'{key}'가 필요합니다.")
    return v


# ------------------------------------------------------------------ endpoints: members / projects

def ep_me(c, me, req, body):
    m = c.execute("SELECT name, display FROM members WHERE name=?", (me,)).fetchone()
    return dict(m)


def ep_members(c, me, req, body):
    return [dict(r) for r in c.execute("SELECT name, display FROM members ORDER BY name")]


def ep_projects(c, me, req, body):
    if req.method == "POST":
        name = need(body, "name").strip().lower()
        if not NAME_RE.match(name):
            raise ApiError("프로젝트 이름은 영문 소문자·숫자·.-_ 48자 이내로 지어 주세요.")
        ex = c.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
        if ex and not ex["archived_at"]:
            raise ApiError(f"'{name}' 프로젝트가 이미 있습니다.", 409)
        if ex:  # 보관된 이름을 다시 쓰면 되살림
            c.execute("UPDATE projects SET archived_at=NULL, description=?, created_by=? WHERE name=?",
                      (body.get("description", ex["description"]), me, name))
        else:
            c.execute("INSERT INTO projects(name,description,created_by,created_at) VALUES (?,?,?,?)",
                      (name, body.get("description", ""), me, now()))
        return dict(project_row(c, name))
    rows = c.execute("SELECT * FROM projects WHERE archived_at IS NULL ORDER BY name").fetchall()
    out = []
    for p in rows:
        live = live_sessions(c, p["name"])
        open_tasks = c.execute(
            f"SELECT COUNT(*) n FROM tasks WHERE project=? AND status IN ({','.join('?'*len(TASK_ACTIVE))})",
            (p["name"], *TASK_ACTIVE),
        ).fetchone()["n"]
        out.append({**dict(p), "sessions_working": sum(1 for s in live if s["presence"] == "working"),
                    "sessions_live": len(live), "members_live": sorted({s["member"] for s in live}),
                    "open_tasks": open_tasks})
    return out


def ep_project(c, me, req, body):
    name = req.path_params["name"]
    p = project_row(c, name)
    if req.method == "DELETE":
        if p["created_by"] != me:
            raise ApiError(f"프로젝트는 만든 사람({p['created_by']})만 지울 수 있습니다.", 403)
        ts = now()
        c.execute("UPDATE projects SET archived_at=? WHERE name=?", (ts, name))
        c.execute("UPDATE sessions SET ended_at=? WHERE project=? AND ended_at IS NULL", (ts, name))
        return {"archived": name}
    return {**dict(p), "sessions": live_sessions(c, name)}


# ------------------------------------------------------------------ endpoints: sessions

def ep_session_register(c, me, req, body):
    sid = need(body, "session_id")
    project = need(body, "project")
    project_row(c, project)
    ts = now()
    ex = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if ex and ex["member"] != me:
        raise ApiError("다른 멤버의 세션 id입니다.", 403)
    if ex:
        c.execute(
            "UPDATE sessions SET project=?, cwd=?, host=?, branch=?, state='working', last_seen=?, ended_at=NULL WHERE id=?",
            (project, body.get("cwd", ""), body.get("host", ""), body.get("branch", ""), ts, sid),
        )
    else:
        c.execute(
            "INSERT INTO sessions(id,member,project,cwd,host,branch,state,status_text,started_at,last_seen)"
            " VALUES (?,?,?,?,?,?,'working',?,?,?)",
            (sid, me, project, body.get("cwd", ""), body.get("host", ""), body.get("branch", ""),
             body.get("status_text", ""), ts, ts),
        )
    s = session_row(c, sid)
    others = [x for x in live_sessions(c, project) if x["id"] != sid]
    fetch = body.get("fetch", True)  # 메시지함 모드: 소식은 가져가지 않고 화면의 메시지함이 보여 준다
    return {"session": session_view(s), "others": others,
            "messages": pending_messages(c, s, mark=True) if fetch else [],
            "task_events": task_events_for(c, me, project, mark=True) if fetch else []}


def ep_session_heartbeat(c, me, req, body):
    s = own_session(c, me, req.path_params["sid"])
    sets, args = ["last_seen=?"], [now()]
    if body.get("state") in ("working", "idle"):
        sets.append("state=?")
        args.append(body["state"])
    if "status_text" in body:
        sets.append("status_text=?")
        args.append(str(body["status_text"])[:200])
    if body.get("branch"):
        sets.append("branch=?")
        args.append(body["branch"])
    c.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id=?", (*args, s["id"]))
    s = session_row(c, s["id"])
    if isinstance(body.get("recent_files"), list):
        upsert_card(c, s, recent_files=json.dumps([str(x)[:300] for x in body["recent_files"][:30]], ensure_ascii=False))
    fetch = body.get("fetch", True)
    return {"session": session_view(s),
            "messages": pending_messages(c, s, mark=True) if fetch else [],
            "task_events": task_events_for(c, me, s["project"], mark=True) if fetch else []}


# ------------------------------------------------------------------ cards

CARD_MAX = 256 * 1024
CARD_KEEP = timedelta(days=7)  # 닫힌 세션의 카드는 7일 동안 "마지막 모습"으로 남긴다


def upsert_card(c, s: sqlite3.Row, **fields) -> None:
    ts = now()
    c.execute("INSERT OR IGNORE INTO cards(session_id, member, project, updated_at) VALUES (?,?,?,?)",
              (s["id"], s["member"], s["project"], ts))
    sets, args = ["updated_at=?", "project=?"], [ts, s["project"]]
    for k, v in fields.items():
        sets.append(f"{k}=?")
        args.append(v)
    c.execute(f"UPDATE cards SET {', '.join(sets)} WHERE session_id=?", (*args, s["id"]))


def ep_session_card(c, me, req, body):
    """PUT: 내 세션 카드 갱신(summary, recent_files, tree, docs 중 보낸 것만)."""
    s = own_session(c, me, req.path_params["sid"])
    fields = {}
    if "summary" in body:
        fields["summary"] = str(body["summary"])[:1500]
        fields["summary_at"] = now()
    for k, default in (("recent_files", []), ("tree", {}), ("docs", [])):
        if k in body:
            v = json.dumps(body[k] if body[k] is not None else default, ensure_ascii=False)
            if len(v) > CARD_MAX:
                raise ApiError(f"{k}가 너무 큽니다({len(v)} > {CARD_MAX}).", 413)
            fields[k] = v
    upsert_card(c, s, **fields)
    return {"ok": True}


def worklog_rows(c, project: str, member: str | None, limit: int) -> list[dict]:
    q, args = "SELECT * FROM worklog WHERE project=?", [project]
    if member:
        q += " AND member=?"
        args.append(member)
    rows = c.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [{**dict(r), "files": json.loads(r["files"])} for r in rows]


def ep_session_worklog(c, me, req, body):
    """POST: 고른 작업 내역 올리기. body: entries=[{text, files}], notify(기본 true: 프로젝트 메시지함에 소식)"""
    s = own_session(c, me, req.path_params["sid"])
    entries = [e for e in (body.get("entries") or []) if str(e.get("text", "")).strip()][:20]
    if not entries:
        raise ApiError("올릴 내역이 없습니다.")
    ts = now()
    ids = []
    for e in entries:
        files = [str(f)[:300] for f in (e.get("files") or [])][:30]
        cur = c.execute("INSERT INTO worklog(project, member, session_id, text, files, created_at) VALUES (?,?,?,?,?,?)",
                        (s["project"], me, s["id"], str(e["text"]).strip()[:1500], json.dumps(files, ensure_ascii=False), ts))
        ids.append(cur.lastrowid)
    if body.get("notify", True):
        text = "\n".join("· " + str(e["text"]).strip()[:300] for e in entries)
        c.execute("INSERT INTO messages(project,from_member,from_session,to_session,to_member,kind,body,reply_to,created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?)", (s["project"], me, s["id"], None, None, "log", text, None, ts))
    return {"ids": ids}


def ep_project_worklog(c, me, req, body):
    project_row(c, req.path_params["name"])
    member = req.query_params.get("member") or None
    limit = max(1, min(int(req.query_params.get("limit") or 30), 200))
    return worklog_rows(c, req.path_params["name"], member, limit)


def card_view(c, row: sqlite3.Row, full: bool) -> dict:
    s = c.execute("SELECT * FROM sessions WHERE id=?", (row["session_id"],)).fetchone()
    docs = json.loads(row["docs"])
    out = {
        "session": session_view(s) if s else {"id": row["session_id"], "short": row["session_id"][:8],
                                              "member": row["member"], "presence": "ended", "open": False},
        "summary": row["summary"], "summary_at": row["summary_at"],
        "recent_files": json.loads(row["recent_files"]), "tree": json.loads(row["tree"]),
        "docs": docs if full else [{k: d.get(k) for k in ("path", "truncated", "redacted")} for d in docs],
        "updated_at": row["updated_at"],
        "worklog": worklog_rows(c, row["project"], row["member"], 20 if full else 5),
    }
    return out


def project_cards(c, project: str) -> list[sqlite3.Row]:
    """열린 세션 카드 + 7일 안에 닫힌 세션 카드(같은 사람·같은 폴더의 더 새 카드가 있으면 뺀다)."""
    cutoff = (now_dt() - CARD_KEEP).isoformat(timespec="seconds")
    rows = c.execute(
        "SELECT k.*, s.cwd AS cwd, s.ended_at AS ended_at FROM cards k LEFT JOIN sessions s ON s.id=k.session_id"
        " WHERE k.project=? AND k.updated_at > ? ORDER BY k.updated_at DESC", (project, cutoff)).fetchall()
    seen, out = set(), []
    for r in rows:
        key = (r["member"], r["cwd"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def ep_project_cards(c, me, req, body):
    project_row(c, req.path_params["name"])
    return [card_view(c, r, full=False) for r in project_cards(c, req.path_params["name"])]


def ep_card(c, me, req, body):
    row = c.execute("SELECT * FROM cards WHERE session_id LIKE ?", (req.path_params["sid"] + "%",)).fetchall()
    if len(row) != 1:
        raise ApiError("카드를 찾지 못했습니다(세션 id 앞부분이 맞는지 확인).", 404)
    return card_view(c, row[0], full=True)


def _snippet(text: str, tok: str, width: int = 120) -> str:
    low = text.lower()
    i = low.find(tok)
    line_start = text.rfind("\n", 0, i) + 1
    line_end = text.find("\n", i)
    line = text[line_start: line_end if line_end != -1 else len(text)].strip()
    return line if len(line) <= width else line[:width - 1] + "…"


def ep_who(c, me, req, body):
    """q에 맞는 세션을 카드(요약·상태·계획 문서·최근 파일·폴더 구조)에서 찾아 점수순으로."""
    project = req.path_params["name"]
    project_row(c, project)
    q = (req.query_params.get("q") or "").strip().lower()
    toks = [t for t in re.findall(r"[0-9a-z가-힣_./-]+", q) if len(t) >= 2]
    if not toks:
        raise ApiError("q에 찾을 낱말을 적어 주세요.")
    results = []
    for r in project_cards(c, project):
        v = card_view(c, r, full=True)
        status = v["session"].get("status_text") or ""
        files = list(dict.fromkeys(list(v["recent_files"]) + list((v["tree"] or {}).get("recent", []))))
        dirs = [d.get("path", "") for d in (v["tree"] or {}).get("dirs", [])]
        score, why = 0.0, []
        for t in toks:
            hit = False
            for label, text, w in (("요약", v["summary"], 4), ("상태", status, 4)):
                if t in text.lower():
                    score += w
                    why.append(f"{label}: {_snippet(text, t)}")
                    hit = True
            for d in v["docs"]:
                n = d.get("text", "").lower().count(t)
                if n:
                    score += min(n, 5) * 1.5
                    why.append(f"{d['path']}: {_snippet(d['text'], t)}")
                    hit = True
            for w_ in v["worklog"]:
                if t in w_["text"].lower() or any(t in f.lower() for f in w_["files"]):
                    score += 2.5
                    why.append(f"작업 내역({w_['created_at'][:10]}): {_snippet(w_['text'], t) if t in w_['text'].lower() else w_['text'][:120]}")
                    hit = True
            fh = [f for f in files if t in f.lower()]
            if fh:
                score += min(len(fh), 5) * 2
                why.append("파일: " + ", ".join(fh[:5]))
                hit = True
            dh = [d for d in dirs if t in d.lower()]
            if dh:
                score += len(dh)
                why.append("폴더: " + ", ".join(dh[:5]))
                hit = True
            if hit:
                score += 1  # 낱말 하나라도 맞으면 가산
        if score > 0:
            if v["session"].get("open"):
                score *= 1.2
            seen_why, uniq = set(), []
            for w_ in why:
                if w_ not in seen_why:
                    seen_why.add(w_)
                    uniq.append(w_)
            results.append({"score": round(score, 1), "session": v["session"], "summary": v["summary"],
                            "why": uniq[:6]})
    results.sort(key=lambda x: -x["score"])
    return results[:5]


def ep_session_end(c, me, req, body):
    s = own_session(c, me, req.path_params["sid"])
    c.execute("UPDATE sessions SET ended_at=?, state='idle' WHERE id=?", (now(), s["id"]))
    return {"ended": s["id"]}


def ep_project_sessions(c, me, req, body):
    project_row(c, req.path_params["name"])
    return live_sessions(c, req.path_params["name"])


# ------------------------------------------------------------------ endpoints: messages

def ep_send(c, me, req, body):
    """body: from_session, (project), to: '<session prefix>' | '@member' | 'all', kind, body, reply_to"""
    text = need(body, "body")
    kind = body.get("kind", "message")
    if kind not in ("message", "question", "answer"):
        raise ApiError("kind는 message | question | answer")
    from_sid = body.get("from_session")
    project = body.get("project")
    if from_sid:
        fs = own_session(c, me, from_sid)
        project = project or fs["project"]
    if not project:
        raise ApiError("project 또는 from_session이 필요합니다.")
    project_row(c, project)
    to_session = to_member = None
    reply_to = body.get("reply_to")
    if kind == "answer":
        if not reply_to:
            raise ApiError("answer에는 reply_to(질문 id)가 필요합니다.")
        q = c.execute("SELECT * FROM messages WHERE id=?", (reply_to,)).fetchone()
        if q is None:
            raise ApiError(f"메시지 #{reply_to}가 없습니다.", 404)
        project = q["project"]
        to_session = q["from_session"]
        to_member = q["from_member"] if not to_session else None
    else:
        to = need(body, "to").strip()
        if to == "all":
            pass
        elif to.startswith("@"):
            to_member = to[1:]
            require_member(c, to_member)
        else:
            to_session = resolve_session_prefix(c, project, to)["id"]
    cur = c.execute(
        "INSERT INTO messages(project,from_member,from_session,to_session,to_member,kind,body,reply_to,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (project, me, from_sid, to_session, to_member, kind, text, reply_to, now()),
    )
    m = c.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone()
    target = None
    if to_session:
        target = session_view(session_row(c, to_session))
    return {"message": msg_view(m), "target": target}


def ep_message(c, me, req, body):
    mid = int(req.path_params["mid"])
    m = c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if m is None:
        raise ApiError(f"메시지 #{mid}가 없습니다.", 404)
    replies = c.execute("SELECT * FROM messages WHERE reply_to=? ORDER BY id", (mid,)).fetchall()
    seen_by = req.query_params.get("seen_by")  # ask()가 답을 직접 받아 갔으면 훅으로 또 보내지 않음
    if seen_by and replies:
        own_session(c, me, seen_by)
        c.executemany("INSERT OR IGNORE INTO deliveries(message_id, session_id, delivered_at) VALUES (?,?,?)",
                      [(r["id"], seen_by, now()) for r in replies])
    delivered = c.execute("SELECT session_id, delivered_at FROM deliveries WHERE message_id=?", (mid,)).fetchall()
    return {"message": msg_view(m), "replies": [msg_view(r) for r in replies],
            "delivered": [dict(d) for d in delivered]}


def ep_session_messages(c, me, req, body):
    s = own_session(c, me, req.path_params["sid"])
    mark = req.query_params.get("peek") != "1"
    return {"messages": pending_messages(c, s, mark=mark),
            "task_events": task_events_for(c, me, s["project"], mark=mark)}


# ------------------------------------------------------------------ endpoints: file transfer

def expire_file_requests(c) -> None:
    cutoff = (now_dt() - FILE_REQ_TTL).isoformat(timespec="seconds")
    c.execute("UPDATE file_requests SET status='expired', error='대상 세션이 응답하지 않았습니다(세션이 닫혔거나 꺼짐).'"
              " WHERE status='pending' AND created_at < ?", (cutoff,))
    # 올라온 지 10분 지난 파일 내용은 받아 갔든 아니든 지운다(세션마다 4초 간격 poll에서도 불려 늘 정리된다)
    old = (now_dt() - timedelta(minutes=10)).isoformat(timespec="seconds")
    c.execute("UPDATE file_requests SET content=NULL WHERE content IS NOT NULL AND done_at IS NOT NULL AND done_at < ?", (old,))


def ep_file_request(c, me, req, body):
    """다른 세션의 로컬 파일(또는 목록)을 요청. 대상 세션이 열려 있어야 한다."""
    kind = body.get("kind", "file")
    if kind not in ("file", "list"):
        raise ApiError("kind는 file | list")
    from_sid = body.get("from_session")
    project = body.get("project")
    if from_sid:
        project = project or own_session(c, me, from_sid)["project"]
    if not project:
        raise ApiError("project 또는 from_session이 필요합니다.")
    target = resolve_session_prefix(c, project, need(body, "to"))
    if not session_view(target)["open"]:
        raise ApiError(f"{target['member']}의 세션 {target['id'][:8]}가 지금 열려 있지 않아 파일을 가져올 수 없습니다.", 409)
    cur = c.execute(
        "INSERT INTO file_requests(project,from_member,from_session,target_session,kind,path,created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (project, me, from_sid, target["id"], kind, body.get("path", "."), now()),
    )
    return {"id": cur.lastrowid, "target": session_view(target)}


def ep_file_request_get(c, me, req, body):
    expire_file_requests(c)
    r = c.execute("SELECT * FROM file_requests WHERE id=?", (int(req.path_params["rid"]),)).fetchone()
    if r is None or r["from_member"] != me:
        raise ApiError("없는 요청", 404)
    out = {k: r[k] for k in ("id", "kind", "path", "status", "size", "error", "target_session")}
    if r["status"] == "done":
        out["content"] = r["content"]
        c.execute("UPDATE file_requests SET picked_at=COALESCE(picked_at, ?) WHERE id=?", (now(), r["id"]))
    return out


def ep_session_ack(c, me, req, body):
    """메시지함에서 처리한 항목을 이 세션에 전달된 것으로 표시. body: message_ids, event_ids"""
    s = own_session(c, me, req.path_params["sid"])
    ts = now()
    mids = [int(x) for x in body.get("message_ids") or []]
    eids = [int(x) for x in body.get("event_ids") or []]
    c.executemany("INSERT OR IGNORE INTO deliveries(message_id, session_id, delivered_at) VALUES (?,?,?)",
                  [(m, s["id"], ts) for m in mids])
    c.executemany("INSERT OR IGNORE INTO event_acks(member, event_id) VALUES (?,?)", [(me, e) for e in eids])
    return {"acked": {"messages": mids, "events": eids}}


def ep_session_poll(c, me, req, body):
    """플러그인 MCP 프로세스가 몇 초마다 부름: 생존 신호 + 내 세션 앞으로 온 파일 요청."""
    s = own_session(c, me, req.path_params["sid"])
    c.execute("UPDATE sessions SET alive_at=?, ended_at=NULL WHERE id=?", (now(), s["id"]))
    expire_file_requests(c)
    rows = c.execute(
        "SELECT id, from_member, kind, path FROM file_requests WHERE target_session=? AND status='pending' ORDER BY id",
        (s["id"],),
    ).fetchall()
    return {"file_requests": [dict(r) for r in rows]}


def ep_file_fulfill(c, me, req, body):
    r = c.execute("SELECT * FROM file_requests WHERE id=?", (int(req.path_params["rid"]),)).fetchone()
    if r is None:
        raise ApiError("없는 요청", 404)
    own_session(c, me, r["target_session"])
    if r["status"] != "pending":
        raise ApiError(f"이미 {r['status']} 상태입니다.", 409)
    if body.get("error"):
        c.execute("UPDATE file_requests SET status='error', error=?, done_at=? WHERE id=?", (str(body["error"])[:500], now(), r["id"]))
        return {"ok": True}
    content = need(body, "content")
    if len(content) > MAX_FILE_B64:
        c.execute("UPDATE file_requests SET status='error', error='파일이 너무 큽니다.', done_at=? WHERE id=?", (now(), r["id"]))
        return {"ok": False}
    c.execute("UPDATE file_requests SET status='done', content=?, size=?, done_at=? WHERE id=?",
              (content, body.get("size"), now(), r["id"]))
    return {"ok": True}


# ------------------------------------------------------------------ endpoints: tasks

def ep_project_tasks(c, me, req, body):
    name = req.path_params["name"]
    project_row(c, name)
    if req.method == "POST":
        title = need(body, "title")
        pri = body.get("priority", "normal")
        if pri not in PRIORITIES:
            raise ApiError(f"priority는 {PRIORITIES}")
        assignee = body.get("assignee") or None
        if assignee:
            require_member(c, assignee)
        ts = now()
        cur = c.execute(
            "INSERT INTO tasks(project,title,body,requester,assignee,priority,due,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (name, title, body.get("body", ""), me, assignee, pri, body.get("due"), ts, ts),
        )
        add_task_event(c, cur.lastrowid, me, "created", body.get("body", ""))
        return dict(task_row(c, cur.lastrowid))
    view = req.query_params.get("view", "team")
    where, args = ["project=?"], [name]
    if view == "inbox":
        where.append("(assignee=? OR assignee IS NULL)")
        args.append(me)
    elif view == "outbox":
        where.append("requester=?")
        args.append(me)
    if req.query_params.get("closed") != "1":
        where.append(f"status IN ({','.join('?'*len(TASK_ACTIVE))})")
        args.extend(TASK_ACTIVE)
    rows = c.execute(
        f"SELECT * FROM tasks WHERE {' AND '.join(where)} ORDER BY "
        "CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, updated_at DESC",
        args,
    ).fetchall()
    return [dict(r) for r in rows]


def ep_task(c, me, req, body):
    tid = int(req.path_params["tid"])
    t = task_row(c, tid)
    action = req.path_params.get("action")
    if action is None:
        evs = c.execute("SELECT * FROM task_events WHERE task_id=? ORDER BY id", (tid,)).fetchall()
        return {"task": dict(t), "events": [dict(e) for e in evs]}
    if action == "claim":
        if t["assignee"] not in (None, me):
            raise ApiError(f"이미 {t['assignee']} 담당입니다.")
        if t["status"] not in ("open", "claimed"):
            raise ApiError(f"상태가 {t['status']}라 맡을 수 없습니다.")
        c.execute("UPDATE tasks SET assignee=?, status='claimed' WHERE id=?", (me, tid))
        add_task_event(c, tid, me, "claimed", body.get("note", ""))
    elif action == "update":
        st = body.get("status")
        if st:
            if st not in TASK_STATUSES or st == "done":
                raise ApiError("status는 in_progress | blocked | review | open | cancelled (완료는 complete)")
            if st == "cancelled" and me != t["requester"]:
                raise ApiError("취소는 요청자만 할 수 있습니다.", 403)
            if st != t["status"]:
                c.execute("UPDATE tasks SET status=? WHERE id=?", (st, tid))
                add_task_event(c, tid, me, "status", f"{t['status']} → {st}")
        if body.get("message"):
            add_task_event(c, tid, me, body.get("kind", "comment"), body["message"])
    elif action == "complete":
        if t["assignee"] not in (None, me) and me != t["requester"]:
            raise ApiError(f"{t['assignee']} 담당입니다.", 403)
        res = need(body, "result")
        c.execute("UPDATE tasks SET status='done', result=?, assignee=COALESCE(assignee, ?) WHERE id=?", (res, me, tid))
        add_task_event(c, tid, me, "result", res)
    elif action == "reassign":
        if me not in (t["requester"], t["assignee"]):
            raise ApiError("요청자나 현재 담당자만 담당을 바꿀 수 있습니다.", 403)
        new = body.get("assignee") or None
        if new:
            require_member(c, new)
        c.execute("UPDATE tasks SET assignee=?, status=CASE WHEN status IN ('claimed','in_progress') THEN 'open' ELSE status END WHERE id=?", (new, tid))
        add_task_event(c, tid, me, "reassigned", f"{t['assignee'] or '누구나'} → {new or '누구나'}")
    else:
        raise ApiError("알 수 없는 동작", 404)
    return {"task": dict(task_row(c, tid))}


# ------------------------------------------------------------------ board (사람용)

CSS = """
:root{color-scheme:light dark;--bg:#fafaf9;--fg:#1c1917;--mut:#78716c;--line:#e7e5e4;--card:#fff;--acc:#c2410c;--ok:#15803d}
@media (prefers-color-scheme:dark){:root{--bg:#1c1917;--fg:#f5f5f4;--mut:#a8a29e;--line:#44403c;--card:#292524;--acc:#fb923c;--ok:#4ade80}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 -apple-system,"Apple SD Gothic Neo",sans-serif;background:var(--bg);color:var(--fg)}
header{padding:14px 20px;border-bottom:1px solid var(--line);display:flex;gap:16px;align-items:baseline}
header a{color:inherit;text-decoration:none}h1{font-size:16px;margin:0}.mut{color:var(--mut);font-size:12px}
main{padding:16px 20px;display:grid;gap:20px}h2{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--mut);margin:0 0 8px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;color:inherit;text-decoration:none;display:block}
.card b{display:block}.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:var(--mut)}
.working .dot{background:var(--ok)}.idle .dot{background:#ca8a04}.pri-high,.pri-urgent{border-left:3px solid var(--acc)}
ul{margin:0;padding-left:18px}li{margin:2px 0;color:var(--mut);font-size:13px}li b{color:var(--fg);font-weight:500}
"""

PRESENCE_KO = {"working": "작업 중", "idle": "대기", "away": "자리 비움", "ended": "종료"}


def page(title: str, who: str, inner: str, token: str) -> HTMLResponse:
    e = html.escape
    return HTMLResponse(
        f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{e(title)}</title>'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="refresh" content="15"><style>{CSS}</style></head><body>'
        f'<header><h1><a href="/board?token={e(token)}">Claude Relay</a></h1><span>{e(title)}</span>'
        f'<span class="mut">{e(who)}로 보는 중 · 15초마다 새로고침</span></header><main>{inner}</main></body></html>'
    )


async def board(req: Request):
    e = html.escape
    with closing(db()) as c:
        try:
            me = auth(c, req)
        except ApiError:
            return HTMLResponse("<p>토큰이 필요합니다: /board?token=...</p>", status_code=401)
        tok = token_of(req)
        name = req.path_params.get("name")
        if not name:
            projs = ep_projects(c, me, req, {})
            cards = "".join(
                f'<a class="card" href="/board/{e(p["name"])}?token={e(tok)}"><b>{e(p["name"])}</b>'
                f'<div class="mut">{e(p["description"])}</div>'
                f'<div class="mut">작업 중 세션 {p["sessions_working"]} · 열린 요청 {p["open_tasks"]}'
                f'{" · " + e(", ".join(p["members_live"])) if p["members_live"] else ""}</div></a>'
                for p in projs
            ) or '<p class="mut">아직 프로젝트가 없습니다.</p>'
            return page("프로젝트", me, f'<section><h2>프로젝트 {len(projs)}</h2><div class="grid">{cards}</div></section>', tok)
        try:
            p = project_row(c, name)
        except ApiError:
            return HTMLResponse("없는 프로젝트", status_code=404)
        sess = live_sessions(c, name)
        tasks = c.execute(
            "SELECT * FROM tasks WHERE project=? AND status != 'cancelled' ORDER BY status='done', updated_at DESC LIMIT 60", (name,)
        ).fetchall()
        msgs = c.execute("SELECT * FROM messages WHERE project=? ORDER BY id DESC LIMIT 40", (name,)).fetchall()
    s_html = "".join(
        f'<div class="card {s["presence"]}"><b><span class="dot"></span>{e(s["member"])} · {e(s["short"])}</b>'
        f'<div>{e(s["status_text"]) or "<span class=mut>상태 미기재</span>"}</div>'
        f'<div class="mut">{PRESENCE_KO[s["presence"]]}{" · 파일 공유 가능" if s["open"] else ""} · {e(s["host"])} · {e(os.path.basename(s["cwd"]))}'
        f'{" (" + e(s["branch"]) + ")" if s["branch"] else ""} · {s["idle_minutes"]}분 전</div></div>'
        for s in sess
    ) or '<p class="mut">열린 세션이 없습니다.</p>'
    t_html = "".join(
        f'<div class="card pri-{e(t["priority"])}"><b>#{t["id"]} {e(t["title"])}</b>'
        f'<div class="mut">{e(t["requester"])} → {e(t["assignee"] or "누구나")} · {e(t["status"])}'
        f'{" · 기한 " + e(t["due"]) if t["due"] else ""}</div></div>'
        for t in tasks
    ) or '<p class="mut">요청이 없습니다.</p>'
    kind_ko = {"message": "메시지", "question": "질문", "answer": "답변"}
    m_html = "".join(
        f'<li>{e(m["created_at"][5:16].replace("T", " "))} <b>{e(m["from_member"])}</b> '
        f'{kind_ko.get(m["kind"], m["kind"])} #{m["id"]} → '
        f'{e((m["to_session"] or "")[:8] or ("@" + m["to_member"] if m["to_member"] else "전체"))}: '
        f'{e(m["body"][:140])}</li>'
        for m in msgs
    ) or '<li>아직 없음</li>'
    inner = (
        f'<p class="mut">{e(p["description"])} · 만든 사람 {e(p["created_by"])}</p>'
        f'<section><h2>세션 {len(sess)}</h2><div class="grid">{s_html}</div></section>'
        f'<section><h2>요청</h2><div class="grid">{t_html}</div></section>'
        f'<section><h2>최근 메시지</h2><ul>{m_html}</ul></section>'
    )
    return page(name, me, inner, tok)


async def health(req: Request):
    return PlainTextResponse("ok")


routes = [
    Route("/health", health),
    Route("/board", board),
    Route("/board/{name}", board),
    Route("/api/me", endpoint(ep_me)),
    Route("/api/members", endpoint(ep_members)),
    Route("/api/projects", endpoint(ep_projects), methods=["GET", "POST"]),
    Route("/api/projects/{name}", endpoint(ep_project), methods=["GET", "DELETE"]),
    Route("/api/projects/{name}/sessions", endpoint(ep_project_sessions)),
    Route("/api/projects/{name}/tasks", endpoint(ep_project_tasks), methods=["GET", "POST"]),
    Route("/api/sessions", endpoint(ep_session_register), methods=["POST"]),
    Route("/api/sessions/{sid}/heartbeat", endpoint(ep_session_heartbeat), methods=["POST"]),
    Route("/api/sessions/{sid}/end", endpoint(ep_session_end), methods=["POST"]),
    Route("/api/sessions/{sid}/messages", endpoint(ep_session_messages)),
    Route("/api/sessions/{sid}/poll", endpoint(ep_session_poll), methods=["POST"]),
    Route("/api/sessions/{sid}/ack", endpoint(ep_session_ack), methods=["POST"]),
    Route("/api/sessions/{sid}/card", endpoint(ep_session_card), methods=["PUT"]),
    Route("/api/sessions/{sid}/worklog", endpoint(ep_session_worklog), methods=["POST"]),
    Route("/api/projects/{name}/worklog", endpoint(ep_project_worklog)),
    Route("/api/cards/{sid}", endpoint(ep_card)),
    Route("/api/projects/{name}/cards", endpoint(ep_project_cards)),
    Route("/api/projects/{name}/who", endpoint(ep_who)),
    Route("/api/files", endpoint(ep_file_request), methods=["POST"]),
    Route("/api/files/{rid:int}", endpoint(ep_file_request_get)),
    Route("/api/files/{rid:int}/fulfill", endpoint(ep_file_fulfill), methods=["POST"]),
    Route("/api/messages", endpoint(ep_send), methods=["POST"]),
    Route("/api/messages/{mid:int}", endpoint(ep_message)),
    Route("/api/tasks/{tid:int}", endpoint(ep_task)),
    Route("/api/tasks/{tid:int}/{action}", endpoint(ep_task), methods=["POST"]),
]

init_db()
app = Starlette(routes=routes)


# ------------------------------------------------------------------ CLI

def main() -> None:
    ap = argparse.ArgumentParser(prog="relay_server")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    a = sub.add_parser("add-member")
    a.add_argument("name")
    a.add_argument("--display")
    sub.add_parser("members")
    r = sub.add_parser("rotate-token")
    r.add_argument("name")
    args = ap.parse_args()
    init_db()
    if args.cmd == "serve":
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    elif args.cmd == "add-member":
        tok = "rly_" + secrets.token_urlsafe(24)
        with closing(db()) as c:
            c.execute("INSERT INTO members(name,display,token,created_at) VALUES (?,?,?,?)",
                      (args.name, args.display or args.name, tok, now()))
            c.commit()
        print(f"{args.name} 추가. 토큰(한 번만 표시): {tok}")
    elif args.cmd == "members":
        with closing(db()) as c:
            for m in c.execute("SELECT name, display, created_at FROM members ORDER BY name"):
                print(f"{m['name']}\t{m['display']}\t{m['created_at']}")
    elif args.cmd == "rotate-token":
        tok = "rly_" + secrets.token_urlsafe(24)
        with closing(db()) as c:
            n = c.execute("UPDATE members SET token=? WHERE name=?", (tok, args.name)).rowcount
            c.commit()
        if not n:
            sys.exit("없는 멤버")
        print(f"{args.name} 새 토큰: {tok}")


if __name__ == "__main__":
    main()
