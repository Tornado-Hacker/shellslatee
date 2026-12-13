# Shellslatee

**Your lectures become memory — not another folder of PDFs you never open.**

Shellslatee is a local-first study cockpit for Windows (Linux and macOS build
from source). It turns your own lecture recordings, slides, and documents into
linked Markdown notes, flashcards, quizzes, a confusion heatmap, and a tutor
that cites the exact lesson and timestamp for every claim — then makes you
recall it before the exam does it for you.

Your notes stay as plain Markdown on your disk. Your API key stays in your
local config. No account, no sync server, no telemetry.

```
  ┌──────────────────────────────────────────────────────────────────┐
  │  Shellslatee                                    ⌘K  search…      │
  ├────────────┬─────────────────────────────────────────────────────┤
  │  Home      │  Today · 34 min planned                             │
  │  Library   │  ▸ 12 due cards        ▸ 3 weak concepts            │
  │  Study     │  ▸ explain-back: "Photosynthesis — light phase"     │
  │  Ask       │                                                     │
  │  Graph     │  Ask the whole course →  answers with source chips   │
  │  Settings  │                                                     │
  └────────────┴─────────────────────────────────────────────────────┘
```

---

## Contents

- [What it does](#what-it-does)
- [Install on Windows](#install-on-windows-end-users)
- [First run](#first-run--five-minutes)
- [Build from source](#build-from-source)
- [Command reference](#command-reference)
- [Where your data lives](#where-your-data-lives)
- [How the engine is found](#how-the-engine-is-found)
- [Troubleshooting](#troubleshooting)
- [Project layout](#project-layout)
- [Roadmap](#roadmap)

---

## What it does

| Feature | What it means for you |
| --- | --- |
| **Ingest anything** | MP4 / MKV / WebM, PPTX, DOCX, PDF, audio, and plain text all become timestamped lessons. |
| **Exam-date planner** | Tell it the exam date and your daily minutes. The home screen sizes today's plan around due cards, new material, and weak concepts. |
| **Explain-back coach** | Write the lesson in your own words. Get a verdict, the gaps you skipped, and one probing question — grounded in your notes, with citations. |
| **Confusion heatmap** | Cards you keep failing cluster by concept, ranked by weakness, one click into a drill session. |
| **Cited tutor** | Ask the whole course. Every claim carries a source chip that jumps to the lesson and timestamp. |
| **Bring your own key** | Any OpenAI-compatible provider. Keys are stored locally, never sent anywhere but the provider you chose. |
| **Local-first** | Notes are Markdown. Vault is a folder. Copy it, back it up, open it in Obsidian if you like. |

---

## Install on Windows (end users)

### What you need

| Piece | Why | Where |
| --- | --- | --- |
| Windows 10 21H2+ or 11, x64 | Runs the app | — |
| WebView2 Runtime | Renders the UI | Preinstalled on Windows 11; [evergreen installer](https://developer.microsoft.com/microsoft-edge/webview2/) on 10 |
| Python 3.10+ (optional) | Runs the local engine | The app can download and install it for you — only tick *Add python.exe to PATH* if installing manually |
| An API key | Powers notes, quizzes, tutor | Any OpenAI-compatible provider |

### Step 1 — Install the app

Download the installer from
[**Releases**](https://github.com/Tornado-Hacker/shellslatee/releases):

- `Shellslatee_0.2.4_x64-setup.exe` — recommended (per-user, no admin needed)
- `Shellslatee_0.2.4_x64_en-US.msi` — for managed / enterprise installs

Run it. SmartScreen will warn because the build is unsigned — choose
**More info → Run anyway**.

The setup wizard opens with a **Notes folder** page. Keep the suggested
`%USERPROFILE%\Shellslatee Notes`, type another path, or use **Browse** to pick
a parent — the folder name stays `Shellslatee Notes`. Setup creates it and
checks that it is writable; if Windows Defender *Controlled folder access*
blocks the location, it falls back to the profile so setup still completes.
Uninstalling never deletes your notes.

### Step 2 — Let the app install the engine

Start **Shellslatee**. On first launch it checks two things and shows a short
setup card:

| Piece | What happens |
| --- | --- |
| Python 3.10+ | Found automatically. If missing, the app offers to download the official Python installer (per-user, no admin). |
| Local engine | **Bundled inside the installer** — installing it takes seconds, no download. |

Tick **"Install the missing software for me"** and press the button. The app
downloads Python only if it has to, installs the bundled engine wheel, restarts
the engine, and walks you into setup. One click, no terminal.

<details>
<summary>Prefer the command line?</summary>

Download the engine wheel from [Releases](https://github.com/Tornado-Hacker/shellslatee/releases)
and install it yourself:

```powershell
python -m pip install --user --upgrade .\shellslatee_engine-0.2.1-py3-none-any.whl
```

The engine is not on PyPI yet — install the wheel from the release.

</details>

### Step 2b — Audio transcription (required for video)

Notes come from a transcript, and transcription runs **locally**. Two ways to
get the stack in place:

**In the app** — Settings → *Transcription engine* → **Set up transcription**.
It downloads a static ffmpeg + ffprobe (~40 MB), a ggml model (~75 MB) and a
faster-whisper wrapper into your per-user app data, then applies it to the
engine. No terminal, no PATH editing.

**From the terminal** — same thing, scriptable:

```powershell
shellslatee provision                  # tiny.en, per-user app data
shellslatee provision --model base.en  # better accuracy, ~140 MB
shellslatee doctor                     # every required line says "ok"
```

| Piece | Why |
| --- | --- |
| `ffmpeg` + `ffprobe` | extracts 16 kHz mono audio |
| a whisper binary | speech → timestamped text (real `whisper-cli` if already on PATH, otherwise a faster-whisper wrapper) |
| a `ggml` model file | the acoustic model |

Prefer your own build? Put `whisper-cli` on PATH, set
`SHELLSLATEE_WHISPER_MODEL` to any ggml file, and `shellslatee doctor` will use
it — provisioning sees the native binary and leaves it alone. Files live in
`%LOCALAPPDATA%\Shellslatee\asr` on Windows (`~/.local/share/shellslatee/asr`
on Linux, `~/Library/Application Support/Shellslatee/asr` on macOS); override
with `SHELLSLATEE_ASR_DIR`. Provisioned settings persist in `asr.env` and are
loaded at engine startup.

**Settings → Transcription engine** shows the same checks live (and a
`Re-check` button), so you can see which piece is missing without a terminal.

### Step 3 — Launch

Start **Shellslatee** from the Start menu. The window opens, the app spawns
`shellslatee serve` on a random loopback port, and the title bar shows the engine
status. First launch walks you through:

1. **Add a key** — pick a provider, paste the key, hit **Test**.
2. **Point at your course** — optionally pick the folder with your videos and
   slides. The notes folder is already set by the installer; change it later
   under **Settings → Vault**.
3. **Drop a lecture** — an MP4, PPTX, or PDF. That's the fastest way to see the
   whole pipeline work.

---

## First run — five minutes

| Step | Do this | You should see |
| --- | --- | --- |
| 1 | **Settings → Provider** → paste key → **Test** | `… accepted the key — test completion ran.` |
| 2 | **Settings → Vault** → keep the installer's folder or pick another | Vault path shown; engine restarts automatically |
| 3 | **Library → Capture** → drop `lecture.mp4` or `slides.pdf` | A job appears, then a lesson with a transcript/outline |
| 4 | Open the lesson → **Study** | Flashcards and quiz generated from the source |
| 5 | **Home** → set exam date and daily minutes | Today's plan with due cards and weak concepts |
| 6 | **Ask** → "explain the light reactions like I'm behind" | Answer with clickable source chips |
| 7 | **Study → Explain back** → write the lesson yourself | Verdict, gaps, one probing question |

**Back up your keys before you reinstall Windows.** Settings → *Export keys*
copies your key file; it is **plaintext JSON** today
(`%USERPROFILE%\.config\shellslatee\desktop_keys.json`) — treat it like a
password, do not sync it, and delete the copy once it is restored. Encryption at
rest is tracked as defect D5 in [`tracking.md`](tracking.md).

---

## Install on Linux and WSL

Support level is honest about the two cases:

| Environment | Status |
| --- | --- |
| **Native Linux** (x86_64) | Fully supported — same pipeline as Windows |
| **WSL2 (Ubuntu/Debian)** | Best effort — the engine, CLI, MCP server and web UI all work; the Tauri window needs a working WSLg display |

### Native Linux

The app is distributed as a tarball with the engine wheel embedded, exactly like
the Windows build. You need Python 3.10+, a WebKit runtime, and nothing else:

```bash
# Debian / Ubuntu
sudo apt install -y python3 python3-venv python3-pip \
  libwebkit2gtk-4.1-0 libgtk-3-0

# Fedora
sudo dnf install -y python3 python3-pip webkit2gtk4.1 gtk3
```

Extract the tarball and run `./shellslatee`. On first launch **Settings → Local
engine → Install** builds a private venv at `~/.config/shellslatee/venv` and
installs the embedded wheel into it.

> **Why a venv and not `pip install --user`?** Debian 12, Ubuntu 23.04+ and
> current Fedora mark their Python as *externally managed* (PEP 668) and refuse
> `--user` installs with `error: externally-managed-environment`. The private venv
> sidesteps that cleanly and keeps your system Python untouched. If venv creation
> fails, install the venv module (`sudo apt install python3-venv`) and retry.

### WSL2

The engine side is the part that matters and it runs unmodified:

```bash
# inside WSL, from the extracted folder
python3 -m venv .venv
. .venv/bin/activate
pip install engine/            # or the wheel, if you built one
shellslatee --version
shellslatee serve --port 8765   # web UI + API on http://127.0.0.1:8765
```

Open the printed URL in your Windows browser — the API binds to loopback and
works across the WSL boundary. For the desktop window itself you need WSLg
(default on Windows 11): `echo $DISPLAY` should print a value, and
`sudo apt install libwebkit2gtk-4.1-0` must succeed before `npm run tauri dev`.

WSL quirks worth knowing:

- Keep the vault **inside** the Linux filesystem (`~/notes`), not under `/mnt/c`.
  Cross-filesystem IO is an order of magnitude slower and file watching misfires.
- `cargo` builds on `/mnt/c` are also much slower; clone to `~/src` instead.
- If the window opens blank, `WEBKIT_DISABLE_COMPOSITING_MODE=1 ./shellslatee`
  is the usual fix for a software-rendered WSLg compositor.

---

## Hunter Mode

Shellslatee has two vault modes. **Study** is the default and is exactly what it
has always been. **Hunter** turns the same vault into a scoped engagement
workspace: every network action is checked against a written scope, rate limited,
and written to a durable ledger that survives a crash or a closed laptop.

Hunter is **opt-in per vault**. A vault with no `workspace.json`, or one that says
`{"mode": "study"}`, never touches any hunting code path — the modules are
imported and immediately no-op.

### Enable it

```bash
mkdir -p ~/engagements/acme/.shellslatee
cat > ~/engagements/acme/.shellslatee/workspace.json <<'JSON'
{
  "mode": "hunter",
  "scope": {
    "allowed_domains": ["acme.example", "*.acme.example", "203.0.113.0/24"],
    "out_of_scope": ["legacy.acme.example"],
    "asset_types": ["web", "api"],
    "banned_tests": ["dos", "social-engineering"]
  },
  "rate_limit": { "requests_per_minute": 30, "concurrency": 2, "delay_ms": 500 }
}
JSON
```

Or use **Settings → Hunter mode** in the app, which validates and writes the same
file.

Scope rules, enforced in `hunter/scope.py`:

- `example.com` matches the apex **and** its subdomains.
- `*.example.com` matches subdomains only — **not** the apex.
- Matching is dot-boundary aware: `example.com` never matches `evilexample.com`.
- `out_of_scope` always wins over `allowed_domains`.
- IP literals match exactly. CIDR ranges are supported for `allowed_domains`.
- An empty or unconfigured scope is a **pass**, not a failure — a fresh vault is
  inert rather than unusable.

### What is enforced, and where

| Surface | Enforcement |
| --- | --- |
| Built-in tools (probe, plugin call) | Fail closed — they route through `hunter.gate.execute`, which checks scope, rate limit, credentials and the ledger before opening a socket |
| Plugins (`~/.shellslatee/plugins/*.py` or the vault) | Convention-checked — a plugin that opens its own sockets bypasses the gate, so plugins are reviewed before they are trusted. The shipped example plugin uses the gate |
| MCP tools | Same gate as the desktop app; there is no side door |
| CLI | Read-only verbs (`status`, `resume`, `scope`, `ledger`) never touch the network |

**Manual steps stay manual.** CAPTCHA solving and email-verification retrieval are
deliberately not automated — the ledger records them as a blocked action with a
`human_action_needed` field, and the operator completes them by hand.

State-changing actions (`exploit`, `sqlmap_run`, `brute_force`, `password_spray`,
`upload_shell`, `modify_target`, `create_account`, `send_email`, `delete_resource`)
return `APPROVAL_REQUIRED`. The operator records an approval entry in the ledger
before the action will run:

```bash
shellslatee hunt note --out ~/engagements/acme \
  --intent approve --approve-action exploit \
  --message "approved by engagement lead, ticket ACME-12"
```

### Credentials

Credential **metadata** (label, kind, username, expiry) lives in
`<vault>/.shellslatee/credentials.json`. The **secret** never touches disk:

1. OS keychain via `secret-tool` (Linux) or `security` (macOS) when available.
2. Otherwise the environment variable `SHELLSLATEE_CRED_<LABEL>` at use time.
3. Otherwise the gate refuses with a credential error and records the blocker.

`credentials.json` is in `.gitignore` and is excluded from every export and vault
share. That is not a convenience — a credential file in a shared vault is an
incident.

### Manual steps that stay manual — now with helpers

Two steps used to mean "open a browser, squint, copy six characters." They still
happen by hand, but the ledger now records them as completed instead of blocking
the whole engagement:

```bash
# CAPTCHA -> OCR. toandev/OCR-for-Captcha (public Hugging Face space) is tried
# first, then tesseract locally. The attempt is ledgered like anything else.
shellslatee hunt captcha --out ~/engagements/acme --image captcha.png

# Verification email -> throwaway inbox. Creates an address (guerrillamail first,
# then mail.tm, then 1secmail), persists it across restarts, and polls for a code.
shellslatee hunt tempmail --out ~/engagements/acme --op create
shellslatee hunt tempmail --out ~/engagements/acme --op wait --subject "verification"
```

The CAPTCHA solver only reads the picture — it never submits a form. The
throwaway inbox only creates fresh addresses — it never reads an existing
mailbox. Both route through the gate, so they land in the hunt ledger. The
handles file `<vault>/.shellslatee/tempmail.json` is gitignored; it holds a
throwaway inbox password, which is engagement material in exactly the way
`credentials.json` is.

CAPTCHA providers: `hf:toandev/OCR-for-Captcha` (default), any other public
space via `SHELLSLATEE_CAPTCHA_SPACE` / `SHELLSLATEE_CAPTCHA_EXTRA_SPACES`, and
`local` (needs `tesseract-ocr` installed).

The MCP tools `hunt_captcha` and `hunt_tempmail` expose the same two operations,
so an agent can complete the puzzle itself and log in with the code. The code
itself is returned to the caller and never written to disk.

### MCP

The MCP server adds Hunter tools **only when started against a hunter vault**.
A study vault sees the original tool list, byte for byte.

Hunter tools: `hunt_status`, `hunt_resume`, `hunt_scope_check`, `hunt_http_probe`,
`hunt_ledger`, `hunt_note`, `hunt_mark_unblocked`, `hunt_skills`, `hunt_plugins`,
`hunt_credentials`, `hunt_captcha`, `hunt_tempmail`.

**stdio** — Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "shellslatee": {
      "command": "shellslatee",
      "args": ["mcp", "--out", "/home/you/engagements/acme"]
    }
  }
}
```

`.mcp.json` for a project-scoped client (Claude Code, Cursor):

```json
{
  "mcpServers": {
    "shellslatee": {
      "command": "shellslatee",
      "args": ["mcp", "--out", "${workspaceFolder}/engagements/acme"]
    }
  }
}
```

**Streamable HTTP** — when the client wants a URL instead of a process:

```bash
shellslatee mcp --http --port 8678 --out ~/engagements/acme
```

```json
{
  "mcpServers": {
    "shellslatee": {
      "type": "http",
      "url": "http://127.0.0.1:8678/mcp"
    }
  }
}
```

Two non-negotiables on the HTTP transport: it binds to loopback by default
(`--allow-remote` is an explicit opt-in), and it rejects any request carrying a
non-local `Origin` header. That is the DNS-rebinding defence — without it, any web
page could drive a local MCP server with a `fetch`.

### Skills and plugins

```bash
# Skills: Markdown with frontmatter, loaded on demand.
~/.shellslatee/skills/<name>/SKILL.md        # global arsenal
<vault>/.shellslatee/skills/<name>/SKILL.md  # engagement-specific, shadows global

# Plugins: hot-reloadable Python, one callable per tool.
~/.shellslatee/plugins/<name>.py
<vault>/.shellslatee/plugins/<name>.py
```

A plugin exposes `TOOLS = {"plugin.<name>.<tool>": callable}`. The callable
receives `(target, params)` and should route any network work through
`hunter.gate.execute`. A broken plugin is isolated — it is reported with its
error and never takes down the others.

---

## Build from source

### Prerequisites

| Tool | Version | Notes |
| --- | --- | --- |
| Node.js | 20+ | `npm ci` fetches the Tauri CLI for your platform |
| Rust | stable, `x86_64-pc-windows-msvc` | [rustup.rs](https://rustup.rs) |
| Visual Studio Build Tools | 2022, **Desktop development with C++** | Includes MSVC + Windows SDK |
| Git | any | |

No-admin Rust install (works when you cannot run installers as admin):

```powershell
winget install --id Microsoft.VisualStudio.2022.BuildTools -e `
  --override "--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
Invoke-WebRequest https://win.rustup.rs/x86_64 -OutFile rustup-init.exe
.\rustup-init.exe -y --default-toolchain stable-x86_64-pc-windows-msvc --profile minimal
```

### Clone and build

```powershell
git clone https://github.com/Tornado-Hacker/shellslatee.git
cd shellslatee
npm ci
```

If `cargo` is not on `PATH`, use the wrapper — it loads vcvars and prepends
`%USERPROFILE%\.cargo\bin` for you:

```powershell
.\build-dev.bat check     # fast type/compile check
.\build-dev.bat dev       # run the app with hot reload
.\build-dev.bat build     # produce installers
```

Or with cargo already on `PATH`:

```powershell
npm run dev               # UI only in a browser, no Tauri bridge
npx tauri dev             # full desktop app with hot reload
.\build.ps1               # release build + installers
.\build.ps1 -DebugBuild   # debug build, faster, no bundling
```

Installers land in:

```
src-tauri/target/release/bundle/msi/Shellslatee_<version>_x64_en-US.msi
src-tauri/target/release/bundle/nsis/Shellslatee_<version>_x64-setup.exe
```

### Build the engine wheel yourself

The engine lives in its own repository. To produce the wheel the installer
expects:

```powershell
python -m pip wheel .\engine --no-deps -w dist-engine
python -m pip install --user --upgrade .\dist-engine\shellslatee_engine-0.2.1-py3-none-any.whl
```

The engine tree is vendored in `engine/`; tests run with
`python -m unittest discover -s engine/tests -t engine`.

---

## Command reference

| Command | What it does |
| --- | --- |
| `npm run dev` | Vite dev server on `:1420` — UI only, browser mode, no engine spawning |
| `npx tauri dev` | Full desktop app, hot reload, engine spawned by Rust |
| `npm run build` | Type-check (`tsc --noEmit`) then production web bundle into `dist/` |
| `npm run tauri build` | Release desktop build + MSI/NSIS installers |
| `npm run tauri info` | Toolchain versions and dependencies Tauri detects |
| `.\build.ps1` | Windows release build wrapper (installers) |
| `.\build.ps1 -DebugBuild` | Windows debug build wrapper |
| `.\build-dev.bat check` | `cargo check` with the VS environment loaded |
| `.\build-dev.bat build` | `tauri build` with the VS environment loaded |
| `.\build-dev.bat dev` | `tauri dev` with the VS environment loaded |

Engine commands (when running it directly):

| Command | What it does |
| --- | --- |
| `shellslatee serve --port 0` | Start the local API on a random free port (what the app does) |
| `shellslatee serve --port 8677` | Fixed port, useful when the browser UI needs a known origin |
| `shellslatee --help` | Engine subcommands (ingest, build, serve, …) |

Environment variables read by the desktop shell:

| Variable | Effect |
| --- | --- |
| `SHELLSLATEE_BIN` | Full path to a `shellslatee` executable — highest priority |
| `SHELLSLATEE_REPO` | Engine repo root; app runs `python -m shellslatee_engine` there |
| `SHELLSLATEE_URL` | Dev only: proxy target for the Vite dev server |

---

## Where your data lives

| What | Path |
| --- | --- |
| Notes / vault | `%USERPROFILE%\Shellslatee Notes\` — chosen in the setup wizard, changeable in **Settings → Vault** |
| Notes-folder marker | `%USERPROFILE%\.config\shellslatee\notes_dir.txt` |
| Installer log | `%USERPROFILE%\.config\shellslatee\install.log` |
| Provider keys | `%USERPROFILE%\.config\shellslatee\desktop_keys.json` |
| AI Key mirror | `%USERPROFILE%\.config\shellslatee\aikey_key` |
| App config | `%USERPROFILE%\.config\shellslatee\desktop.json` |

### Upgrading from an earlier build

Builds before the rename used a different bundle identifier, so the installer
does not upgrade in place. Uninstall the earlier app from *Apps & features*
once the new one opens correctly, then delete the leftover
`%USERPROFILE%\.config\` folder from that build if you do not want the old
key file on disk.

---

## How the engine is found

On launch, in order:

1. `SHELLSLATEE_BIN` — full path to a `shellslatee` executable.
2. `SHELLSLATEE_REPO` — repo root; the app runs `python -m shellslatee_engine` there.
3. User-script roots:
   - `%APPDATA%\Python\*\Scripts\shellslatee.exe`
   - `%LOCALAPPDATA%\Programs\Python\*\Scripts\shellslatee.exe`
   - `~/.local/bin/shellslatee`
4. `shellslatee` on `PATH`.

This is why `pip install --user` works without touching `PATH`: GUI processes
rarely inherit the user-script directory.

The app starts `shellslatee serve --port 0`, reads the loopback URL the engine
prints on stderr, proxies every API call through Rust (no CORS, no open port
to the LAN), and kills the child on exit. Saving a key restarts the engine with
the provider's environment variable set.

---

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `could not start the local engine` | Engine not installed or not discoverable | Install the wheel, or set `SHELLSLATEE_BIN` to `…\Scripts\shellslatee.exe` |
| `the engine did not report a loopback URL in time` | Engine crashed on start — usually a bad key or missing dependency | Run `shellslatee serve --port 8677` in a terminal and read the traceback |
| `engine is unreachable` after an update | Stale spawn after the port died | Settings → *Restart engine* |
| Window is blank / unstyled | WebView2 missing or outdated | Install the WebView2 evergreen runtime |
| `npm ci` fails on Windows | Postinstall scripts blocked by npm policy | `npm install --ignore-scripts` then `npx tauri --version` |
| `cargo` not recognized | Rust not on `PATH` for this shell | Use `build-dev.bat`, or add `%USERPROFILE%\.cargo\bin` |
| `link.exe not found` | MSVC environment not loaded | Run from *x64 Native Tools Command Prompt*, or use `build-dev.bat` |
| SmartScreen blocks the installer | Build is unsigned | **More info → Run anyway**, or configure a signing certificate |
| Notes folder was not created | Windows Defender *Controlled folder access* blocked `Documents` | The app falls back to `%USERPROFILE%\Shellslatee Notes`; check `install.log`, or allow Shellslatee under **Ransomware protection → Allow an app through Controlled folder access** |
| Setup never asked for a folder | You ran the MSI or a silent `/S` install | Use `Shellslatee_0.2.4_x64-setup.exe`; silent installs use the profile default by design |
| Port `1420` already in use | Another vite instance | Kill it, or set `VITE_PORT` and update `devUrl` in `tauri.conf.json` |
| Scanned PDF produces no text | PDF is images, no text layer | OCR is on the roadmap for 0.4.0; meanwhile convert with an OCR tool first |

Logs:

```powershell
# engine stderr is captured by the app; for a raw view run it directly
shellslatee serve --port 8677
# web bundle / build logs
npm run build
```

---

## Project layout

```
shellslatee/
├── index.html                 entry document
├── package.json               web side + Tauri CLI scripts
├── build.ps1                  Windows release wrapper
├── build-dev.bat              vcvars + cargo wrapper (no PATH setup needed)
├── src/
│   ├── App.tsx                splash → onboarding → connection → routed shell
│   ├── components/            sidebar, top bar, command palette, capture,
│   │                          onboarding, connection screen, markdown
│   ├── lib/                   Tauri bridge, API client, zustand store, types
│   └── pages/                 Home, Library, Note, Study, Ask, Graph, Settings
├── engine/                    vendored Python engine (0.2.1) + tests
├── scripts/dev/               ASR provisioning + dev shim (not shipped)
└── src-tauri/
    ├── Cargo.toml             crate `shellslatee-studio`
    ├── tauri.conf.json        window, bundle, identifier
    ├── capabilities/          Tauri v2 permission grants
    └── src/main.rs            engine lifecycle, key storage, API proxy
```

---

## Roadmap

| Version | Name | Focus |
| --- | --- | --- |
| 0.2.4 | **Session** | Current — setup wizard picks the notes folder; engine lifecycle, key storage, study loop |
| 0.3.0 | **Voice** | ASR provisioning on first run, engine vendored in-tree, natural-language ask + timestamp citations, licence and signing, first 10-lecture batch |
| 0.4.0 | **Recall** | Scanned-PDF OCR, concept pruning, richer slide-note extraction, explain-back rubric |
| 0.5.0 | **Reliability** | Multi-hour batches with resume/retry, cost ceiling, budget ledger |
| 0.9.0 | **Release Candidate** | Signed MSI + NSIS, upgrade path, installer QA matrix, SBOM |
| 1.0.0 | **Cockpit** | Plugin marketplace with sandboxed ABI, publishable adapter API, accessibility pass |

Measured status, defect list and exit criteria live in [`tracking.md`](tracking.md).

---

## Notes and caveats

- The shell is **not standalone** — it spawns the Python engine on launch.
  For a single-file installer, freeze the engine with PyInstaller and point
  `SHELLSLATEE_BIN` at the result.
- Installers are unsigned until certificates are configured.
- The graph view computes a force layout in the renderer; very large vaults
  (500+ lessons) take a moment to settle.
- Licence: **MIT** — see `LICENSE`.
- The engine now lives in `engine/` (0.2.1) and the installer bundles a wheel
  built from it. It was recovered from the shipped wheel because the upstream
  engine repository is not public; provenance and the fix list are in
  [`tracking.md`](tracking.md).
- Course-wide answers accept natural-language questions and return the section
  heading plus the second in the video when the heading carries a timestamp.
- Engine-side features that exist but are not yet in the UI: drills, publish,
  plugins, MCP server, watch mode, TUI.
