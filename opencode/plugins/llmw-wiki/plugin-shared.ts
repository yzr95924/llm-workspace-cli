import type { JsonRecord } from "./plugin-context.ts"

export const WIKI_MARKER = "wiki_metadata.toml"
export const METADATA_KEY = "llmw"
export const CLIENT_REPORT_TAG = "@llmw_opencode_client"

export type SerialQueue = {
  enqueue: <T>(task: () => Promise<T>) => Promise<T>
  latest(): Promise<unknown>
}

export function wikiPrefix(name: string): string {
  return `[${name}] `
}

export type ManagedWikiFields = {
  wiki: string
  wikiRoot: string
  prefix: string
}

export function managedWikiFields(name: string, root: string): ManagedWikiFields {
  return { wiki: name, wikiRoot: root, prefix: wikiPrefix(name) }
}

export function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

export function createSerialQueue(): SerialQueue {
  let pending: Promise<unknown> = Promise.resolve()
  let latest: Promise<unknown> = pending
  const enqueue = <T>(task: () => Promise<T>): Promise<T> => {
    const result = pending.then(task, task) as Promise<T>
    pending = result.catch(() => undefined)
    latest = result
    return result
  }
  return { enqueue, latest: () => latest }
}
