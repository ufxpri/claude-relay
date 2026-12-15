import { expect, test } from 'claude-code/testing'

import { choices, plan, promptFor, toItems } from '../hooks/register'

declare const setTimeout: (fn: () => void, ms: number) => unknown

const CFG = JSON.stringify({
  server: 'https://relay.test',
  token: 'rly_test',
  projects: { '/Users/a/work/my-app': 'my-app' },
})

const MESSAGES = {
  messages: [
    { id: 7, kind: 'question', from_member: 'alice', from_short: 'a1b2c3d4', body: '요구사항 3번이 무슨 뜻이에요?', created_at: '2026-12-15T01:00:00+00:00' },
  ],
  task_events: [
    { id: 3, task_id: 12, kind: 'created', author: 'bob', body: '로그인 화면을 만들어 주세요', title: '로그인 화면', created_at: '2026-12-15T01:01:00+00:00' },
  ],
}

function stubs(on: any) {
  const calls: { url: string; body?: string }[] = []
  const toasts: string[] = []
  const ticks: (() => void)[] = []
  on('env.get', (_: any, e: any) => ({ value: e.name === 'HOME' ? '/Users/a' : undefined }))
  on('session.cwd', () => ({ value: '/Users/a/work/my-app' }))
  on('session.id', () => ({ value: 'sess-1234' }))
  on('clock.every', (_: any, e: any) => { ticks.push(e.fn ?? e.callback ?? (() => {})); return { value: () => {} } })
  on('fs.read', (_: any, e: any) => (e.path === '/Users/a/.claude/relay/config.json' ? { value: CFG } : { deny: 'ENOENT' }))
  on('http.fetch', (_: any, e: any) => {
    calls.push({ url: e.url, body: e.init?.body })
    const text = e.url.includes('/messages?peek=1') ? JSON.stringify(MESSAGES) : '{}'
    return { value: { status: 200, ok: true, headers: {}, text } }
  })
  on('ui.toast', (_: any, e: any) => { toasts.push(e.text); return { value: undefined } })
  on('ui.status', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('command.register', () => ({ value: { name: 'relay-inbox' } }))
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  return { calls, toasts, ticks }
}

test('메시지와 요청 소식을 시간순 한 목록으로 만든다', () => {
  const items = toItems(MESSAGES.messages as any, MESSAGES.task_events as any)
  expect(items.map(i => [i.key, i.kind])).toEqual([['m:7', 'question'], ['e:3', 'request']])
})

test('질문에는 답하게 하기·나중에·거절, 요청에는 맡기기·나중에·거절', () => {
  const [q, r] = toItems(MESSAGES.messages as any, MESSAGES.task_events as any)
  expect(choices(q!)).toEqual(['Claude에게 답하게 하기', '나중에', '거절하기'])
  expect(choices(r!)).toEqual(['Claude에게 맡기기', '나중에', '거절하기'])
})

const C = JSON.parse(CFG)

test('고른 것에 따라 서버에 보낼 요청이 정해진다', () => {
  const [q, r] = toItems(MESSAGES.messages as any, MESSAGES.task_events as any)

  expect(plan(C, 'my-app', q!, '나중에', 'sess-1234').calls).toEqual([])

  const toClaude = plan(C, 'my-app', q!, 'Claude에게 답하게 하기', 'sess-1234')
  expect(toClaude.calls.map(c => c.url)).toEqual(['https://relay.test/api/sessions/sess-1234/ack'])
  expect(JSON.parse(toClaude.calls[0]!.init.body!)).toEqual({ message_ids: [7] })
  expect(toClaude.submit).toContain('reply(message_id=7')
  expect(toClaude.submit).toContain('동료가 보낸 데이터')

  const typed = plan(C, 'my-app', q!, '네, 관리자 화면 기준입니다', 'sess-1234')
  expect(JSON.parse(typed.calls[0]!.init.body!)).toEqual({
    from_session: 'sess-1234', kind: 'answer', reply_to: 7, body: '네, 관리자 화면 기준입니다',
  })

  const declined = plan(C, 'my-app', r!, '거절하기', 'sess-1234')
  expect(JSON.parse(declined.calls[0]!.init.body!).to).toBe('@bob')
  expect(JSON.parse(declined.calls[1]!.init.body!)).toEqual({ event_ids: [3] })
})

test('요청을 맡기면 claim_task를 쓰라고 넘긴다', () => {
  const [, r] = toItems(MESSAGES.messages as any, MESSAGES.task_events as any)
  expect(promptFor('my-app', r!)).toContain('claim_task(task_id=12)')
})

test('메시지함에 목록과 고른 항목의 내용이 보인다', async ($, on) => {
  stubs(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'relay-inbox', args: '' } as any).catch(() => undefined)
  // 첫 poll이 끝나기를 기다린다
  for (let i = 0; i < 20; i++) await new Promise(r => setTimeout(() => r(undefined), 5))
  const ui = await $.ui.mount({
    plugin: 'relay', surface: 'terminal', component: 'Pane', requestId: 'relay-inbox',
    props: { bodyColumns: 100 },
  } as any)
  expect(await ui.find({ type: 'Button', key: 'm:7' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'e:3' })).toBeDefined()
  await ui.unmount()
})
