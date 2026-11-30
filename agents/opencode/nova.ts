/**
 * NOVA's plugin for opencode: runs the same Python hooks Claude Code uses (NOVA's agents/nova_hooks.py),
 * so opencode gets
 *   - the skills-folder write gate and the Jev command check before bash / edit tools (deny = blocked),
 *   - the per-message Jev memory + skill hint (prompt-submit) and the brain context (session-start),
 *     added to the system prompt.
 * Hooks never break a session: any failure or timeout means "no opinion".
 * Installed by `nova agents install opencode`, which writes the hooks' path below.
 */
import type { Plugin } from "@opencode-ai/plugin"

const HOOKS = process.env.NOVA_HOOKS || "__NOVA_HOOKS__"
const TIMEOUT_MS = 15_000
const EDIT_TOOLS = new Set(["edit", "write", "patch", "multiedit"])

async function runHook(name: string, payload: Record<string, unknown>): Promise<any | null> {
  try {
    const proc = Bun.spawn(["python3", HOOKS, name], {
      stdin: new Blob([JSON.stringify(payload)]),
      stdout: "pipe",
      stderr: "ignore",
      env: { ...process.env, NOVA_AGENT: "opencode" },
    })
    const timer = setTimeout(() => proc.kill(), TIMEOUT_MS)
    const out = await new Response(proc.stdout).text()
    clearTimeout(timer)
    return out.trim() ? JSON.parse(out) : null
  } catch {
    return null
  }
}

export const Nova: Plugin = async ({ directory }) => {
  const perSession = new Map<string, string>() // latest Jev pre-check text per session
  let brain: string | null = null // session-start brain context, loaded once per process

  return {
    "chat.message": async (input, output) => {
      const text = output.parts
        .filter((p: any) => p.type === "text" && !p.synthetic)
        .map((p: any) => p.text)
        .join("\n")
        .trim()
      if (!text) return
      const r = await runHook("prompt-submit", { prompt: text, session_id: input.sessionID, cwd: directory })
      const ctx = r?.hookSpecificOutput?.additionalContext
      if (ctx) perSession.set(input.sessionID, ctx)
      else perSession.delete(input.sessionID)
    },

    "experimental.chat.system.transform": async (input, output) => {
      if (brain === null) {
        const r = await runHook("session-start", { session_id: input.sessionID ?? "", cwd: directory })
        brain = r?.hookSpecificOutput?.additionalContext ?? ""
      }
      if (brain) output.system.push(brain)
      const ctx = input.sessionID ? perSession.get(input.sessionID) : undefined
      if (ctx) output.system.push(ctx)
    },

    "tool.execute.before": async (input, output) => {
      let r: any = null
      if (input.tool === "bash") {
        r = await runHook("pre-bash", {
          tool_name: "Bash",
          tool_input: { command: String(output.args?.command ?? "") },
          session_id: input.sessionID,
          cwd: output.args?.workdir ?? directory,
        })
      } else if (EDIT_TOOLS.has(input.tool)) {
        const file = output.args?.filePath ?? output.args?.file_path ?? output.args?.path ?? ""
        r = await runHook("pre-edit", {
          tool_name: "Edit",
          tool_input: { file_path: String(file) },
          session_id: input.sessionID,
          cwd: directory,
        })
      }
      const d = r?.hookSpecificOutput
      if (d?.permissionDecision === "deny") {
        throw new Error(d.permissionDecisionReason || "Blocked by a NOVA hook")
      }
    },
  }
}
