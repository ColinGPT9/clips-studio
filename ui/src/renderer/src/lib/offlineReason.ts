/** Why the Models page couldn't read the models.
 *
 *  The engine answers /models with an error when Ollama is down, but a fetch
 *  also fails when the engine itself isn't running, and the page used to say
 *  "Ollama isn't reachable" either way. Two reporters whose engine never
 *  started (#272, #341) went to check an Ollama that was fine. So the engine
 *  is asked whether it is there at all: only when it answers is Ollama the
 *  problem. */
export async function offlineReason(health: () => Promise<unknown>): Promise<'engine' | 'ollama'> {
  try {
    await health()
    return 'ollama'
  } catch {
    return 'engine'
  }
}
