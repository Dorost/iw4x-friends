#!/bin/bash
# Install the maps + bots pack into an MW2 game folder: the custom maps (usermaps/), the bots
# (userraw/), MW2's own DLC maps (zone/dlc/, with their textures main/iw_dlc1_00.iwd and
# iw_dlc2_00.iwd, and from MW2's Steam update zone/english/patch_mp.ff with the maps' scripts
# and names: the disc's 2009 one can't start 4 of them) and main/iw_23.iwd, textures some IW4x
# maps (e.g. Shipment) need but IW4x doesn't ship.
# macOS (CrossOver bottle) and Linux. Safe to re-run: skips if already installed,
# and an interrupted download resumes.
# Every run also deletes the usermaps/ folders of maps IW4x ships itself (zone/**/<map>.ff).
# Older packs had 7 of those (Backlot, Broadcast, District, Ambush, Countdown, Seatown,
# Showdown). IW4x plays its own copy anyway but still loads the folder's textures on top,
# a server with the folder only lets in players with the same copy, and on IW4x before
# r5292 the pack's Countdown froze the server. zone/iw4x/stage doesn't count: 64-bit IW4x keeps
# its converted copy of every map there, the custom ones too.
# Every run also moves the DLC maps from zone/iw4x/x86/dlc/, where this script put them until
# December 2026, to zone/dlc/. 64-bit IW4x (since r5423) looks for them only there, and with one
# of a map pack's 10 files missing it says "You do not have this map" for all 5 maps.
#
# Run it straight from GitHub:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/Dorost/iw4x-friends/main/scripts/mac/install-maps.sh)" install-maps
# Options (after that last word):
#   --bottle <name>  macOS: CrossOver bottle to install into (default: mw)
#   --dir <path>     game folder to install into (overrides --bottle). Without --dir and
#                    --bottle: the folder this runs in if it has iw4x.exe, else the bottle
#                    (macOS) or ~/Games/iw4x/game (Linux, where setup-game.sh installs)
#   --maps-url <link>  download link of the pack (a Google Drive share link works);
#                    also MW_MAPS_URL. When needed and not given, it asks for the setup
#                    password (decrypts the links below) or the link itself
#   --zip <path>     use this pack zip instead of downloading
#   --keep-zip       keep the zip afterwards (default: delete it if this script downloaded it)
#   --force          install again even if already installed

set -euo pipefail

ZIP_NAME="mw2-iw4x-maps-bots.zip"
MARK=".iw4x-maps-installed-v3"  # v3: the pack gained MW2's DLC maps, so older installs update
# download links, encrypted with the setup password (written by `task links`)
LINKS_ENC="U2FsdGVkX18BSFqqHMCQ++5w+wJL5cdh3asQpzzejdBx2HWUrjeVW3q15pMGc31tolezaREbLw7dPLBzNarkDGagqk5k81ChbyM7uVo97si+Qc/A/GDQ+Y1Gkje41pLweL2l2zWtdoyWSKS33+xtZ92FbDNb5kYs4B9rHU3DfkJFIP0naKFFciIY7ikspmyrxsHNiTtW8zGg5eFIJbcxXe/vVJiCjUDQyPGbkry3TdA="

BOTTLE="mw" BOTTLE_SET=0 DIR="" ZIP="" KEEP_ZIP=0 FORCE=0 LINK="${MW_MAPS_URL:-}"
while (( $# )); do
  case "$1" in
    --bottle) BOTTLE="$2"; BOTTLE_SET=1; shift ;;
    --dir) DIR="$2"; shift ;;
    --maps-url) LINK="$2"; shift ;;
    --zip) ZIP="$2"; KEEP_ZIP=1; shift ;;
    --keep-zip) KEEP_ZIP=1 ;;
    --force) FORCE=1 ;;
    *) echo "unknown option: $1"; exit 1 ;;
  esac
  shift
done

step() { printf '\n\033[36m==> %s\033[0m\n' "$1"; }
ok()   { printf '    \033[32m✓\033[0m %s\n' "$1"; }
die()  { printf '    \033[31m✗ %s\033[0m\n' "$1"; exit 1; }
size_of() { if [[ -f "$1" ]]; then wc -c < "$1" | tr -d ' '; else echo 0; fi; }
# a Google Drive share link becomes its direct download URL; other links are used as-is
download_url() {
  if [[ "$1" =~ /d/([A-Za-z0-9_-]{20,}) ]] || [[ "$1" =~ [?\&]id=([A-Za-z0-9_-]{20,}) ]]; then
    echo "https://drive.usercontent.google.com/download?id=${BASH_REMATCH[1]}&export=download&confirm=t"
  else
    echo "$1"
  fi
}

# delete the usermaps/ folders of maps IW4x ships itself (see the top of this file)
remove_duplicate_maps() {
  local folder map removed=()
  [[ -d "$DIR/usermaps" && -d "$DIR/zone" ]] || return 0
  for folder in "$DIR"/usermaps/*/; do
    [[ -d "$folder" ]] || continue  # an empty usermaps/
    map=$(basename "$folder")
    [[ -n "$(find "$DIR/zone" -path '*/zone/iw4x/stage' -prune -o -name "$map.ff" -print -quit)" ]] || continue
    rm -rf "$folder"
    removed+=("$map")
  done
  (( ${#removed[@]} == 0 )) || ok "removed ${removed[*]} from usermaps/ (IW4x has its own copy)"
}

# print the DLC maps' files, 2 per map
dlc_files() {
  local map
  for map in compact complex crash overgrown storm abandon fuel2 strike trailerpark vacant; do
    printf '%s\n' "mp_$map.ff" "mp_${map}_load.ff"
  done
}

# move the DLC maps to zone/dlc (see the top of this file). Files already there stay as they are
move_dlc_maps() {
  local file moved=0
  for file in $(dlc_files); do
    [[ -f "$DIR/zone/iw4x/x86/dlc/$file" && ! -f "$DIR/zone/dlc/$file" ]] || continue
    # mv keeps the time: IW4x converts newer files again
    { mkdir -p "$DIR/zone/dlc" && mv "$DIR/zone/iw4x/x86/dlc/$file" "$DIR/zone/dlc/$file"; } ||
      die "can't move $file to zone/dlc. Close the game and run this again"
    moved=$((moved + 1))
  done
  (( moved == 0 )) || ok "moved $moved DLC map files to zone/dlc, where IW4x looks for them"
}

# ask for the setup password and print the decrypted links ("game=<url>" and "maps=<url>"
# lines). Fails when there are none, on Enter (paste a link instead) or after 3 wrong tries
unlock_links() {
  [[ -n "$LINKS_ENC" ]] && command -v openssl >/dev/null || return 1
  local pass plain try
  for try in 1 2 3; do
    read -rsp "    Setup password (or Enter to paste a link instead): " pass < /dev/tty || return 1
    echo > /dev/tty
    [[ -n "$pass" ]] || return 1
    plain=$(echo "$LINKS_ENC" | PASS="$pass" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 -a -A -pass env:PASS 2>/dev/null | tr -d '\0') || plain=""
    [[ "$plain" == game=http* ]] && { echo "$plain"; return 0; }
    printf '    \033[33m!\033[0m wrong password\n' > /dev/tty
  done
  return 1
}

if [[ -z "$DIR" ]]; then
  if (( ! BOTTLE_SET )) && [[ -f "$PWD/iw4x.exe" ]]; then
    DIR="$PWD"
  elif [[ "$(uname)" == "Darwin" ]]; then
    DIR="$HOME/Library/Application Support/CrossOver/Bottles/$BOTTLE/drive_c/Program Files (x86)/Call of Duty Modern Warfare 2"
  elif [[ -f "$HOME/Games/iw4x/game/iw4x.exe" ]]; then
    DIR="$HOME/Games/iw4x/game"  # where setup-game.sh installs
  else
    die "no MW2 + IW4x install found here or in ~/Games/iw4x/game: pass --dir <game folder>"
  fi
  ok "game folder: $DIR"
fi
[[ -f "$DIR/iw4x.exe" ]] || die "no MW2 + IW4x install found in: $DIR"

step "Maps + bots pack (~2 GB)"

# already installed: done, without contacting Google Drive (use --force to reinstall)
if (( ! FORCE )) && [[ -f "$DIR/$MARK" ]]; then
  remove_duplicate_maps
  move_dlc_maps
  missing=()
  for file in $(dlc_files); do [[ -f "$DIR/zone/dlc/$file" ]] || missing+=("$file"); done
  # on 64-bit IW4x this script deleted them all until December 2026 (see zone/iw4x/stage at the top)
  [[ -n "$(ls "$DIR/usermaps" 2>/dev/null)" ]] || missing+=("the custom maps")
  if (( ${#missing[@]} )); then
    printf '    \033[33m!\033[0m %s\n' "not installed: ${missing[*]}
      Run install-maps again with --force to install the pack again (~2 GB download)"
  else
    ok "already installed"
  fi
  exit 0
fi

if [[ -z "$ZIP" ]]; then
  # reuse a complete copy if one is lying around (a partial download has no zip index yet)
  for candidate in "$HOME/Downloads/$ZIP_NAME" "$PWD/$ZIP_NAME"; do
    # an older pack without the DLC maps doesn't count: download the current one
    if [[ -f "$candidate" ]] && unzip -l "$candidate" 'zone/english/patch_mp.ff' >/dev/null 2>&1; then
      ZIP="$candidate"; [[ "$candidate" == "$HOME/Downloads/$ZIP_NAME" ]] || KEEP_ZIP=1
      break
    fi
  done
fi

# ask only when needed and there's a terminal to ask on; a file path works too
if [[ -z "$ZIP" && -z "$LINK" ]] && { : < /dev/tty; } 2>/dev/null; then
  if links=$(unlock_links); then
    LINK=$(sed -n 's/^maps=//p' <<< "$links")
  else
    printf '    Paste the download link for the maps pack, or the path to %s: ' "$ZIP_NAME" > /dev/tty
    read -r LINK < /dev/tty || true
  fi
fi
LINK="${LINK//\\ / }"; LINK="${LINK% }"; LINK="${LINK/#\~/$HOME}"   # drag-and-drop escapes spaces
if [[ -z "$ZIP" && -f "$LINK" ]]; then ZIP="$LINK"; KEEP_ZIP=1; fi

if [[ -n "$ZIP" ]]; then
  [[ -f "$ZIP" ]] || die "zip not found: $ZIP"
  ok "using $ZIP"
else
  [[ -n "$LINK" ]] || die "no download link given. Pass --maps-url <link>, or put $ZIP_NAME in ~/Downloads"
  URL=$(download_url "$LINK")
  # Google Drive answers with an HTML page instead of the file when its daily download
  # quota is used up ("Quota exceeded") or the link doesn't work
  head=$(curl -sIL --max-time 20 "$URL" || true)
  remote_size=$(awk 'tolower($1)=="content-length:" {s=$2} END {gsub("\r","",s); print s}' <<< "$head")
  if grep -qi '^content-type: text/html' <<< "$head" || [[ -z "$remote_size" || "$remote_size" == "0" ]]; then
    die "the download was refused. With Google Drive that's usually 'Quota exceeded'
      (too many downloads today), or the link isn't shared. Try again later, or open
      the link in a browser, save it to ~/Downloads as $ZIP_NAME and run this again."
  fi
  mkdir -p "$HOME/Downloads"
  ZIP="$HOME/Downloads/$ZIP_NAME"
  # a partial file that is really an HTML error page can't be resumed
  [[ -f "$ZIP" ]] && [[ "$(head -c 1 "$ZIP")" == "<" ]] && rm -f "$ZIP"
  # a complete zip here is an older pack (the current one would have been used above), and
  # resuming it would glue the end of the new pack onto it; a partial one has no zip index yet
  [[ -f "$ZIP" ]] && unzip -l "$ZIP" >/dev/null 2>&1 && rm -f "$ZIP"
  echo "    Downloading to $ZIP (if it stops, run this again and it continues)"
  curl -fL -C - --retry 5 --retry-delay 5 --progress-bar "$URL" -o "$ZIP"
  [[ "$(size_of "$ZIP")" == "$remote_size" ]] || die "download incomplete, run this again to resume"
fi

# only the pack this script is for: an older one (from a link that still serves it, or an old
# file) would get this version's mark and never be replaced
if ! unzip -l "$ZIP" 'zone/english/patch_mp.ff' >/dev/null 2>&1; then
  (( KEEP_ZIP )) || rm -f "$ZIP"
  die "$ZIP is an older maps pack, without MW2's DLC maps. If it came from the
      download link, the new pack isn't there yet: try again later."
fi

# extract next to the game (same disk), then merge into the game folder
tmp="$DIR/.maps-setup-$$"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp"
echo "    Extracting..."
unzip -q -o "$ZIP" 'usermaps/*' 'userraw/*' 'main/*' 'zone/*' -d "$tmp" || [[ $? -eq 11 ]]  # 11: an older pack without main/ or zone/
rm -f "$DIR"/.iw4x-maps-installed*  # gone until all is copied, so a run that stops halfway is done again
for part in usermaps userraw main zone; do
  if [[ ! -d "$tmp/$part" ]]; then
    [[ "$part" == main || "$part" == zone ]] && continue
    die "pack doesn't contain $part/"
  fi
  mkdir -p "$DIR/$part"
  # someone's link to IW4x's own dlc folder: cp can't copy onto it
  if [[ "$part" == zone && -L "$DIR/zone/dlc" ]]; then rm "$DIR/zone/dlc"; fi
  cp -R "$tmp/$part/." "$DIR/$part/"
done
# an earlier install's copies: 32-bit IW4x would go on using them, and makes new ones from zone/dlc
for f in "$tmp"/zone/dlc/*; do
  old="$DIR/zone/iw4x/x86/dlc/${f##*/}"
  [[ "$old" -ef "$DIR/zone/dlc/${f##*/}" ]] || rm -f "$old"  # the same file if that folder is a link to zone/dlc
done
remove_duplicate_maps  # an older pack (e.g. one left in ~/Downloads) still has them
size_of "$ZIP" > "$DIR/$MARK"
dlc=$(unzip -Z1 "$ZIP" 'zone/dlc/*_load.ff' 2>/dev/null | wc -l | tr -d ' ')
ok "installed $(ls "$DIR/usermaps" | wc -l | tr -d ' ') custom maps, $dlc DLC maps and the bots mod into $DIR"
(( KEEP_ZIP )) || { rm -f "$ZIP"; ok "removed $ZIP_NAME"; }
