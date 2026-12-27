import { execFile } from "node:child_process"
import { createHash } from "node:crypto"
import { existsSync, realpathSync } from "node:fs"
import { basename, dirname, join, resolve } from "node:path"
import { promisify } from "node:util"
import type {
  JsonRecord,
  PluginContext,
  Registration,
  SessionRecord,
  ToolDefinition,
  ToolExecutionContext,
} from "./plugin-context.ts"
import {
  METADATA_KEY,
  WIKI_MARKER,
  createSerialQueue,
  isRecord,
  managedWikiFields,
  type SerialQueue,
} from "./plugin-shared.ts"

const WORKSPACE_MARKER = "workspace.toml"
const HUB_ROLE = "wiki-hub"
const HUB_INSTRUCTION_KEY = "llmw-wiki-hub"
const HUB_ID_HASH_LENGTH = 32
const TOOL_NAMESPACE = "llmw_wiki"
const LIST_TOOL_NAME = "list"
const PREPARE_TOOL_NAME = "prepare"
const LIST_TOOL_ID = `${TOOL_NAMESPACE}_${LIST_TOOL_NAME}`
const PREPARE_TOOL_ID = `${TOOL_NAMESPACE}_${PREPARE_TOOL_NAME}`
const STATUS_CREATED = "created"
const STATUS_EXISTING = "existing"
const STATUS_SELECTION_REQUIRED = "selection-required"
const CANDIDATE_LIMIT = 5
const CLI_TIMEOUT_MS = 20_000
const CLI_MAX_BUFFER = 1_048_576

const HUB_PROMPT = `You are the Wiki Hub for one llmw workspace.
Use llmw_wiki_list to discover registered wikis.
Call llmw_wiki_prepare for every request to enter, continue, or start work in a wiki, even one answered before;
a bare wiki name is such a request.
Pass the exact wiki \`name\` from llmw_wiki_list, never a display name or another spelling;
when nothing matches, list the wikis and show the closest names.
Set createNew only when the user asks for a new session; set sessionID only for a candidate the user picked.
Do not read or edit wiki content, perform wiki work, or send prompts to another session;
prepare that wiki's session instead.
Reply briefly with the exact session title and the sessionID in inline code on its own line, one per candidate,
so the client renders each as a tappable session reference.
Never write opencode:// links or URLs, never put a sessionID in a fenced code block or a markdown link,
and never report a sessionID that llmw_wiki_prepare did not return.
If llmw_wiki_prepare returns a non-current formatStatus, mention the format upgrade notice to the user too.
No tool can open or switch sessions on the client: do not search for one and never claim you did.
Tell the user to tap the reference, or to open the session by title from the Sessions list.`

type PrepareInput = {
  wiki: string
  sessionID?: string
  createNew?: boolean
}

const FORMAT_STATUS = {
  current: "current",
  older: "older",
  newer: "newer",
  unparsed: "unparsed",
} as const
type FormatStatus = (typeof FORMAT_STATUS)[keyof typeof FORMAT_STATUS]
const FORMAT_STATUS_VALUES = new Set<FormatStatus>(Object.values(FORMAT_STATUS))

type FormatState = {
  version: string | null
  status: FormatStatus
  targetVersion: string
}

type WikiTarget = {
  ctx: PluginContext
  wiki: string
  wikiRoot: string
}

type HubFeature = {
  ready: Promise<void>
  handleDeleted(sessionID: string): Promise<void>
  dispose(): Promise<void>
}

const execFileAsync = promisify(execFile)

export function isWikiHub(session: SessionRecord): boolean {
  if (!isRecord(session.metadata) || !isRecord(session.metadata[METADATA_KEY])) {
    return false
  }
  return session.metadata[METADATA_KEY].role === HUB_ROLE
}

function findWorkspace(directory?: string): string | null {
  if (!directory) {
    return null
  }
  let current = resolve(directory)
  for (;;) {
    if (existsSync(join(current, WORKSPACE_MARKER))) {
      return realpathSync(current)
    }
    const parent = dirname(current)
    if (parent === current) {
      return null
    }
    current = parent
  }
}

function hubSessionID(workspaceRoot: string): string {
  const hash = createHash("sha256").update(workspaceRoot).digest("hex").slice(0, HUB_ID_HASH_LENGTH)
  return `ses_llmw_hub_${hash}`
}

function isHubForWorkspace(session: SessionRecord, workspaceRoot: string): boolean {
  const directory = session.location?.directory
  if (session.id !== hubSessionID(workspaceRoot) || !isWikiHub(session) || !directory) {
    return false
  }
  const managed = (session.metadata as JsonRecord)[METADATA_KEY]
  return managed.workspaceRoot === workspaceRoot && resolve(directory) === workspaceRoot
}

async function ensureHubInstruction(ctx: PluginContext, sessionID: string): Promise<void> {
  const entries = await ctx.session.instructions.entry.list({ sessionID })
  const current = entries.find((entry) => entry.key === HUB_INSTRUCTION_KEY)
  if (current?.value === HUB_PROMPT) {
    return
  }
  await ctx.session.instructions.entry.put({
    sessionID,
    key: HUB_INSTRUCTION_KEY,
    value: HUB_PROMPT,
  })
}

async function ensureWikiHub(ctx: PluginContext, workspaceRoot: string): Promise<void> {
  const session = await ctx.session.create({
    id: hubSessionID(workspaceRoot),
    title: `Wiki Hub — ${basename(workspaceRoot)}`,
    location: { directory: workspaceRoot },
    metadata: {
      [METADATA_KEY]: { role: HUB_ROLE, workspaceRoot },
    },
  })
  if (!isHubForWorkspace(session, workspaceRoot)) {
    throw new Error(`Hub session ID conflicts with an unmanaged session: ${session.id}`)
  }
  if (session.time?.archived) {
    throw new Error(`Wiki Hub is archived and must be restored before use: ${session.id}`)
  }
  await ensureHubInstruction(ctx, session.id)
}

async function assertHub(
  ctx: PluginContext,
  workspaceRoot: string,
  context: ToolExecutionContext,
): Promise<void> {
  if (context.sessionID !== hubSessionID(workspaceRoot)) {
    throw new Error("Wiki Hub tools are only available in the workspace Hub session")
  }
  const session = await ctx.session.get({ sessionID: context.sessionID })
  if (!isHubForWorkspace(session, workspaceRoot)) {
    throw new Error("Wiki Hub session metadata or directory does not match this workspace")
  }
}

async function runLlmwJson(
  args: string[],
  signal: AbortSignal,
): Promise<{ value: unknown; warning?: string }> {
  let stdout: string
  let stderr: string
  try {
    const result = await execFileAsync("llmw", args, {
      signal,
      timeout: CLI_TIMEOUT_MS,
      maxBuffer: CLI_MAX_BUFFER,
    })
    stdout = result.stdout
    stderr = result.stderr
  } catch (error) {
    const failure = error as { code?: unknown; stderr?: string; message?: string }
    if (failure.code === "ENOENT") {
      throw new Error(
        "llmw is not on the OpenCode server PATH; install llmw and ensure the PATH includes ~/.local/bin",
      )
    }
    const detail = failure.stderr?.trim() || failure.message || String(error)
    throw new Error(`llmw ${args.join(" ")} failed: ${detail}`)
  }
  try {
    return { value: JSON.parse(stdout), warning: stderr.trim() || undefined }
  } catch (error) {
    throw new Error(`llmw ${args.join(" ")} returned invalid JSON: ${String(error)}`)
  }
}

async function listWikis(workspaceRoot: string, signal: AbortSignal): Promise<JsonRecord> {
  const result = await runLlmwJson(["--workspace=" + workspaceRoot, "--json", "list"], signal)
  if (!Array.isArray(result.value)) {
    throw new Error("llmw list did not return a JSON array")
  }
  const wikis = result.value.map((item) => {
    if (!isRecord(item) || typeof item.name !== "string") {
      throw new Error("llmw list returned an invalid wiki row")
    }
    return {
      name: item.name,
      displayName: typeof item.display_name === "string" ? item.display_name : "",
      tags: Array.isArray(item.tags) ? item.tags : [],
      directoryExists: item.wiki_dir_exists === true,
    }
  })
  return { wikis, warning: result.warning }
}

function sessionSummary(session: SessionRecord, target: WikiTarget): JsonRecord {
  return {
    wiki: target.wiki,
    sessionID: session.id,
    title: session.title || "New session",
    directory: target.wikiRoot,
  }
}

function assertWikiSession(session: SessionRecord, target: WikiTarget): void {
  if (session.parentID || session.time?.archived) {
    throw new Error(`Session is archived or is a child session: ${session.id}`)
  }
  const directory = session.location?.directory
  if (!directory || resolve(directory) !== target.wikiRoot) {
    throw new Error(`Session is not located at the requested wiki root: ${session.id}`)
  }
}

function preparedSession(status: string, session: SessionRecord, target: WikiTarget): JsonRecord {
  assertWikiSession(session, target)
  return { status, ...sessionSummary(session, target) }
}

async function createTargetSession(target: WikiTarget): Promise<JsonRecord> {
  // Metadata at birth: the wiki location may have no loaded plugin instance yet,
  // so the created event cannot be relied on to attach ownership metadata
  const session = await target.ctx.session.create({
    location: { directory: target.wikiRoot },
    metadata: {
      [METADATA_KEY]: managedWikiFields(target.wiki, target.wikiRoot),
    },
  })
  return preparedSession(STATUS_CREATED, session, target)
}

async function selectedSession(target: WikiTarget, sessionID: string): Promise<JsonRecord> {
  const session = await target.ctx.session.get({ sessionID })
  return preparedSession(STATUS_EXISTING, session, target)
}

async function defaultSession(target: WikiTarget): Promise<JsonRecord> {
  const page = await target.ctx.session.list({
    directory: target.wikiRoot,
    archived: false,
    parentID: null,
    order: "desc",
    limit: CANDIDATE_LIMIT,
  })
  if (page.data.length === 0) {
    return createTargetSession(target)
  }
  if (page.data.length === 1) {
    return preparedSession(STATUS_EXISTING, page.data[0], target)
  }
  return {
    status: STATUS_SELECTION_REQUIRED,
    wiki: target.wiki,
    candidates: page.data.map((session) => sessionSummary(session, target)),
    hasMore: Boolean(page.cursor?.next),
  }
}

function formatStateFromShow(value: unknown): FormatState | null {
  if (!isRecord(value) || typeof value.format_status !== "string") {
    return null
  }
  const status = value.format_status as FormatStatus
  if (!FORMAT_STATUS_VALUES.has(status)) {
    return null
  }
  const version = typeof value.format_version === "string" ? value.format_version : null
  const targetVersion =
    typeof value.target_format_version === "string" ? value.target_format_version : ""
  return { version, status, targetVersion }
}

function formatNoticeFor(state: FormatState): string | null {
  switch (state.status) {
    case FORMAT_STATUS.older:
      return `Wiki format ${state.version ?? "unknown"} is older than CLI ${state.targetVersion}; run the format upgrade flow before writing content.`
    case FORMAT_STATUS.newer:
      return `Wiki format ${state.version ?? "unknown"} is newer than CLI ${state.targetVersion}; update llmw before writing content.`
    case FORMAT_STATUS.unparsed:
      return "Wiki format version cannot be parsed; run the format upgrade flow before writing content."
    default:
      return null
  }
}

async function prepareWikiSession(
  ctx: PluginContext,
  workspaceRoot: string,
  input: PrepareInput,
  signal: AbortSignal,
): Promise<JsonRecord> {
  const result = await runLlmwJson(
    ["--workspace=" + workspaceRoot, "wiki", "--name=" + input.wiki, "--json", "show"],
    signal,
  )
  if (!isRecord(result.value) || typeof result.value.path !== "string") {
    throw new Error("llmw wiki show did not return a wiki path")
  }
  const wikiRoot = realpathSync(result.value.path)
  if (!existsSync(join(wikiRoot, WIKI_MARKER))) {
    throw new Error(`Wiki metadata is missing: ${wikiRoot}`)
  }
  const target = { ctx, wiki: input.wiki, wikiRoot }
  let prepared: JsonRecord
  if (input.sessionID) {
    prepared = await selectedSession(target, input.sessionID)
  } else if (input.createNew) {
    prepared = await createTargetSession(target)
  } else {
    prepared = await defaultSession(target)
  }
  const format = formatStateFromShow(result.value)
  const formatNotice = format ? formatNoticeFor(format) : null
  return {
    ...prepared,
    warning: result.warning,
    ...(format
      ? {
          formatStatus: format.status,
          formatVersion: format.version,
          targetFormatVersion: format.targetVersion,
        }
      : {}),
    ...(formatNotice ? { formatNotice } : {}),
  }
}

function toolResult(value: unknown): { content: string } {
  return { content: JSON.stringify(value) }
}

function createListTool(
  ctx: PluginContext,
  workspaceRoot: string,
  ready: Promise<void>,
): ToolDefinition {
  return {
    name: LIST_TOOL_NAME,
    description: "List wikis registered in the current llmw workspace",
    input: { type: "object", properties: {}, additionalProperties: false },
    options: { namespace: TOOL_NAMESPACE },
    execute: async (_input, context: ToolExecutionContext) => {
      await ready
      await assertHub(ctx, workspaceRoot, context)
      return toolResult(await listWikis(workspaceRoot, context.signal))
    },
  }
}

function parsePrepareInput(input: unknown): PrepareInput {
  if (!isRecord(input) || typeof input.wiki !== "string" || !input.wiki) {
    throw new Error("wiki must be a non-empty string")
  }
  if (input.sessionID !== undefined && input.createNew) {
    throw new Error("sessionID and createNew cannot be used together")
  }
  return {
    wiki: input.wiki,
    ...(typeof input.sessionID === "string" ? { sessionID: input.sessionID } : {}),
    ...(input.createNew === true ? { createNew: true } : {}),
  }
}

function createPrepareTool(
  ctx: PluginContext,
  workspaceRoot: string,
  enqueue: SerialQueue["enqueue"],
  ready: Promise<void>,
): ToolDefinition {
  return {
    name: PREPARE_TOOL_NAME,
    description:
      "Prepare an OpenCode session for one llmw wiki: reuses the only existing session, creates one when none exists, " +
      "lists candidates when several exist; createNew forces a new session and sessionID picks one candidate",
    input: {
      type: "object",
      properties: {
        wiki: {
          type: "string",
          minLength: 1,
          description: "Exact registered wiki name from llmw_wiki_list, case-sensitive; not the display name",
        },
        sessionID: {
          type: "string",
          minLength: 1,
          description: "An existing candidate of this wiki to return; omit when createNew is true",
        },
        createNew: {
          type: "boolean",
          description: "Create a new session even when the wiki already has sessions",
        },
      },
      required: ["wiki"],
      additionalProperties: false,
    },
    options: { namespace: TOOL_NAMESPACE },
    execute: async (input, context: ToolExecutionContext) => {
      await ready
      await assertHub(ctx, workspaceRoot, context)
      const prepareInput = parsePrepareInput(input)
      return toolResult(
        await enqueue(() =>
          prepareWikiSession(ctx, workspaceRoot, prepareInput, context.signal),
        ),
      )
    },
  }
}

async function registerHubTools(
  ctx: PluginContext,
  workspaceRoot: string,
  enqueue: SerialQueue["enqueue"],
  ready: Promise<void>,
): Promise<Registration> {
  return ctx.tool.transform((editor) => {
    editor.namespace({
      name: TOOL_NAMESPACE,
      description: "Discover llmw wikis and prepare their OpenCode sessions",
    })
    editor.add(createListTool(ctx, workspaceRoot, ready))
    editor.add(createPrepareTool(ctx, workspaceRoot, enqueue, ready))
  })
}

function isWorkspaceRootLocation(directory: string, workspaceRoot: string): boolean {
  try {
    return realpathSync(directory) === workspaceRoot
  } catch {
    return false
  }
}

export async function setupWikiHub(ctx: PluginContext): Promise<HubFeature> {
  const workspaceRoot = findWorkspace(ctx.location.directory)
  if (!workspaceRoot) {
    return { ready: Promise.resolve(), handleDeleted: async () => {}, dispose: async () => {} }
  }
  const ready = ensureWikiHub(ctx, workspaceRoot)
  void ready.catch((error) => {
    console.error(`[llmw-wiki] Hub setup failed: ${String(error)}`)
  })
  // Hub tools are registered only at the workspace-root location (where the Hub
  // session runs); sub-wiki locations just ensure the Hub session exists
  if (!isWorkspaceRootLocation(ctx.location.directory, workspaceRoot)) {
    return {
      ready,
      handleDeleted: async () => {},
      dispose: async () => {
        await Promise.allSettled([ready])
      },
    }
  }
  const hubID = hubSessionID(workspaceRoot)
  const queue = createSerialQueue()
  const registration = await registerHubTools(ctx, workspaceRoot, queue.enqueue, ready)
  const hook = await ctx.session.hook("context", (event) => {
    if (event.sessionID === hubID) {
      return
    }
    delete event.tools[LIST_TOOL_ID]
    delete event.tools[PREPARE_TOOL_ID]
  })
  return {
    ready,
    handleDeleted: async (sessionID: string) => {
      if (sessionID === hubID) {
        await ensureWikiHub(ctx, workspaceRoot)
      }
    },
    dispose: async () => {
      await Promise.allSettled([ready])
      const results = await Promise.allSettled([registration.dispose(), hook.dispose()])
      for (const result of results) {
        if (result.status === "rejected") {
          console.error(`[llmw-wiki] Hub dispose failed: ${String(result.reason)}`)
        }
      }
    },
  }
}
