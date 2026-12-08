import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { PreviewDocumentFrame } from './preview-document-frame'

afterEach(() => {
  cleanup()
  document.documentElement.removeAttribute('data-iskra-desktop-host')
  vi.unstubAllGlobals()
})

it.each(['allow-scripts', ''])('sends browser HTML only to its own isolated frame (%s)', sandbox => {
  document.documentElement.dataset.iskraDesktopHost = 'browser'
  vi.stubGlobal('__ISKRA_BASE_PATH__', '/iskra')
  vi.stubGlobal('__ISKRA_UI_SURFACE__', 'webapp')
  const { container, rerender } = render(<PreviewDocumentFrame sandbox={sandbox} srcDoc="<h1>private</h1>" />)
  const frame = container.querySelector('iframe')!
  expect(frame.getAttribute('srcdoc')).toBeNull()
  expect(frame.src).toBe(`${window.location.origin}/iskra/assets/webapp-preview.html`)
  expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
  const send = vi.spyOn(frame.contentWindow!, 'postMessage')
  fireEvent.load(frame)
  expect(send).toHaveBeenLastCalledWith({
    type: 'iskra-preview-document', html: '<h1>private</h1>', scripts: sandbox === 'allow-scripts'
  }, '*')
  rerender(<PreviewDocumentFrame sandbox={sandbox} srcDoc="<h1>updated</h1>" />)
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ html: '<h1>updated</h1>' }), '*')
})

it('keeps native Desktop srcdoc and its original script permission', () => {
  const { container } = render(<PreviewDocumentFrame sandbox="" srcDoc="<h1>native</h1>" />)
  const frame = container.querySelector('iframe')!
  expect(frame.getAttribute('srcdoc')).toBe('<h1>native</h1>')
  expect(frame.getAttribute('sandbox')).toBe('')
  expect(frame.getAttribute('src')).toBeNull()
})
