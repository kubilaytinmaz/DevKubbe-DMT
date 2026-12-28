# Terminals

**General › Terminals** is a terminal workspace inside DevKubbe for shells and AI coding CLIs. It is a
**desktop-only** feature: it runs on the local core of the PC you are sitting at, even when the app is connected to a
team server. On a server the terminal API is admin-only and the service refuses to open shells (HTTP 400); the
browser UI shows "desktop only".

## How it works

- **Windows ConPTY.** Sessions use the Windows pseudo console API through plain `ctypes` (no extra package), so
  full-screen TUIs, colours and resizing work like in Windows Terminal.
- **Linux and macOS.** Sessions use a Unix pseudo terminal. The backend is tested on Linux only; on macOS, Ctrl+C
  and resizing may not reach the program yet. There is no Linux or macOS desktop package yet.
- **Sessions are bound to DevKubbe.** Every session's process tree is placed in a Windows Job object with
  `KILL_ON_JOB_CLOSE`. Closing a session, quitting DevKubbe or stopping the core ends the shell **and all of its child
  processes**. Hiding the window to the tray keeps sessions running. A core restart (for example an in-app update)
  ends them.
- **Ending a session on Linux and macOS.** Programs first get a hangup signal and up to half a second to save their work
  (the signal can arrive more than once). Then everything the session started is ended, including a `tmux` or `screen`
  server. These programs can keep running:
  - programs of another user, for example through `sudo`
  - detached programs that hide or clear their environment, such as `ssh-agent`, and any detached program on macOS
  - detached and `nohup` programs when the core crashes or is killed, because no Job object ends them
- **Environment on Linux and macOS.** Programs start through `/bin/sh`. Some shells, such as `dash` on Debian and Ubuntu,
  drop variables whose names are not valid shell names, for example names with a dot or exported Bash functions.
- **Output stream.** Output is streamed to the UI over Server-Sent Events as byte-offset chunks. The last ~2 MB per
  session are kept in memory, so you can leave the page and come back; a dropped connection resumes from the last
  offset. Input is sent in small ordered batches.
- **Limits.** At most 12 running sessions and 24 listed sessions (running + finished).
- **Working folder.** The selected project's local repository folder, a folder you pick, or your user folder.

## Privacy

- **Nothing you type and nothing printed is logged** or written to the audit log (passwords are typed in terminals).
  Only lifecycle events are audited: `terminal.open`, `terminal.exit`, `terminal.agent_add`, `terminal.agent_remove`.
- **Environment filtering.** Child processes do not inherit DevKubbe's own variables: everything starting with
  `PCC_` (session token, server key, data paths) and Claude Code's nesting markers (`CLAUDECODE`,
  `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_SSE_PORT`, `CLAUDE_CODE_CHILD_SESSION`) are removed. `TERM=xterm-256color`,
  `COLORTERM=truecolor` and `TERM_PROGRAM=DevKubbe` are set.

## Tool catalog

The left **Agent list** shows tools DevKubbe recognises. A tool is "available" only if its executable was actually
found (on `PATH` with `PATHEXT`, or in known locations). DevKubbe never installs anything; it only shows the install
hint.

| Tool | Command | Install hint |
|---|---|---|
| Claude Code | `claude` | `npm install -g @anthropic-ai/claude-code` |
| Codex CLI | `codex` | `npm install -g @openai/codex` |
| Gemini CLI | `gemini` | `npm install -g @google/gemini-cli` |
| OpenCode | `opencode` | `npm install -g opencode-ai` |
| Qwen Code | `qwen` | `npm install -g @qwen-code/qwen-code` |
| GitHub Copilot | `copilot` | `npm install -g @github/copilot` |
| Amp | `amp` | `npm install -g @sourcegraph/amp` |
| Aider | `aider` | `python -m pip install aider-install` |

Shells: PowerShell 7 (`pwsh`), Windows PowerShell, Command Prompt, Git Bash (Git for Windows' `bash.exe` is preferred
over WSL's `bash.exe`), WSL. On Linux and macOS: Bash, Zsh, Fish, sh and PowerShell 7, with the shell named in `SHELL`
first.

npm-installed tools are `.cmd` shims; DevKubbe starts them through `cmd.exe /c`.

## Custom tools

**Connect AI** adds a tool that is not in the list: a name and a command line (double quotes supported), e.g.
`mytool --model local`. The command must be found on `PATH` when you add it. Custom tools are stored in the
`terminal.agents` setting (name → command line, up to 300 entries) and appear with a dashed frame.

## Using the workspace

- Click a tool to see its open sessions, **+** for a new one.
- Split view: two sessions side by side; the focused pane drives the toolbar, search and status bar.
- `Ctrl+Shift+P` command palette (also inside the terminal), `Ctrl+F` search, copy/paste, font size, tabs.
- Activity indicators are driven only by measured output: a session that prints nothing is shown as idle. For AI tools
  a "turn" indicator starts when you press Enter and shows "your turn" after 1.8 s without output; it never claims
  the tool is "done" (it may be waiting for your approval).
- Animations stop with reduced motion or animation quality "Off".

## Relationship to DevKubbe's Claude features

Terminals are free-form sessions under your control. DevKubbe's automated Claude features (fixes, calendar tasks,
article drafts) open their own windows with the guardrails described in
[integrations/ai-assistants.md](integrations/ai-assistants.md); terminal sessions do not get those restrictions.
