import { existsSync } from "node:fs"
import { basename, dirname, join, resolve } from "node:path"
import { setTimeout as delay } from "node:timers/promises"
import { isWikiHub, setupWikiHub } from "./hub.ts"
import type {
  JsonRecord,
  PluginContext as PluginContextBase,
  SessionRecord,
  SessionUpdate,
} from "./plugin-context.ts"

const ID = "llmw-wiki"
const WIKI_MARKER = "wiki_metadata.toml"
const METADATA_KEY = "llmw"
const RESYNC_DELAY_MS = 1000
const EVENT_TYPES = ["session.created", "session.renamed", "session.moved"]

type SyncMode = "preview" | "apply"

type WikiInfo = {
  name: string
  root: string
  prefix: string
}

type SyncChange = {
  sessionID: string
  wiki: string
  title: string
}

type SyncError = {
  sessionID: string
  message: string
}

export type SyncResult = {
  checked: number
  planned: number
  applied: number
  failed: number
  changes: SyncChange[]
  errors: SyncError[]
}

type PluginContext = PluginContextBase & {
  event: {
    subscribe(options?: {
      types?: string[]
      signal?: AbortSignal
    }): AsyncIterable<{
      type: string
      data?: { sessionID?: string; title?: string }
    }>
  }
}

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

export function findWiki(directory?: string | null): WikiInfo | null {
  if (!directory) {
    return null
  }
  let current = resolve(directory)
  for (;;) {
    if (existsSync(join(current, WIKI_MARKER))) {
      const name = basename(current)
      return { name, root: current, prefix: `[${name}] ` }
    }
    const parent = dirname(current)
    if (parent === current) {
      return null
    }
    current = parent
  }
}

function managedMetadata(session: SessionRecord): JsonRecord | null {
  if (!isRecord(session.metadata) || !isRecord(session.metadata[METADATA_KEY])) {
    return null
  }
  return session.metadata[METADATA_KEY]
}

function previousPrefix(session: SessionRecord): string {
  const managed = managedMetadata(session)
  return typeof managed?.prefix === "string" ? managed.prefix : ""
}

function mergeWikiMetadata(metadata: unknown, wiki: WikiInfo): JsonRecord {
  const current = isRecord(metadata) ? metadata : {}
  const managed = isRecord(current[METADATA_KEY]) ? current[METADATA_KEY] : {}
  return {
    ...current,
    [METADATA_KEY]: {
      ...managed,
      wiki: wiki.name,
      wikiRoot: wiki.root,
      prefix: wiki.prefix,
    },
  }
}

export function titleWithWikiPrefix(
  title: string,
  wiki: WikiInfo,
  previous: string,
): string {
  if (title.startsWith(wiki.prefix)) {
    return title
  }
  const base = previous && title.startsWith(previous) ? title.slice(previous.length) : title
  return base ? `${wiki.prefix}${base}` : ""
}

function metadataNeedsUpdate(current: unknown, desired: JsonRecord): boolean {
  if (!isRecord(current) || !isRecord(current[METADATA_KEY])) {
    return true
  }
  const managed = current[METADATA_KEY]
  return (["wiki", "wikiRoot", "prefix"] as const).some((key) => managed[key] !== desired.llmw![key])
}

export function wikiUpdateFor(session: SessionRecord): (SessionUpdate & { wiki: WikiInfo }) | null {
  if (isWikiHub(session)) {
    return null
  }
  const wiki = findWiki(session.location?.directory)
  if (!wiki) {
    return null
  }
  const metadata = mergeWikiMetadata(session.metadata, wiki)
  const title = titleWithWikiPrefix(session.title ?? "", wiki, previousPrefix(session))
  const update: SessionUpdate = {}
  if (title !== (session.title ?? "")) {
    update.title = title
  }
  if (metadataNeedsUpdate(session.metadata, metadata)) {
    update.metadata = metadata
  }
  return Object.keys(update).length ? { ...update, wiki } : null
}

export function cleanupAfterMove(session: SessionRecord): SessionUpdate | null {
  if (isWikiHub(session)) {
    return null
  }
  const managed = managedMetadata(session)
  if (!managed || !isRecord(session.metadata)) {
    return null
  }
  const prefix = typeof managed.prefix === "string" ? managed.prefix : ""
  const title = session.title ?? ""
  const update: SessionUpdate = {}
  if (prefix && title.startsWith(prefix)) {
    update.title = title.slice(prefix.length)
  }
  const metadata = { ...session.metadata }
  delete metadata[METADATA_KEY]
  update.metadata = metadata
  return update
}

function createSerialQueue() {
  let pending = Promise.resolve()
  return <T>(task: () => Promise<T>): Promise<T> => {
    const result = pending.then(task, task)
    pending = result.catch(() => {})
    return result
  }
}

async function applyUpdate(
  ctx: PluginContext,
  session: SessionRecord,
  update: (SessionUpdate & { wiki?: WikiInfo }) | null,
  mode: SyncMode,
): Promise<SyncChange | null> {
  if (!update) {
    return null
  }
  const change = {
    sessionID: session.id,
    wiki: update.wiki?.name ?? "",
    title: update.title ?? session.title ?? "",
  }
  if (mode === "apply") {
    const { wiki, ...changes } = update
    await ctx.session.update({ sessionID: session.id, ...changes })
    console.log(`[llmw-wiki] updated session=${session.id} wiki=${wiki?.name ?? ""}`)
  }
  return change
}

async function reconcileSession(
  ctx: PluginContext,
  sessionID: string,
  mode: SyncMode,
  eventTitle?: string,
): Promise<SyncChange | null> {
  const session = await ctx.session.get({ sessionID })
  const candidate = eventTitle === undefined ? session : { ...session, title: eventTitle }
  return applyUpdate(ctx, session, wikiUpdateFor(candidate), mode)
}

async function reconcileMovedSession(
  ctx: PluginContext,
  sessionID: string,
  mode: SyncMode,
): Promise<SyncChange | null> {
  const session = await ctx.session.get({ sessionID })
  return applyUpdate(ctx, session, wikiUpdateFor(session) ?? cleanupAfterMove(session), mode)
}

export async function syncAllSessions(ctx: PluginContext, mode: SyncMode): Promise<SyncResult> {
  const result: SyncResult = {
    checked: 0,
    planned: 0,
    applied: 0,
    failed: 0,
    changes: [],
    errors: [],
  }
  let cursor: string | undefined
  for (;;) {
    const page = await ctx.session.list({ limit: 100, ...(cursor ? { cursor } : {}) })
    for (const session of page.data) {
      result.checked += 1
      try {
        const change = await reconcileSession(ctx, session.id, mode)
        if (change) {
          result.changes.push(change)
          result[mode === "preview" ? "planned" : "applied"] += 1
        }
      } catch (error) {
        result.failed += 1
        result.errors.push({ sessionID: session.id, message: String(error) })
      }
    }
    cursor = page.cursor?.next ?? undefined
    if (!cursor) {
      break
    }
  }
  return result
}

async function consumeEvents(
  ctx: PluginContext,
  reconcile: (sessionID: string, title?: string) => Promise<SyncChange | null>,
  reconcileMoved: (sessionID: string) => Promise<SyncChange | null>,
  signal: AbortSignal,
): Promise<void> {
  while (!signal.aborted) {
    try {
      for await (const event of ctx.event.subscribe({ types: EVENT_TYPES, signal })) {
        const sessionID = event.data?.sessionID
        if (!sessionID) {
          continue
        }
        if (event.type === "session.moved") {
          await reconcileMoved(sessionID)
        } else if (EVENT_TYPES.includes(event.type)) {
          await reconcile(sessionID, event.data?.title)
        }
      }
    } catch (error) {
      if (signal.aborted) {
        return
      }
      console.error(`[llmw-wiki] event stream failed: ${String(error)}`)
    }
    if (signal.aborted) {
      return
    }
    try {
      const preview = await syncAllSessions(ctx, "preview")
      if (preview.planned || preview.failed) {
        console.warn(
          `[llmw-wiki] events may have been missed; preview planned=${preview.planned} failed=${preview.failed} errors=${JSON.stringify(preview.errors)}`,
        )
      }
    } catch (error) {
      console.error(`[llmw-wiki] reconnect preview failed: ${String(error)}`)
    }
    try {
      await delay(RESYNC_DELAY_MS, undefined, { signal })
    } catch (error) {
      if (signal.aborted) {
        return
      }
      throw error
    }
  }
}

export default {
  id: ID,
  async setup(ctx: PluginContext) {
    const controller = new AbortController()
    const enqueue = createSerialQueue()
    const events = consumeEvents(
      ctx,
      (sessionID, title) => enqueue(() => reconcileSession(ctx, sessionID, "apply", title)),
      (sessionID) => enqueue(() => reconcileMovedSession(ctx, sessionID, "apply")),
      controller.signal,
    ).catch((error) => {
      console.error(`[llmw-wiki] event loop stopped: ${String(error)}`)
    })
    let disposeHub = async () => {}
    try {
      const hub = await setupWikiHub(ctx)
      disposeHub = hub.dispose
    } catch (error) {
      console.error(`[llmw-wiki] Hub registration failed: ${String(error)}`)
    }
    return async () => {
      controller.abort()
      await Promise.all([events, disposeHub()])
    }
  },
}
