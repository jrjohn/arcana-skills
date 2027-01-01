# Arcana Skills for Claude Code

Enterprise-grade development skills collection for Claude Code CLI.

## Quick Installation

### macOS / Linux

#### Option 1: One-Line Install (Recommended)

```bash
curl -fsSL https://raw.githubusercontent.com/jrjohn/arcana-skills/main/install.sh | bash
```

> **Note**: Pipe mode automatically installs all skills and auto-configures settings.

#### Option 2: Clone and Install

```bash
git clone https://github.com/jrjohn/arcana-skills.git
cd arcana-skills
./install.sh
```

#### Installation Options

```bash
# Interactive — show status table + select what to install (recommended for re-runs)
./install.sh

# Reinstall ALL skills
./install.sh --all

# Update only OUTDATED installed skills
./install.sh --update

# Install only NEW skills (skip already-installed)
./install.sh --new

# Show status table only (no install)
./install.sh --list
```

The interactive mode shows a status table per skill:
- `[+] new` — not yet installed
- `[↑] update available` — installed but newer version in repo
- `[✓] up-to-date` — installed and current

Default action (Enter): install [+] + update [↑], skip [✓]. Or pick individual skills by number.

### Windows

#### Option 1: PowerShell One-Line Install (Recommended)

```powershell
iwr -useb https://raw.githubusercontent.com/jrjohn/arcana-skills/main/install.ps1 | iex
```

#### Option 2: Clone and Install

```powershell
git clone https://github.com/jrjohn/arcana-skills.git
cd arcana-skills
.\install.ps1
```

#### Installation Options

```powershell
.\install.ps1            # Interactive — status table + select what to install
.\install.ps1 -All       # Reinstall all skills
.\install.ps1 -Update    # Update only outdated installed
.\install.ps1 -New       # Install only new skills
.\install.ps1 -List      # Show status table only (no install)
```

Interactive mode shows the same status table as the bash version (`[+] new`, `[↑] update available`, `[✓] up-to-date`). Default action: install [+] + update [↑].

## Included Skills

### Development Framework Skills

| Skill | Description |
|-------|-------------|
| `arcana-ios-developer-skill` | iOS development guide based on Arcana iOS enterprise architecture (Clean Architecture, MVVM, SwiftUI) |
| `arcana-android-developer-skill` | Android development guide based on Arcana Android enterprise architecture (Jetpack Compose, Hilt DI) |
| `arcana-react-developer-skill` | React development guide based on Arcana React enterprise architecture (React 19, Offline-First) |
| `arcana-angular-developer-skill` | Angular development guide based on Arcana Angular enterprise architecture (Angular Signals) |
| `arcana-nodejs-developer-skill` | Node.js/Express development guide (gRPC-first, Prisma ORM) |
| `arcana-python-developer-skill` | Python/Flask development guide (gRPC-first, Clean Architecture) |
| `arcana-springboot-developer-skill` | Spring Boot development guide (Dual-protocol, OSGi Plugin System) |
| `arcana-windows-developer-skill` | Windows desktop development guide (WinUI 3, CRDT-based offline sync) |
| `arcana-go-developer-skill` | Go cloud development guide based on Arcana Cloud Go enterprise architecture (Clean Architecture, gRPC-first, dual-protocol) |
| `arcana-rust-developer-skill` | Rust cloud development guide based on Arcana Cloud Rust enterprise architecture (Axum/tokio, Clean Architecture, gRPC-first) |
| `arcana-vue-developer-skill` | Vue development guide based on Arcana Vue enterprise architecture (Clean Architecture, Offline-First, MVVM Input/Output/Effect) |
| `arcana-stm32-developer-skill` | STM32 embedded development guide based on Arcana STM32 enterprise architecture (HAL layering, Clean Architecture for firmware) |
| `arcana-esp32-developer-skill` | ESP32 embedded development guide based on Arcana ESP32 enterprise architecture (ESP-IDF, layered firmware, OTA/secure boot) |
| `arcana-harmonyos-developer-skill` | HarmonyOS development guide based on Arcana HarmonyOS enterprise architecture (ArkTS/ArkUI, Clean Architecture, Offline-First) |

### DevOps & Infrastructure Skills

| Skill | Description |
|-------|-------------|
| `arcana-devops-skill` | Unified CI/CD infrastructure for multi-language stacks — ships 15 language pipeline templates (Go, Rust, Node, Spring Boot, Python, .NET, Vue, React, Angular, Android, HarmonyOS, ESP32, STM32, iOS, Windows) run as Jenkins **multibranch** pipelines with JCasC, private Docker registry, SonarQube + Architecture Qube quality gates, Nexus proxy repos, Prometheus/Grafana/Loki monitoring, and versioned job-config disaster-recovery backup |
| `daily-ci-agent-skill` | Containerized Claude CLI that runs daily on a self-hosted VPS — CI/CD health checks, Renovate dependency-PR review, image-upgrade scanning, and a markdown report served via authenticated nginx |
| `arcana-ai-agent-flow-skill` | Self-service workflow monitoring platform — dual Kogito engine (BPMN role/human flows + SonataFlow automated) on one Data Index, engine-agnostic arcana-cloud-rust read-API, live Angular dashboard (multi-instance task list + SVG flow diagram with role lanes), and a task-worker that drives flows (ai→Claude/agent-task-node, jenkins→Jenkins); deploys behind Authelia, with a Jenkins red-build → BPMN-instance trigger |
| `arch-qube-skill` | Usage guide for **Architecture Qube** (`arch-qube`) — the AI-powered Architecture Quality Gate run as the fleet's "Architecture Qube" Jenkins stage. Covers running scans, the 21 rules / 14 framework profiles, fixing MVVM / Clean Architecture / layer-direction violations, two-stage AST+AI analysis, scoring, CI integration (Jenkins/SonarQube/GitHub Actions/pre-commit), and adding custom rules/profiles as YAML (no code change) |

### Design Skills

| Skill | Description |
|-------|-------------|
| `app-uiux-designer.skill` | Enterprise-grade UI/UX design expert (SRS/SDD → Batch UI Generation, Visual Style Extraction, Motion Design, Dark Mode, i18n Localization, Design Review) |

### Requirements & Documentation Skills

| Skill | Description |
|-------|-------------|
| `app-requirements-skill` | IEC 62304 compliant software requirements gathering and documentation (SRS/SDD/SWD/STP/STC/SVV/RTM with 100% traceability) |

### Utility Skills

| Skill | Description |
|-------|-------------|
| `doc-indexer-skill` | Document indexing and full-text search tool (Apache Tika + Lucene, PDF/Word/Excel/OCR support, Chinese tokenization) |
| `claude-session-archive-skill` | Permanent local SQLite FTS5 archive of every Claude Code session (`~/claude-archive/sessions.db`) — cross-session full-text recall via `csearch`, auto-ingested every 15 min via launchd, with SQLite tuning and FTS5 syntax helpers |
| `mis-management-skill` | Central MIS hub for SMB network — FortiGate threatfeed automation (auto-curate inbound attackers + nested addrgrp wrap for FG 6.2 600-member cap), NetBox-driven IP labeling, LibreNMS custom service checks, QNAP NAS ClamAV signature update proxy (legacy TLS workaround), AD LDAP queries from Linux, DNS-based AI usage tracking |
| `luminous-skill` | Luminous (靈犀) — 思辨同理對話 persona for life decisions / emotional support / critical thinking practice. Combines First Principles + Golden Circle + Eastern philosophy (Zen / Taoism / Buddhist 因明學). Switches Claude into 「先同理後梳理」 mode with 4-stage internal processing (sense → retrieve → structure → self-verify). For human-emotional / philosophical scenarios — NOT for coding/technical work. |
| `windows-ui-automation-skill` | Drive the UI of **any Windows desktop app that has no API** (ERP, Delphi/VB/PowerBuilder legacy systems, install wizards, MES/accounting/inventory apps) from Mac/Linux over **SSH + PsExec + pywinauto** — Claude "sees" via screenshots and "acts" via coordinates. Covers dynamic control location (IDs change every launch), self-drawn grids (maximize-for-fixed-coordinates), CJK input via clipboard, modal-dialog handling, ffmpeg screen recording (even-dimension fix + orphan-process guard), and 20+ battle-tested pitfalls (SSH/PsExec instability, cold-start timeouts, coordinate drift). Destructive actions stay human-gated. |
| `narrated-explainer-skill` | 有人聲旁白的解說動畫 — turn a real case into a single-file HTML explainer (architecture diagram + cards + clickable timeline) with a local AI voice: script → silent preview → record → automatic checks → publish. Voice runs on-device with Qwen3-TTS, so nothing is sent out. **macOS on Apple silicon only** |

## Uninstallation

### macOS / Linux

```bash
# Interactive uninstall
./uninstall.sh

# Uninstall all
./uninstall.sh --all
```

### Windows

```powershell
# Manual uninstall - remove skills directory
Remove-Item -Recurse -Force "$env:USERPROFILE\.claude\skills"
```

## Manual Installation

If you only want to install a specific skill, you can manually copy it:

### macOS / Linux

```bash
# Copy a single skill to Claude Code skills directory
cp -r arcana-ios-developer-skill ~/.claude/skills/
```

### Windows

```powershell
# Copy a single skill to Claude Code skills directory
Copy-Item -Recurse arcana-ios-developer-skill "$env:USERPROFILE\.claude\skills\"
```

## Directory Structure

```
arcana-skills/
├── install.sh                          # Installation script (macOS/Linux)
├── install.ps1                         # Installation script (Windows PowerShell)
├── uninstall.sh                        # Uninstallation script
├── README.md                           # This file
├── config/                             # Auto-configuration templates
│   ├── settings.template.json          # Claude Code settings (macOS/Linux)
│   ├── settings.template.windows.json  # Claude Code settings (Windows)
│   ├── CLAUDE.template.md              # CLAUDE.md template
│   ├── statusline-command.sh           # Status line script (macOS/Linux)
│   ├── statusline-command.ps1          # Status line script (Windows)
│   └── hooks/                          # Hook scripts
│       ├── validate-ui-flow.sh         # (macOS/Linux)
│       └── validate-ui-flow.ps1        # (Windows)
├── arcana-ios-developer-skill/
├── arcana-android-developer-skill/
├── arcana-angular-developer-skill/
├── arcana-react-developer-skill/
├── arcana-nodejs-developer-skill/
├── arcana-python-developer-skill/
├── arcana-springboot-developer-skill/
├── arcana-windows-developer-skill/
├── app-requirements-skill/
├── app-uiux-designer.skill/
├── doc-indexer-skill/
├── claude-session-archive-skill/
├── mis-management-skill/
├── windows-ui-automation-skill/
└── narrated-explainer-skill/
```

## System Requirements

- **macOS / Linux**: Bash, Git, curl, rsync
- **Windows**: PowerShell 5.1+ or PowerShell Core, Git
- Claude Code CLI (`npm install -g @anthropic-ai/claude-code`)
- Node.js 18+ (required for some skills)
- Java 17+ (required for doc-indexer-skill)
- jq (optional, for settings auto-configuration on macOS/Linux)

## Verify Installation

After installation, start Claude Code and ask:

```
What Skills are available?
```

Or use a specific skill:

```
Use arcana-ios-developer-skill to help me create a new iOS project
```

## Update Skills

> **Note:** The installer automatically removes old skill versions before reinstalling, ensuring a clean update.

### macOS / Linux

#### Option 1: One-Line Update (Recommended)

If you used the one-line install method, simply run the same command again to update:

```bash
curl -fsSL https://raw.githubusercontent.com/jrjohn/arcana-skills/main/install.sh | bash
```

#### Option 2: Update from Cloned Repository

If you cloned the repository:

```bash
cd arcana-skills
git pull
./install.sh --all
```

### Windows

#### Option 1: One-Line Update (Recommended)

```powershell
iwr -useb https://raw.githubusercontent.com/jrjohn/arcana-skills/main/install.ps1 | iex
```

#### Option 2: Update from Cloned Repository

**PowerShell:**
```powershell
cd arcana-skills
git pull
.\install.ps1 -All
```

**Command Prompt (cmd.exe):**
```cmd
cd arcana-skills
git pull
install.bat -All
```

## License

MIT License

## Contributing

Pull requests and issues are welcome!
