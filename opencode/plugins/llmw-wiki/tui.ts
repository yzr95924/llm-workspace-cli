import { execFile } from "node:child_process"
import { promisify } from "node:util"
import { createEffect, createRoot } from "solid-js"
import { Plugin } from "@opencode/plugin/tui"
import type { Context } from "@opencode/plugin/tui/context"
import { CLIENT_REPORT_TAG, createSerialQueue } from "./plugin-shared.ts"

const execFileAsync = promisify(execFile)
const pane = process.env.TMUX_PANE
const TMUX_TIMEOUT_MS = 5_000

async function tmux(args: string[]) {
  const result = await execFileAsync("tmux", args, { timeout: TMUX_TIMEOUT_MS })
  return result.stdout.trim()
}

function isMissingWindow(error: unknown) {
  return /no such window|can't find window/i.test(String(error))
}

async function taggedWindowId() {
  if (!pane) return ""
  const wiki = await tmux(["display-message", "-p", "-t", pane, "#{@llmw_wiki}"])
  return wiki ? tmux(["display-message", "-p", "-t", pane, "#{window_id}"]) : ""
}

function currentSession(context: Context) {
  const route = context.ui.router.current()
  return route?.type === "session" ? route.sessionID : ""
}

function openSessions(context: Context) {
  if (!context.ui.tabs.enabled()) return []
  return context.ui.tabs.list().map((tab) => tab.sessionID)
}

async function clearReport(windowId: string, expected: string) {
  try {
    const current = await tmux(["display-message", "-p", "-t", windowId, `#{${CLIENT_REPORT_TAG}}`])
    if (current !== expected) return
    await tmux(["set-option", "-w", "-u", "-t", windowId, CLIENT_REPORT_TAG])
  } catch (error) {
    if (!isMissingWindow(error)) console.error(`[llmw-wiki] failed to clear client report: ${String(error)}`)
  }
}

async function publishReport(windowId: string, payload: string) {
  try {
    await tmux(["set-option", "-w", "-t", windowId, CLIENT_REPORT_TAG, payload])
    return true
  } catch (error) {
    if (isMissingWindow(error)) return false
    throw error
  }
}

export default Plugin.define({
  id: "llmw-wiki.tui",
  async setup(context) {
    let windowId = ""
    try {
      windowId = await taggedWindowId()
    } catch (error) {
      console.error(`[llmw-wiki] client report disabled: ${String(error)}`)
      return
    }
    if (!windowId) return

    let revision = 0
    let written = ""
    const queue = createSerialQueue()

    const publish = async (report: object) => {
      const payload = JSON.stringify(report)
      try {
        if (await publishReport(windowId, payload)) written = payload
      } catch (error) {
        console.error(`[llmw-wiki] failed to report client sessions: ${String(error)}`)
        await clearReport(windowId, written)
        written = ""
      }
    }

    const dispose = createRoot((disposeEffect) => {
      createEffect(() => {
        const report = {
          current: currentSession(context),
          open: openSessions(context),
        }
        const reportRevision = ++revision
        void queue.enqueue(async () => {
          if (reportRevision !== revision) return
          await publish(report)
        })
      })
      return disposeEffect
    })

    return async () => {
      dispose()
      await queue.latest()
      await clearReport(windowId, written)
    }
  },
})
