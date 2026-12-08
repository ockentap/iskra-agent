import { describe, expect, it } from 'vitest'

import {
  normalizeIskraOpenString,
  pathFromIskraDeepLink,
  pathFromOpenDeepLink,
  resolveIskraOpenPath
} from './iskra-open-target'

describe('normalizeIskraOpenString', () => {
  it('accepts hash-router paths and strips a leading hash', () => {
    expect(normalizeIskraOpenString('/index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeIskraOpenString('#/index-network/intent/1')).toBe('/index-network/intent/1')
  })

  it('maps plugin-scoped iskra:// deep links to the same path', () => {
    expect(normalizeIskraOpenString('iskra://index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeIskraOpenString('iskra://index-network/intent/1?focus=true')).toBe(
      '/index-network/intent/1?focus=true'
    )
  })

  it('maps iskra://open/… deep links by stripping the open host', () => {
    expect(normalizeIskraOpenString('iskra://open/index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeIskraOpenString('iskra://open/settings/plugins')).toBe('/settings/plugins')
  })

  it('rejects reserved iskra kinds and unsafe paths', () => {
    expect(normalizeIskraOpenString('iskra://blueprint/morning-brief')).toBeNull()
    expect(normalizeIskraOpenString('iskra://plugin/install')).toBeNull()
    expect(normalizeIskraOpenString('https://example.com/x')).toBeNull()
    expect(normalizeIskraOpenString('/../etc/passwd')).toBeNull()
    expect(normalizeIskraOpenString('index-network')).toBeNull()
  })
})

describe('resolveIskraOpenPath', () => {
  it('merges structured path + params', () => {
    expect(resolveIskraOpenPath({ path: '/index-network/intent/1', params: { focus: 'true' } })).toBe(
      '/index-network/intent/1?focus=true'
    )
  })

  it('resolves href the same as a bare string', () => {
    expect(resolveIskraOpenPath({ href: 'iskra://index-network/intent/1' })).toBe('/index-network/intent/1')
  })
})

describe('pathFromIskraDeepLink', () => {
  it('builds the navigate path from a plugin-scoped deep-link payload', () => {
    expect(pathFromIskraDeepLink('index-network', 'intent/1')).toBe('/index-network/intent/1')
  })

  it('builds the navigate path from iskra://open/… payloads', () => {
    expect(pathFromOpenDeepLink('index-network/intent/1')).toBe('/index-network/intent/1')
    expect(pathFromIskraDeepLink('open', 'agent/42')).toBe('/agent/42')
  })

  it('ignores reserved kinds', () => {
    expect(pathFromIskraDeepLink('blueprint', 'morning-brief')).toBeNull()
    expect(pathFromIskraDeepLink('plugin', 'install')).toBeNull()
  })
})
