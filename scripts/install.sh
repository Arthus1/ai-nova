#!/usr/bin/env bash
# Interactive, idempotent installer for a fresh Linux machine (Fedora first). Run it from the repo:
#   scripts/install.sh [--yes] [--notes existing:PATH|starter:PATH|none] [--ollama yes|no]
#                      [--services yes|no] [--linger yes|no] [--agents opencode,claude,codex,cursor|none]
#                      [--home yes|no] [--kitchen yes|no]
#                      [--wsl-keepalive yes|no] [--wsl-voice yes|no] [--wsl-mic-hold yes|no]   (only asked on WSL)
# Every question shows what it is for and a default. A flag answers its question without asking;
# --yes takes the default for every question left. A re-run skips what is done and only fills
# nova.toml keys that are unset. git, uv and node are the user's to install, never installed here. Coding
# agents are installed only after a yes for each one (--agents answers those questions); never with sudo.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"
conf_dir="$HOME/.config/nova"
conf="$conf_dir/nova.toml"
helper="$repo/scripts/install_config.py"

yes=0 notes="" ollama_answer="" services="" linger="" agents_answer="" home_answer="" kitchen_answer=""
wsl_keepalive="" wsl_voice="" wsl_mic_hold=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) yes=1 ;;
    --notes) notes="${2:?--notes needs a value}"; shift ;;
    --ollama) ollama_answer="${2:?--ollama needs yes or no}"; shift ;;
    --services) services="${2:?--services needs yes or no}"; shift ;;
    --linger) linger="${2:?--linger needs yes or no}"; shift ;;
    --home) home_answer="${2:?--home needs yes or no}"; shift ;;
    --kitchen) kitchen_answer="${2:?--kitchen needs yes or no}"; shift ;;
    --wsl-keepalive) wsl_keepalive="${2:?--wsl-keepalive needs yes or no}"; shift ;;
    --wsl-voice) wsl_voice="${2:?--wsl-voice needs yes or no}"; shift ;;
    --wsl-mic-hold) wsl_mic_hold="${2:?--wsl-mic-hold needs yes or no}"; shift ;;
    --agents) agents_answer="${2:?--agents needs a list (opencode,claude,codex,cursor) or none}"; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ -n "$agents_answer" ] && [ "$agents_answer" != none ]; then
  IFS=, read -r -a listed <<<"$agents_answer"
  for name in "${listed[@]}"; do
    case "$name" in opencode|claude|codex|cursor) ;; *) echo "unknown agent: $name (use opencode, claude, codex, cursor or none)" >&2; exit 2 ;; esac
  done
fi

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }

# ask VAR "explanation" "question" default [sudo]  -- VAR already set (by a flag) is kept; else --yes or Enter takes
# the default. Without a terminal and without --yes nobody can answer, so a question marked "sudo" (it would run
# sudo) defaults to no: the command is printed instead.
ask() {
  local var="$1" why="$2" question="$3" default="$4" risky="${5:-}" reply=""
  if [ -n "${!var}" ]; then return; fi
  say "$why"
  if [ "$yes" = 1 ]; then printf -v "$var" '%s' "$default"; return; fi
  if [ ! -t 0 ]; then
    [ -n "$risky" ] && default=no
    printf -v "$var" '%s' "$default"; return
  fi
  read -r -p "$question [$default] " reply || true
  printf -v "$var" '%s' "${reply:-$default}"
}

yesno() { [ "$1" = yes ] || [ "$1" = y ]; }
# set_conf SECTION KEY [--list] VALUE...  -- raw values; the helper encodes them as TOML
set_conf() { uv run python "$helper" set "$conf" "$@" >/dev/null; }

was_running=""
systemctl --user is-active --quiet nova 2>/dev/null && was_running=1

# 1. prerequisites -----------------------------------------------------------------------------------
step "Prerequisites"
missing=()
# awk is checked too: the Fedora WSL image has none, and the memory read below would fall back to 0 GB and
# silently pick the smallest model.
for tool in git uv node npm curl awk; do command -v "$tool" >/dev/null 2>&1 || missing+=("$tool"); done
if [ ${#missing[@]} -gt 0 ]; then
  say "Missing: ${missing[*]}"
  if command -v dnf >/dev/null 2>&1; then
    say "Install them with: sudo dnf install git uv nodejs-npm curl gawk"
  elif command -v apt-get >/dev/null 2>&1; then
    say "Install them with: sudo apt install git curl npm gawk"
    say "uv is not packaged there: see https://docs.astral.sh/uv/ (its installer: curl -LsSf https://astral.sh/uv/install.sh | sh)"
  elif command -v pacman >/dev/null 2>&1; then
    say "Install them with: sudo pacman -S git uv nodejs npm curl gawk"
  else
    say "Install them with your package manager (git, uv, Node.js with npm, curl, awk), then run this again."
  fi
  exit 1
fi
say "git, uv, node, npm, curl and awk found."
# Voice's tools do not stop the install: Voice is optional and stays off until they are there.
voice_missing=()
for tool in ffmpeg pw-record pw-play; do command -v "$tool" >/dev/null 2>&1 || voice_missing+=("$tool"); done
if [ ${#voice_missing[@]} -gt 0 ]; then
  if command -v dnf >/dev/null 2>&1; then voice_line="sudo dnf install ffmpeg-free pipewire-utils"
  elif command -v apt-get >/dev/null 2>&1; then voice_line="sudo apt install ffmpeg pipewire-bin"
  elif command -v pacman >/dev/null 2>&1; then voice_line="sudo pacman -S ffmpeg pipewire-audio"
  else voice_line="your package manager's packages for ffmpeg, pw-record and pw-play"; fi
  say "Voice (optional) needs ffmpeg, pw-record and pw-play; missing here: ${voice_missing[*]}. To use Voice: $voice_line"
fi

# 1b. Windows (WSL) ----------------------------------------------------------------------------------
# NOVA_INSTALL_WSLINTEROP and NOVA_INSTALL_PID1 exist only so tests can fake a WSL machine.
if [ -n "${WSL_DISTRO_NAME:-}" ] || [ -e "${NOVA_INSTALL_WSLINTEROP:-/proc/sys/fs/binfmt_misc/WSLInterop}" ]; then
  step "Windows (WSL)"
  if [ "$(cat "${NOVA_INSTALL_PID1:-/proc/1/comm}" 2>/dev/null || true)" != systemd ]; then
    say "NOVA's services need systemd, and this WSL distro does not run it. Switch it on: add this to /etc/wsl.conf"
    say "  [boot]"
    say "  systemd=true"
    say "then in Windows PowerShell run: wsl --shutdown, open the distro again and run scripts/install.sh again."
    exit 1
  fi

  # WSL stops a distro about 15 s after its last terminal closes; running services and linger do not count.
  say "WSL stops this distro, and NOVA with it, about 15 s after the last terminal closes (systemd services and"
  say "linger do not count). The fix is a shortcut in your Windows Startup folder that keeps one session open"
  say "without a window:"
  distro="${WSL_DISTRO_NAME:-}"
  case "$distro" in ''|*[!A-Za-z0-9._-]*) distro_ok=""; shown="<your distro name>" ;; *) distro_ok=1; shown="$distro" ;; esac
  say "  Target:    %SystemRoot%\\System32\\conhost.exe"
  say "  Arguments: --headless wsl.exe -d $shown --exec sleep infinity"
  [ -n "$distro_ok" ] || say "Run wsl -l in Windows to list your distro names; nothing is created here without one."
  say "wsl --shutdown also ends it; signing in to Windows again or running the shortcut starts it."
  if [ -n "$distro_ok" ]; then
    ask wsl_keepalive "The shortcut can be made for you with powershell.exe (file: NOVA keep-alive (WSL).lnk; a re-run overwrites it)." \
      "Create that shortcut in your Windows Startup folder now?" no sudo
    if yesno "$wsl_keepalive"; then
      if ! command -v powershell.exe >/dev/null 2>&1; then
        say "powershell.exe is not on PATH: make the shortcut yourself with the target and arguments above."
      else
        ps_make="\$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\\NOVA keep-alive (WSL).lnk'); \$s.TargetPath=\$env:SystemRoot+'\\System32\\conhost.exe'; \$s.Arguments='--headless wsl.exe -d $distro --exec sleep infinity'; \$s.WindowStyle=7; \$s.Save()"
        ps_start="Start-Process -FilePath (Join-Path ([Environment]::GetFolderPath('Startup')) 'NOVA keep-alive (WSL).lnk')"
        if powershell.exe -NoProfile -NonInteractive -Command "$ps_make"; then
          say "Shortcut made. Starting it once, so NOVA keeps running after this terminal closes."
          powershell.exe -NoProfile -NonInteractive -Command "$ps_start" \
            || say "Could not start it: open your Startup folder (Win+R, shell:startup) and run NOVA keep-alive (WSL)."
        else
          say "Could not make the shortcut: make it yourself with the target and arguments above."
        fi
      fi
    else
      say "Not created. Make the shortcut yourself with the target and arguments above."
    fi
  fi

  # Voice: WSL has no sound card, only WSLg's PulseAudio server, so PipeWire is bridged to it.
  ask wsl_voice "Voice on WSL: WSL has no sound card; sound goes through WSLg's audio server. This installs PipeWire
and bridges it to WSLg (~/.config/pipewire/pipewire.conf.d/50-wslg.conf)." \
    "Set up Voice for WSL now?" no sudo
  if yesno "$wsl_voice"; then
    if command -v dnf >/dev/null 2>&1; then
      sudo dnf install -y pipewire pipewire-utils wireplumber pulseaudio-utils ffmpeg-free \
        || say "dnf did not finish: install those packages yourself, then run this again."
    else
      say "Only Fedora was tested. Fedora's line: sudo dnf install -y pipewire pipewire-utils wireplumber pulseaudio-utils ffmpeg-free"
      say "  apt:    sudo apt install pipewire pipewire-bin wireplumber pulseaudio-utils ffmpeg"
      say "  pacman: sudo pacman -S pipewire pipewire-audio wireplumber libpulse ffmpeg"
      say "Not installed here: install the closest names for your system yourself."
    fi
    pw_dir="$HOME/.config/pipewire/pipewire.conf.d"
    mkdir -p "$pw_dir"
    if [ -e "$pw_dir/50-wslg.conf" ] && [ "$(cksum < "$pw_dir/50-wslg.conf")" != "$(cksum < scripts/wsl/50-wslg.conf)" ]; then
      say "$pw_dir/50-wslg.conf already exists and differs: left as it is (ours: scripts/wsl/50-wslg.conf)."
    else
      cp scripts/wsl/50-wslg.conf "$pw_dir/50-wslg.conf"
    fi
    dropin="$HOME/.config/systemd/user/pipewire.service.d/50-wait-wslg.conf"
    mkdir -p "${dropin%/*}"
    if [ -e "$dropin" ] && [ "$(cksum < "$dropin")" != "$(cksum < scripts/wsl/pipewire-wait-wslg.conf)" ]; then
      say "$dropin already exists and differs: left as it is (ours: scripts/wsl/pipewire-wait-wslg.conf)."
    else
      cp scripts/wsl/pipewire-wait-wslg.conf "$dropin"
    fi
    systemctl --user daemon-reload
    systemctl --user enable --now pipewire.socket pipewire.service wireplumber.service \
      || say "Could not start PipeWire. Later: systemctl --user enable --now pipewire.socket pipewire.service wireplumber.service"

    ask wsl_mic_hold "WSLg's microphone stops delivering sound the first time a recording is closed (Voice switched off
and on, or nova preflight), and only wsl --shutdown brings it back. The fix is a service that keeps one recording
open and throws it away: nothing is kept, but Windows shows the microphone in use whenever this distro runs,
also while NOVA's Voice is off." \
      "Install that service?" no sudo
    if yesno "$wsl_mic_hold"; then
      unit="$HOME/.config/systemd/user/wslg-mic-hold.service"
      mkdir -p "$HOME/.config/systemd/user"
      if [ -e "$unit" ] && [ "$(cksum < "$unit")" != "$(cksum < scripts/wsl/wslg-mic-hold.service)" ]; then
        say "$unit already exists and differs: left as it is (ours: scripts/wsl/wslg-mic-hold.service)."
      else
        cp scripts/wsl/wslg-mic-hold.service "$unit"
      fi
      systemctl --user daemon-reload
      systemctl --user enable --now wslg-mic-hold.service
    else
      say "Later: copy scripts/wsl/wslg-mic-hold.service to ~/.config/systemd/user/, then run:"
      say "  systemctl --user daemon-reload && systemctl --user enable --now wslg-mic-hold.service"
    fi
    say "Run wsl --shutdown from Windows once so the microphone starts clean, then start the distro again."
  fi
fi

# 2. python ------------------------------------------------------------------------------------------
step "Python 3.13"
uv python find 3.13 >/dev/null 2>&1 || uv python install 3.13

# 3. build -------------------------------------------------------------------------------------------
step "Building NOVA"
uv sync
if [ -f ui/package-lock.json ]; then npm --prefix ui ci; else npm --prefix ui install; fi
npm --prefix ui run build

# 4. config ------------------------------------------------------------------------------------------
step "Config"
mkdir -p "$conf_dir"
conf_existed=""
if [ -f "$conf" ]; then conf_existed=1; conf_before="$(cksum < "$conf")"; say "$conf exists; only unset keys will be filled."; else cp config/nova.example.toml "$conf"; conf_before="$(cksum < "$conf")"; say "Created $conf"; fi

# 4b. optional modules -------------------------------------------------------------------------------
# Off unless answered yes. An nova.toml that already existed keeps today's behaviour (both on when the key is
# absent), so a re-run asks nothing there unless a flag answers; a value the user already set is never flipped.
step "Optional modules"
# An existing nova.toml: a module is asked about and written only when its own flag answers it.
for module in home kitchen; do
  var="${module}_answer"
  if [ -n "$conf_existed" ] && [ -z "${!var}" ]; then continue; fi
  if [ "$module" = home ]; then
    ask "$var" "Home Assistant: control lights and devices through your Home Assistant. Needs a running Home Assistant and a token." \
      "Add the Home module?" no
  else
    ask "$var" "Kitchen: Monsieur Cuisine recipes and meal plans from Lidl. Needs a Lidl account for favourites." \
      "Add the Kitchen module?" no
  fi
  if yesno "${!var}"; then flag=true; else flag=false; fi
  set_conf "$module" enabled --bool "$flag"
done
[ -z "$conf_existed" ] || say "Existing $conf: a module without its own flag stays as it is (uv run nova module list)."

# 5. notes -------------------------------------------------------------------------------------------
step "Notes (the AI brain)"
ask notes "NOVA indexes a folder of Markdown notes (an Obsidian vault works as it is). They make the 3D brain,
and the chat answers from them. Open Brain is not supported yet.
Options: existing:PATH (use a vault you have), starter:PATH (make a small new one), none." \
  "Notes (existing:PATH | starter:PATH | none)" "starter:$HOME/Documents/NOVA"
case "$notes" in
  existing:*)
    vault="${notes#existing:}"; vault="${vault/#\~/$HOME}"
    [ -d "$vault" ] || { say "No such folder: $vault"; exit 1; }
    folders=()
    if [ -d "$vault/AI Brain" ]; then folders=("AI Brain")
    else
      for d in "$vault"/*/; do
        d="${d%/}"
        [ -d "$d" ] && [ ! -L "$d" ] || continue
        name="$(basename "$d")"; case "$name" in .*) continue ;; esac
        folders+=("$name")
      done
    fi
    set_conf vault dir "$vault"; set_conf vault include --list "${folders[@]}"
    say "Using $vault, indexing: ${folders[*]:-nothing}." ;;
  starter:*)
    vault="${notes#starter:}"; vault="${vault/#\~/$HOME}"
    for d in Repos Tools Errors Decisions Learnings Queries; do mkdir -p "$vault/AI Brain/$d"; done
    [ -f "$vault/AI Brain/hot.md" ] || printf '# Hot\n\nWhat is in play right now. Keep it short; NOVA reads it first.\n' > "$vault/AI Brain/hot.md"
    [ -f "$vault/AI Brain/_index.md" ] || printf '# Index\n\nOne line per note, grouped by folder: Repos, Tools, Errors, Decisions, Learnings, Queries.\n' > "$vault/AI Brain/_index.md"
    if [ ! -f "$vault/AI Brain/Learnings/Welcome to NOVA.md" ]; then
      cat > "$vault/AI Brain/Learnings/Welcome to NOVA.md" <<NOTE
---
tags: [nova, welcome]
---
# Welcome to NOVA

NOVA is a local assistant for this machine. It shows your notes as a 3D brain and answers questions from them,
saying which note each answer came from.

NOVA's settings are in $conf. The notes it reads are in $vault/AI Brain.
Add a Markdown note to any folder there and NOVA indexes it. Say "remember that ..." in the chat to save a fact.
NOTE
    fi
    set_conf vault dir "$vault"; set_conf vault include --list "AI Brain"
    say "Starter notes in $vault/AI Brain." ;;
  none) say "No notes folder. Set [vault] dir in $conf any time." ;;
  *) say "Unknown --notes value: $notes"; exit 2 ;;
esac

# 6. local model -------------------------------------------------------------------------------------
step "Local model (Ollama)"
# the model for this machine's memory, then smaller ones, then the older qwen3 family (works on older Ollama)
mem_kb="$(awk '/^MemTotal:/ {print $2}' "${NOVA_INSTALL_MEMINFO:-/proc/meminfo}" 2>/dev/null || echo 0)"
gb=$(( mem_kb / 1024 / 1024 ))
if [ "$gb" -ge 16 ]; then models=(qwen3.5:9b qwen3.5:4b qwen3.5:2b qwen3:8b qwen3:4b qwen3:1.7b qwen3:0.6b)
elif [ "$gb" -ge 8 ]; then models=(qwen3.5:4b qwen3.5:2b qwen3:4b qwen3:1.7b qwen3:0.6b)
else models=(qwen3.5:2b qwen3:1.7b qwen3:0.6b); fi
ask ollama_answer "The chat's fast brain is a small model that runs on this machine through Ollama. Without
it NOVA can use Claude as the brain ([brain] boot = \"claude:haiku\"), but nothing answers until one is set up." \
  "Set up Ollama and a model now?" yes sudo
if yesno "$ollama_answer"; then
  if ! command -v ollama >/dev/null 2>&1; then
    if command -v dnf >/dev/null 2>&1 && dnf info ollama >/dev/null 2>&1; then
      sudo dnf install -y ollama
    elif command -v pacman >/dev/null 2>&1 && pacman -Si ollama >/dev/null 2>&1; then
      sudo pacman -S --noconfirm ollama
    else
      # a script from the internet: never run by a flag or --yes, only after "yes" is typed at a terminal
      say "Ollama's official installer: curl -fsSL https://ollama.com/install.sh | sh"
      go=""
      if [ "$yes" != 1 ] && [ -t 0 ]; then read -r -p "Type yes to run it now: " go || true; fi
      if [ "$go" = yes ]; then curl -fsSL https://ollama.com/install.sh | sh
      else say "Not run. Run it yourself if you trust it, then run scripts/install.sh again."; fi
    fi
  fi
  if ! command -v ollama >/dev/null 2>&1; then
    say "Ollama is not installed: install it (https://ollama.com/download), then run this again."
  else
    if systemctl list-unit-files ollama.service 2>/dev/null | grep -q ollama; then
      sudo systemctl enable --now ollama
    else
      say "Start Ollama with: ollama serve"
    fi
    # a just-started Ollama takes a moment to listen; a pull before that fails like a missing model
    for _ in $(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done
    pulled=""; newer=""
    for m in "${models[@]}"; do
      say "Pulling $m ($gb GB of memory here)..."
      if [ -t 1 ]; then
        if ollama pull "$m"; then pulled="$m"; break; fi
        pull_out=""
      else  # not a terminal: ollama's progress bar would fill the log with escape codes
        if pull_out="$(ollama pull "$m" 2>&1)"; then
          pulled="$m"; say "$(printf '%s' "$pull_out" | tr '\r' '\n' | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | grep -v '^$' | tail -1)"; break
        fi
        say "$(printf '%s' "$pull_out" | tr '\r' '\n' | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | grep -v '^$' | tail -1)"
      fi
      say "Could not pull $m."
      if printf '%s' "$pull_out" | grep -q "requires a newer version of Ollama" && [ -z "$newer" ]; then
        newer=1
        say "This Ollama is too old for $m (it needs a newer version); the official installer from ollama.com has newer ones."
      fi
    done
    if [ -n "$pulled" ]; then
      set_conf brain boot --replace-if "ollama:qwen3.5:9b" "ollama:$pulled"
      say "Brain: ollama:$pulled"
    else
      say "No model could be pulled. Try later: ollama pull ${models[-1]}, then set [brain] boot in $conf."
    fi
  fi
else
  say "Later: install Ollama (https://ollama.com/download), run: ollama pull ${models[0]},"
  say "then set [brain] boot = \"ollama:${models[0]}\" in $conf."
fi

# 7. agents ------------------------------------------------------------------------------------------
step "Agents"
say "NOVA runs coding agents through their command-line tools: Claude Code, opencode, Cursor and OpenAI's Codex."
say "Each one needs its own account or login, which is yours to do. opencode also has free models that need none."
found_agent=""
installed_here=()
opencode_old=""
opencode_tried=""
for entry in "claude:Claude Code" "opencode:opencode" "cursor-agent:Cursor agent" "agent:Cursor agent (agent)" "codex:Codex CLI"; do
  bin="${entry%%:*}"
  if command -v "$bin" >/dev/null 2>&1; then
    say "  found    $bin"
    case "$bin" in claude|opencode) found_agent=1 ;; esac
    # NOVA's runs and plugin need opencode 2 (npm @opencode/cli); opencode 1 rejects the run flags.
    # `--version` prints "1.19.6" or "opencode v2.4.3": the last word, without a leading v.
    if [ "$bin" = opencode ]; then
      version="$(opencode --version 2>/dev/null | head -n 1 || true)"
      version="${version##* }"
      version="${version#v}"
      case "$version" in 0.*|1.*) opencode_old="$version" ;; esac
    fi
  else say "  missing  $bin"; fi
done

# want_agent NAME LABEL  -- one question per missing agent, default no. --agents answers it; --yes never does.
want_agent() {
  local reply=""
  if [ -n "$agents_answer" ]; then case ",$agents_answer," in *",$1,"*) return 0 ;; esac; return 1; fi
  if [ "$yes" = 1 ] || [ ! -t 0 ]; then return 1; fi
  read -r -p "Install $2 now? [no] " reply || true
  yesno "${reply:-no}"
}
# npm 12 runs no package's install script unless it is named: opencode 2 and Claude Code fetch their program in
# one, so the package being installed (only it, not its dependencies) is named with --allow-scripts.
npm_major="$(npm --version 2>/dev/null || true)"; npm_major="${npm_major%%.*}"
case "$npm_major" in ''|*[!0-9]*) npm_major=0 ;; esac
# npm_line PACKAGE  -- the install command, as text; npm_global PACKAGE runs it
npm_line() {
  if [ "$npm_major" -ge 12 ]; then printf 'npm install -g --prefix "$HOME/.local" --allow-scripts=%s %s' "$1" "$1"
  else printf 'npm install -g --prefix "$HOME/.local" %s' "$1"; fi
}
npm_global() {
  if [ "$npm_major" -ge 12 ]; then npm install -g --prefix "$HOME/.local" --allow-scripts="$1" "$1"
  else npm install -g --prefix "$HOME/.local" "$1"; fi
}
# npm_agent NAME LABEL BIN PACKAGE LOGIN  -- into ~/.local (no sudo), then the service finds it by its path in nova.toml
# conf_path SECTION KEY PATH  -- a failed write must not stop the run: the login lines still have to print
conf_path() {
  set_conf "$1" "$2" "$3" || say "Could not write $2 to $conf: set it yourself: [$1] $2 = \"$3\""
}
npm_agent() {
  command -v "$3" >/dev/null 2>&1 && return
  want_agent "$1" "$2" || return 0
  if ! npm_global "$4"; then
    say "Installing $2 did not work. Try it yourself: $(npm_line "$4")"
  elif [ ! -x "$HOME/.local/bin/$3" ]; then
    say "npm finished but $3 is not in ~/.local/bin: look for it with: npm prefix -g, then run scripts/install.sh again."
  else
    installed_here+=("$2: $5")
    case "$1" in claude|opencode) found_agent=1 ;; esac
    # the services start with their own PATH, so NOVA is told where the program is
    case "$1" in
      opencode) conf_path runs opencode_bin "$HOME/.local/bin/$3" ;;
      claude) conf_path claude bin "$HOME/.local/bin/$3" ;;
      codex) conf_path codex bin "$HOME/.local/bin/$3" ;;
    esac
    case ":$PATH:" in *":$HOME/.local/bin:"*) ;;
      *) say "$HOME/.local/bin is not on your PATH. Add it: echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc" ;;
    esac
  fi
}
# upgrade_opencode  -- an opencode 1 that is found is replaced by opencode 2 only after a yes (--agents opencode
# answers it; --yes alone never does). opencode 2 goes into ~/.local; npm's opencode 1 there is removed first,
# whichever opencode was found, because both packages own bin/opencode and npm would refuse the install. An
# opencode 1 installed anywhere else is left alone, and NOVA is pointed at the new one in ~/.local. After a
# yes, the plain opencode install below is skipped even when this one failed: one attempt, one message.
upgrade_opencode() {
  [ -n "$opencode_old" ] || return 0
  local old_bin new_bin="$HOME/.local/bin/opencode"
  old_bin="$(command -v opencode)"
  say "opencode $opencode_old is installed, but NOVA needs opencode 2 (npm @opencode/cli): opencode 1 cannot run NOVA's runs or load its plugin."
  if ! want_agent opencode "opencode 2 in place of opencode $opencode_old"; then
    say "Not upgraded. Upgrade later: npm uninstall -g opencode-ai && $(npm_line @opencode/cli)"
    return 0
  fi
  opencode_tried=1
  if [ -d "$HOME/.local/lib/node_modules/opencode-ai" ]; then
    say "Removing opencode 1 from ~/.local (npm opencode-ai): opencode 2 takes its place there."
    npm uninstall -g --prefix "$HOME/.local" opencode-ai || say "Could not remove opencode 1 from ~/.local; installing opencode 2 anyway."
  fi
  if ! npm_global @opencode/cli || [ ! -x "$new_bin" ]; then
    say "Installing opencode 2 did not work. Try it yourself: $(npm_line @opencode/cli)"
    return 0
  fi
  installed_here+=("opencode 2: free models work without a login; for others run: opencode auth login")
  # an opencode_bin the user set to something else is kept; one that named the old program is replaced
  set_conf runs opencode_bin --replace-if "$old_bin" "$new_bin" \
    || say "Could not write opencode_bin to $conf: set it yourself: [runs] opencode_bin = \"$new_bin\""
  if [ "$old_bin" != "$new_bin" ]; then
    say "The old opencode at $old_bin is still there and may come first on your PATH; NOVA uses $new_bin."
    say "Remove the old one with: npm uninstall -g opencode-ai (it may need sudo), or your package manager."
  fi
}
upgrade_opencode
[ -n "$opencode_tried" ] || npm_agent opencode "opencode" opencode @opencode/cli "free models work without a login; for others run: opencode auth login"
npm_agent claude "Claude Code" claude @anthropic-ai/claude-code "run claude once to log in"
npm_agent codex "Codex" codex @openai/codex "run: codex login (or set OPENAI_API_KEY)"
if ! command -v cursor-agent >/dev/null 2>&1 && ! command -v agent >/dev/null 2>&1 \
   && { [ -z "$agents_answer" ] || want_agent cursor Cursor; }; then
  # a script from the internet: never run by a flag or --yes, only after "yes" is typed at a terminal
  say "Cursor's official installer: curl https://cursor.com/install -fsS | bash"
  go=""
  if [ -z "$agents_answer" ] && [ "$yes" != 1 ] && [ -t 0 ]; then read -r -p "Type yes to run it now: " go || true; fi
  if [ "$go" = yes ] && curl https://cursor.com/install -fsS | bash; then
    installed_here+=("Cursor: run: cursor-agent login")
    if [ -x "$HOME/.local/bin/cursor-agent" ]; then conf_path cursor bin "$HOME/.local/bin/cursor-agent"; fi
  else say "Not run. Run it yourself if you trust it, then run scripts/install.sh again."; fi
fi
if [ ${#installed_here[@]} -gt 0 ]; then
  say "Installed here. Log in yourself:"
  for line in "${installed_here[@]}"; do say "  $line"; done
fi
say "After installing one, run: uv run nova agents install   (connects it to NOVA: its MCP server with memory, skill and device tools, and the hooks)"
if [ -n "$found_agent" ]; then
  connect=""
  say "An agent is installed. Connecting edits that agent's own config."
  if [ "$yes" = 1 ]; then connect=no; else read -r -p "Run uv run nova agents install now? [no] " connect || true; fi
  if yesno "${connect:-no}"; then uv run nova agents install; fi
fi

# 8. services ----------------------------------------------------------------------------------------
step "Services"
ask services "NOVA runs as two systemd user services (the core and the runner), so it is there when you open it." \
  "Install and start them?" yes
if yesno "$services"; then
  scripts/install-service.sh
  systemctl --user daemon-reload
  systemctl --user enable --now nova nova-runner
  ask linger "Without linger, user services stop when you log out and do not start at boot." \
    "Enable linger (needs sudo)?" yes sudo
  if yesno "$linger"; then sudo loginctl enable-linger "$USER"
  else say "Later: sudo loginctl enable-linger \"$USER\"   (keeps NOVA running after logout and starts it at boot)"; fi
else
  say "Later: scripts/install-service.sh, then systemctl --user enable --now nova nova-runner"
  say "Or by hand: uv run nova serve, and in a second terminal uv run nova runner."
fi

# 8b. skills -----------------------------------------------------------------------------------------
step "Skills"
say "NOVA's own skills (memory pass, health check, ...) are installed through NOVA's security scan; skills you have are kept."
uv run nova skills install || say "Some skills were not installed (see above). Later: uv run nova skills install"

# 9. check -------------------------------------------------------------------------------------------
step "Check"
port="$(uv run python "$helper" get "$conf" server port 4700)"
url="http://127.0.0.1:$port"
if ! yesno "$services"; then
  say "Services not started here. Start NOVA, then run: uv run nova preflight"
  say "NOVA will be at $url; config: $conf"
  exit 0
fi
# a core that was already running has the old config in memory
if [ -n "$was_running" ] && [ "$(cksum < "$conf")" != "$conf_before" ]; then
  say "nova.toml changed: restarting NOVA."
  systemctl --user restart nova nova-runner
fi
up=""
for _ in $(seq 1 60); do
  if curl -fs "$url/api/health" >/dev/null 2>&1; then up=1; break; fi
  sleep 1
done
if [ -z "$up" ]; then
  say "NOVA did not answer at $url within 60 s. See: journalctl --user -u nova"
  exit 1
fi
out="$(uv run nova preflight 2>&1 || true)"
off="$(printf '%s\n' "$out" | grep '^– ' || true)"
say "$(printf '%s\n' "$out" | grep ' pass · ' | tail -1)"
say ""
say "NOVA is running: $url"
say "Config: $conf"
if [ -n "$off" ]; then
  say "Not set up yet (optional):"
  printf '%s\n' "$off" | sed 's/^/  /'
fi
exit 0
