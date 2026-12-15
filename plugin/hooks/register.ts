import type { Register } from 'claude-code'

// 프롬프트 아래 상태 줄에 이 세션이 연결된 공유 프로젝트를 띄운다.
//   ⇄ my-app · 작업 중 2 · alice, bob
// 프로젝트는 ~/.claude/relay/config.json의 폴더 매핑(가장 긴 접두 경로)으로 정하고,
// 접속 현황은 relay MCP가 state/project-<이름>.json에 몇 초마다 써 두는 캐시를 읽는다.

type Mapping = string | { project: string; share_files?: boolean }
type Config = { projects?: Record<string, Mapping> }
type Presence = { working: number; live: number; members: string[]; at: number }

const REFRESH_MS = 5000

const strip = (p: string) => (p.length > 1 ? p.replace(/\/+$/, '') : p)
// macOS: /tmp ↔ /private/tmp, /var ↔ /private/var 같은 경로를 같은 것으로 본다
const variants = (p: string) => {
  const s = strip(p)
  return s.startsWith('/private/') ? [s, s.slice(8)] : [s, `/private${s}`]
}

function resolveProject(cfg: Config, cwd: string): string | undefined {
  let best: { len: number; project: string } | undefined
  for (const [root, v] of Object.entries(cfg.projects ?? {})) {
    const project = typeof v === 'string' ? v : v.project
    for (const r of variants(root)) {
      for (const c of variants(cwd)) {
        if ((c === r || c.startsWith(`${r}/`)) && (!best || r.length > best.len)) {
          best = { len: r.length, project }
        }
      }
    }
  }
  return best?.project
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const home = (await $.env.get('RELAY_HOME')) ?? `${(await $.env.get('HOME')) ?? ''}/.claude/relay`
    const cfgPath = (await $.env.get('RELAY_CONFIG')) ?? `${home}/config.json`
    let last: string | undefined

    const refresh = async () => {
      let line: string | undefined
      try {
        const cfg = JSON.parse(await $.fs.read(cfgPath)) as Config
        const project = resolveProject(cfg, await $.session.cwd())
        if (project) {
          line = `⇄ ${project}`
          try {
            const p = JSON.parse(await $.fs.read(`${home}/state/project-${project}.json`)) as Presence
            if (Date.now() / 1000 - p.at < 60) {
              line += ` · 작업 중 ${p.working}`
              if (p.members.length) line += ` · ${p.members.slice(0, 4).join(', ')}`
            }
          } catch {
            // 아직 캐시가 없으면 이름만
          }
        }
      } catch {
        line = undefined // 설정 없음: relay를 안 쓰는 세션
      }
      if (line !== last) {
        $.ui.status(line)
        last = line
      }
    }

    await refresh()
    $.clock.every(REFRESH_MS, () => void refresh())
    return next(e)
  })
}
