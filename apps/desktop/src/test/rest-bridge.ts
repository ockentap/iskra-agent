import { vi } from 'vitest'

import type { IskraApiRequest } from '@/global'

/** Install a fake `window.iskraDesktop.api`, the preload bridge every REST helper sends through. */
export function installRestBridge(answer: (request: IskraApiRequest) => object) {
  const api = vi.fn(async (request: IskraApiRequest) => answer(request))

  Object.defineProperty(window, 'iskraDesktop', { configurable: true, value: { api }, writable: true })

  return api
}
