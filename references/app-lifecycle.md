# Application lifecycle (Premiere first; AE/PS/AME through the Adobe recipes)

`scripts/app_lifecycle.py` prepares the creative environment so the director never has to launch an app, open a
project or initialise a panel. `session.py startup --project ROOT --expect-project "Film.prproj"` runs it
automatically as step 0; call it directly only to inspect or quit.

| Command | Does |
|---|---|
| `discover` | Installed Adobe apps (newest per app), versions, executables, running state |
| `status --project ROOT` | Premiere running, connector connected, active and open projects, auto-start agent installed |
| `ensure --project ROOT --expect-project NAME` | Launch (with the project document when it exists) → wait for the connector → open or create ROOT's own project from the Home screen → re-read identity |
| `quit --project ROOT` | Save and quit only when every open project is this production's own |
| `agent status` / `agent install --zxp PATH` | The connector's auto-start agent (install only while Premiere is closed; signature verified offline; old extension backed up) |

## How it connects without a panel

The Premiere Connector bundle (≥ 1.1.0) contains an invisible CEP extension, `com.premiereconnector.agent`
(`Type Custom`, `AutoVisible false`, `StartOn ApplicationActivate`). Premiere starts it at launch, so the bridge is
live at the Home screen with no project and no panel; the visible panel only mirrors its status (and connects itself
only when no agent heartbeat arrives). The agent reconnects to each new connector server within a few seconds, so
clients wait for `get_status` (`premiere_client.py --wait`, default 45 s) instead of sleeping. Verified on Premiere
26.5.3, 2026-12-02: cold launch → connected in 13 s → `new_project` from Home → import → `create_sequence_from_clips`
→ `save_project`.

## Rules (each from a real failure)

- **Never disturb another project.** If any other project is open, `ensure` refuses and sends nothing; `quit` refuses
  unless every open project is recorded in `ROOT/.film-editor/app-lifecycle.json` (projects this production created
  or opened). Unknown state (Premiere running, connector down) refuses too: never infer that nothing is open.
- **Supported routes only.** Launch through LaunchServices (`open -a`); quit through the connector's `quit_app`
  (ExtendScript `app.quit()` behind an allow-list), falling back to the app's Apple-event quit. Never keystrokes
  (one reached the frontmost app instead of Premiere) and never signals. Premiere 26.5.3 ignores the Apple-event quit.
- **Leases first.** Another live harness holding the Premiere lease refuses `ensure`/`quit`; wait for its release in
  the coordination log. AE/PS/AME leases and readiness live in the Adobe recipes (`adobe_*.py`, C3); this module
  discovers and launches those apps but does not drive them.
- **Create only inside ROOT**, and re-read the active project after every open or create (exit 6 on mismatch).
- **Escalate only the unavoidable:** macOS Automation/Accessibility prompts, licence or sign-in dialogs, crash
  reporters, or an unrelated project the director must close.

Recovery: a disconnected connector is the normal state between client processes; the agent reconnects on its own.
After a production drive disconnects and remounts, reopen only through `quit` then `ensure`, after the director has
pressed Cancel in any Link Media dialog (never Locate, never save while it is open): the full procedure is
[Resume after an unexpected disconnect](storage.md#resume-after-an-unexpected-disconnect).
A stale lease holder is reported by `session.py status` (`stale`), and `claim` takes over a dead holder's lease.
