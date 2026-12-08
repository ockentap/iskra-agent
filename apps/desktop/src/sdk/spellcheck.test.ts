// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'

import { host } from '@/sdk'

const desktopWindow = window as unknown as { iskraDesktop?: Partial<Window['iskraDesktop']> }

afterEach(() => {
  delete desktopWindow.iskraDesktop
})

describe('host.spellcheck dictionary verbs', () => {
  it("routes one word through the app's dictionary IPC and reports main's verdict", async () => {
    const spellcheckDictionary = vi.fn(async () => true)

    desktopWindow.iskraDesktop = { spellcheckDictionary }

    expect(await host.spellcheck.addWord('Iskra')).toBe(true)
    expect(await host.spellcheck.removeWord('Iskra')).toBe(true)

    expect(spellcheckDictionary.mock.calls).toEqual([
      ['add', 'Iskra'],
      ['remove', 'Iskra']
    ])

    spellcheckDictionary.mockResolvedValueOnce(false)

    expect(await host.spellcheck.addWord('two words')).toBe(false)
  })

  it('resolves false instead of throwing without a desktop shell or with a non-string', async () => {
    expect(await host.spellcheck.addWord('Iskra')).toBe(false)

    const spellcheckDictionary = vi.fn(async () => {
      throw new Error('older shell')
    })

    desktopWindow.iskraDesktop = { spellcheckDictionary }

    expect(await host.spellcheck.removeWord('Iskra')).toBe(false)
    expect(await host.spellcheck.addWord(42 as unknown as string)).toBe(false)
    expect(spellcheckDictionary).toHaveBeenCalledTimes(1)
  })
})
