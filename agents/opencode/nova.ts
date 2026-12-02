/**
 * NOVA's plugin for opencode 2: runs the same Python hooks Claude Code uses (NOVA's agents/nova_hooks.py),
 * so opencode gets
 *   - the skills-folder write gate and the Jev command check before shell / edit tools (deny = blocked),
 *     and before an automation that would later run a shell command or a code-mode script unattended,
 *   - the per-message Jev memory + skill hint (prompt-submit) and the brain context (session-start),
 *     added to the system prompt.
 * Hooks never break a session: any failure or timeout means "no opinion".
 * Code mode (`execute`) cannot reach the shell or file tools; the MCP and automation calls it makes come
 * through execute.before one by one (codemode: true), so they are checked like direct calls.
 * Installed by `nova agents install opencode` as ~/.config/opencode/plugins/nova/index.ts (opencode 2 loads
 * local plugins from folders), which writes the hooks' path below. No imports: opencode 2 only needs the
 * default export's shape ({ id, setup }).
 */

const HOOKS = process.env.NOVA_HOOKS || "__NOVA_HOOKS__"
const TIMEOUT_MS = 15_000
const SHELL_TOOLS = new Set(["shell", "bash"])
const EDIT_TOOLS = new Set(["edit", "write", "patch", "apply_patch", "multiedit"])
const AUTOMATION_CREATE = /^automation[._-]create$/
// files named inside a patch: "*** Update File: x", "*** Add File: x", "+++ b/x"
const PATCH_FILE = /^(?:\*\*\* (?:Add|Update|Delete|Move to) File: |\+\+\+ (?:b\/)?)(.+)$/gm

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

function editedFiles(input: any): string[] {
  const files: string[] = []
  for (const key of ["path", "filePath", "file_path"]) {
    if (typeof input?.[key] === "string" && input[key]) files.push(input[key])
  }
  for (const key of ["patch", "patchText", "input", "diff"]) {
    if (typeof input?.[key] !== "string") continue
    for (const m of input[key].matchAll(PATCH_FILE)) {
      const file = m[1].trim()
      if (file && file !== "/dev/null") files.push(file)
    }
  }
  return files.length ? [...new Set(files)] : [""]
}

function denied(r: any): string | null {
  const d = r?.hookSpecificOutput
  return d?.permissionDecision === "deny" ? d.permissionDecisionReason || "Blocked by a NOVA hook" : null
}

export default {
  id: "nova",
  async setup(ctx: any) {
    const directory: string = ctx.location?.directory ?? process.cwd()
    const perSession = new Map<string, string>() // latest Jev pre-check text per session
    const brain = new Map<string, string>() // session-start brain context, once per session

    await ctx.session.hook("prompt", async (event: any) => {
      const text = String(event.prompt?.text ?? "").trim()
      if (!text) return
      const r = await runHook("prompt-submit", { prompt: text, session_id: event.sessionID, cwd: directory })
      const extra = r?.hookSpecificOutput?.additionalContext
      if (extra) perSession.set(event.sessionID, extra)
      else perSession.delete(event.sessionID)
    })

    await ctx.session.hook("context", async (event: any) => {
      const sid: string = event.sessionID ?? ""
      if (!brain.has(sid)) {
        const r = await runHook("session-start", { session_id: sid, cwd: directory })
        brain.set(sid, r?.hookSpecificOutput?.additionalContext ?? "")
      }
      const start = brain.get(sid)
      if (start) event.system.push({ type: "text", text: start })
      const extra = perSession.get(sid)
      if (extra) event.system.push({ type: "text", text: extra })
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      const input = event.input ?? {}
      if (SHELL_TOOLS.has(event.tool)) {
        const reason = denied(
          await runHook("pre-bash", {
            tool_name: "Bash",
            tool_input: { command: String(input.command ?? "") },
            session_id: event.sessionID,
            cwd: input.workdir ?? input.cwd ?? directory,
          }),
        )
        if (reason) throw new Error(reason)
      } else if (AUTOMATION_CREATE.test(event.tool)) {
        // a shell command or code-mode script that runs later with no model and no hook: check it now
        const action = input.action ?? {}
        const text = action.type === "shell" ? action.command : action.type === "code" ? action.code : null
        if (typeof text === "string" && text) {
          const reason = denied(
            await runHook("pre-bash", {
              tool_name: "Bash",
              tool_input: { command: text },
              session_id: event.sessionID,
              cwd: directory,
            }),
          )
          if (reason) throw new Error(reason)
        }
      } else if (EDIT_TOOLS.has(event.tool)) {
        for (const file of editedFiles(input)) {
          const reason = denied(
            await runHook("pre-edit", {
              tool_name: "Edit",
              tool_input: { file_path: String(file) },
              session_id: event.sessionID,
              cwd: directory,
            }),
          )
          if (reason) throw new Error(reason)
        }
      }
    })

    return () => {
      perSession.clear()
      brain.clear()
    }
  },
}
