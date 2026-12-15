import { expect, test } from 'claude-code/testing'

import { draftText, polishPrompt } from '../hooks/register'

declare const setTimeout: (fn: () => void, ms: number) => unknown

const CFG = JSON.stringify({
  server: 'https://relay.test',
  token: 'rly_test',
  projects: { '/Users/a/work/my-app': 'my-app' },
})
const DRAFTS = [
  { id: 'd1', project: 'my-app', session_id: 's1', at: '2026-12-15T10:00:00+09:00', prompt: '로그인 콜백 고쳐줘 (비밀번호는 1234)', files: ['src/auth/callback.ts'], commits: ['fix: OAuth 콜백 state 검증'] },
  { id: 'd2', project: 'my-app', session_id: 's1', at: '2026-12-15T11:00:00+09:00', prompt: '테스트 추가', files: ['tests/auth.test.ts'], commits: [] },
  { id: 'd3', project: 'other', session_id: 's9', at: '2026-12-15T11:30:00+09:00', prompt: '다른 프로젝트', files: ['x.ts'], commits: [] },
]

test('그대로 공유하는 글에는 요청 원문이 들어가지 않는다', () => {
  const t = draftText(DRAFTS[0] as any)
  expect(t).toBe('커밋: fix: OAuth 콜백 state 검증 · 바뀐 파일: src/auth/callback.ts')
  expect(t).not.toContain('비밀번호')
})

test('다듬기 요청은 share_worklog와 초안 id를 알려 준다', () => {
  const p = polishPrompt('my-app', DRAFTS.slice(0, 2) as any)
  expect(p).toContain('share_worklog(entries=[...], draft_ids=[...])')
  expect(p).toContain('[d1]')
  expect(p).toContain('공유 글에 옮기지 말 것')
})

test('공유 패널에는 이 프로젝트의 초안만 나온다', async ($, on) => {
  on('env.get', (_: any, e: any) => ({ value: e.name === 'HOME' ? '/Users/a' : undefined }))
  on('session.cwd', () => ({ value: '/Users/a/work/my-app' }))
  on('session.id', () => ({ value: 'sess-1' }))
  on('clock.every', () => ({ value: undefined }))
  on('fs.read', (_: any, e: any) => {
    if (e.path === '/Users/a/.claude/relay/config.json') return { value: CFG }
    if (e.path === '/Users/a/.claude/relay/drafts.json') return { value: JSON.stringify(DRAFTS) }
    return { deny: 'ENOENT' }
  })
  on('http.fetch', () => ({ value: { status: 200, ok: true, headers: {}, text: '{"messages":[],"task_events":[]}' } }))
  on('ui.status', () => ({ value: undefined }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('command.register', (_: any, e: any) => ({ value: { command: e.name } }))
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(() => r(undefined), 5))
  await $.command.run({ command: 'relay-share', args: '' } as any).catch(() => undefined)
  const ui = await $.ui.mount({
    plugin: 'relay', surface: 'terminal', component: 'Pane', requestId: 'relay-share', props: { bodyColumns: 120 },
  } as any)
  expect(await ui.find({ type: 'Button', key: 'd2' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'd1' })).toBeDefined()
  expect(await ui.find({ type: 'Button', key: 'd3' })).toBeUndefined()
  await ui.unmount()
})
