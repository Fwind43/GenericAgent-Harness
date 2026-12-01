# Legacy Electron shell

For current desktop installers, data migration and recovery, see the [Tauri desktop guide](../desktop-tauri/README.md). This directory contains the Electron transition client and the Python staging tools shared by the desktop and server builds.

The Electron shell provides a thin window around the existing `ui-web` backend. The React host, web plugins, sessions and
model settings are all served by Python exactly as in the browser; the shell adds no UI of its
own. Targets Windows, macOS and Linux (Electron bundles Chromium, so rendering is identical).

## Run from source

```sh
cd frontend && npm install && npm run build   # ui-web serves frontend/dist only
cd ../desktop && npm install && npm start
```

The backend is `python -m ga_harness.cli run --ui web` using the repository `.venv` by default.
Optional `<userData>/desktop.json` (path shown in startup error dialogs):

```json
{ "ga_root": "E:/Work/GenericAgent",
  "python": "E:/Work/GenericAgent/.venv/Scripts/python.exe",
  "args": [], "cwd": "C:/path/to/ga-harness", "env": {} }
```

`GAH_DESKTOP_PYTHON` overrides `python`. Backend output goes to `<program location>/data/logs/backend.log` (next to the exe, the AppImage, or the `.app` bundle on macOS), together with the Python `host.log`, `worker-YYYYMMDD.log` and `faults.log`; `<userData>/logs` is used only if that folder is not writable.

**GenericAgent folder.** Before spawning the backend the shell resolves the GA checkout in this
order: `--ga-root` in `args` > `ga_root` in desktop.json > `$GA_ROOT` > `ga_root` in
`config.toml` of the data folder below. If none points at a folder containing `agentmain.py` (typical when
launched from the Start menu / Finder, where shell env vars are absent), a dialog asks the user to
choose it and saves the choice as `ga_root` in desktop.json. The startup-failure dialog also offers
"Choose GenericAgent folder..." and relaunches.

**Bundled GenericAgent copy.** Packaged builds ship GA code under `resources/py` and seed a writable
copy of it on first start (existing copies are never overwritten on launch or update, preserving user
and Agent-managed modifications; send the official `/update` command in chat so the Agent fetches and
merges upstream GenericAgent changes while keeping local modifications and `memory/`). On Windows the copy lives in the install folder, `<install dir>/GenericAgent`
(falling back to `<userData>/GenericAgent` if that folder is not writable); macOS and Linux keep
it in `<userData>/GenericAgent`. The installer creates that folder and, when it runs elevated
(e.g. installing under Program Files), grants regular users modify rights on it only, since the
app itself cannot write there. A copy left in `<userData>` by older versions is moved (or, into
the pre-created folder, copied) over on first start; if that fails the old location keeps being
used and an interrupted copy is retried on the next start. The copy holds `mykey.py`,
memory and sessions, so the NSIS installer (`resources/installer.nsh`) keeps it on upgrade and
asks before deleting it on uninstall (silent uninstall keeps it).

**Data folder.** ga-harness's own data (`config.toml`, plugin settings, presets, uploads, chat
history) lives in `GAH_HOME`, which the shell sets to a `data` folder next to the program: the
install or unpack folder on Windows, the unpacked folder or the AppImage's folder on Linux. macOS
(the signed .app is replaced on update), running from source, or a `data` folder that is not
writable fall back to `~/.ga-harness`; a `GAH_HOME` set in the environment or desktop.json `env`
wins. On first start an existing `~/.ga-harness` is copied into the new folder (the original is
left in place; an interrupted copy is retried). Settings > GenericAgent shows the folder in use.
The installer pre-creates `<install dir>/data` with the same permissions as `GenericAgent`, keeps
it on upgrade and asks before deleting it on uninstall.

Startup errors from `gah` itself (`[gah] ...`) are written to the real stderr even after
`ga-stdout` has replaced `sys.stderr`, so they appear in `backend.log` and the failure dialog.

## Backend contract

The shell sets these for `ui-web` (documented in its module docstring):

| Variable | Purpose |
|---|---|
| `GAH_WEB_PORT=0` | free port on 127.0.0.1, preferring the one used last time (`$GAH_HOME/ui-web-port.json`) so the page origin and its localStorage (theme, language) survive restarts; the browser launch does the same by default |
| `GAH_WEB_OPEN_BROWSER=0` | the shell owns the window |
| `GAH_WEB_TOKEN` | random per launch; required on every request (HttpOnly cookie after `/?gah_token=`) |
| `GAH_WEB_READY_FILE` | `{"url","pid"}` written atomically once listening (no token inside) |
| `GAH_WEB_EXIT_ON_STDIN_EOF=1` | backend aborts the run and stops if the shell dies |

Closing the window only hides it to the system tray; the backend and running tasks keep going.
Left-click the tray icon (or launch the app again / click the Dock icon on macOS) to bring it back;
the tray menu **Quit** (or Cmd+Q on macOS) really exits. Without a tray (some Linux desktops) closing
the window quits as before.

Quit: stdin is closed first (graceful stop), then the process tree is killed after 5 s
(`taskkill /T` on Windows, process group on macOS/Linux). One instance per user (single-instance lock).

## Plugin bridge

`window.gahDesktop` (only on the backend origin; context-isolated, sandboxed renderer):
`version`, `platform`, `pickDirectory({title, defaultPath})`, `openPath(abs)`, `openExternal(http_url)`,
`updates.status()`, `updates.check()`, `updates.configure({mirror, auto_check})`.
Plugins must feature-detect it and keep a browser fallback. Native work beyond this belongs in the
plugin's Python side, reached over HTTP.

### Plugin windows

A web plugin can get its own desktop window without any shell change by declaring it in
`web.host.register(..., desktop=[...])`. Each entry: `id` (`[a-z0-9-]`), `page` (an `.html` entry of
`files`), optional `kind` (`"overlay"` default, or `"window"`), `title`, `width`/`height`, `anchor`
(`top`, `top-left`, `top-right`, `bottom`, `bottom-left`, `bottom-right`, `center`; overlay start
position), `focusable`, `tray` (label of a tray item that opens it) and `data` (JSON <= 8 KiB handed to
the page, e.g. plugin settings). The declarations reach the shell through `/api/state`
(`web_plugins[].desktop`), so enabling, disabling or reconfiguring the plugin opens, reloads or closes
its windows live. Browsers ignore them.

- `overlay`: frameless, transparent, always on top, not focusable by default; hidden until the page
  calls `gahDesktop.plugin.layout({visible, width, height})`. Dragged positions are remembered in
  `<userData>/plugin-windows.json`. Windows and macOS only.
- `window`: an ordinary window opened from its tray item or `gahDesktop.openPluginWindow("<plugin>/<id>")`.

Pages are served from `/web/<plugin>/` and get the same preload. Bridge for them:
`gahDesktop.plugin.layout(box)`, `.drag(phase, screenX, screenY)` (`start`/`move`/`end`),
`.openMain()`, `.notify({title, body, silent})`, `.flashFrame(on)` and
`.onState(fn)` with `{mainFocused, plugin, window, kind, data}`. `desktop-island` is the reference user.

## Packaging

```
cd frontend && npm ci && npm run build
cd ../desktop && npm ci && npm run dist      # needs uv on PATH
```

`scripts/prepare.mjs` stages a standalone CPython (`uv python install`, default 3.12, override with
`GAH_DESKTOP_PYTHON_VERSION`) into `stage/python` and the `ga_harness` package (with built web
bundles) into `stage/py`; electron-builder ships both as `resources/python` and `resources/py`.
The packaged app runs `resources/python` with `PYTHONPATH=resources/py`; GA itself is still
resolved by `--ga-root` / `$GA_ROOT` / `<data folder>/config.toml` and its own interpreter.

These commands package the legacy Electron client locally. The `desktop` workflow builds Tauri
installers, the shared Harness code update and the headless server packages. On a release tag it
also attaches the signed Tauri updater feed and the digest-pinned Electron v0.1.5 bridge assets
to the draft release. Older Electron clients use those assets to reach the handoff client.

## Tauri migration handoff

Open the packaged Electron transition build normally. Finish active tasks, then
open Settings > Updates > Prepare to migrate to Tauri and choose
**Quit and prepare migration**. Once Electron exits, open the packaged Tauri build.
Keep the old installation and folders until you have verified the import.

Electron writes `~/.ga-harness-migration/electron-to-tauri.json` after a clean backend
exit. The schema 1 manifest records the absolute Harness and GenericAgent directories.
**Export manifest only** saves a separate manifest for inspection without preparing
an automatic handoff.

Tauri copies Harness data into its app data directory. It reuses an independent
GenericAgent checkout and copies a checkout shipped with or located under Electron,
excluding `mykey.py`, `.git`, `__pycache__`, and `temp` from that checkout copy. Set up
any required credentials in the copied checkout through your usual configuration
workflow. Tauri stages the copy before committing it and refuses to overwrite an
existing Tauri data directory. For a trial, keep Electron closed until Tauri finishes.
If you return to Electron, quit Tauri first. Electron opens its original Harness data.
Changes made to Harness data in Tauri stay with Tauri.

## Updates

Two kinds, both checked from the tray menu (Updates > Check for updates) and automatically
15 s after start and every 6 h (`auto_check`):

- **Code update** (most releases): `update.json` + `ga-harness-app-<version>.zip`, built by
  `scripts/app_bundle.py` (the `ga_harness` package incl. web dist and plugins, ~a few MB). The
  app verifies sha256, unpacks into `<userData>/app/<version>/`, then restarts; from then on
  the backend runs that code instead of `resources/py`. Only the new and the current version are
  kept. If the updated code fails to start, the app marks it bad and falls back to the bundled code.
  It waits for confirmation while a task is running.
- **Installer update**: when the required shell for this platform in `update.json` (`shell.required`,
  falling back to the legacy `min_shell`) is newer than the installed app, the
  code package is not applied; Windows/Linux (AppImage) download the new installer through
  electron-updater (`latest.yml` / `latest-linux.yml` + blockmap, generic feed on
  `releases/latest/download`) and install on restart. macOS builds are only ad-hoc signed, so they
  download `GenericAgent-Harness-<version>-mac-<arch>.zip` and swap the `.app` bundle after quitting.
  The Linux tar.gz (unpacked folder writable by the user) downloads
  `GenericAgent-Harness-<version>-linux-<arch>.tar.gz` into `<folder>/.gah-shell-update`; on restart a
  shell script waits for the app to exit, replaces each top-level entry the archive ships (`data/` and
  any other files of yours stay; a setuid-root `chrome-sandbox` is kept), restores the old files if a
  move fails, and starts the app again. It logs to `<folder>/.gah-shell-update.log`. A read-only
  folder (e.g. a system install) still opens the release page.
- **Shell versions** live in `desktop/shell.json`, per platform (`win32`, `darwin`, `linux`):
  - `required`: raise only when the new code cannot run on older shells (backend launch contract,
    bundled Python or its dependencies, preload API the code uses), and only for the affected
    platforms. This forces the full download, so keep it rare.
  - `recommended`: for shell fixes or features the code does not depend on. Code and shell
    versions are checked independently: Settings > Updates offers a separate **Update desktop
    shell** action, including when the code is already current. A code update does not enable
    features that require a newer shell. The optional shell action uses the same installer flow
    as a required shell update, without forcing users to download it to update code.
  `update.json` also keeps `min_shell` (highest `required` across platforms) for shells released
  before per-platform requirements; those shells see the stricter global value.

The settings page feature-detects `updates.installShell`. On older shells without that bridge,
**Download desktop installer** always opens the release page (even after a code-only update).
Those shells cannot gain the native shell-update action through a code update alone; install
one newer shell manually first. "Code is up to date" on an older shell is not a claim that the
shell is current. Once an update is staged, restart before checking or staging another update.

GitHub mirror: Updates > Download mirror offers direct, `https://ghfast.top/` and
`https://gh-proxy.com/`, or edit `<userData>/desktop.json`:

```json
{ "update": { "mirror": "https://ghfast.top/", "auto_check": true } }
```

A mirror is a prefix put before the full GitHub URL; use `{url}` for other shapes
(`"https://example.com/get?u={url}"`). Mirrors only proxy downloads; sha256 still comes from
`update.json` fetched through the same mirror, so pick one you trust.

## Not done yet

User plugin directory and per-plugin venvs (uv), Developer ID signing and notarization, in-place updates on macOS.
Windows installers are unsigned (SmartScreen warns). macOS builds are ad-hoc signed
(`mac.identity: "-"`), so Gatekeeper reports "cannot verify the developer" instead of "damaged":
open once via System Settings > Privacy & Security > Open Anyway, or run
`xattr -cr "/Applications/GenericAgent-Harness.app"`.
