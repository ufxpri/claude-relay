import { expect, test } from 'claude-code/testing'

const CFG = JSON.stringify({
  projects: {
    '/Users/a/work': { project: 'outer' },
    '/Users/a/work/my-app': 'my-app',
  },
})

function stubs(on: any, cwd: string, presence?: object) {
  const shown: (string | undefined)[] = []
  on('env.get', (_: any, e: any) => ({ value: e.name === 'HOME' ? '/Users/a' : undefined }))
  on('session.cwd', () => ({ value: cwd }))
  on('clock.every', () => ({ value: () => {} }))
  on('fs.read', (_: any, e: any) => {
    if (e.path === '/Users/a/.claude/relay/config.json') return { value: CFG }
    if (e.path.endsWith('project-my-app.json') && presence) return { value: JSON.stringify(presence) }
    return { deny: 'ENOENT' }
  })
  on('ui.status', (_: any, e: any) => { shown.push(e.text); return { value: undefined } })
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  return shown
}

test('연결된 폴더 하위에서는 가장 긴 매핑의 프로젝트와 접속 현황을 띄운다', async ($, on) => {
  const shown = stubs(on, '/Users/a/work/my-app/docs',
    { working: 2, live: 3, members: ['alice', 'bob'], at: Date.now() / 1000 })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(shown.at(-1)).toBe('⇄ my-app · 작업 중 2 · alice, bob')
})

test('캐시가 없으면 이름만', async ($, on) => {
  const shown = stubs(on, '/Users/a/work/other')
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(shown.at(-1)).toBe('⇄ outer')
})

test('매핑 밖 폴더에서는 아무것도 띄우지 않는다', async ($, on) => {
  const shown = stubs(on, '/Users/a/elsewhere')
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(shown.filter(Boolean)).toEqual([])
})
