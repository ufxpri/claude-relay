// relay 플러그인이 $.state에 두는 값.

/** 메시지함의 한 줄: 동료가 보낸 메시지·질문·답변, 또는 업무 요청 소식 */
export type InboxItem = {
  /** 'm:<메시지 id>' | 'e:<요청 소식 id>' — 버튼 key이자 고유 id */
  key: string
  /** question | message | answer: 메시지, request: 새 업무 요청, task: 요청의 진행 소식 */
  kind: 'question' | 'message' | 'answer' | 'log' | 'request' | 'task'
  id: number
  from: string
  /** 보낸 세션 id 앞 8자리(없을 수 있음) */
  fromShort: string
  /** 요청 제목(요청 소식만) */
  title: string
  body: string
  /** ISO 시각 */
  at: string
  /** 요청 번호(요청 소식만, 아니면 0) */
  taskId: number
  /** 요청 소식 종류(created, claimed, comment, result …) */
  taskKind: string
  /** 답변이면 원래 질문 번호, 아니면 0 */
  replyTo: number
}

/** 내 PC에만 있는 작업 기록 초안(~/.claude/relay/drafts.json) */
export type Draft = {
  id: string
  project: string
  session_id: string
  at: string
  /** 사용자의 원래 요청 첫 부분: 공유할 때 기본으로 빠진다 */
  prompt: string
  files: string[]
  commits: string[]
}

declare module 'claude-code' {
  interface PluginState {
    relay: {
      items: Shaped<InboxItem[]>
      selected: string
      drafts: Shaped<Draft[]>
      shareFocus: string
      shareChecked: Shaped<string[]>
    }
  }
}
