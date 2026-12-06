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

const WORKSPACE_MARKER = "workspace.toml"
const WIKI_MARKER = "wiki_metadata.toml"
const METADATA_KEY = "llmw"
const HUB_ROLE = "wiki-hub"
const HUB_INSTRUCTION_KEY = "llmw-wiki-hub"
const TOOL_NAMESPACE = "llmw_wiki"
const LIST_TOOL_ID = "llmw_wiki_list"
const PREPARE_TOOL_ID = "llmw_wiki_prepare"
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
No tool can open or switch sessions on the client: do not search for one and never claim you did.
Tell the user to tap the reference, or to open the session by title from the Sessions list.`

type PrepareInput = {
  wiki: string
  sessionID?: string
  createNew?: boolean
}

type HubFeature = {
  ready: Promise<void>
  dispose(): Promise<void>
}

type SerialQueue = <T>(task: () => Promise<T>) => Promise<T>

const execFileAsync = promisify(execFile)

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

export function isWikiHub(session: SessionRecord): boolean {
  if (!isRecord(session.metadata) || !isRecord(session.metadata[METADATA_KEY])) {
    return false
  }
  return session.metadata[METADATA_KEY].role === HUB_ROLE
}

export function findWorkspace(directory?: string): string | null {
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
  const hash = createHash("sha256").update(workspaceRoot).digest("hex").slice(0, 32)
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

function createSerialQueue() {
  let pending = Promise.resolve()
  return <T>(task: () => Promise<T>): Promise<T> => {
    const result = pending.then(task, task)
    pending = result.catch(() => {})
    return result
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

function sessionSummary(session: SessionRecord, wiki: string, directory: string) {
  return {
    wiki,
    sessionID: session.id,
    title: session.title || session.id,
    directory,
  }
}

function assertWikiSession(session: SessionRecord, wikiRoot: string): void {
  if (session.parentID || session.time?.archived) {
    throw new Error(`Session is archived or is a child session: ${session.id}`)
  }
  const directory = session.location?.directory
  if (!directory || resolve(directory) !== wikiRoot) {
    throw new Error(`Session is not located at the requested wiki root: ${session.id}`)
  }
}

async function createTargetSession(
  ctx: PluginContext,
  wiki: string,
  wikiRoot: string,
): Promise<JsonRecord> {
  const session = await ctx.session.create({
    title: `[${wiki}] New session`,
    location: { directory: wikiRoot },
  })
  assertWikiSession(session, wikiRoot)
  return { status: "created", ...sessionSummary(session, wiki, wikiRoot) }
}

async function selectedSession(
  ctx: PluginContext,
  sessionID: string,
  wiki: string,
  wikiRoot: string,
): Promise<JsonRecord> {
  const session = await ctx.session.get({ sessionID })
  assertWikiSession(session, wikiRoot)
  return { status: "existing", ...sessionSummary(session, wiki, wikiRoot) }
}

async function defaultSession(
  ctx: PluginContext,
  wiki: string,
  wikiRoot: string,
): Promise<JsonRecord> {
  const page = await ctx.session.list({
    directory: wikiRoot,
    archived: false,
    parentID: null,
    order: "desc",
    limit: CANDIDATE_LIMIT,
  })
  if (page.data.length === 0) {
    return createTargetSession(ctx, wiki, wikiRoot)
  }
  if (page.data.length === 1) {
    return { status: "existing", ...sessionSummary(page.data[0], wiki, wikiRoot) }
  }
  return {
    status: "selection-required",
    wiki,
    candidates: page.data.map((session) => sessionSummary(session, wiki, wikiRoot)),
    hasMore: Boolean(page.cursor?.next),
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
  let prepared: JsonRecord
  if (input.sessionID) {
    prepared = await selectedSession(ctx, input.sessionID, input.wiki, wikiRoot)
  } else if (input.createNew) {
    prepared = await createTargetSession(ctx, input.wiki, wikiRoot)
  } else {
    prepared = await defaultSession(ctx, input.wiki, wikiRoot)
  }
  return { ...prepared, warning: result.warning }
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
    name: "list",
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
  enqueue: SerialQueue,
  ready: Promise<void>,
): ToolDefinition {
  return {
    name: "prepare",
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
  enqueue: SerialQueue,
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

export async function setupWikiHub(ctx: PluginContext): Promise<HubFeature> {
  const workspaceRoot = findWorkspace(ctx.location.directory)
  if (!workspaceRoot) {
    return { ready: Promise.resolve(), dispose: async () => {} }
  }
  const enqueue = createSerialQueue()
  const ready = ensureWikiHub(ctx, workspaceRoot)
  void ready.catch((error) => {
    console.error(`[llmw-wiki] Hub setup failed: ${String(error)}`)
  })
  const registration = await registerHubTools(ctx, workspaceRoot, enqueue, ready)
  const hook = await ctx.session.hook("context", (event) => {
    if (event.sessionID === hubSessionID(workspaceRoot)) {
      return
    }
    delete event.tools[LIST_TOOL_ID]
    delete event.tools[PREPARE_TOOL_ID]
  })
  return {
    ready,
    dispose: async () => {
      await Promise.allSettled([ready])
      await Promise.all([registration.dispose(), hook.dispose()])
    },
  }
}
