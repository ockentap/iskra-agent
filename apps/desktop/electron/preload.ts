import { contextBridge, ipcRenderer, webFrame, webUtils } from 'electron'

import { unwrapCloudSignInIpc } from '../../shared/src/cloud-signin-ipc'

import type { DesktopDefaultProfileChange, DesktopProfileRoute } from './desktop-profile'
import type { GatewayServiceBridge, GatewayServiceStatus } from './gateway-service-types'
import type { HudModifierApi, HudModifierStatus } from './hud-modifier-types'
import { customWindowControlsEnabled } from './window-controls'

// Which translucency the OS can back. Asked synchronously because the renderer
// needs it before its first paint, and answered by main because deciding it
// needs `os.release()` — a sandboxed preload may only require electron, events,
// timers and url, so importing node:os here throws before contextBridge runs
// and takes the ENTIRE bridge down with it (window.iskraDesktop undefined =>
// "Desktop IPC bridge is unavailable"). No reply means no glass, which degrades
// to an ordinary opaque window rather than a page thinned over nothing.
const translucencySupport = ipcRenderer.sendSync('iskra:translucency:support')
const hudWindowing = ipcRenderer.sendSync('iskra:hud:windowing')
const hudNativeDrag = hudWindowing?.nativeDrag === true

const launchFlags: { localModels?: boolean; assumeFreshInstall?: boolean; launchId?: string } | undefined =
  ipcRenderer.sendSync('iskra:feature-flags')

// Local, sanitized skin payload for the first renderer theme paint. This does
// not wait on `gateway.ready`, so an unreachable remote primary cannot force
// the built-in palette over the skin configured on this machine.
const localSkin = ipcRenderer.sendSync('iskra:skin:local')

// This machine's UI preferences store (#145213), read before the first paint so
// a preference set in another window or in this machine's Webapp paints at once.
const uiPreferencesSnapshot = ipcRenderer.sendSync('iskra:ui-preferences:snapshot')

contextBridge.exposeInMainWorld('iskraDesktop', {
  glassSupported: translucencySupport?.glass === true,
  translucencySupported: translucencySupport?.translucency === true,
  // Launch-flag fact: the app was started with --local, so the renderer may
  // show the local-models surfaces. Static for the window's lifetime.
  localModelsEnabled: launchFlags?.localModels === true,
  // Dev-only launch fact: an unpackaged app started with --fresh-install, so
  // onboarding treats this launch as a fresh install. Always false when packaged.
  assumeFreshInstall: launchFlags?.assumeFreshInstall === true,
  // This app launch's id: the same in every window until the app quits.
  launchId: typeof launchFlags?.launchId === 'string' ? launchFlags.launchId : undefined,
  localSkin: localSkin && typeof localSkin === 'object' ? localSkin : null,
  uiPreferences: {
    snapshot: uiPreferencesSnapshot && typeof uiPreferencesSnapshot === 'object' ? uiPreferencesSnapshot : null,
    read: () => ipcRenderer.invoke('iskra:ui-preferences:read'),
    write: payload => ipcRenderer.invoke('iskra:ui-preferences:write', payload),
    onChanged: callback => {
      const listener = (_event, snapshot) => callback(snapshot)
      ipcRenderer.on('iskra:ui-preferences:changed', listener)

      return () => ipcRenderer.removeListener('iskra:ui-preferences:changed', listener)
    }
  },
  getConnection: (profile, opts) => ipcRenderer.invoke('iskra:connection', profile, opts).then(unwrapCloudSignInIpc),
  // Loopback origin that hosts YouTube's player for the file:// renderer.
  getEmbedHostOrigin: () => ipcRenderer.invoke('iskra:embed-host:origin'),
  // Registry-scoped backend resolution: { connectionId, profile } → descriptor.
  getConnectionFor: payload => ipcRenderer.invoke('iskra:connection:for', payload).then(unwrapCloudSignInIpc),
  getProfileRoutes: profiles => ipcRenderer.invoke('iskra:plugin-profile-routes', profiles),
  revalidateConnection: () => ipcRenderer.invoke('iskra:connection:revalidate'),
  getGatewayWsUrl: (profile, options) =>
    ipcRenderer
      .invoke('iskra:gateway:ws-url', profile, options?.wake ? { wake: true } : undefined)
      .then(unwrapCloudSignInIpc),
  // Registry-scoped fresh WS URL: { connectionId, profile } → result shape of
  // getGatewayWsUrl, minted against that connection's backend.
  getGatewayWsUrlFor: payload => ipcRenderer.invoke('iskra:gateway:ws-url-for', payload).then(unwrapCloudSignInIpc),
  // { connectionId, profile, pluginId, path } → one-use local plugin socket URL, null, or { refused: 'permission' }.
  getPluginWsUrl: payload => ipcRenderer.invoke('iskra:plugin:ws-url', payload),
  // Union agent roster across every registered connection.
  getAgentRoster: () => ipcRenderer.invoke('iskra:agents:roster'),
  openSessionWindow: (sessionId, opts) => ipcRenderer.invoke('iskra:window:openSession', sessionId, opts),
  openSessionInTerminal: (sessionId, opts) => ipcRenderer.invoke('iskra:window:openInTerminal', sessionId, opts),
  openWindow: (options?: DesktopProfileRoute) => ipcRenderer.invoke('iskra:window:openInstance', options),
  openBrowserWindow: tabId => ipcRenderer.invoke('iskra:window:openBrowser', tabId),
  windowRelay: {
    send: payload => ipcRenderer.send('iskra:window:relay', payload),
    onMessage: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:window:relay', listener)

      return () => ipcRenderer.removeListener('iskra:window:relay', listener)
    }
  },
  onBrowserPopoutClosed: callback => {
    const listener = (_event, tabId) => callback(tabId)
    ipcRenderer.on('iskra:browser-popout:closed', listener)

    return () => ipcRenderer.removeListener('iskra:browser-popout:closed', listener)
  },
  claimAmbientCue: key => ipcRenderer.invoke('iskra:ambient:claim', key),
  windowControls: {
    custom: customWindowControlsEnabled(),
    minimize: () => ipcRenderer.send('iskra:window-control', 'minimize'),
    toggleMaximize: () => ipcRenderer.send('iskra:window-control', 'toggle-maximize'),
    close: () => ipcRenderer.send('iskra:window-control', 'close')
  },
  wakeIndicator: {
    getState: () => ipcRenderer.invoke('iskra:wake-indicator:get'),
    setState: state => ipcRenderer.send('iskra:wake-indicator:set', state),
    onState: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('iskra:wake-indicator:state', listener)

      return () => ipcRenderer.removeListener('iskra:wake-indicator:state', listener)
    }
  },
  chatOnboarding: {
    size: mode => ipcRenderer.send('iskra:window:size', mode)
  },
  petOverlay: {
    // Main renderer → main process: window lifecycle + drag. `request` is
    // `{ bounds, screen }`; resolves with the screen bounds it actually used.
    open: request => ipcRenderer.invoke('iskra:pet-overlay:open', request),
    close: () => ipcRenderer.invoke('iskra:pet-overlay:close'),
    setBounds: bounds => ipcRenderer.send('iskra:pet-overlay:set-bounds', bounds),
    setIgnoreMouse: ignore => ipcRenderer.send('iskra:pet-overlay:ignore-mouse', ignore),
    // Flip the overlay focusable (and focus it) while the composer needs keys.
    setFocusable: focusable => ipcRenderer.send('iskra:pet-overlay:set-focusable', focusable),
    // Main renderer → overlay (forwarded by main): push the latest pet state.
    pushState: payload => ipcRenderer.send('iskra:pet-overlay:state', payload),
    // Overlay → main renderer (forwarded by main): pop back in / composer submit.
    control: payload => ipcRenderer.send('iskra:pet-overlay:control', payload),
    // Overlay subscribes to state pushes.
    onState: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:pet-overlay:state', listener)

      return () => ipcRenderer.removeListener('iskra:pet-overlay:state', listener)
    },
    // Main renderer subscribes to overlay control messages.
    onControl: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:pet-overlay:control', listener)

      return () => ipcRenderer.removeListener('iskra:pet-overlay:control', listener)
    }
  },
  // HUD mode: the chrome-free floating chat. A full app renderer (own gateway)
  // sized as a floating bar, so it mounts the real composer. Main owns the
  // window; `onChanged` keeps every window's toggle truthful.
  hud: {
    nativeDrag: hudNativeDrag,
    windowing: {
      clientPlacement: hudWindowing?.clientPlacement !== false,
      controlDrag: hudWindowing?.controlDrag === true,
      nativeDrag: hudNativeDrag,
      solid: hudWindowing?.solid === true,
      workspaceTransfer: hudWindowing?.workspaceTransfer === true
    },
    open: request => ipcRenderer.invoke('iskra:hud:open', request),
    close: () => ipcRenderer.invoke('iskra:hud:close'),
    setIgnoreMouse: ignore => ipcRenderer.send('iskra:hud:ignore-mouse', ignore),
    beginMove: () => ipcRenderer.send('iskra:hud:begin-move'),
    endMove: () => ipcRenderer.send('iskra:hud:end-move'),
    moveBy: delta => ipcRenderer.send('iskra:hud:move-by', delta),
    setWorkspaceTransfer: transferring => ipcRenderer.send('iskra:hud:workspace-transfer', transferring),
    setBounds: bounds => ipcRenderer.send('iskra:hud:set-bounds', bounds),
    resetLayout: () => ipcRenderer.invoke('iskra:hud:reset-layout'),
    // Whether the band covers the window below the bar. Main pairs it with the
    // user's translucency setting to decide the native frost (macOS vibrancy /
    // Windows 11 DWM backdrop) — see hudFrostFor.
    setFrost: showing => ipcRenderer.invoke('iskra:hud:frost', showing),
    // The HUD tells main which session it is on; main hands that back to the
    // app window when the HUD closes, so the app can re-home onto it.
    setSession: sessionId => ipcRenderer.send('iskra:hud:session', sessionId),
    onGoto: callback => {
      const listener = (_event, sessionId) => callback(sessionId)
      ipcRenderer.on('iskra:hud:goto', listener)

      return () => ipcRenderer.removeListener('iskra:hud:goto', listener)
    },
    onChanged: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('iskra:hud:changed', listener)

      return () => ipcRenderer.removeListener('iskra:hud:changed', listener)
    },
    // Linux only, and silent elsewhere: where the cursor is, in page
    // coordinates, or null when it has left the window. Stands in for the
    // mousemove that `setIgnoreMouseEvents(true, { forward: true })` delivers on
    // macOS and Windows but not here.
    onCursor: callback => {
      const listener = (_event, point) => callback(point)
      ipcRenderer.on('iskra:hud:cursor', listener)

      return () => ipcRenderer.removeListener('iskra:hud:cursor', listener)
    },
    // Main's game-overlay watch: whether a fullscreen app (a game) is under
    // the HUD, so the renderer can step back to the low-opacity overlay
    // treatment while one owns the screen.
    onGameOverlay: callback => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('iskra:hud:game-overlay', listener)

      return () => ipcRenderer.removeListener('iskra:hud:game-overlay', listener)
    }
  },
  hudModifier: {
    getSettings: () => ipcRenderer.invoke('iskra:hud-modifier:settings:get'),
    setEnabled: enabled => ipcRenderer.invoke('iskra:hud-modifier:settings:set', enabled),
    openPermissionSettings: () => ipcRenderer.invoke('iskra:hud-modifier:permission'),
    onStatus: callback => {
      const listener = (_event: Electron.IpcRendererEvent, status: HudModifierStatus) => callback(status)
      ipcRenderer.on('iskra:hud-modifier:status', listener)

      return () => ipcRenderer.removeListener('iskra:hud-modifier:status', listener)
    }
  } satisfies HudModifierApi,
  // macOS native screenshot gesture; captures require a main-issued request.
  screenshot:
    process.platform === 'darwin'
      ? {
          getSettings: () => ipcRenderer.invoke('iskra:screenshot:settings:get'),
          setEnabled: enabled => ipcRenderer.invoke('iskra:screenshot:settings:set', enabled),
          openPermissionSettings: kind => ipcRenderer.invoke('iskra:screenshot:permission', kind),
          capture: requestId => ipcRenderer.invoke('iskra:screenshot:capture', requestId),
          onStatus: callback => {
            const listener = (_event, status) => callback(status)
            ipcRenderer.on('iskra:screenshot:status', listener)

            return () => ipcRenderer.removeListener('iskra:screenshot:status', listener)
          },
          onRequest: callback => {
            const channel = 'iskra:screenshot:request'
            const listener = (_event, requestId) => callback(requestId)

            if (ipcRenderer.listenerCount(channel) === 0) {
              ipcRenderer.send('iskra:screenshot:subscribe', true)
            }

            ipcRenderer.on(channel, listener)

            return () => {
              ipcRenderer.removeListener(channel, listener)

              if (ipcRenderer.listenerCount(channel) === 0) {
                ipcRenderer.send('iskra:screenshot:subscribe', false)
              }
            }
          }
        }
      : undefined,
  // Quick Entry: the global-hotkey mini composer window. Main owns the OS
  // shortcut + the persisted preference; the quick window only captures text
  // and hands it back, and the primary renderer submits it through the normal
  // prompt path.
  quickEntry: {
    getSettings: () => ipcRenderer.invoke('iskra:quick-entry:settings:get'),
    setSettings: patch => ipcRenderer.invoke('iskra:quick-entry:settings:set', patch),
    // Invoke returns the delivery result so the draft is not lost (#85590).
    submit: payload => ipcRenderer.invoke('iskra:quick-entry:submit', payload),
    // Main cannot invoke the primary renderer, so it receives this ack (#85590).
    ackSubmit: (correlationId, result) => ipcRenderer.send('iskra:quick-entry:ack', { correlationId, result }),
    dismiss: () => ipcRenderer.send('iskra:quick-entry:dismiss'),
    // Primary renderer → main → quick window: gateway connection state + the
    // recent-session options the target picker offers. Main caches the latest
    // payload so a freshly spawned quick window starts from truth.
    pushState: payload => ipcRenderer.send('iskra:quick-entry:state', payload),
    // Quick window subscribes to those pushes.
    onState: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:quick-entry:state', listener)

      return () => ipcRenderer.removeListener('iskra:quick-entry:state', listener)
    },
    // Main → primary renderer: a submit captured by the quick window.
    onSubmit: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:quick-entry:submit', listener)

      return () => ipcRenderer.removeListener('iskra:quick-entry:submit', listener)
    },
    // Main → quick window: you were just summoned (reset draft + refocus).
    onShown: callback => {
      const listener = () => callback()
      ipcRenderer.on('iskra:quick-entry:shown', listener)

      return () => ipcRenderer.removeListener('iskra:quick-entry:shown', listener)
    },
    // Main → quick window: the outcome of a submit whose relay already timed
    // out. Delivery is now KNOWN — reconcile the unknown state instead of
    // leaving the user to resend a prompt that may already be delivered.
    onLateResult: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:quick-entry:late-result', listener)

      return () => ipcRenderer.removeListener('iskra:quick-entry:late-result', listener)
    }
  },
  getBootProgress: () => ipcRenderer.invoke('iskra:boot-progress:get'),
  getConnectionConfig: profile => ipcRenderer.invoke('iskra:connection-config:get', profile),
  saveConnectionConfig: payload => ipcRenderer.invoke('iskra:connection-config:save', payload),
  applyConnectionConfig: payload => ipcRenderer.invoke('iskra:connection-config:apply', payload),
  testConnectionConfig: payload => ipcRenderer.invoke('iskra:connection-config:test', payload),
  // Plugin SDK host.setProfileBackend / clearProfileBackend: main confirms
  // natively before a plugin's backend serves, or stops serving, a profile.
  setProfileBackend: payload => ipcRenderer.invoke('iskra:profile-backend:set', payload),
  confirmSetProfileBackend: payload => ipcRenderer.invoke('iskra:profile-backend:confirm-set', payload),
  clearProfileBackend: payload => ipcRenderer.invoke('iskra:profile-backend:clear', payload),
  confirmClearProfileBackend: payload => ipcRenderer.invoke('iskra:profile-backend:confirm-clear', payload),
  // Opt-in OS-keychain encryption for stored gateway secrets (default off —
  // see secret-storage-policy.ts). get never touches the OS keychain.
  getSecretStorageEncryption: () => ipcRenderer.invoke('iskra:secret-storage:get'),
  setSecretStorageEncryption: (on: boolean) => ipcRenderer.invoke('iskra:secret-storage:set', on),
  // v2 multi-connection registry: named agent sources (local / remote / cloud / ssh).
  connections: {
    list: () => ipcRenderer.invoke('iskra:connections:list'),
    save: payload => ipcRenderer.invoke('iskra:connections:save', payload),
    remove: id => ipcRenderer.invoke('iskra:connections:remove', id),
    setPrimary: id => ipcRenderer.invoke('iskra:connections:set-primary', id),
    setLaunchMode: mode => ipcRenderer.invoke('iskra:connections:set-launch-mode', mode),
    setLastUsed: id => ipcRenderer.invoke('iskra:connections:set-last-used', id),
    test: id => ipcRenderer.invoke('iskra:connections:test', id),
    updateManaged: id => ipcRenderer.invoke('iskra:connections:update-managed', id),
    // Fan out `iskra update` to every eligible registered connection.
    // Optional excludeIds skips rows the caller updates through another path.
    updateAll: options => ipcRenderer.invoke('iskra:connections:update-all', options),
    // Registry lifecycle push (main → renderer): a connection was removed or
    // materially edited, so secondaries scoped to it must be disposed (and,
    // for edits, re-dialed at the new target).
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:connections:changed', listener)

      return () => ipcRenderer.removeListener('iskra:connections:changed', listener)
    }
  },
  sshConfigHosts: () => ipcRenderer.invoke('iskra:ssh-config:hosts'),
  sshResolveHost: host => ipcRenderer.invoke('iskra:ssh-config:resolve', host),
  probeConnectionConfig: remoteUrl => ipcRenderer.invoke('iskra:connection-config:probe', remoteUrl),
  // `options` lets a registry-editor draft sign in BEFORE it is saved: the
  // main process settles the draft's connection id up front so the login
  // window writes into the per-connection cookie jar the saved entry will
  // read (not the legacy shared jar an unsaved URL would fall back to).
  oauthLoginConnectionConfig: (remoteUrl, options) =>
    ipcRenderer.invoke('iskra:connection-config:oauth-login', remoteUrl, options),
  oauthLogoutConnectionConfig: remoteUrl => ipcRenderer.invoke('iskra:connection-config:oauth-logout', remoteUrl),
  // Iskra Cloud: one system-browser sign-in powers discovery + silent
  // per-agent sign-in (portal token exchange).
  cloud: {
    status: () => ipcRenderer.invoke('iskra:cloud:status'),
    login: () => ipcRenderer.invoke('iskra:cloud:login'),
    cancelLogin: () => ipcRenderer.invoke('iskra:cloud:login-cancel'),
    loginUrl: () => ipcRenderer.invoke('iskra:cloud:login-url'),
    logout: () => ipcRenderer.invoke('iskra:cloud:logout'),
    discover: () => ipcRenderer.invoke('iskra:cloud:discover'),
    agentSignIn: (dashboardUrl, agentId) => ipcRenderer.invoke('iskra:cloud:agent-sign-in', dashboardUrl, agentId)
  },
  profile: {
    getDefault: () => ipcRenderer.invoke('iskra:profile:default:get'),
    setDefault: (route: DesktopProfileRoute) => ipcRenderer.invoke('iskra:profile:default:set', route),
    onDefaultChanged: (callback: (route: DesktopProfileRoute | null, change?: DesktopDefaultProfileChange) => void) => {
      const listener = (
        _event: Electron.IpcRendererEvent,
        route: DesktopProfileRoute | null,
        change?: DesktopDefaultProfileChange
      ) => callback(route, change)
      ipcRenderer.on('iskra:profile:default:changed', listener)

      return () => ipcRenderer.removeListener('iskra:profile:default:changed', listener)
    },
    get: () => ipcRenderer.invoke('iskra:profile:get'),
    remember: name => ipcRenderer.invoke('iskra:profile:remember', name),
    importConnections: (record: Record<string, string>) =>
      ipcRenderer.invoke('iskra:profile:connections:import', record),
    rememberConnection: (connectionId: string, profile: string) =>
      ipcRenderer.invoke('iskra:profile:connections:remember', connectionId, profile),
    set: name => ipcRenderer.invoke('iskra:profile:set', name)
  },
  // Main answers with its envelope (apps/shared/src/cloud-signin-ipc.ts): the
  // remote body, a refused Cloud sign-in, or an expected 404 (which Electron
  // would otherwise log with a stack), each its own variant, never by shape.
  api: request => ipcRenderer.invoke('iskra:api', request).then(unwrapCloudSignInIpc),
  notify: payload => ipcRenderer.invoke('iskra:notify', payload),
  notifySupported: () => ipcRenderer.invoke('iskra:notify:supported'),
  claimStartupLatency: () => ipcRenderer.invoke('iskra:startup-latency:claim'),
  requestMicrophoneAccess: () => ipcRenderer.invoke('iskra:requestMicrophoneAccess'),
  readWindowBelow: () => ipcRenderer.invoke('iskra:window:readBelow'),
  readFileDataUrl: filePath => ipcRenderer.invoke('iskra:readFileDataUrl', filePath),
  readFileDataUrlForAttach: filePath => ipcRenderer.invoke('iskra:readFileDataUrlForAttach', filePath),
  dataUrlReadMax: {
    get: () => ipcRenderer.invoke('iskra:data-url-read-max:get'),
    set: maxMb => ipcRenderer.invoke('iskra:data-url-read-max:set', maxMb)
  },
  readFileText: filePath => ipcRenderer.invoke('iskra:readFileText', filePath),
  readPluginSource: (filePath: string) => ipcRenderer.invoke('iskra:readPluginSource', filePath),
  selectPaths: options => ipcRenderer.invoke('iskra:selectPaths', options),
  selectSavePath: options => ipcRenderer.invoke('iskra:selectSavePath', options),
  saveTextFileAs: request => ipcRenderer.invoke('iskra:saveTextFileAs', request),
  writeClipboard: text => ipcRenderer.invoke('iskra:writeClipboard', text),
  readClipboard: () => ipcRenderer.invoke('iskra:readClipboard'),
  saveGatewayFile: payload => ipcRenderer.invoke('iskra:saveGatewayFile', payload),
  saveImageFromUrl: url => ipcRenderer.invoke('iskra:saveImageFromUrl', url),
  contextMenuEdit: command => ipcRenderer.invoke('iskra:context-menu:edit', command),
  contextMenuCopyImage: () => ipcRenderer.invoke('iskra:context-menu:copy-image'),
  contextMenuSpellcheck: action => ipcRenderer.invoke('iskra:context-menu:spellcheck', action),
  contextMenuGuestAddWord: payload => ipcRenderer.invoke('iskra:context-menu:guest-add-word', payload),
  spellcheckDictionary: (op, word) => ipcRenderer.invoke('iskra:spellcheck:dictionary', { op, word }),
  onContextMenuSpellcheck: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:context-menu-spellcheck', listener)

    return () => ipcRenderer.removeListener('iskra:context-menu-spellcheck', listener)
  },
  saveImageBuffer: (data, ext, name) => ipcRenderer.invoke('iskra:saveImageBuffer', { data, ext, name }),
  capturePreview: payload => ipcRenderer.invoke('iskra:capturePreview', payload),
  savePastedText: text => ipcRenderer.invoke('iskra:savePastedText', { text }),
  saveClipboardImage: () => ipcRenderer.invoke('iskra:saveClipboardImage'),
  getPathForFile: file => {
    try {
      return webUtils.getPathForFile(file) || ''
    } catch {
      return ''
    }
  },
  normalizePreviewTarget: (target, baseDir) => ipcRenderer.invoke('iskra:normalizePreviewTarget', target, baseDir),
  watchPreviewFile: url => ipcRenderer.invoke('iskra:watchPreviewFile', url),
  watchDirectory: dir => ipcRenderer.invoke('iskra:watchDirectory', dir),
  stopPreviewFileWatch: id => ipcRenderer.invoke('iskra:stopPreviewFileWatch', id),
  setActiveWork: payload => ipcRenderer.send('iskra:active-work', payload),
  scheduleStreamWorkWake: (token, delayMs) => ipcRenderer.send('iskra:stream-work-wake', { token, delayMs }),
  onStreamWorkWake: callback => {
    const listener = (_event, token) => callback(token)
    ipcRenderer.on('iskra:stream-work-ready', listener)

    return () => ipcRenderer.removeListener('iskra:stream-work-ready', listener)
  },
  setTitleBarTheme: payload => ipcRenderer.send('iskra:titlebar-theme', payload),
  setNativeTheme: mode => ipcRenderer.send('iskra:native-theme', mode),
  setTranslucency: payload => ipcRenderer.send('iskra:translucency', payload),
  setKeepAwake: mode => ipcRenderer.send('iskra:keep-awake', mode),
  // Once per computer, after a timed sleep interrupted a turn with keep-awake off.
  onKeepAwakeOffer: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:keep-awake-offer', listener)

    return () => ipcRenderer.removeListener('iskra:keep-awake-offer', listener)
  },
  minimizeToTray: {
    get: () => ipcRenderer.invoke('iskra:minimize-to-tray:get'),
    set: on => ipcRenderer.invoke('iskra:minimize-to-tray:set', on),
    onChanged: callback => {
      const listener = (_event, status) => callback(status)
      ipcRenderer.on('iskra:minimize-to-tray:changed', listener)

      return () => ipcRenderer.removeListener('iskra:minimize-to-tray:changed', listener)
    }
  },
  gatewayService: {
    get: () => ipcRenderer.invoke('iskra:gateway-service:get'),
    set: enabled => ipcRenderer.invoke('iskra:gateway-service:set', enabled),
    onChanged: callback => {
      const listener = (_event: unknown, status: GatewayServiceStatus) => callback(status)
      ipcRenderer.on('iskra:gateway-service:changed', listener)

      return () => ipcRenderer.removeListener('iskra:gateway-service:changed', listener)
    }
  } satisfies GatewayServiceBridge,
  setDisableF12: blocked => ipcRenderer.send('iskra:devtools:disable-f12', blocked),
  setF12ShortcutActive: active => ipcRenderer.send('iskra:f12ShortcutActive', Boolean(active)),
  onF12Shortcut: callback => {
    const listener = (_event, input) => callback(input)
    ipcRenderer.on('iskra:f12-shortcut', listener)

    return () => ipcRenderer.removeListener('iskra:f12-shortcut', listener)
  },
  setPreviewShortcutActive: active => ipcRenderer.send('iskra:previewShortcutActive', Boolean(active)),
  setPreviewGuestHidden: (webContentsId, hidden) =>
    ipcRenderer.send('iskra:preview-guest-hidden', { webContentsId, hidden: Boolean(hidden) }),
  beginPreviewGuestActivity: webContentsId => ipcRenderer.invoke('iskra:preview-guest-activity:begin', webContentsId),
  endPreviewGuestActivity: token => ipcRenderer.invoke('iskra:preview-guest-activity:end', token),
  executePreviewGuestScript: (token, code) => ipcRenderer.invoke('iskra:preview-guest-activity:script', token, code),
  syncPreviewSignins: request => ipcRenderer.invoke('iskra:preview-signins:sync', request),
  migratePreviewSigninsForProfile: (request: { oldProfile: string; newProfile: string }) =>
    ipcRenderer.invoke('iskra:preview-signins:profile-renamed', request),
  dropPreviewSigninsForProfile: (request: { profile: string }) =>
    ipcRenderer.invoke('iskra:preview-signins:profile-deleted', request),
  openExternal: url => ipcRenderer.invoke('iskra:openExternal', url),
  freeTierChallenge: {
    // Load the account service's challenge page in a hidden window (revealed
    // only if the page asks for the human). Resolves with how it ended.
    run: request => ipcRenderer.invoke('iskra:freeTierChallenge:run', request)
  },
  mcpOauth: {
    // One-shot loopback listener for MCP OAuth against remote backends: bind
    // on this machine, hand redirectUri to mcp.servers.oauth.start, then wait
    // for the provider redirect and relay code/state via oauth.callback.
    listen: () => ipcRenderer.invoke('iskra:mcp-oauth:listen'),
    wait: (id, timeoutMs) => ipcRenderer.invoke('iskra:mcp-oauth:wait', id, timeoutMs),
    cancel: id => ipcRenderer.invoke('iskra:mcp-oauth:cancel', id)
  },
  openPreviewInBrowser: url => ipcRenderer.invoke('iskra:openPreviewInBrowser', url),
  reachPreviewUrl: url => ipcRenderer.invoke('iskra:preview:reach', url),
  setActiveConnectionRoute: route => ipcRenderer.send('iskra:connection:active-route', route),
  fetchLinkTitle: url => ipcRenderer.invoke('iskra:fetchLinkTitle', url),
  resolveFavicon: url => ipcRenderer.invoke('iskra:resolveFavicon', url),
  sanitizeWorkspaceCwd: cwd => ipcRenderer.invoke('iskra:workspace:sanitize', cwd),
  settings: {
    getDefaultProjectDir: () => ipcRenderer.invoke('iskra:setting:defaultProjectDir:get'),
    setDefaultProjectDir: dir => ipcRenderer.invoke('iskra:setting:defaultProjectDir:set', dir),
    pickDefaultProjectDir: () => ipcRenderer.invoke('iskra:setting:defaultProjectDir:pick')
  },
  preparedSubmissions: {
    read: () => ipcRenderer.invoke('iskra:prepared-submissions:read'),
    update: (key, entry) => ipcRenderer.invoke('iskra:prepared-submissions:update', key, entry),
    compareAndSet: (key, expected, entry) =>
      ipcRenderer.invoke('iskra:prepared-submissions:compare-and-set', key, expected, entry)
  },
  zoom: {
    // Current zoom of this window, as { level, percent }.
    get: () => ipcRenderer.invoke('iskra:zoom:get'),
    // Synchronous zoom factor (1 = 100%). Coordinate math needs it in the
    // same tick as the event it converts, so no IPC round-trip here.
    factor: () => webFrame.getZoomFactor(),
    setPercent: percent => ipcRenderer.send('iskra:zoom:set-percent', percent),
    // Fires on every zoom change, including the Ctrl/Cmd +/-/0 shortcuts,
    // so the settings UI can stay in sync with the keyboard.
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:zoom:changed', listener)

      return () => ipcRenderer.removeListener('iskra:zoom:changed', listener)
    }
  },
  revealLogs: () => ipcRenderer.invoke('iskra:logs:reveal'),
  getRecentLogs: () => ipcRenderer.invoke('iskra:logs:recent'),
  // Fire-and-forget: persists a renderer error-boundary catch (with component
  // stack) to desktop.log so crashes survive the window (#79428).
  reportRendererError: report => ipcRenderer.send('iskra:logs:renderer-error', report),
  logLine: (line: string): void => ipcRenderer.send('iskra:logs:renderer-line', line),
  readDir: dirPath => ipcRenderer.invoke('iskra:fs:readDir', dirPath),
  gitRoot: startPath => ipcRenderer.invoke('iskra:fs:gitRoot', startPath),
  revealPath: targetPath => ipcRenderer.invoke('iskra:fs:reveal', targetPath),
  openDir: dirPath => ipcRenderer.invoke('iskra:fs:openDir', dirPath),
  desktopPluginsRoot: () => ipcRenderer.invoke('iskra:fs:desktopPluginsRoot'),
  reconcileDesktopPlugins: async () => (await ipcRenderer.invoke('iskra:fs:reconcileDesktopPlugins')).published,
  reconcileDesktopPluginsReport: () => ipcRenderer.invoke('iskra:fs:reconcileDesktopPlugins'),
  logsRoot: (profile?: string) => ipcRenderer.invoke('iskra:fs:logsRoot', profile),
  renamePath: (targetPath, newName) => ipcRenderer.invoke('iskra:fs:rename', targetPath, newName),
  writeTextFile: (filePath, content) => ipcRenderer.invoke('iskra:fs:writeText', filePath, content),
  trashPath: targetPath => ipcRenderer.invoke('iskra:fs:trash', targetPath),
  pluginFiles: {
    request: (pluginId, labels) => ipcRenderer.invoke('iskra:pluginFiles:request', pluginId, labels),
    grants: pluginId => ipcRenderer.invoke('iskra:pluginFiles:grants', pluginId),
    revoke: (pluginId, folderId) => ipcRenderer.invoke('iskra:pluginFiles:revoke', pluginId, folderId),
    op: (pluginId, request) => ipcRenderer.invoke('iskra:pluginFiles:op', pluginId, request),
    onChanged: callback => {
      const listener = (_event, change) => callback(change)
      ipcRenderer.on('iskra:pluginFiles:changed', listener)

      return () => ipcRenderer.removeListener('iskra:pluginFiles:changed', listener)
    }
  },
  git: {
    worktreeList: repoPath => ipcRenderer.invoke('iskra:git:worktreeList', repoPath),
    worktreeAdd: (repoPath, options) => ipcRenderer.invoke('iskra:git:worktreeAdd', repoPath, options),
    worktreeRemove: (repoPath, worktreePath, options) =>
      ipcRenderer.invoke('iskra:git:worktreeRemove', repoPath, worktreePath, options),
    branchSwitch: (repoPath, branch) => ipcRenderer.invoke('iskra:git:branchSwitch', repoPath, branch),
    branchList: repoPath => ipcRenderer.invoke('iskra:git:branchList', repoPath),
    baseBranchList: repoPath => ipcRenderer.invoke('iskra:git:baseBranchList', repoPath),
    repoStatus: repoPath => ipcRenderer.invoke('iskra:git:repoStatus', repoPath),
    fileDiff: (repoPath, filePath) => ipcRenderer.invoke('iskra:git:fileDiff', repoPath, filePath),
    scanRepos: (roots, options) => ipcRenderer.invoke('iskra:git:scanRepos', roots, options),
    review: {
      list: (repoPath, scope, baseRef) => ipcRenderer.invoke('iskra:git:review:list', repoPath, scope, baseRef),
      diff: (repoPath, filePath, scope, baseRef, staged) =>
        ipcRenderer.invoke('iskra:git:review:diff', repoPath, filePath, scope, baseRef, staged),
      stage: (repoPath, filePath) => ipcRenderer.invoke('iskra:git:review:stage', repoPath, filePath),
      unstage: (repoPath, filePath) => ipcRenderer.invoke('iskra:git:review:unstage', repoPath, filePath),
      revert: (repoPath, filePath) => ipcRenderer.invoke('iskra:git:review:revert', repoPath, filePath),
      revParse: (repoPath, ref) => ipcRenderer.invoke('iskra:git:review:revParse', repoPath, ref),
      commit: (repoPath, message, push) => ipcRenderer.invoke('iskra:git:review:commit', repoPath, message, push),
      commitContext: repoPath => ipcRenderer.invoke('iskra:git:review:commitContext', repoPath),
      push: repoPath => ipcRenderer.invoke('iskra:git:review:push', repoPath),
      shipInfo: repoPath => ipcRenderer.invoke('iskra:git:review:shipInfo', repoPath),
      prList: (repoPath, branches, numbers) =>
        ipcRenderer.invoke('iskra:git:review:prList', repoPath, branches, numbers),
      createPr: repoPath => ipcRenderer.invoke('iskra:git:review:createPr', repoPath)
    }
  },
  terminal: {
    attach: id => ipcRenderer.invoke('iskra:terminal:attach', id),
    cwd: id => ipcRenderer.invoke('iskra:terminal:cwd', id),
    dispose: id => ipcRenderer.invoke('iskra:terminal:dispose', id),
    resize: (id, size) => ipcRenderer.invoke('iskra:terminal:resize', id, size),
    start: options => ipcRenderer.invoke('iskra:terminal:start', options),
    write: (id, data) => ipcRenderer.invoke('iskra:terminal:write', id, data),
    onData: (id, callback) => {
      const channel = `iskra:terminal:${id}:data`
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on(channel, listener)

      return () => ipcRenderer.removeListener(channel, listener)
    },
    onExit: (id, callback) => {
      const channel = `iskra:terminal:${id}:exit`
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on(channel, listener)

      return () => ipcRenderer.removeListener(channel, listener)
    }
  },
  userDevice: {
    state: () => ipcRenderer.invoke('iskra:user-device:state'),
    setMode: (agent, mode) => ipcRenderer.invoke('iskra:user-device:set-mode', agent, mode),
    forgetAgent: (agent, renamedTo) => ipcRenderer.invoke('iskra:user-device:forget-agent', agent, renamedTo),
    authorize: (params, agent) => ipcRenderer.invoke('iskra:user-device:authorize', params, agent),
    grant: (agent, sessionId, scope) => ipcRenderer.invoke('iskra:user-device:grant', agent, sessionId, scope),
    exec: (params, agent) => ipcRenderer.invoke('iskra:user-device:exec', params, agent),
    cancel: (params, agent) => ipcRenderer.invoke('iskra:user-device:cancel', params, agent),
    release: (params, agent) => ipcRenderer.invoke('iskra:user-device:release', params, agent),
    onChanged: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:user-device:changed', listener)

      return () => ipcRenderer.removeListener('iskra:user-device:changed', listener)
    }
  },
  onClosePreviewRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:close-preview-requested', listener)

    return () => ipcRenderer.removeListener('iskra:close-preview-requested', listener)
  },
  onPreviewNav: callback => {
    const listener = (_event, command) => callback(command)
    ipcRenderer.on('iskra:preview-nav', listener)

    return () => ipcRenderer.removeListener('iskra:preview-nav', listener)
  },
  onOpenFolderRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:open-folder-requested', listener)

    return () => ipcRenderer.removeListener('iskra:open-folder-requested', listener)
  },
  onOpenUpdatesRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:open-updates', listener)

    return () => ipcRenderer.removeListener('iskra:open-updates', listener)
  },
  onDeepLink: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:deep-link', listener)

    return () => ipcRenderer.removeListener('iskra:deep-link', listener)
  },
  signalDeepLinkReady: () => ipcRenderer.invoke('iskra:deep-link-ready'),
  // A pop-out's Sign in to Nous: the main window runs it (electron/cloud-signin-window.ts).
  requestCloudSignIn: () => ipcRenderer.send('iskra:cloud-signin:request'),
  takeCloudSignInRequest: () => ipcRenderer.invoke('iskra:cloud-signin:take'),
  onCloudSignInRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:cloud-signin:start', listener)

    return () => ipcRenderer.removeListener('iskra:cloud-signin:start', listener)
  },
  // The main window's sign-in succeeded: every window hears it (a parked Cloud machine redials).
  cloudSignInDone: () => ipcRenderer.send('iskra:cloud-signin:done'),
  onCloudSignedIn: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:cloud-signin:signed-in', listener)

    return () => ipcRenderer.removeListener('iskra:cloud-signin:signed-in', listener)
  },
  probePluginRepo: payload => ipcRenderer.invoke('iskra:plugin:probe', payload),
  installDesktopPlugin: payload => ipcRenderer.invoke('iskra:plugin:installDesktop', payload),
  removeDesktopPlugin: payload => ipcRenderer.invoke('iskra:plugin:removeDesktop', payload),
  onWindowStateChanged: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:window-state-changed', listener)

    return () => ipcRenderer.removeListener('iskra:window-state-changed', listener)
  },
  onFocusSession: callback => {
    const listener = (_event, sessionId) => callback(sessionId)
    ipcRenderer.on('iskra:focus-session', listener)

    return () => ipcRenderer.removeListener('iskra:focus-session', listener)
  },
  onNotificationAction: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:notification-action', listener)

    return () => ipcRenderer.removeListener('iskra:notification-action', listener)
  },
  onNotificationActivate: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:notification-activate', listener)

    return () => ipcRenderer.removeListener('iskra:notification-activate', listener)
  },
  onExternalOpenFailed: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:external-open-failed', listener)

    return () => ipcRenderer.removeListener('iskra:external-open-failed', listener)
  },
  onPreviewFileChanged: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:preview-file-changed', listener)

    return () => ipcRenderer.removeListener('iskra:preview-file-changed', listener)
  },
  onBackendExit: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:backend-exit', listener)

    return () => ipcRenderer.removeListener('iskra:backend-exit', listener)
  },
  // Soft gateway-mode apply finished tearing down the primary backend. Renderer
  // should wipe session lists + re-dial without a window reload. `detail.profile`
  // names the one profile whose route moved (a plugin's setProfileBackend).
  onConnectionApplied: callback => {
    const listener = (_event, detail) => callback(detail && typeof detail === 'object' ? detail : {})
    ipcRenderer.on('iskra:connection:applied', listener)

    return () => ipcRenderer.removeListener('iskra:connection:applied', listener)
  },
  onPowerResume: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:power-resume', listener)

    return () => ipcRenderer.removeListener('iskra:power-resume', listener)
  },
  // AC ↔ battery transitions; renderers slow their backstop polls on battery.
  getOnBattery: () => ipcRenderer.invoke('iskra:power-battery:get'),
  onBatteryChanged: callback => {
    const listener = (_event, onBattery) => callback(Boolean(onBattery))
    ipcRenderer.on('iskra:power-battery', listener)

    return () => ipcRenderer.removeListener('iskra:power-battery', listener)
  },
  // Whether the user is at this computer, by the OS idle clock where one is trustworthy.
  presence: {
    get: () => ipcRenderer.invoke('iskra:presence:get'),
    onChange: callback => {
      const listener = (_event, snapshot) => callback(snapshot)
      ipcRenderer.on('iskra:presence', listener)

      return () => ipcRenderer.removeListener('iskra:presence', listener)
    }
  },
  onBootProgress: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:boot-progress', listener)

    return () => ipcRenderer.removeListener('iskra:boot-progress', listener)
  },
  // First-launch bootstrap progress -- emitted by the install.ps1 stage
  // runner in main.ts (apps/desktop/electron/bootstrap-runner.ts).
  // Renderer's install overlay subscribes to live events and queries the
  // current snapshot via getBootstrapState() to recover after a devtools
  // reload mid-bootstrap.
  getBootstrapState: () => ipcRenderer.invoke('iskra:bootstrap:get'),
  probeLocalBackend: () => ipcRenderer.invoke('iskra:local-backend:probe'),
  continueBootstrapLocal: () => ipcRenderer.invoke('iskra:bootstrap:continue-local'),
  recycleBackend: profile => ipcRenderer.invoke('iskra:backend:recycle', profile),
  resetBootstrap: () => ipcRenderer.invoke('iskra:bootstrap:reset'),
  updateHold: {
    recheck: () => ipcRenderer.invoke('iskra:update-hold:recheck'),
    quit: () => ipcRenderer.invoke('iskra:update-hold:quit'),
    startAnyway: (request: { holdId: string; confirmed: true }) =>
      ipcRenderer.invoke('iskra:update-hold:start-anyway', request)
  },
  repairBootstrap: () => ipcRenderer.invoke('iskra:bootstrap:repair'),
  cancelBootstrap: () => ipcRenderer.invoke('iskra:bootstrap:cancel'),
  onBootstrapEvent: callback => {
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('iskra:bootstrap:event', listener)

    return () => ipcRenderer.removeListener('iskra:bootstrap:event', listener)
  },
  getVersion: (scope?: { connectionId?: string; profile?: string }) => ipcRenderer.invoke('iskra:version', scope),
  relaunchApp: () => ipcRenderer.invoke('iskra:app:relaunch'),
  getMachineProfile: () => ipcRenderer.invoke('iskra:machine:profile'),
  getRemoteDisplayReason: () => ipcRenderer.invoke('iskra:get-remote-display-reason'),
  uninstall: {
    summary: () => ipcRenderer.invoke('iskra:uninstall:summary'),
    run: mode => ipcRenderer.invoke('iskra:uninstall:run', { mode }),
    openAppsSettings: () => ipcRenderer.invoke('iskra:uninstall:openAppsSettings')
  },
  updates: {
    check: opts => ipcRenderer.invoke('iskra:updates:check', opts),
    apply: opts => ipcRenderer.invoke('iskra:updates:apply', opts),
    setChannel: name => ipcRenderer.invoke('iskra:updates:channel:set', name),
    getPrestage: () => ipcRenderer.invoke('iskra:updates:prestage:get'),
    setPrestage: enabled => ipcRenderer.invoke('iskra:updates:prestage:set', enabled),
    onStatus: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:updates:status', listener)

      return () => ipcRenderer.removeListener('iskra:updates:status', listener)
    },
    onProgress: callback => {
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('iskra:updates:progress', listener)

      return () => ipcRenderer.removeListener('iskra:updates:progress', listener)
    },
    takePendingRun: () => ipcRenderer.invoke('iskra:updates:metric:take'),
    ackPendingRun: sent => ipcRenderer.invoke('iskra:updates:metric:ack', sent),
    onPendingRun: callback => {
      const listener = () => callback()
      ipcRenderer.on('iskra:updates:metric:pending', listener)

      return () => ipcRenderer.removeListener('iskra:updates:metric:pending', listener)
    }
  },
  desktopMetrics: {
    setEnabled: (on, profile) => ipcRenderer.invoke('iskra:desktop-metrics:set-enabled', on, profile),
    takeRendererCrashes: () => ipcRenderer.invoke('iskra:desktop-metrics:crash:take'),
    ackRendererCrashes: sent => ipcRenderer.invoke('iskra:desktop-metrics:crash:ack', sent)
  },
  themes: {
    fetchMarketplace: id => ipcRenderer.invoke('iskra:vscode-theme:fetch', id),
    searchMarketplace: query => ipcRenderer.invoke('iskra:vscode-theme:search', query)
  },
  // Find-in-page (Ctrl/Cmd+F): delegates to Electron's
  // webContents.findInPage on the IPC sender's window so a Cmd+F pressed
  // in a secondary session window searches THAT window, not the primary.
  // `onFoundInPage` returns the unsubscribe fn; the renderer wires it via
  // `initFindInPageListener` in store/find-in-page.ts and tears it down
  // when the FindBar unmounts.
  findInPage: (query, options) => ipcRenderer.invoke('iskra:find-in-page', query, options),
  stopFindInPage: () => ipcRenderer.invoke('iskra:stop-find-in-page'),
  onFoundInPage: callback => {
    const listener = (_event, result) => callback(result)
    ipcRenderer.on('iskra:found-in-page', listener)

    return () => ipcRenderer.removeListener('iskra:found-in-page', listener)
  },
  // Main-process `before-input-event` forwards Ctrl/Cmd+F here so renderer
  // can open the FindBar even when the GTK compositor has already grabbed
  // the chord at the windowing layer (#81727).
  onOpenFindBarRequested: callback => {
    const listener = () => callback()
    ipcRenderer.on('iskra:open-find-bar', listener)

    return () => ipcRenderer.removeListener('iskra:open-find-bar', listener)
  }
})
