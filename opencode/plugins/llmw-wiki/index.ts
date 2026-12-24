import { existsSync } from "node:fs"
import { basename, dirname, join, resolve } from "node:path"
import { setTimeout as delay } from "node:timers/promises"
import { isWikiHub, setupWikiHub } from "./hub.ts"
import type { JsonRecord, PluginContext, SessionRecord, SessionUpdate } from "./plugin-context.ts"
import {
  METADATA_KEY,
  WIKI_MARKER,
  createSerialQueue,
  isRecord,
  wikiPrefix,
} from "./plugin-shared.ts"

const ID = "llmw-wiki"
const RESYNC_DELAY_MS = 1000
const EVENT_TYPES = ["session.created", "session.renamed", "session.moved"]
const MANAGED_KEYS = ["wiki", "wikiRoot", "prefix"] as const
const WIKI_SKILL_PROMPT =
  "Wiki workspace reminder: this session is inside an llmw wiki. Before any wiki query, archive, " +
  "ingest, lint, or format-upgrade work—including short follow-up requests—load the " +
  "`yzr-llm-wiki-management` skill and follow its workflows. Resolve the wiki root from the " +
  "session working directory; do not assume `LLM_WIKI_ROOT` is set."

type WikiInfo = {
  name: string
  root: string
  prefix: string
}

type SyncError = {
  sessionID: string
  message: string
}

type SyncPreview = {
  planned: number
  failed: number
  errors: SyncError[]
}

function findWiki(directory?: string | null): WikiInfo | null {
  if (!directory) {
    return null
  }
  let current = resolve(directory)
  for (;;) {
    if (existsSync(join(current, WIKI_MARKER))) {
      const name = basename(current)
      return { name, root: current, prefix: wikiPrefix(name) }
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

function managedFields(wiki: WikiInfo): JsonRecord {
  return { wiki: wiki.name, wikiRoot: wiki.root, prefix: wiki.prefix }
}

function mergeWikiMetadata(metadata: unknown, wiki: WikiInfo): JsonRecord {
  const current = isRecord(metadata) ? metadata : {}
  const managed = isRecord(current[METADATA_KEY]) ? current[METADATA_KEY] : {}
  return { ...current, [METADATA_KEY]: { ...managed, ...managedFields(wiki) } }
}

function titleWithWikiPrefix(title: string, wiki: WikiInfo, previous: string): string {
  if (title.startsWith(wiki.prefix)) {
    return title
  }
  const base = previous && title.startsWith(previous) ? title.slice(previous.length) : title
  return base ? `${wiki.prefix}${base}` : ""
}

function metadataNeedsUpdate(current: unknown, desired: JsonRecord): boolean {
  const managed = isRecord(current) && isRecord(current[METADATA_KEY]) ? current[METADATA_KEY] : null
  if (!managed) {
    return true
  }
  const desiredManaged = desired[METADATA_KEY] as JsonRecord
  return MANAGED_KEYS.some((key) => managed[key] !== desiredManaged[key])
}

function wikiUpdateFor(
  session: SessionRecord,
  wiki: WikiInfo,
): (SessionUpdate & { wiki: WikiInfo }) | null {
  if (isWikiHub(session)) {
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

function cleanupAfterMove(session: SessionRecord): SessionUpdate | null {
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

function updateForMovedSession(session: SessionRecord): (SessionUpdate & { wiki?: WikiInfo }) | null {
  const wiki = findWiki(session.location?.directory)
  return wiki ? wikiUpdateFor(session, wiki) : cleanupAfterMove(session)
}

async function writeUpdate(
  ctx: PluginContext,
  session: SessionRecord,
  update: SessionUpdate & { wiki?: WikiInfo },
): Promise<void> {
  const { wiki, ...changes } = update
  await ctx.session.update({ sessionID: session.id, ...changes })
  console.log(`[llmw-wiki] updated session=${session.id} wiki=${wiki?.name ?? ""}`)
}

async function reconcileSession(
  ctx: PluginContext,
  sessionID: string,
  eventTitle?: string,
): Promise<void> {
  const session = await ctx.session.get({ sessionID })
  // Prefer the re-read title: a newer rename may have landed after this event
  const title = session.title || eventTitle
  const candidate = title ? { ...session, title } : session
  const wiki = findWiki(candidate.location?.directory)
  if (!wiki) {
    return
  }
  const update = wikiUpdateFor(candidate, wiki)
  if (update) {
    await writeUpdate(ctx, session, update)
  }
}

async function reconcileMovedSession(ctx: PluginContext, sessionID: string): Promise<void> {
  const session = await ctx.session.get({ sessionID })
  const update = updateForMovedSession(session)
  if (update) {
    await writeUpdate(ctx, session, update)
  }
}

async function previewAllSessions(ctx: PluginContext): Promise<SyncPreview> {
  const preview: SyncPreview = { planned: 0, failed: 0, errors: [] }
  let cursor: string | undefined
  for (;;) {
    const page = await ctx.session.list({ limit: 100, ...(cursor ? { cursor } : {}) })
    for (const session of page.data) {
      try {
        const wiki = findWiki(session.location?.directory)
        if (wiki && wikiUpdateFor(session, wiki)) {
          preview.planned += 1
        }
      } catch (error) {
        preview.failed += 1
        preview.errors.push({ sessionID: session.id, message: String(error) })
      }
    }
    cursor = page.cursor?.next ?? undefined
    if (!cursor) {
      break
    }
  }
  return preview
}

async function reportMissedSessions(ctx: PluginContext): Promise<void> {
  try {
    const preview = await previewAllSessions(ctx)
    if (preview.planned || preview.failed) {
      console.warn(
        `[llmw-wiki] events may have been missed; preview planned=${preview.planned} failed=${preview.failed} errors=${JSON.stringify(preview.errors)}`,
      )
    }
  } catch (error) {
    console.error(`[llmw-wiki] reconnect preview failed: ${String(error)}`)
  }
}

async function consumeEvents(ctx: PluginContext, signal: AbortSignal): Promise<void> {
  const queue = createSerialQueue()
  while (!signal.aborted) {
    try {
      for await (const event of ctx.event.subscribe({ types: EVENT_TYPES, signal })) {
        const sessionID = event.data?.sessionID
        if (!sessionID) {
          continue
        }
        try {
          if (event.type === "session.moved") {
            await queue.enqueue(() => reconcileMovedSession(ctx, sessionID))
          } else {
            await queue.enqueue(() => reconcileSession(ctx, sessionID, event.data?.title))
          }
        } catch (error) {
          console.error(`[llmw-wiki] reconcile failed session=${sessionID}: ${String(error)}`)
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
    await reportMissedSessions(ctx)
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
    const events = consumeEvents(ctx, controller.signal).catch((error) => {
      console.error(`[llmw-wiki] event loop stopped: ${String(error)}`)
    })
    let disposeHub = async () => {}
    try {
      const hub = await setupWikiHub(ctx)
      disposeHub = hub.dispose
    } catch (error) {
      // Keep title sync running when the Hub cannot register: only the llmw_wiki tools are lost.
      console.error(`[llmw-wiki] Hub registration failed: ${String(error)}`)
    }
    let disposeSkill = async () => {}
    if (findWiki(ctx.location.directory)) {
      try {
        const registration = await ctx.session.hook("context", (event) => {
          if (Array.isArray(event.system)) {
            event.system.push({ type: "text", text: WIKI_SKILL_PROMPT })
          }
        })
        disposeSkill = registration.dispose
      } catch (error) {
        console.error(`[llmw-wiki] skill prompt registration failed: ${String(error)}`)
      }
    }
    return async () => {
      controller.abort()
      await Promise.all([events, disposeHub(), disposeSkill()])
    }
  },
}
