export type JsonRecord = Record<string, unknown>

export type SessionRecord = {
  id: string
  parentID?: string | null
  title?: string | null
  time?: { archived?: number }
  location?: { directory?: string } | null
  metadata?: unknown
}

export type SessionUpdate = {
  title?: string
  metadata?: JsonRecord
}

export type SessionListInput = {
  cursor?: string
  limit?: number
  directory?: string
  archived?: boolean
  parentID?: string | null
  order?: "asc" | "desc"
}

export type ToolExecutionContext = {
  sessionID: string
  signal: AbortSignal
}

export type ToolDefinition = {
  name: string
  description: string
  input: Record<string, unknown>
  options?: { namespace?: string }
  execute: (input: unknown, context: ToolExecutionContext) => Promise<{ content: string }>
}

export type Registration = {
  dispose(): Promise<void>
}

export type PluginContext = {
  location: {
    directory: string
  }
  session: {
    get(input: { sessionID: string }): Promise<SessionRecord>
    create(input: {
      id?: string
      title?: string
      location?: { directory?: string }
      metadata?: JsonRecord
    }): Promise<SessionRecord>
    update(input: { sessionID: string } & SessionUpdate): Promise<void>
    list(input?: SessionListInput): Promise<{
      data: SessionRecord[]
      cursor?: { next?: string | null }
    }>
    instructions: {
      entry: {
        list(input: { sessionID: string }): Promise<
          readonly { key: string; value: unknown }[]
        >
        put(input: { sessionID: string; key: string; value: unknown }): Promise<void>
      }
    }
    hook(
      name: "context",
      callback: (event: {
        sessionID: string
        tools: Record<string, unknown>
        system: { type: "text"; text: string }[]
      }) => void,
    ): Promise<Registration>
  }
  event: {
    subscribe(options?: {
      types?: string[]
      signal?: AbortSignal
    }): AsyncIterable<{
      type: string
      data?: { sessionID?: string; title?: string }
    }>
  }
  tool: {
    transform(callback: (editor: {
      namespace(definition: { name: string; description: string }): void
      add(tool: ToolDefinition): void
    }) => void): Promise<Registration>
  }
}
