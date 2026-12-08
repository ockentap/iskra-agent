/**
 * The Webapp tab is served BY a Iskra Cloud agent (its own origin is the
 * agent). Cloud then owns every update: the app itself comes from that agent.
 * Kept free of the session store so low-level modules (notifications, the
 * settings manifest) can ask it without an import cycle.
 */

import { isIskraCloudUrl } from '@iskra/shared'

import { isBrowserHostedDesktop } from '@/lib/platform'

export function servedByIskraCloud(): boolean {
  return typeof window !== 'undefined' && isBrowserHostedDesktop() && isIskraCloudUrl(window.location.origin)
}
