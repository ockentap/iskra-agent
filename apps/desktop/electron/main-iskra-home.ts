// The Iskra home the desktop main process runs against, resolved once at boot.
// Resolving it here also registers it with the file-preview read guard, so the
// home's (and every profile's) credential stores are refused before any IPC
// read can be served.

import { resolveDesktopIskraHome } from './data-paths'
import { directoryExists } from './fs-probes'
import { setSensitiveIskraHome } from './hardening'
import { readWindowsUserEnvVar } from './windows-user-env'

export function resolveMainIskraHome(home: string): string {
  const iskraHome = resolveDesktopIskraHome({
    home,
    directoryExists,
    readWindowsHome: (): string | null => readWindowsUserEnvVar('ISKRA_HOME')
  })

  setSensitiveIskraHome(iskraHome)

  return iskraHome
}
