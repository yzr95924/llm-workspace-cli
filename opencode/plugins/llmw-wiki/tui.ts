import { execFile } from "node:child_process"
import { promisify } from "node:util"
import { createEffect } from "solid-js"
import { Plugin } from "@opencode/plugin/tui"

const execFileAsync = promisify(execFile)
const pane = process.env.TMUX_PANE

async function tmux(args: string[]) {
  const result = await execFileAsync("byobu-tmux", args)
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

function currentSession(context) {
  const route = context.ui.router.current()
  return route?.type === "session" ? route.sessionID : ""
}

function openSessions(context) {
  if (!context.ui.tabs.enabled()) return []
  return context.ui.tabs.list().map((tab) => tab.sessionID)
}

async function clearReport(windowId: string) {
  try {
    await tmux(["set-option", "-w", "-u", "-t", windowId, "@llmw_opencode_client"])
  } catch (error) {
    if (!isMissingWindow(error)) throw error
  }
}

async function publishReport(windowId: string, report: object) {
  try {
    await tmux([
      "set-option",
      "-w",
      "-t",
      windowId,
      "@llmw_opencode_client",
      JSON.stringify(report),
    ])
  } catch (error) {
    if (isMissingWindow(error)) return
    console.error(`[llmw-wiki] failed to report client sessions: ${String(error)}`)
    await clearReport(windowId)
    throw error
  }
}

export default Plugin.define({
  id: "llmw-wiki.tui",
  async setup(context) {
    const windowId = await taggedWindowId()
    if (!windowId) return

    let revision = 0
    let pending = Promise.resolve()
    const dispose = createEffect(() => {
      const report = {
        current: currentSession(context),
        open: openSessions(context),
      }
      const reportRevision = ++revision
      const publish = async () => {
        if (reportRevision !== revision) return
        await publishReport(windowId, report)
      }
      pending = pending.then(publish, publish)
    })

    return async () => {
      dispose()
      await pending
      await clearReport(windowId)
    }
  },
})
