import { describe, expect, it } from 'vitest'

import { isIskraCloudUrl } from './iskra-cloud'

describe('isIskraCloudUrl', () => {
  it('recognises production and staging agent hosts, nothing else', () => {
    expect(isIskraCloudUrl('https://ares-3009.agents.nousresearch.com')).toBe(true)
    expect(isIskraCloudUrl('https://ares--app.agents.staging-nousresearch.com/')).toBe(true)
    expect(isIskraCloudUrl('https://agents.nousresearch.com.evil.example')).toBe(false)
    expect(isIskraCloudUrl('https://my-box.tailnet.ts.net')).toBe(false)
    expect(isIskraCloudUrl('not a url')).toBe(false)
    expect(isIskraCloudUrl(undefined)).toBe(false)
  })
})
