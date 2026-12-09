/**
 * Which persisted keys are machine-level UI preferences (#145213).
 *
 * Only these leave localStorage for the machine's shared store, so native
 * Desktop and every browser that opens this machine's Webapp show the same
 * choices. Scoped families keep their scope inside the key name (a
 * `….profile.<name>` or per-connection suffix): only the location changes.
 *
 * Deliberately NOT here (they stay in this browser/window):
 * - credentials, grants and connection config: gateway registry, custom model
 *   endpoints, plugin decisions and preview-script grants, embed permissions;
 * - per-window or per-device runtime state: layout tree, open tiles and tabs,
 *   last route/session, scroll, zoom, pet and popout geometry, keep-awake;
 * - drafts, queues, journals and caches: composer queue, in-flight turns,
 *   pending/prepared submissions, previews, pricing, backend skin cache, the
 *   "provider configured" onboarding cache (each backend answers that itself);
 * - one-off notices: butterbar, update and real-profile prompts.
 */

const SHARED_KEYS: ReadonlySet<string> = new Set([
  // Appearance.
  'iskra-desktop-theme-v2',
  'iskra-desktop-mode-v1',
  'iskra-desktop-profile-themes-v1',
  'iskra-desktop-profile-modes-v1',
  'iskra-desktop-user-themes-v1',
  'iskra.desktop.backdrop.v1',
  'iskra.desktop.chat-text-scale.v1',
  'iskra.desktop.interfaceMode.v1',
  'iskra.desktop.portalAccent.v1',
  'iskra.desktop.portalArtwork.v1',
  'iskra.desktop.portalDensity.v1',
  'iskra.desktop.portalReadingWidth.v1',
  'iskra.desktop.textDirection',
  'iskra.desktop.translucency.v2',
  'iskra.desktop.user-bubble-transparency.v1',
  // Sessions sidebar and profile rail.
  'iskra.desktop.agentShell.v1',
  'iskra.desktop.agentsGroupedByWorkspace',
  'iskra.desktop.profileColors',
  'iskra.desktop.profileOrder',
  'iskra.desktop.profileRailVisible',
  'iskra.desktop.sessionListDensity',
  'iskra.desktop.sessionOrder',
  'iskra.desktop.sessionOrder.manual',
  'iskra.desktop.showAllProfiles',
  'iskra.desktop.sidebarAgentsGrouped.allProfiles',
  'iskra.desktop.sidebarCardRows',
  'iskra.desktop.sidebarGrouping',
  'iskra.desktop.sidebarGrouping.allProfiles',
  'iskra.desktop.sidebarHideMessaging',
  'iskra.desktop.sidebarRowMeta',
  'iskra.desktop.sidebarShowAllSessions',
  'iskra.desktop.sidebarShowArchived',
  'iskra.desktop.sidebarSortKey',
  // Status bar.
  'iskra.desktop.statusbarHidden.v2',
  'iskra.desktop.statusbarOrder.v1',
  'iskra.desktop.statusbarVisible.v2',
  // Transcript and tools.
  'iskra.desktop.hideThreadTimeline',
  'iskra.desktop.reasoning.collapsedByDefault',
  'iskra.desktop.toolView.hideCodeDiffs',
  'iskra.desktop.toolView.technical',
  // Shell, panes and behaviour.
  'iskra.desktop.alwaysExternalLinks.v1',
  'iskra.desktop.capabilities.catalogCardView',
  'iskra.desktop.composerPopout.enabled',
  'iskra.desktop.composerPopout.gesturesEnabled',
  'iskra.desktop.files.showIgnored',
  'iskra.desktop.keybinds',
  'iskra.desktop.layoutPresets.v2',
  'iskra.desktop.panesFlipped',
  'iskra.desktop.tabStripDefault',
  'iskra.desktop.titlebarAppActions',
  // Guidance: what the user already skipped, saw or dismissed does not come
  // back in every new browser or origin (#145600).
  'iskra-onboarding-skipped-v1',
  'iskra.desktop.guidance.v1',
  'iskra.desktop.tips.last.v1',
  'iskra.desktop.tips.next.v1',
  'iskra.desktop.tips.retired.v1',
  'iskra.desktop.tips.rotation.v1',
  'iskra.desktop.tips.shownAt.v1',
  'iskra.desktop.tours.v1',
  // Sound and media.
  'iskra.desktop.autoSpeakReplies',
  'iskra.desktop.completionSoundVariantId',
  'iskra.desktop.hapticsMuted',
  'iskra.desktop.videoPlaybackSpeed',
  // Model picker.
  'iskra.desktop.collapsed-providers',
  'iskra.desktop.favorite-models',
  // visible-models is a diff against known-models: they only make sense together.
  'iskra.desktop.known-models',
  'iskra.desktop.model-presets',
  'iskra.desktop.visible-models'
])

/** Families whose scope rides in the key suffix (gateway aliases/order/collapsed). */
const SHARED_PREFIXES: readonly string[] = ['iskra.desktop.sidebar.gatewayGroups.v1.']

export function isSharedPreferenceKey(key: string): boolean {
  return SHARED_KEYS.has(key) || SHARED_PREFIXES.some(prefix => key.startsWith(prefix))
}
