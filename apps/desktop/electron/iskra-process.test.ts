import { describe, expect, it } from 'vitest'

import { commandLineIsIskraRuntime } from './iskra-process'

// HX003: process identity comes from a whole argv TOKEN, never an argv substring.
describe('commandLineIsIskraRuntime (HX003 token matching)', () => {
  it('matches a real Iskra gateway command line', () => {
    expect(commandLineIsIskraRuntime('iskra\0gateway\0run')).toBe(true)
    expect(commandLineIsIskraRuntime('iskra gateway run')).toBe(true)
    expect(commandLineIsIskraRuntime('iskra --profile work gateway run')).toBe(true)
  })

  it('matches a Iskra launched by an interpreter (basename of a path token)', () => {
    expect(commandLineIsIskraRuntime('/venv/bin/python\0/venv/bin/iskra\0gateway\0run')).toBe(true)
    expect(commandLineIsIskraRuntime('C:\\Iskra\\iskra.exe gateway run')).toBe(true)
  })

  // The bug this replaces: a bare `.includes('iskra')` matched any of these.
  it('does NOT match an unrelated process whose path merely contains "iskra"', () => {
    expect(commandLineIsIskraRuntime('vim /home/user/iskra-notes.txt')).toBe(false)
    expect(commandLineIsIskraRuntime('/opt/hermesbrew/bin/tool --run')).toBe(false)
    expect(commandLineIsIskraRuntime('node /srv/iskra-dashboard/server.js')).toBe(false)
    expect(commandLineIsIskraRuntime('cat ~/.iskra/config.yaml')).toBe(false)
  })

  // G2 (#150283): the real unmanaged-gateway launch is `python -m iskra_cli.main … gateway
  // run`, which the executable-basename-only matcher REJECTED — so findRunningGatewayProfiles
  // missed a live gateway at first launch / profile repair. Mirror the canonical Python matcher
  // (gateway.status.looks_like_gateway_command_line): recognize the module entry point, by argv
  // TOKENS not a substring, carrying the gateway subcommand.
  it('matches a module-launched gateway (python -m iskra_cli.main … gateway run)', () => {
    expect(commandLineIsIskraRuntime('python\0-m\0iskra_cli.main\0-p\0x\0gateway\0run')).toBe(true)
    expect(commandLineIsIskraRuntime('python -m iskra_cli.main -p x gateway run')).toBe(true)
    expect(commandLineIsIskraRuntime('/venv/bin/python /venv/lib/iskra_cli/main.py gateway run')).toBe(true)
    expect(commandLineIsIskraRuntime('python -m iskra_cli.main --profile work gateway run')).toBe(true)
  })

  it('does NOT match a module entry without the gateway subcommand, nor an unrelated iskra-tool path', () => {
    // A iskra_cli.main invocation that is not a gateway (e.g. `chat`) is not a running gateway.
    expect(commandLineIsIskraRuntime('python -m iskra_cli.main chat')).toBe(false)
    // HX003: no substring; an unrelated tool whose path contains "iskra" is never a runtime.
    expect(commandLineIsIskraRuntime('/opt/hermes-tool/foo gateway run')).toBe(false)
    // `-p gateway` is a profile value, not a subcommand.
    expect(commandLineIsIskraRuntime('python -m iskra_cli.main -p gateway chat')).toBe(false)
  })
})
