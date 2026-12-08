export function logError(error: unknown): void {
  if (!process.env.ISKRA_INK_DEBUG_ERRORS) {
    return
  }

  console.error(error)
}
