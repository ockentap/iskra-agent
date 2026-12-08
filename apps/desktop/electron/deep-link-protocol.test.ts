import assert from 'node:assert/strict'

import { test } from 'vitest'

import { handleLaunchDeepLink, registerDeepLinkProtocol } from './deep-link-protocol'

function run(env: NodeJS.ProcessEnv, defaultApp = true) {
  const calls: unknown[][] = []
  const log: string[] = []
  registerDeepLinkProtocol({
    app: { setAsDefaultProtocolClient: (...args: unknown[]) => { calls.push(args);

 return true } },
    protocol: 'iskra',
    env,
    defaultApp,
    argv: ['/electron', '.'],
    execPath: '/electron',
    resolve: entry => `/checkout/${entry}`,
    log: line => log.push(line)
  })

  return { calls, log }
}

test('the E2E/dev guard leaves the OS iskra:// handler untouched; normal launches still register', () => {
  const skipped = run({ ISKRA_DESKTOP_SKIP_PROTOCOL_REGISTRATION: '1' })
  assert.deepEqual(skipped.calls, [])
  assert.match(skipped.log.join('\n'), /registration skipped/)

  assert.deepEqual(run({}).calls, [['iskra', '/electron', ['/checkout/.']]])
  assert.deepEqual(run({}, false).calls, [['iskra']])
})

function launch(url: string, ready = true) {
  let activated = 0
  const handled = handleLaunchDeepLink(url, ['iskra-dev', 'iskra'], { ready, activate: () => { activated += 1 } })

  return { handled, activated }
}

test('iskra://launch only focuses the app, whatever it carries, malformed tails included', () => {
  for (const url of ['iskra://launch', 'iskra://launch/', 'iskra://launch/chat/new?prompt=rm%20-rf', 'iskra://launch/%', 'iskra-dev://launch?x=1']) {
    assert.deepEqual(launch(url), { handled: true, activated: 1 }, url)
  }

  // A window still booting reveals itself; the link is consumed without an early show.
  assert.deepEqual(launch('iskra://launch', false), { handled: true, activated: 0 })

  for (const url of ['iskra://', 'iskra://open/launch', 'iskra://plugin/install?repo=launch', 'iskra://launcher', 'iskra://close-preview', 'other://launch', 'not a url']) {
    assert.deepEqual(launch(url), { handled: false, activated: 0 }, url)
  }
})
