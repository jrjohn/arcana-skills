#!/bin/bash
#
# Arcana Skills Installer for Claude Code
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/jrjohn/arcana-skills/main/install.sh | bash
#
# Or clone and run locally:
#   git clone https://github.com/jrjohn/arcana-skills.git
#   cd arcana-skills
#   ./install.sh
#

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuration
REPO_URL="https://github.com/jrjohn/arcana-skills.git"
SKILLS_DIR="$HOME/.claude/skills"
TEMP_DIR=$(mktemp -d)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Skills to install
SKILLS=(
    "arcana-ios-developer-skill"
    "arcana-android-developer-skill"
    "arcana-react-developer-skill"
    "arcana-angular-developer-skill"
    "arcana-nodejs-developer-skill"
    "arcana-python-developer-skill"
    "arcana-springboot-developer-skill"
    "arcana-windows-developer-skill"
    "arcana-go-developer-skill"
    "arcana-rust-developer-skill"
    "arcana-vue-developer-skill"
    "arcana-stm32-developer-skill"
    "arcana-esp32-developer-skill"
    "arcana-harmonyos-developer-skill"
    "app-requirements-skill"
    "app-uiux-designer.skill"
    "doc-indexer-skill"
    "claude-session-archive-skill"
    "mis-management-skill"
    "luminous-skill"
    "daily-ci-agent-skill"
    "arcana-devops-skill"
    "arcana-ai-agent-flow-skill"
    "arch-qube-skill"
    "windows-ui-automation-skill"
    "narrated-explainer-skill"
)

# Skills renamed to the arcana-* prefix (2026-06). On install we remove any
# old-named copy from ~/.claude/skills so users don't end up with duplicates.
LEGACY_RENAMED_SKILLS=(
    "ios-developer-skill"
    "android-developer-skill"
    "react-developer-skill"
    "angular-developer-skill"
    "nodejs-developer-skill"
    "python-developer-skill"
    "springboot-developer-skill"
    "windows-developer-skill"
    "go-developer-skill"
    "rust-developer-skill"
    "vue-developer-skill"
    "stm32-developer-skill"
    "esp32-developer-skill"
    "harmonyos-developer-skill"
)

# Config paths
CLAUDE_DIR="$HOME/.claude"
USER_SETTINGS="$CLAUDE_DIR/settings.json"
USER_CLAUDE_MD="$CLAUDE_DIR/CLAUDE.md"
HOOKS_DIR="$CLAUDE_DIR/hooks"

# Per-install tracking: which skills installed, version, timestamp
INSTALL_RECORD="$SKILLS_DIR/.arcana-install.json"

# Print banner
print_banner() {
    echo -e "${BLUE}"
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║                                                              ║"
    echo "║              Arcana Skills Installer                         ║"
    echo "║              for Claude Code                                 ║"
    echo "║                                                              ║"
    echo "╚══════════════════════════════════════════════════════════════╝"
    echo -e "${NC}"
}

# Print message with color
info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Install Node.js
install_nodejs() {
    info "Installing Node.js..."
    case "$(uname -s)" in
        Darwin*)
            if command -v brew &> /dev/null; then
                info "Using Homebrew to install Node.js..."
                brew install node
            else
                error "Homebrew not found. Please install Node.js manually."
                info "Install Homebrew: /bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
                info "Or download Node.js from: https://nodejs.org/"
                exit 1
            fi
            ;;
        Linux*)
            if command -v apt-get &> /dev/null; then
                info "Using apt to install Node.js..."
                curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash -
                sudo apt-get install -y nodejs
            elif command -v yum &> /dev/null; then
                info "Using yum to install Node.js..."
                curl -fsSL https://rpm.nodesource.com/setup_lts.x | sudo bash -
                sudo yum install -y nodejs
            elif command -v pacman &> /dev/null; then
                info "Using pacman to install Node.js..."
                sudo pacman -S nodejs npm
            else
                error "Package manager not found. Please install Node.js manually."
                info "Install from: https://nodejs.org/"
                exit 1
            fi
            ;;
        *)
            error "Unsupported OS. Please install Node.js manually."
            info "Install from: https://nodejs.org/"
            exit 1
            ;;
    esac

    # Verify installation
    if command -v node &> /dev/null; then
        success "Node.js installed successfully: $(node --version)"
    else
        error "Node.js installation failed."
        exit 1
    fi
}

# Install Claude Code CLI
install_claude_cli() {
    info "Installing Claude Code CLI..."
    npm install -g @anthropic-ai/claude-code

    # Verify installation
    if command -v claude &> /dev/null; then
        success "Claude Code CLI installed successfully"
    else
        error "Claude Code CLI installation failed."
        info "Try running: sudo npm install -g @anthropic-ai/claude-code"
        exit 1
    fi
}

# Check prerequisites
check_prerequisites() {
    info "Checking prerequisites..."

    # Check if git is installed
    if ! command -v git &> /dev/null; then
        error "git is not installed. Please install git first."
        exit 1
    fi

    # Check if rsync is installed (required for copying skills)
    if ! command -v rsync &> /dev/null; then
        error "rsync is not installed. Please install rsync first."
        case "$(uname -s)" in
            Linux*)
                info "Install via: sudo apt install rsync (Debian/Ubuntu)"
                info "         or: sudo yum install rsync (RHEL/CentOS)"
                ;;
            Darwin*)
                info "Install via: brew install rsync"
                ;;
        esac
        exit 1
    fi

    # Check if Node.js is installed (required)
    if ! command -v node &> /dev/null; then
        warn "Node.js is not installed."
        if [ -t 0 ]; then
            read -p "  Install Node.js automatically? (Y/n) " -n 1 -r
            echo
        else
            info "  Auto-installing Node.js (pipe mode)..."
            REPLY="y"
        fi
        if [[ ! $REPLY =~ ^[Nn]$ ]]; then
            install_nodejs
        else
            error "Node.js is required. Please install it manually."
            info "Install from: https://nodejs.org/"
            exit 1
        fi
    fi

    # Check if Claude Code is installed (required)
    if ! command -v claude &> /dev/null; then
        warn "Claude Code CLI not found."
        if [ -t 0 ]; then
            read -p "  Install Claude Code CLI automatically? (Y/n) " -n 1 -r
            echo
        else
            info "  Auto-installing Claude Code CLI (pipe mode)..."
            REPLY="y"
        fi
        if [[ ! $REPLY =~ ^[Nn]$ ]]; then
            install_claude_cli
        else
            error "Claude Code CLI is required. Please install it manually."
            info "Install: npm install -g @anthropic-ai/claude-code"
            exit 1
        fi
    fi

    success "Prerequisites check passed"
}

# Check and install jq if needed (for JSON merging)
ensure_jq() {
    if command -v jq &> /dev/null; then
        return 0
    fi

    warn "jq is not installed (needed for settings merge)."
    if [ -t 0 ]; then
        read -p "  Install jq automatically? (Y/n) " -n 1 -r
        echo
    else
        info "  Auto-installing jq (pipe mode)..."
        REPLY="y"
    fi

    if [[ $REPLY =~ ^[Nn]$ ]]; then
        warn "Skipping settings.json merge (jq not available)"
        return 1
    fi

    info "Installing jq..."
    case "$(uname -s)" in
        Darwin*)
            if command -v brew &> /dev/null; then
                brew install jq
            else
                error "Homebrew not found. Please install jq manually: brew install jq"
                return 1
            fi
            ;;
        Linux*)
            if command -v apt-get &> /dev/null; then
                sudo apt-get install -y jq
            elif command -v yum &> /dev/null; then
                sudo yum install -y jq
            elif command -v pacman &> /dev/null; then
                sudo pacman -S jq
            else
                error "Package manager not found. Please install jq manually."
                return 1
            fi
            ;;
        *)
            error "Unsupported OS. Please install jq manually."
            return 1
            ;;
    esac

    if command -v jq &> /dev/null; then
        success "jq installed successfully"
        return 0
    else
        error "jq installation failed"
        return 1
    fi
}

# Generate skill permissions JSON array from SKILLS array
generate_skill_permissions() {
    local permissions=""
    for skill in "${SKILLS[@]}"; do
        if [ -n "$permissions" ]; then
            permissions="$permissions,"
        fi
        permissions="$permissions\"Skill($skill)\""
    done
    echo "[$permissions]"
}

# Merge settings.json
merge_settings() {
    local template_settings="$SCRIPT_DIR/config/settings.template.json"

    if [ ! -f "$template_settings" ]; then
        warn "settings.template.json not found, skipping settings merge"
        return 0
    fi

    # Ensure jq is available
    if ! ensure_jq; then
        return 0
    fi

    info "Merging settings.json..."

    # Generate dynamic skill permissions from SKILLS array
    local skill_perms
    skill_perms=$(generate_skill_permissions)

    # Create enriched template with dynamic skill permissions
    local enriched_template
    enriched_template=$(jq --argjson skills "$skill_perms" '
        .permissions.allow = (.permissions.allow + $skills | unique)
    ' "$template_settings")

    # Create user settings if not exists
    if [ ! -f "$USER_SETTINGS" ]; then
        info "  Creating new settings.json"
        echo "$enriched_template" > "$USER_SETTINGS"
        success "Settings configured"
        return 0
    fi

    # Backup existing settings
    cp "$USER_SETTINGS" "$USER_SETTINGS.backup"
    info "  Backed up existing settings to settings.json.backup"

    # Deep merge using jq (preserves user's existing settings while adding new ones)
    echo "$enriched_template" | jq -s '
        def deep_merge(a; b):
            a as $a | b as $b |
            if ($a | type) == "object" and ($b | type) == "object" then
                ($a | keys) + ($b | keys) | unique |
                map({(.): deep_merge($a[.]; $b[.])}) | add
            elif $b == null then $a
            else $b
            end;
        deep_merge(.[0]; .[1])
    ' "$USER_SETTINGS.backup" - > "$USER_SETTINGS.tmp"

    if [ -s "$USER_SETTINGS.tmp" ]; then
        mv "$USER_SETTINGS.tmp" "$USER_SETTINGS"
        success "Settings merged successfully"
    else
        error "Settings merge failed, restoring backup"
        mv "$USER_SETTINGS.backup" "$USER_SETTINGS"
        rm -f "$USER_SETTINGS.tmp"
    fi
}

# Merge CLAUDE.md
merge_claude_md() {
    local template_claude_md="$SCRIPT_DIR/config/CLAUDE.template.md"
    local marker="# Arcana Skills Configuration"

    if [ ! -f "$template_claude_md" ]; then
        warn "CLAUDE.template.md not found, skipping CLAUDE.md merge"
        return 0
    fi

    info "Configuring CLAUDE.md..."

    # Create user CLAUDE.md if not exists
    if [ ! -f "$USER_CLAUDE_MD" ]; then
        info "  Creating new CLAUDE.md"
        cp "$template_claude_md" "$USER_CLAUDE_MD"
        success "CLAUDE.md configured"
        return 0
    fi

    # Check if already contains our config
    if grep -q "$marker" "$USER_CLAUDE_MD" 2>/dev/null; then
        info "  CLAUDE.md already contains Arcana Skills config"

        # In pipe mode, auto-update; otherwise ask
        if [ -t 0 ]; then
            read -p "  Update existing Arcana Skills config? (y/N) " -n 1 -r
            echo
        else
            info "  Auto-updating config (pipe mode)..."
            REPLY="y"
        fi
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            info "  Keeping existing config"
            return 0
        fi

        # Remove old config and add new
        info "  Updating Arcana Skills config..."
        # Use portable sed syntax for both macOS (BSD) and Linux (GNU)
        if [[ "$(uname -s)" == "Darwin" ]]; then
            # macOS BSD sed requires separate -i and backup extension
            sed -i '' "/$marker/,/# End Arcana Skills/d" "$USER_CLAUDE_MD"
        else
            # Linux GNU sed
            sed -i "/$marker/,/# End Arcana Skills/d" "$USER_CLAUDE_MD"
        fi
    fi

    # Append template to user's CLAUDE.md
    echo "" >> "$USER_CLAUDE_MD"
    cat "$template_claude_md" >> "$USER_CLAUDE_MD"
    success "CLAUDE.md updated"
}

# Install hooks
install_hooks() {
    local hooks_source="$SCRIPT_DIR/config/hooks"

    if [ ! -d "$hooks_source" ]; then
        return 0
    fi

    info "Installing hooks..."
    mkdir -p "$HOOKS_DIR"

    # Copy shell hook scripts
    for hook_file in "$hooks_source"/*.sh; do
        if [ -f "$hook_file" ]; then
            local filename=$(basename "$hook_file")
            cp "$hook_file" "$HOOKS_DIR/$filename"
            chmod +x "$HOOKS_DIR/$filename"
            info "  Installed hook: $filename"
        fi
    done

    # Copy Node.js hook scripts (cross-platform)
    for hook_file in "$hooks_source"/*.js; do
        if [ -f "$hook_file" ]; then
            local filename=$(basename "$hook_file")
            cp "$hook_file" "$HOOKS_DIR/$filename"
            chmod +x "$HOOKS_DIR/$filename"
            info "  Installed hook: $filename"
        fi
    done

    # Also install statusline command if exists
    if [ -f "$SCRIPT_DIR/config/statusline-command.sh" ]; then
        cp "$SCRIPT_DIR/config/statusline-command.sh" "$CLAUDE_DIR/statusline-command.sh"
        chmod +x "$CLAUDE_DIR/statusline-command.sh"
        info "  Installed statusline command"
    fi

    success "Hooks installed"
}

# Install shared tools (Puppeteer, etc.)
install_shared_tools() {
    local tools_dir="$CLAUDE_DIR/tools"

    info "Installing shared tools (Puppeteer)..."
    mkdir -p "$tools_dir"

    # Create package.json for shared tools
    cat > "$tools_dir/package.json" << 'EOF'
{
  "name": "claude-shared-tools",
  "version": "1.0.0",
  "description": "Shared tools for Claude Code skills",
  "dependencies": {
    "puppeteer": "^23.0.0"
  }
}
EOF

    # Install npm dependencies
    info "  Installing Puppeteer (this may take a moment)..."
    local npm_output
    local npm_exit_code

    # Run npm install and capture output
    npm_output=$(cd "$tools_dir" && npm install 2>&1)
    npm_exit_code=$?

    if [ $npm_exit_code -eq 0 ] && [ -d "$tools_dir/node_modules/puppeteer" ]; then
        success "Shared tools installed"
    elif [ -d "$tools_dir/node_modules/puppeteer" ]; then
        # Puppeteer exists but npm had warnings
        success "Shared tools installed (with warnings)"
    else
        warn "Puppeteer installation failed"
        if [ -n "$npm_output" ]; then
            echo ""
            echo -e "${YELLOW}npm output:${NC}"
            echo "$npm_output"
        fi
        echo ""
        info "Please run manually:"
        info "  cd $tools_dir"
        info "  npm install"
    fi
}

# Create skills directory if not exists
ensure_skills_dir() {
    if [ ! -d "$SKILLS_DIR" ]; then
        info "Creating skills directory: $SKILLS_DIR"
        mkdir -p "$SKILLS_DIR"
    fi
}

# Remove pre-rename (un-prefixed) developer skills so the arcana-* versions
# don't end up duplicated alongside their old selves. Idempotent.
migrate_legacy_skills() {
    local migrated=0
    for old in "${LEGACY_RENAMED_SKILLS[@]}"; do
        if [ -d "$SKILLS_DIR/$old" ]; then
            info "Migrating renamed skill: removing legacy $old (now arcana-$old)"
            rm -rf "$SKILLS_DIR/$old"
            migrated=1
        fi
    done
    [ "$migrated" = "1" ] && success "Legacy un-prefixed developer skills cleaned up."
    return 0
}

# Detect if running from cloned repo or via curl
detect_source() {
    if [ -f "$SCRIPT_DIR/arcana-ios-developer-skill/SKILL.md" ]; then
        echo "local"
    else
        echo "remote"
    fi
}

# Clone repository
clone_repo() {
    info "Cloning repository from $REPO_URL..."
    git clone --depth 1 "$REPO_URL" "$TEMP_DIR/arcana-skills"
    SCRIPT_DIR="$TEMP_DIR/arcana-skills"
}

# === Version detection + install tracking ===

# Read VERSION file from a skill folder; default "0.0.0" if missing
get_skill_version() {
    local skill_path=$1
    if [ -f "$skill_path/VERSION" ]; then
        cat "$skill_path/VERSION" | tr -d '[:space:]'
    else
        echo "0.0.0"
    fi
}

# Read installed version from tracking file; empty if not installed
get_installed_version() {
    local skill=$1
    if [ ! -f "$INSTALL_RECORD" ]; then
        return
    fi
    if command -v jq &> /dev/null; then
        jq -r --arg s "$skill" '.[$s].version // ""' "$INSTALL_RECORD" 2>/dev/null
    fi
}

# Compare two semver-ish version strings.
# Returns: 0 = equal, 1 = a > b, 2 = a < b
version_compare() {
    local a=$1 b=$2
    if [ "$a" = "$b" ]; then return 0; fi
    local first=$(printf '%s\n%s\n' "$a" "$b" | sort -V | head -1)
    if [ "$first" = "$a" ]; then return 2; else return 1; fi
}

# Get status for a skill: NEW | UP_TO_DATE | UPDATE_AVAILABLE | NOT_IN_REPO
get_skill_status() {
    local skill=$1
    local source_path="$SCRIPT_DIR/$skill"
    if [ ! -d "$source_path" ]; then
        echo "NOT_IN_REPO"
        return
    fi
    local repo_ver=$(get_skill_version "$source_path")
    local installed=$(get_installed_version "$skill")
    if [ -z "$installed" ] && [ ! -d "$SKILLS_DIR/$skill" ]; then
        echo "NEW"
    elif [ -z "$installed" ] && [ -d "$SKILLS_DIR/$skill" ]; then
        # Installed but no record (legacy install before this versioning system)
        echo "UPDATE_AVAILABLE"
    else
        version_compare "$repo_ver" "$installed"
        local rc=$?
        case $rc in
            1) echo "UPDATE_AVAILABLE" ;;
            *) echo "UP_TO_DATE" ;;
        esac
    fi
}

# Record a successful install in tracking file
record_install() {
    local skill=$1
    local version=$2
    local timestamp=$(date -Iseconds 2>/dev/null || date +%Y-%m-%dT%H:%M:%S)

    if ! command -v jq &> /dev/null; then
        return 0  # silently skip if no jq
    fi

    if [ ! -f "$INSTALL_RECORD" ]; then
        echo "{}" > "$INSTALL_RECORD"
    fi

    local tmp=$(mktemp)
    jq --arg s "$skill" --arg v "$version" --arg t "$timestamp" \
       '.[$s] = {"version": $v, "installed_at": $t}' \
       "$INSTALL_RECORD" > "$tmp" && mv "$tmp" "$INSTALL_RECORD"
}

# Print status table for all skills
print_status_table() {
    echo ""
    info "Skill installation status:"
    echo ""
    printf "  %-4s %-22s %-36s %-10s %-10s\n" "#" "Status" "Skill" "Repo" "Installed"
    printf "  %s\n" "─────────────────────────────────────────────────────────────────────────────────"

    local i=1
    local stats_new=0 stats_update=0 stats_uptodate=0
    for skill in "${SKILLS[@]}"; do
        local source_path="$SCRIPT_DIR/$skill"
        local repo_ver="-"
        if [ -d "$source_path" ]; then
            repo_ver=$(get_skill_version "$source_path")
        fi
        local installed=$(get_installed_version "$skill")
        if [ -z "$installed" ]; then installed="-"; fi
        local status=$(get_skill_status "$skill")

        local marker=""
        case "$status" in
            NEW)              marker="${BLUE}[+] new${NC}              " ; stats_new=$((stats_new + 1)) ;;
            UPDATE_AVAILABLE) marker="${YELLOW}[↑] update available${NC}"; stats_update=$((stats_update + 1)) ;;
            UP_TO_DATE)       marker="${GREEN}[✓] up-to-date${NC}      " ; stats_uptodate=$((stats_uptodate + 1)) ;;
            NOT_IN_REPO)      marker="${RED}[!] missing in repo${NC}   " ;;
        esac

        printf "  %-4s %b %-36s %-10s %-10s\n" "$i)" "$marker" "$skill" "$repo_ver" "$installed"
        ((i++))
    done
    echo ""
    info "Summary: $stats_new new, $stats_update update available, $stats_uptodate up-to-date"
    echo ""
}

# Status-aware interactive selector
select_with_status() {
    print_status_table

    echo "  Action options:"
    echo "    [Enter]  Install [+] new + update [↑] outdated  (recommended)"
    echo "    a        Reinstall ALL skills"
    echo "    n        Install only [+] new skills"
    echo "    u        Update only [↑] outdated skills"
    echo "    s        Select specific skill numbers (comma-separated)"
    echo "    q        Quit"
    echo ""
    read -p "  > " -r selection

    case "$selection" in
        ""|"y"|"Y")
            for skill in "${SKILLS[@]}"; do
                local status=$(get_skill_status "$skill")
                if [ "$status" = "NEW" ] || [ "$status" = "UPDATE_AVAILABLE" ]; then
                    install_skill "$skill"
                fi
            done
            ;;
        a|A)
            install_all_skills
            ;;
        n|N)
            for skill in "${SKILLS[@]}"; do
                if [ "$(get_skill_status "$skill")" = "NEW" ]; then
                    install_skill "$skill"
                fi
            done
            ;;
        u|U)
            for skill in "${SKILLS[@]}"; do
                if [ "$(get_skill_status "$skill")" = "UPDATE_AVAILABLE" ]; then
                    install_skill "$skill"
                fi
            done
            ;;
        s|S)
            echo ""
            read -p "  Enter skill numbers (comma-separated): " nums
            IFS=',' read -ra SELECTED <<< "$nums"
            for idx in "${SELECTED[@]}"; do
                idx=$(echo "$idx" | tr -d ' ')
                if [[ "$idx" =~ ^[0-9]+$ ]] && [ "$idx" -ge 1 ] && [ "$idx" -le "${#SKILLS[@]}" ]; then
                    install_skill "${SKILLS[$((idx-1))]}"
                fi
            done
            ;;
        q|Q)
            info "Cancelled"
            exit 0
            ;;
        *)
            warn "Unknown option: $selection — try Enter, a, n, u, s, or q"
            exit 1
            ;;
    esac
}

# Merge skill-specific CLAUDE.md into user's CLAUDE.md
merge_skill_claude_md() {
    local skill_name=$1
    local skill_claude_md="$SKILLS_DIR/$skill_name/CLAUDE.md"
    local marker_start="# Skill: $skill_name"
    local marker_end="# End Skill: $skill_name"

    if [ ! -f "$skill_claude_md" ]; then
        return 0
    fi

    info "  Merging CLAUDE.md for $skill_name..."

    # Create user CLAUDE.md if not exists
    if [ ! -f "$USER_CLAUDE_MD" ]; then
        echo "" > "$USER_CLAUDE_MD"
    fi

    # Check if already contains this skill's config
    if grep -q "$marker_start" "$USER_CLAUDE_MD" 2>/dev/null; then
        # Remove old skill config
        if [[ "$(uname -s)" == "Darwin" ]]; then
            sed -i '' "/$marker_start/,/$marker_end/d" "$USER_CLAUDE_MD"
        else
            sed -i "/$marker_start/,/$marker_end/d" "$USER_CLAUDE_MD"
        fi
    fi

    # Append skill CLAUDE.md with markers
    {
        echo ""
        echo "$marker_start"
        cat "$skill_claude_md"
        echo ""
        echo "$marker_end"
    } >> "$USER_CLAUDE_MD"

    success "  CLAUDE.md merged for $skill_name"
}

# Install a single skill
install_skill() {
    local skill_name=$1
    local source_path="$SCRIPT_DIR/$skill_name"
    local target_path="$SKILLS_DIR/$skill_name"

    if [ ! -d "$source_path" ]; then
        warn "Skill not found: $skill_name (skipping)"
        return 0
    fi

    # Auto-remove old skill if exists (for clean reinstall)
    if [ -d "$target_path" ]; then
        info "Removing old version: $skill_name"
        rm -rf "$target_path"
    fi

    # Copy skill (excluding node_modules, .git, etc.)
    info "Installing: $skill_name"
    mkdir -p "$target_path"

    rsync -av --exclude='node_modules' \
              --exclude='.git' \
              --exclude='.DS_Store' \
              --exclude='*.log' \
              "$source_path/" "$target_path/"

    # Install npm dependencies if package.json exists
    if [ -f "$target_path/package.json" ]; then
        info "  Installing npm dependencies for $skill_name..."
        (cd "$target_path" && npm install --silent)
    fi

    # Merge skill-specific CLAUDE.md if exists
    merge_skill_claude_md "$skill_name"

    # Record install with version
    local version
    version=$(get_skill_version "$source_path")
    record_install "$skill_name" "$version"

    success "Installed: $skill_name ($version)"
}

# Install all skills
install_all_skills() {
    info "Installing ${#SKILLS[@]} skills..."
    echo ""

    for skill in "${SKILLS[@]}"; do
        install_skill "$skill"
    done
}

# Interactive skill selection
select_skills() {
    echo ""
    info "Available skills:"
    echo ""

    local i=1
    for skill in "${SKILLS[@]}"; do
        echo "  $i) $skill"
        ((i++))
    done

    echo ""
    echo "  a) Install all skills"
    echo "  q) Quit"
    echo ""

    read -p "Enter skill numbers (comma-separated) or 'a' for all: " selection

    if [ "$selection" = "q" ]; then
        info "Installation cancelled"
        exit 0
    fi

    if [ "$selection" = "a" ]; then
        install_all_skills
        return
    fi

    # Parse comma-separated selection
    IFS=',' read -ra SELECTED <<< "$selection"
    for idx in "${SELECTED[@]}"; do
        idx=$(echo "$idx" | tr -d ' ')
        if [[ "$idx" =~ ^[0-9]+$ ]] && [ "$idx" -ge 1 ] && [ "$idx" -le "${#SKILLS[@]}" ]; then
            install_skill "${SKILLS[$((idx-1))]}"
        else
            warn "Invalid selection: $idx"
        fi
    done
}

# Cleanup
cleanup() {
    if [ -d "$TEMP_DIR" ]; then
        rm -rf "$TEMP_DIR"
    fi
}

# Print completion message
print_completion() {
    echo ""
    echo -e "${GREEN}╔══════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${GREEN}║                                                              ║${NC}"
    echo -e "${GREEN}║              Installation Complete!                          ║${NC}"
    echo -e "${GREEN}║                                                              ║${NC}"
    echo -e "${GREEN}╚══════════════════════════════════════════════════════════════╝${NC}"
    echo ""
    info "Skills installed to: $SKILLS_DIR"
    echo ""
    info "To verify installation, run Claude Code and ask:"
    echo "  'What Skills are available?'"
    echo ""
}

# Main
main() {
    print_banner

    # Parse arguments
    local install_mode="interactive"
    while [[ $# -gt 0 ]]; do
        case $1 in
            --all|-a)
                install_mode="all"
                shift
                ;;
            --update|-u)
                install_mode="update"
                shift
                ;;
            --new|-n)
                install_mode="new"
                shift
                ;;
            --list|-l)
                install_mode="list"
                shift
                ;;
            --help|-h)
                echo "Usage: $0 [OPTIONS]"
                echo ""
                echo "Options:"
                echo "  (no flag)     Interactive — show status table, select what to install"
                echo "  -a, --all     Reinstall ALL skills"
                echo "  -u, --update  Update only skills with newer version available"
                echo "  -n, --new     Install only skills not yet present"
                echo "  -l, --list    Show status table only (no install)"
                echo "  -h, --help    Show this help"
                echo ""
                echo "Pipe mode (curl | bash) defaults to --all."
                exit 0
                ;;
            *)
                error "Unknown option: $1 — try --help"
                exit 1
                ;;
        esac
    done

    # Auto-detect pipe mode (curl | bash) - stdin is not a terminal
    if [ "$install_mode" = "interactive" ] && [ ! -t 0 ]; then
        info "Detected pipe mode (curl | bash), installing all skills..."
        install_mode="all"
    fi

    check_prerequisites
    ensure_skills_dir
    migrate_legacy_skills
    ensure_jq >/dev/null 2>&1 || true   # quiet pre-warm; OK if not installed

    # Detect source and clone if needed
    local source
    source=$(detect_source)
    if [ "$source" = "remote" ]; then
        clone_repo
    fi

    # Dispatch by mode
    case "$install_mode" in
        all)
            install_all_skills
            ;;
        new)
            info "Installing only NEW skills (not yet present)..."
            local count=0
            for skill in "${SKILLS[@]}"; do
                if [ "$(get_skill_status "$skill")" = "NEW" ]; then
                    install_skill "$skill"
                    count=$((count + 1))
                fi
            done
            if [ "$count" = "0" ]; then info "No new skills to install — all are already present."; fi
            ;;
        update)
            info "Updating only OUTDATED skills..."
            local count=0
            for skill in "${SKILLS[@]}"; do
                if [ "$(get_skill_status "$skill")" = "UPDATE_AVAILABLE" ]; then
                    install_skill "$skill"
                    count=$((count + 1))
                fi
            done
            if [ "$count" = "0" ]; then info "All installed skills are up-to-date."; fi
            ;;
        list)
            print_status_table
            cleanup
            exit 0
            ;;
        interactive|*)
            select_with_status
            ;;
    esac

    # Configure settings and hooks
    echo ""
    info "Configuring Claude Code settings..."
    merge_settings
    merge_claude_md
    install_hooks
    install_shared_tools

    cleanup
    print_completion
}

# Trap cleanup on exit
trap cleanup EXIT

# Run main
main "$@"
