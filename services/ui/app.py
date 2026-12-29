# /// script
# requires-python = ">=3.13"
# dependencies = ["fastapi", "uvicorn", "psutil", "pillow"]
# ///
"""Small web UI to configure and control the IW4x LAN dedicated server."""

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import os
import queue
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from functools import cache
from pathlib import Path

import psutil
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from PIL import Image
from pydantic import BaseModel

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
# macOS: the server runs inside a CrossOver bottle (IW4X_BOTTLE is the older name of
# IW4X_SERVER_BOTTLE). Windows: it runs natively from the game folder.
# Linux: plain Wine (WINEPREFIX from the environment), game folder in game/ of the repo.
BOTTLE = os.environ.get("IW4X_SERVER_BOTTLE") or os.environ.get("IW4X_BOTTLE", "mw")
if IS_WINDOWS:
    DEFAULT_GAME_DIR = Path(r"C:\Games\Call of Duty Modern Warfare 2")
elif IS_LINUX:
    DEFAULT_GAME_DIR = Path(__file__).resolve().parent.parent.parent / "game"
else:
    DEFAULT_GAME_DIR = (Path.home() / "Library/Application Support/CrossOver/Bottles" / BOTTLE
                        / "drive_c/Program Files (x86)/Call of Duty Modern Warfare 2")
GAME_DIR = Path(os.environ.get("IW4X_SERVER_DIR", DEFAULT_GAME_DIR))
CFG = GAME_DIR / "main" / "server.cfg"
# server console log (a volume in Docker, so it survives rebuilds)
DATA_DIR = Path(os.environ.get("UI_DATA_DIR", Path(__file__).resolve().parent))
LOG = DATA_DIR / "server.log"
WINE = os.environ.get("WINE", "wine" if IS_LINUX else "/Applications/CrossOver.app/Contents/SharedSupport/CrossOver/bin/wine")
PORT = int(os.environ.get("IW4X_PORT", "28960"))
UI_PORT = int(os.environ.get("UI_PORT", "8080"))
UI_HOST = os.environ.get("UI_HOST", "0.0.0.0")
# login password for the web UI; empty = no login
UI_PASSWORD = os.environ.get("UI_PASSWORD", "")
# name players connect to (the VPS domain); empty = this machine's LAN address
JOIN_HOST = os.environ.get("JOIN_HOST", "")

GAMETYPE_NAMES = {
    "war": "Team Deathmatch", "dm": "Free-for-all", "dom": "Domination",
    "sd": "Search & Destroy", "koth": "Headquarters", "sab": "Sabotage",
    "ctf": "Capture the Flag", "dd": "Demolition", "arena": "Arena",
    "oneflag": "One-Flag CTF", "gtnw": "Global Thermonuclear War",
    "conf": "Kill Confirmed", "gun": "Gun Game", "infect": "Infected", "vip": "VIP",
}
MAP_NAMES = {
    "mp_afghan": "Afghan", "mp_derail": "Derail", "mp_estate": "Estate",
    "mp_favela": "Favela", "mp_highrise": "Highrise", "mp_invasion": "Invasion",
    "mp_checkpoint": "Karachi", "mp_quarry": "Quarry", "mp_rundown": "Rundown",
    "mp_rust": "Rust", "mp_boneyard": "Scrapyard", "mp_nightshift": "Skidrow",
    "mp_subbase": "Sub Base", "mp_terminal": "Terminal", "mp_underpass": "Underpass",
    "mp_brecourt": "Wasteland", "mp_nuked": "Nuketown", "mp_shipment": "Shipment",
    "mp_shipment_long": "Shipment (long)", "mp_rust_long": "Rust (long)",
    "mp_killhouse": "Killhouse", "mp_backlot": "Backlot", "mp_bog_sh": "Bog",
    "mp_bloc": "Bloc", "mp_bloc_sh": "Bloc (short)", "mp_cargoship": "Wet Work",
    "mp_cargoship_sh": "Wet Work (short)", "mp_crash_snow": "Winter Crash",
    "mp_crash_tropical": "Crash Tropical", "mp_cross_fire": "Crossfire",
    "mp_citystreets": "District", "mp_convoy": "Ambush", "mp_countdown": "Countdown",
    "mp_farm": "Downpour", "mp_pipeline": "Pipeline", "mp_showdown": "Showdown",
    "mp_village": "Village", "mp_underground": "Underground", "mp_seatown": "Seatown",
    "mp_dome": "Dome", "mp_hardhat": "Hardhat", "mp_paris": "Resistance",
    "mp_plaza2": "Arkaden", "mp_alpha": "Lockdown", "mp_bravo": "Mission",
    "mp_carentan": "Chinatown", "mp_broadcast": "Broadcast", "mp_firingrange": "Firing Range",
    "mp_estate_tropical": "Estate Tropical", "mp_fav_tropical": "Favela Tropical",
    "mp_storm_spring": "Chemical Plant", "mp_dust2": "Dust II", "mp_bakaara": "Bakaara",
    "mp_bo2carrier": "Carrier (BO2)", "mp_bo2plaza": "Plaza (BO2)", "mp_creek": "Creek",
    "mp_summit": "Summit",
    # MW2's DLC: Stimulus, then Resurgence
    "mp_complex": "Bailout", "mp_compact": "Salvage", "mp_storm": "Storm",
    "mp_overgrown": "Overgrown", "mp_crash": "Crash", "mp_abandon": "Carnival",
    "mp_fuel2": "Fuel", "mp_strike": "Strike", "mp_trailerpark": "Trailer Park",
    "mp_vacant": "Vacant",
}
# mp_backlot: the dedicated server fails to load it ("Invalid trigger index") and drops to the lobby
BROKEN_MAPS = {"mp_backlot"}
BOT_SKILLS = {
    "0": "Mixed", "1": "1 (easiest)", "2": "2", "3": "3", "4": "4", "5": "5", "6": "6",
    "7": "7 (hardest)", "9": "Completely random",
}
# per-mode settings (scr_<mode>_<name>), set from the Game panel; empty = the mode's default
MODE_LIMITS = ["scorelimit", "timelimit", "roundlimit", "winlimit", "roundswitch", "numlives"]
ON_OFF = {"0": "off", "1": "on"}
# Physics and movement dvars from the Fun panel: dvar -> (label, game default, hint, choices or None).
# Applied right away on Save, also mid-match.
FUN_DVARS = {
    "g_gravity": ("Gravity", "800", "lower = floatier, 200 = moon", None),
    "jump_height": ("Jump height", "39", "higher = jump onto roofs", None),
    "g_speed": ("Move speed", "190", "player run speed", None),
    "g_knockback": ("Knockback", "1000", "push from damage and explosions", None),
    "bg_fallDamageMinHeight": ("Fall damage from", "128", "fall height where damage starts", None),
    "bg_fallDamageMaxHeight": ("Fall death at", "300", "fall height that kills", None),
    "jump_slowdownEnable": ("Jump slowdown", "1", "off = keep speed after landing (bunny hop)", ON_OFF),
    "player_sprintUnlimited": ("Unlimited sprint", "0", "sprint forever", ON_OFF),
}
# Match rule dvars from the Fun panel: dvar -> (label, game default, hint, choices or None).
# The game reads these when a match starts: they apply on the next Start game or map restart.
FUN_RULES = {
    "sv_funweapons": ("Weapons", "0", "everyone gets a random weapon of this kind on every spawn (weapons.gsc)",
                      {"0": "classes (normal)", "1": "knife only", "2": "snipers only", "3": "pistols only",
                       "4": "shotguns only", "5": "rockets (refill)", "6": "riot shields", "7": "roulette (any)",
                       "8": "akimbo", "9": "one in the chamber", "10": "AC-130 cannons", "11": "semtex only",
                       "12": "bomberman (C4 / claymores)", "13": "throwing knives", "14": "noob tubes",
                       "15": "gun game", "16": "gun game extended"}),
    "sv_funammo": ("Infinite ammo", "0", "magazine stays full, no reloading, for everyone (weapons.gsc)", ON_OFF),
    "sv_funlottery": ("AC-130 lottery", "0", "every spawn has this chance to come with an AC-130 cannon (weapons.gsc)",
                      {"0": "off", "3": "1 in 3", "6": "1 in 6", "10": "1 in 10"}),
    "sv_funrotate": ("AC-130 rotation", "0", "one player at a time holds the AC-130 cannon this long, or until they die, then it moves on (weapons.gsc)",
                     {"0": "off", "30": "30s each", "60": "60s each", "120": "2 min each"}),
    "sv_funpotato": ("Hot potato", "0", "one random player carries a bomb: get a kill to pass it on, or explode (weapons.gsc)",
                     {"0": "off", "15": "15s fuse", "20": "20s fuse", "30": "30s fuse"}),
    "sv_funairkill": ("Air support per kill", "0", "kills hand out a random air killstreak that stacks up: predator, harrier, choppers, AC-130 (weapons.gsc)",
                      {"0": "off", "1": "every kill", "2": "every 2 kills", "3": "every 3 kills"}),
    "sv_sdroulette": ("S&D round roulette", "0", "Search & Destroy: every round gets a random modifier (knife round, snipers, moon, ...), replacing Weapons (sdfun.gsc)", ON_OFF),
    "sv_sdclutch": ("S&D clutch mode", "0", "Search & Destroy: the last player alive on a team gets radar, endless ammo and extra speed (sdfun.gsc)", ON_OFF),
    "sv_sdhunted": ("S&D hunted carrier", "0", "Search & Destroy: the bomb carrier shows on the enemy minimap but runs faster (sdfun.gsc)", ON_OFF),
    "sv_sdrevive": ("S&D revive", "0", "Search & Destroy: stand on a dead teammate's green marker for 3s to bring them back, once per round (sdfun.gsc)", ON_OFF),
    "scr_game_hardpoints": ("Killstreaks", "1", "killstreak rewards", ON_OFF),
    "scr_game_perks": ("Perks", "1", "perks from classes", ON_OFF),
    "scr_game_allowkillcam": ("Killcam", "1", "replay of your death", ON_OFF),
    # the game itself reads g_hardcore: lobby.gsc sets it from this one
    "scr_hardcore": ("Hardcore", "0", "30 health without regen (whatever Health says), no crosshair, almost no HUD", ON_OFF),
    "sv_hardcorekillcam": ("Killcam in hardcore", "1", "off = no killcam while Hardcore is on (lobby.gsc)", ON_OFF),
    "scr_team_fftype": ("Friendly fire", "0", "what happens when you shoot a teammate",
                        {"0": "off", "1": "on", "2": "reflect", "3": "shared"}),
    "scr_player_maxhealth": ("Health", "100", "player health, 30 = one shot kills, 300 = tank", None),
    "scr_player_healthregentime": ("Health regen (s)", "5", "seconds before health comes back", None),
}
# cheat protected: the server ignores them from the config and rcon, so save_cfg also
# writes a copy as sv_fun_<name> and lobby.gsc applies it from the game script
CHEAT_DVARS = ("bg_fallDamageMinHeight", "bg_fallDamageMaxHeight")
# what the stock hardcore modes change besides g_hardcore: save_cfg, and lobby.gsc at every match start
HARDCORE_HEALTH = {"scr_player_maxhealth": "30", "scr_player_healthregentime": "0"}
# voice chat is always on, for everyone: both teams, dead or alive (lobby.gsc keeps g_deadChat on,
# which the game turns off in modes with one life)
VOICE = {"sv_voice": "1", "sv_alltalk": "1", "g_deadChat": "1"}
NO_FALL_DAMAGE = {"bg_fallDamageMinHeight": "9998", "bg_fallDamageMaxHeight": "9999"}
# One-click Fun setups, in groups: group -> name -> (hint, dvars that differ from the
# defaults). They only fill the fields; the numbers stay editable before Save.
FUN_PRESETS = {
    "Movement": {
        "Normal": ("stock MW2", {}),
        "Moon": ("low gravity, floaty high jumps, soft landings",
                 {"g_gravity": "150", "jump_height": "120", **NO_FALL_DAMAGE}),
        "Super jump": ("jump onto rooftops, never die from falling",
                       {"jump_height": "350", **NO_FALL_DAMAGE}),
        "Speed demon": ("run fast, sprint forever",
                        {"g_speed": "320", "player_sprintUnlimited": "1", "jump_slowdownEnable": "0"}),
        "Bunny hop": ("keep speed between jumps",
                      {"g_speed": "230", "jump_height": "60", "jump_slowdownEnable": "0", "player_sprintUnlimited": "1"}),
        "Parkour": ("fast, high jumps, no fall damage",
                    {"g_speed": "260", "jump_height": "110", "g_gravity": "650", "jump_slowdownEnable": "0",
                     "player_sprintUnlimited": "1", **NO_FALL_DAMAGE}),
        "Heavy metal": ("double gravity, slow, short jumps",
                        {"g_gravity": "1600", "jump_height": "22", "g_speed": "150"}),
        "Glass legs": ("any small drop hurts, a big one kills",
                       {"bg_fallDamageMinHeight": "40", "bg_fallDamageMaxHeight": "120"}),
    },
    "Weapons": {
        "Knife fight": ("knives only, fast and jumpy, no killstreaks",
                        {"sv_funweapons": "1", "g_speed": "240", "jump_height": "60", "scr_game_hardpoints": "0",
                         "player_sprintUnlimited": "1"}),
        "Ninja": ("knives only, silent leaps across the map, no killcam",
                  {"sv_funweapons": "1", "g_gravity": "400", "jump_height": "150", "g_speed": "260",
                   "scr_game_allowkillcam": "0", "scr_game_hardpoints": "0", **NO_FALL_DAMAGE}),
        "Sniper duel": ("snipers only, one shot, no killstreaks",
                        {"sv_funweapons": "2", "scr_player_maxhealth": "30", "scr_game_hardpoints": "0"}),
        "Trickshot": ("snipers, floaty jumps, keep speed after landing: spin and quickscope",
                      {"sv_funweapons": "2", "g_gravity": "500", "jump_height": "100", "g_speed": "230",
                       "jump_slowdownEnable": "0", "scr_game_hardpoints": "0", **NO_FALL_DAMAGE}),
        "Pistol whip": ("pistols only, extra health", {"sv_funweapons": "3", "scr_player_maxhealth": "150"}),
        "Shotgun rush": ("shotguns only, fast, sprint forever",
                         {"sv_funweapons": "4", "g_speed": "250", "player_sprintUnlimited": "1", "jump_slowdownEnable": "0"}),
        "Akimbo madness": ("two guns at once, endless ammo, run fast",
                           {"sv_funweapons": "8", "sv_funammo": "1", "g_speed": "220", "player_sprintUnlimited": "1"}),
        "One in the chamber": ("Deagle with one bullet, every kill gives one more, one shot kills",
                               {"sv_funweapons": "9", "scr_player_maxhealth": "30", "scr_game_hardpoints": "0",
                                "scr_game_perks": "0"}),
        "Shield bash": ("riot shields only, melee to kill", {"sv_funweapons": "6", "scr_game_hardpoints": "0"}),
        "Sticky situation": ("semtex only, refills every second, no killstreaks",
                             {"sv_funweapons": "11", "scr_game_hardpoints": "0"}),
        "Bomberman": ("knife plus C4 or claymores that refill, trap the map",
                      {"sv_funweapons": "12", "scr_game_hardpoints": "0"}),
        "Knife thrower": ("throwing knives only, floaty jumps for trickshots",
                          {"sv_funweapons": "13", "g_gravity": "500", "jump_height": "80", "scr_game_hardpoints": "0",
                           **NO_FALL_DAMAGE}),
        "Noob tube war": ("Thumpers only, endless grenades",
                          {"sv_funweapons": "14", "scr_game_hardpoints": "0"}),
        "Gun game": ("every kill gives the next weapon (melee kills only on the knife level), a melee death takes one back, a knife kill at the end wins (best in Free-for-all)",
                     {"sv_funweapons": "15", "scr_game_hardpoints": "0", "scr_game_perks": "0"}),
        "Gun game extended": ("gun game with a 45 level ladder: pistols to snipers, launchers, riot shield, knife, throwing knife last (only a knife throw kill wins)",
                              {"sv_funweapons": "16", "scr_game_hardpoints": "0", "scr_game_perks": "0"}),
        "Gunship war": ("everyone holds an AC-130 cannon, floaty jumps, blasts launch you",
                        {"sv_funweapons": "10", "g_knockback": "5000", "g_gravity": "400", "jump_height": "80",
                         "scr_game_hardpoints": "0", **NO_FALL_DAMAGE}),
    },
    "Party": {
        "Rocket ride": ("explosions launch players across the map",
                        {"g_knockback": "6000", "g_gravity": "500", **NO_FALL_DAMAGE}),
        "Rocket arena": ("rockets that refill, explosions launch you, no fall damage",
                         {"sv_funweapons": "5", "g_knockback": "4000", "g_gravity": "500", "jump_height": "80",
                          "scr_game_hardpoints": "0", **NO_FALL_DAMAGE}),
        "Space snipers": ("snipers on the moon",
                          {"sv_funweapons": "2", "g_gravity": "100", "jump_height": "200", **NO_FALL_DAMAGE}),
        "Roulette": ("random weapon every spawn", {"sv_funweapons": "7"}),
        "Hot potato": ("one player carries a 20s bomb: get a kill or explode", {"sv_funpotato": "20"}),
        "Air raid": ("every kill hands out a random air killstreak, they stack up", {"sv_funairkill": "1"}),
        "Spray and pray": ("random weapon every spawn, ammo never runs out",
                           {"sv_funweapons": "7", "sv_funammo": "1"}),
        "Old school": ("CoD classic: no killstreaks, no perks, high jumps, no fall damage",
                       {"scr_game_hardpoints": "0", "scr_game_perks": "0", "jump_height": "64", **NO_FALL_DAMAGE}),
        "One shot": ("every hit kills, no regen",
                     {"scr_player_maxhealth": "30", "scr_player_healthregentime": "0"}),
        "Tanks": ("triple health, fast regen, slow walk",
                  {"scr_player_maxhealth": "300", "scr_player_healthregentime": "2", "g_speed": "160"}),
        "Juggernauts": ("huge health, endless ammo, slow and heavy, no knockback",
                        {"scr_player_maxhealth": "500", "sv_funammo": "1", "g_speed": "140", "g_gravity": "1200",
                         "g_knockback": "0"}),
        "Glass cannons": ("hardcore, friendly fire reflects, killcam off",
                          {"scr_hardcore": "1", "scr_team_fftype": "2", "scr_game_allowkillcam": "0"}),
        "S&D party": ("Search & Destroy with round roulette, clutch mode, hunted carrier and revives",
                      {"sv_sdroulette": "1", "sv_sdclutch": "1", "sv_sdhunted": "1", "sv_sdrevive": "1"}),
        "Chaos": ("friendly fire on, rockets launch you, moon gravity",
                  {"scr_team_fftype": "1", "g_knockback": "5000", "g_gravity": "200", "jump_height": "100",
                   **NO_FALL_DAMAGE}),
    },
}
# The server runs as a lobby (party) server, so map changes keep everyone connected. It only
# sits in the lobby at start: the UI then starts the saved map and mode, and every match
# that ends loads the next one itself (vote.gsc). The lobby never starts one by itself.
LOBBY_ARGS = ["+set", "party_enable", "1"]
# ends the match on "sv_tolobby 1" (End match): the scoreboard shows, then the next map loads
LOBBY_GSC = Path(__file__).resolve().parent / "lobby.gsc"
# weapon modes (knife only, snipers, ...) from the Fun panel's sv_funweapons
WEAPONS_GSC = Path(__file__).resolve().parent / "weapons.gsc"
# per-player actions from the Players table (kill, launch, give, ...) via sv_uicmd
PLAYERS_GSC = Path(__file__).resolve().parent / "players.gsc"
# Search & Destroy extras from the Fun panel (round roulette, clutch, hunted carrier, revive)
SD_GSC = Path(__file__).resolve().parent / "sdfun.gsc"
# in-game game type and map picks for everyone (!gt, !map, !menu); reads VOTE_LIST
VOTE_GSC = Path(__file__).resolve().parent / "vote.gsc"
VOTE_LIST = "scriptdata/vote.txt"  # in userraw, where IW4x's FileRead looks
# Bot names, one "name,clan tag" per line (no comments: every line is a name). IW4x's own files
# bring a bots.txt (main/iw4x/x86/iw4x_00.iwd) that starts with eight joke names like /dev/full,
# and bots take names from the top; this one in userraw wins over it. IW4x reads it once, when
# the first bot joins, so a change applies from the next server start.
BOTS_TXT = Path(__file__).resolve().parent / "bots.txt"
# What bots say in chat instead of Bot Warfare's English lines: botchat.gsc reads botchat.txt
# (in userraw/scriptdata) at the start of every match. FileRead returns at most 64 KB.
BOTCHAT_GSC = Path(__file__).resolve().parent / "botchat.gsc"
BOTCHAT_TXT = Path(__file__).resolve().parent / "botchat.txt"
PLAYER_ACTIONS = {"kill", "launch", "up", "give"}
# weapons the Players table can give: name -> weapon id
GIVE_WEAPONS = {
    "Intervention": "cheytac_mp", "Barrett .50cal": "barrett_mp", "ACR": "masada_mp", "M4A1": "m4_mp",
    "AK-47": "ak47_mp", "Vector": "kriss_mp", "UMP45": "ump45_mp", "AA-12": "aa12_mp", "SPAS-12": "spas12_mp",
    "M240": "m240_mp", "Desert Eagle": "deserteagle_mp", "Akimbo 1887s": "model1887_akimbo_mp",
    "RPG-7": "rpg_mp", "Javelin": "javelin_mp", "Riot shield": "riotshield_mp",
    # the guns of the air killstreaks as hand weapons (Fun "Air support per kill" gives the real killstreaks)
    "AC-130 cannon": "ac130_105mm_mp", "AC-130 40mm": "ac130_40mm_mp", "AC-130 25mm": "ac130_25mm_mp",
    "Predator missile": "remotemissile_projectile_mp", "Harrier cannon": "harrier_20mm_mp",
    "Chopper gunner minigun": "cobra_player_minigun_mp", "Attack heli gun": "cobra_20mm_mp",
    "Pave Low minigun": "pavelow_minigun_mp",
}
# Our own playlist file: the stock playlists set "rule party_minplayers 4" (re-applied on
# every return to the lobby), so with enough players the lobby starts the next playlist
# map by itself, and that list includes DLC maps that aren't installed.
LOBBY_PLAYLIST = "playlists_lobby.info"
# restart the game server when it runs but hasn't answered for this long (it can hang at start)
WATCHDOG_SECONDS = 90
# S&D round wins needed to win when the Game panel's Win limit is empty (the game's own default is 4)
SD_WINLIMIT = "12"
# the 16 original MW2 maps
STOCK_MAPS = ["mp_afghan", "mp_boneyard", "mp_brecourt", "mp_checkpoint", "mp_derail", "mp_estate",
              "mp_favela", "mp_highrise", "mp_invasion", "mp_nightshift", "mp_quarry", "mp_rundown",
              "mp_rust", "mp_subbase", "mp_terminal", "mp_underpass"]
# MW2's own DLC maps (Stimulus, then Resurgence): their own group in the mini app
DLC_MAPS = ["mp_complex", "mp_compact", "mp_storm", "mp_overgrown", "mp_crash",
            "mp_abandon", "mp_fuel2", "mp_strike", "mp_trailerpark", "mp_vacant"]
# community maps whose entities have everything S&D needs: attacker and defender spawns, the bomb
# and two bomb sites (checked in their zone files). IW4x's ports of MW2's pre-release maps
# (*_sh, *_tropical, *_long, mp_storm_spring, mp_firingrange) and the maps pack's custom maps
# can't be read that way, so they stay out until tested in game.
SD_COMMUNITY_MAPS = ["mp_alpha", "mp_backlot", "mp_bloc", "mp_bravo", "mp_broadcast", "mp_carentan",
                     "mp_cargoship", "mp_citystreets", "mp_convoy", "mp_countdown", "mp_crash_snow",
                     "mp_cross_fire", "mp_dome", "mp_farm", "mp_hardhat", "mp_killhouse", "mp_nuked",
                     "mp_paris", "mp_pipeline", "mp_plaza2", "mp_seatown", "mp_shipment", "mp_showdown",
                     "mp_underground", "mp_village"]
# the maps S&D is offered on (Game panel, mini app, in-game menu)
SD_MAPS = set(STOCK_MAPS) | set(DLC_MAPS) | set(SD_COMMUNITY_MAPS)

app = FastAPI()


# ---------- login ----------
# One password (UI_PASSWORD) on a login form, then a signed session cookie. The signing
# secret is session.key in the data dir (a volume in Docker); deleting it logs everyone out.

SESSION_KEY_FILE = DATA_DIR / "session.key"
SESSION_COOKIE = "iw4x_session"
SESSION_DAYS = 30
AUTH_OPEN = {"/login", "/api/auth/login"}  # work without a session


def session_key() -> bytes:
    if not SESSION_KEY_FILE.exists():
        SESSION_KEY_FILE.write_text(secrets.token_hex(32))
    return SESSION_KEY_FILE.read_text().strip().encode()


def session_cookie() -> str:
    expires = str(int(time.time()) + SESSION_DAYS * 86400)
    return expires + "." + hmac.new(session_key(), expires.encode(), hashlib.sha256).hexdigest()


def logged_in(request: Request) -> bool:
    expires, _, sig = request.cookies.get(SESSION_COOKIE, "").partition(".")
    good = hmac.new(session_key(), expires.encode(), hashlib.sha256).hexdigest()
    return expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(sig, good)


def basic_auth_ok(request: Request) -> bool:
    """HTTP basic auth, for scripts like task stop (curl -u)."""
    try:
        given = base64.b64decode(request.headers.get("authorization", "").removeprefix("Basic ")).decode()
        return secrets.compare_digest(given.split(":", 1)[1].encode(), UI_PASSWORD.encode())
    except (ValueError, IndexError):
        return False


@app.middleware("http")
async def require_password(request: Request, call_next):
    """With UI_PASSWORD set, everything but the login form needs a session."""
    if request.url.path.startswith("/tg/"):
        # the Telegram mini app: Telegram's signature instead of the password (telegram_user),
        # and its page on another server calls this one (TELEGRAM_APP_SERVERS)
        response = Response(status_code=204) if request.method == "OPTIONS" else await call_next(request)
        response.headers.update(TG_CORS)
        return response
    if UI_PASSWORD and request.url.path not in AUTH_OPEN and not logged_in(request) and not basic_auth_ok(request):
        if request.url.path == "/":
            return RedirectResponse("/login")
        return Response(status_code=401)
    return await call_next(request)


def installed_maps() -> list[dict]:
    names = {
        p.stem for p in (GAME_DIR / "zone").rglob("mp_*.ff")
        if not p.stem.endswith(("_load", "_shaders"))
    }
    custom = {
        d.name for d in (GAME_DIR / "usermaps").glob("mp_*") if (d / f"{d.name}.ff").exists()
    }
    maps = [
        {"id": n, "name": MAP_NAMES.get(n, n), "custom": n in custom and n not in names, "stock": n in STOCK_MAPS,
         "dlc": n in DLC_MAPS, "sd": n in SD_MAPS}
        for n in (names | custom) - BROKEN_MAPS
    ]
    return sorted(maps, key=lambda m: m["name"])


@cache
def gametypes() -> dict[str, str]:
    """Stock modes plus any gametype script found in iwd archives or userraw."""
    ids = set(GAMETYPE_NAMES)
    pattern = re.compile(r"maps/mp/gametypes/([a-z0-9]+)\.gsc$", re.IGNORECASE)
    for iwd in [*GAME_DIR.glob("main/**/*.iwd"), *GAME_DIR.glob("userraw/*.iwd")]:
        try:
            ids |= {m[1].lower() for n in zipfile.ZipFile(iwd).namelist() if (m := pattern.search(n))}
        except zipfile.BadZipFile:
            continue
    ids |= {p.stem.lower() for p in GAME_DIR.glob("userraw/maps/mp/gametypes/*.gsc") if not p.stem.startswith("_")}
    names = {g: GAMETYPE_NAMES.get(g, g) for g in ids}
    return dict(sorted(names.items(), key=lambda kv: kv[1]))


# ---------- server.cfg ----------

def read_cfg() -> dict[str, str]:
    values = {}
    if CFG.exists():
        for line in CFG.read_text().splitlines():
            m = re.match(r'\s*seta?\s+(\S+)\s+"(.*)"', line)
            if m:
                values[m.group(1)] = m.group(2)
    return values


def config_view() -> dict:
    v = read_cfg()
    gt = v.get("g_gametype", "war")
    return {
        "hostname": v.get("sv_hostname", ""),
        "password": v.get("g_password", ""),
        "rcon_password": v.get("rcon_password", ""),
        "maxclients": int(v.get("sv_maxclients", "18")),
        "lan_only": v.get("sv_lanOnly", "1") == "1",
        "fun": {k: v.get(k, d[1]) for k, d in {**FUN_DVARS, **FUN_RULES}.items()},
        "gametype": gt,
        **{k: v.get(f"scr_{gt}_{k}", "") for k in MODE_LIMITS},
        "map": v.get("ui_mapname", ""),
        "bots_fill": int(v.get("bots_manage_fill", "0")),
        "bots_fill_mode": v.get("bots_manage_fill_mode", "0"),
        "bots_skill": v.get("bots_skill", "0"),
    }


class Config(BaseModel):
    hostname: str
    password: str
    rcon_password: str
    maxclients: int
    lan_only: bool
    fun: dict[str, str] = {}
    bots_fill: int
    bots_fill_mode: str
    bots_skill: str


def clean(s: str) -> str:
    return s.replace('"', "").replace("\n", "").strip()


def fun_value(key: str, raw: str) -> str:
    """A Fun field's value: a number (or one of its choices); empty = the game's default."""
    _, default, _, choices = {**FUN_DVARS, **FUN_RULES}[key]
    val = clean(raw) or default
    if not re.fullmatch(r"-?\d+(\.\d+)?", val) or (choices and val not in choices):
        raise HTTPException(400, f"{key}: invalid value")
    if key in CHEAT_DVARS and float(val) < 1:  # the game rejects these below 1
        raise HTTPException(400, f"{FUN_DVARS[key][0]}: 1 or more (9999 = no fall damage)")
    return val


def set_hardcore(v: dict[str, str], on: bool) -> None:
    """Switches hardcore in v. Off brings the normal health back; save_cfg sets hardcore's."""
    v["scr_hardcore"] = "1" if on else "0"
    if not on and HARDCORE_HEALTH.items() <= v.items():
        v.update({key: FUN_RULES[key][1] for key in HARDCORE_HEALTH})


def write_cfg(c: Config) -> None:
    if c.bots_skill not in BOT_SKILLS or c.bots_fill_mode not in ("0", "1"):
        raise HTTPException(400, "invalid bot settings")
    v = read_cfg()
    hardcore = v.get("scr_hardcore")
    for key in {**FUN_DVARS, **FUN_RULES}:
        v[key] = fun_value(key, c.fun.get(key, ""))
    if hardcore == "1" != v["scr_hardcore"]:
        set_hardcore(v, False)  # the form still has hardcore's health
    v.update({
        "sv_hostname": clean(c.hostname),
        "sv_lanOnly": "1" if c.lan_only else "0",
        "sv_maxclients": str(max(1, min(c.maxclients, 18))),
        "party_maxplayers": str(max(1, min(c.maxclients, 18))),
        "g_password": clean(c.password),
        "rcon_password": clean(c.rcon_password),
        "bots_manage_fill": str(max(0, min(c.bots_fill, 17))),
        "bots_manage_fill_mode": c.bots_fill_mode,
        "bots_skill": c.bots_skill,
        "bots_manage_fill_kick": "1",                  # remove bots when players join or the number goes down
        "bots_main_waitForHostTime": "0",              # a dedicated server has no host: don't wait 10 s for one
    })
    save_cfg(v)


def save_cfg(v: dict[str, str]) -> None:
    # always a lobby server: an old "party_enable 0" would end the lobby on "exec server.cfg"
    v["party_enable"] = "1"
    v.update(VOICE)
    v.setdefault("sv_hardcorekillcam", FUN_RULES["sv_hardcorekillcam"][1])
    if v.get("scr_hardcore") == "1":
        v.update(HARDCORE_HEALTH)
    for key in ("sv_mapRotation", "lobby_playlist", "sv_hangout_enabled", "sv_vote_enabled"):  # left over from older versions
        v.pop(key, None)
    for key in CHEAT_DVARS:
        if key in v:
            v[f"sv_fun_{key}"] = v[key]
    v.setdefault("scr_sd_winlimit", SD_WINLIMIT)  # empty S&D Win limit = ours, not the game's 4
    lines = ["// IW4x LAN dedicated server (edited by server-ui)"]
    lines += [f'set {k} "{val}"' for k, val in v.items()]
    CFG.write_text("\n".join(lines) + "\n")


# ---------- process control ----------

def server_procs() -> list[psutil.Process]:
    """The dedicated server (and on macOS its wine wrapper); never shells that merely mention it.
    Under Wine the server's command line starts with its Windows path (C:\\... or Z:\\...)."""
    found = []
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            cmd = " ".join(proc.info["cmdline"] or [])
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
        if "iw4x.exe" not in cmd or "-dedicated" not in cmd:
            continue
        if IS_WINDOWS:
            real = (proc.info["name"] or "").lower() == "iw4x.exe"
        else:
            # Linux: "wine iw4x.exe ..." until Wine rewrites it to the Windows path,
            # or (Debian's Wine 8) to the bare "iw4x.exe ..."
            real = (bool(re.match(r"[A-Z]:\\", cmd)) or "winewrapper" in cmd
                    or (IS_LINUX and Path(proc.info["cmdline"][0]).name.startswith(("wine", "iw4x.exe"))))
        if real:
            found.append(proc)
    return found


def server_pids() -> list[int]:
    return [p.pid for p in server_procs()]


def install_lobby_gsc() -> None:
    """The server loads custom scripts on every map load, so this also reaches a running server."""
    for src in (LOBBY_GSC, WEAPONS_GSC, PLAYERS_GSC, SD_GSC, VOTE_GSC, BOTCHAT_GSC):
        dest = GAME_DIR / "userraw" / "scripts" / "mp" / src.name
        if GAME_DIR.exists() and (not dest.exists() or dest.read_bytes() != src.read_bytes()):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    if GAME_DIR.exists():
        # maps and modes for vote.gsc: map<TAB>id<TAB>name[<TAB>sd], mode<TAB>id<TAB>name
        lines = [f"map\t{m['id']}\t{m['name']}" + ("\tsd" if m["sd"] else "") for m in installed_maps()]
        lines += [f"mode\t{g}\t{name}" for g, name in gametypes().items()]
        dest = GAME_DIR / "userraw" / VOTE_LIST
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(("\n".join(lines) + "\n").encode())
        (GAME_DIR / "userraw" / "bots.txt").write_bytes(BOTS_TXT.read_bytes())
        (dest.parent / "botchat.txt").write_bytes(BOTCHAT_TXT.read_bytes())


# A joining client asks for the lobby playlist, and the server answers with this file (zlib) in
# one UDP datagram. Over about 1472 bytes it gets split into IP fragments, which some networks
# drop: Zenlayer's (Istanbul) drops them all, and the client gives up with "playlist request
# timeout". So the file has only what the game reads, and must compress to less than this
PLAYLIST_PACKET_BUDGET = 1400
OTHER_LANGUAGE = re.compile(rb"(name|description) (?!english )\w+ ")


def slim_definition(block: bytes) -> bytes:
    """A stock gametype definition without comments, padding and names in other languages."""
    lines = []
    for line in block.replace(b"\r\n", b"\n").split(b"\n"):
        line = re.sub(rb"[ \t]+", b" ", line.split(b"//")[0]).strip()
        if line and not OTHER_LANGUAGE.match(line):
            lines.append(line)
    return b"\n".join(lines) + b"\n\n"  # a blank line after each, as in the stock file


def install_lobby_playlist() -> bool:
    """Writes userraw/playlists_lobby.info: the stock definitions of the modes the playlists use
    plus one playlist per mode, whose rules never let the lobby start a match itself (needs 18
    players and a 27 hour countdown). The UI starts matches with xpartygo, which skips both,
    on the map it picked: a playlist's map list is never used, so each has one map.
    Clients take the mode name in the lobby and on the loading screen from the playlist
    entry, hence a playlist per mode. The server reads this file once, at start."""
    stock = GAME_DIR / "main" / "iw4x" / "x86" / "playlists_default.info"
    if not stock.exists():
        return False
    data = stock.read_bytes()
    gametypes_only = data[:m.start()] if (m := re.search(rb"^playlist ", data, re.MULTILINE)) else data
    # playlist gametype ids differ from the scripts they run (tdm -> war, ffa -> dm, hq -> koth):
    # the first definition per script is the plain mode, then come hc_ / die_ variants (unused:
    # hardcore is the Fun panel's scr_hardcore on any mode)
    definitions: dict[str, bytes] = {}
    playlist_ids: dict[str, str] = {}
    for block in re.split(rb"(?m)^(?=gametype )", gametypes_only)[1:]:
        gid = re.match(rb"gametype (\w+)", block)[1].decode()
        if script := re.search(rb"(?m)^script (\w+)", block):
            definitions[gid] = slim_definition(block)
            playlist_ids.setdefault(script[1].decode(), gid)
    maxplayers = read_cfg().get("party_maxplayers", "18")
    modes = [g for g in gametypes() if g in playlist_ids]
    playlists = []
    for i, mode in enumerate(modes, 1):
        playlists += [
            f"playlist {i}",
            f'name english "Lobby {mode}"',
            "rule party_minplayers 18",
            f"rule party_maxplayers {maxplayers}",
            "rule party_matchedplayercount 1",
            "rule party_gameStartTimerLength 99999",
            "",  # rules, then the map list, as in the stock file
            f"{STOCK_MAPS[0]},{playlist_ids[mode]},1",
            "",
        ]
    used = {playlist_ids[mode] for mode in modes}
    content = b"".join(d for gid, d in definitions.items() if gid in used)
    content += ("\n".join(playlists) + "\n").encode()
    packed = len(zlib.compress(content, 9))
    print(f"lobby playlist: {len(modes)} modes, {len(content)} bytes, {packed} compressed", flush=True)
    if packed > PLAYLIST_PACKET_BUDGET:
        print(f"lobby playlist: over {PLAYLIST_PACKET_BUDGET} bytes compressed, players behind networks "
              "that drop IP fragments (Istanbul) can't join", flush=True)
    dest = GAME_DIR / "userraw" / LOBBY_PLAYLIST
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    return True


def lobby_text() -> str:
    """The lobby playlist file, which is what the running server loaded."""
    try:
        return (GAME_DIR / "userraw" / LOBBY_PLAYLIST).read_text(errors="replace")
    except OSError:
        return ""


def lobby_playlists() -> dict[str, str]:
    """The lobby playlist of each mode: its index (0-based, for the playlist command)."""
    modes = re.findall(r'^name english "Lobby (\w+)"', lobby_text(), re.MULTILINE)
    return {m: str(i) for i, m in enumerate(modes)}


def lobby_playlist(mode: str) -> str:
    """Index of the lobby playlist for this mode. A mode with no playlist definition (a custom
    gametype) uses Team Deathmatch's."""
    playlists = lobby_playlists()
    return playlists.get(mode, playlists.get("war", "0"))


def lobby_label(mode: str) -> str | None:
    """The mode name of the mode's lobby playlist, which clients show (party_gametype)."""
    text = lobby_text()
    for m in (mode, "war"):
        if entry := re.search(rf'^name english "Lobby {m}"\n(?:.*\n)*?\w+,(\w+),1$', text, re.MULTILINE):
            name = re.search(rf'^gametype {entry[1]}\n(?:.*\n)*?name english "(.*?)"', text, re.MULTILINE)
            return name[1] if name else None
    return None


def start_server() -> None:
    global last_alive, rcon_gap
    if server_pids():
        return
    last_alive = time.monotonic()
    install_lobby_gsc()
    if CFG.exists() and ("scr_sd_winlimit" not in (v := read_cfg()) or not VOICE.items() <= v.items()
                         or "sv_hardcorekillcam" not in v
                         or (v.get("scr_hardcore") == "1" and not HARDCORE_HEALTH.items() <= v.items())):
        save_cfg(v)  # a server.cfg from before the S&D Win limit default, voice for all or hardcore's health gets them
    # g_logSync 1: games_mp.log gets every line right away, for the kill stats (Stats)
    args = ["-dedicated", "+set", "net_port", str(PORT), "+set", "rcon_timeout", str(RCON_TIMEOUT_MS),
            "+set", "g_logSync", "1", "+exec", "server.cfg"]
    args += LOBBY_ARGS
    if install_lobby_playlist():
        # sv_lobby_playlists "war:10,dom:3,...": vote.gsc switches the playlist itself
        playlists = ",".join(f"{m}:{i}" for m, i in lobby_playlists().items())
        args += ["+set", "playlistFilename", LOBBY_PLAYLIST, "+set", "sv_lobby_playlists", playlists,
                 "+playlist", lobby_playlist(read_cfg().get("g_gametype", "war"))]
    else:
        args += ["+playlist", "0"]
    if IS_WINDOWS:
        cmd = [str(GAME_DIR / "iw4x.exe"), *args]
        detach = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
    elif IS_LINUX:
        cmd = [WINE, "iw4x.exe", *args]
        detach = {"start_new_session": True}
    else:
        cmd = [WINE, "--bottle", BOTTLE, "--cx-app", "iw4x.exe", *args]
        detach = {"start_new_session": True}
    subprocess.Popen(cmd, cwd=GAME_DIR, stdout=LOG.open("w"), stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, **detach)
    rcon_gap = FAST_RCON_GAP  # it runs with RCON_TIMEOUT_MS


def stop_server() -> None:
    for force in (False, True):
        procs = server_procs()
        if not procs:
            return
        for proc in procs:
            try:
                proc.kill() if force else proc.terminate()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(procs, timeout=15)


# ---------- network queries ----------

def udp(msg: str, timeout: float = 1.0) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    s.sendto(b"\xff\xff\xff\xff" + msg.encode() + b"\n", ("127.0.0.1", PORT))
    parts = []
    try:
        while True:
            data = s.recv(65535)[4:].decode(errors="replace")
            parts.append(data.split("\n", 1)[1] if "\n" in data else "")
            s.settimeout(0.1)  # the rest of a long answer follows right away
    except OSError:
        pass
    finally:
        s.close()
    return "".join(parts)


# IW4x drops rcon requests from an address that arrive within rcon_timeout of the previous one:
# 500 ms by default, so a mode change (~20 requests) took ~15 s more than it needs to.
# start_server runs the game with 100 ms; a game server the app didn't start keeps the slow pace.
# The server takes packets once a frame (50 ms), so requests 0.25 s apart can look 0.2 s apart
# to it, or less while it's busy (a map load): 0.15 s of margin
RCON_TIMEOUT_MS = 100
FAST_RCON_GAP = 0.25
rcon_gap = 0.6
rcon_lock = threading.RLock()  # held across several rcon() calls that must go back to back
last_rcon = 0.0


def rcon(cmd: str) -> str:
    global last_rcon
    with rcon_lock:
        time.sleep(max(0.0, last_rcon + rcon_gap - time.monotonic()))
        try:
            return udp(f'rcon {read_cfg().get("rcon_password", "")} {cmd}')
        finally:
            last_rcon = time.monotonic()


def strip_colors(s: str) -> str:
    return re.sub(r"\^\d", "", s)


def live_status() -> dict | None:
    raw = udp("getstatus", 0.7)
    if not raw:
        return None
    info = raw.split("\n", 1)[0].split("\\")[1:]
    kv = dict(zip(info[::2], info[1::2]))
    players = []
    row = re.compile(r"^\s*(\d+)\s+(-?\d+)\s+(\S+)\s+(\S+)\s+(.*?)\s+(\d+)\s+(\S+)\s+(-?\d+)\s+(\d+)\s*$")
    status = rcon("status")  # "map: ..." during a match, "Server is not running." in the lobby
    if not status.lstrip().startswith("map:") and "Server is not running" not in status:
        # no answer in time, e.g. while the server restarts an S&D round: ask once more
        status = rcon("status")
    for line in status.splitlines():
        m = row.match(line)
        if m:
            players.append({
                "num": int(m[1]), "score": m[2], "ping": m[3], "guid": m[4],
                "name": strip_colors(m[5]), "address": m[7], "bot": m[4].startswith("bot"),
            })
    in_game = status.lstrip().startswith("map:")
    # neither: no usable answer, so not known whether a match runs (never taken as the lobby)
    lobby = "Server is not running" in status
    if not in_game and not lobby:
        print(f"rcon status: no usable answer ({status.strip()[:60]!r}), lobby or match unknown", flush=True)
    lobby_count = 0
    if not in_game:
        # IW4x can't list lobby members, but getinfo counts them
        info = udp("getinfo", 0.7).split("\\")[1:]
        lobby_count = int(dict(zip(info[::2], info[1::2])).get("clients", "0").strip() or 0)
    return {
        "hostname": strip_colors(kv.get("sv_hostname", "")),
        "map": kv.get("mapname", ""),
        "gametype": kv.get("g_gametype", ""),
        "version": kv.get("shortversion", ""),
        "in_game": in_game,
        "lobby": lobby,
        "players": players,
        "lobby_count": lobby_count,
    }


def lan_ip() -> str:
    """Address of the interface that routes outward (no packet is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


lobby_started = False  # the match after this lobby visit has been started
starting_match = threading.Event()  # Start game is passing through the lobby: don't start one here too
last_alive = time.monotonic()  # last time the game server answered (watchdog)
# a map load can report "lobby" for a moment: the lobby counts once it lasts this long
LOBBY_CONFIRM_SECONDS = 15
lobby_since = 0.0  # when the server started reporting the lobby; 0 = it doesn't
# a match start the lobby dropped: started again when the lobby lasts this long after it
LOBBY_RETRY_SECONDS = 60
lobby_start_at = 0.0
lobby_start = threading.Lock()  # one start from the lobby at a time (poll loop, page polls)


def dvar(name: str) -> str | None:
    """A dvar's value, None when the server didn't answer or doesn't have it."""
    m = re.search(rf'"{re.escape(name)}" is: "(.*?)\^7"', rcon(name))
    return m[1] if m else None


def set_playlist(mode: str, settle: float = 1.0) -> bool:
    """Switches the lobby to the mode's playlist and reads it back: a match takes its mode from
    the playlist, and a busy server (e.g. right after start) can drop the rcon command.
    In the lobby, a switch re-picks the lobby map: it settles first; during a match (settle 0)
    the switch only waits for the lobby."""
    index = lobby_playlist(mode)
    for _ in range(3):
        if dvar("playlist") == index:
            return True
        rcon(f"playlist {index}")
        time.sleep(settle)
    return dvar("playlist") == index


def go_from_lobby(mode: str) -> bool:
    """Lobby -> match on server.cfg's map and settings, in this mode. The match runs the mode of
    the lobby's playlist, and clients name it on the loading screen and the scoreboard for as
    long as the match runs (map changes too: only the lobby can switch it), hence
    sv_party_mode, which tells a map change to a new mode that it must pass through the lobby.
    The lobby takes the playlist it opens with right away, a later switch a while later (see
    start_match). False when the lobby didn't take the mode's playlist."""
    if not set_playlist(mode):
        return False
    rcon("exec server.cfg")
    rcon(f"set sv_party_mode {mode}")
    # xpartygo before the lobby shows the new mode starts the old one (the map is server.cfg's,
    # whatever map the lobby shows)
    label = lobby_label(mode)
    for _ in range(10):
        if not label or (shown := dvar("party_gametype")) == label:
            break
        time.sleep(1)
    else:
        print(f"the lobby still shows {shown}, not {label}: starting anyway", flush=True)
    output = rcon("xpartygo")
    if "StartMatch" not in output:  # the poll starts it again if the lobby stays
        print(f"xpartygo: no match start in the answer ({output.strip()[:80]!r})", flush=True)
    return True


def lobby_next() -> tuple[str, str] | None:
    """The map and mode vote.gsc sent to the lobby to start (sv_lobby_next "<map> <mode>"),
    as a match that changes the mode has to go through it."""
    parts = (dvar("sv_lobby_next") or "").split()
    if len(parts) == 2 and parts[1] in gametypes() and parts[0] in {m["id"] for m in installed_maps()}:
        return parts[0], parts[1]
    return None


def start_from_lobby(nxt: tuple[str, str] | None = None) -> bool:
    """Lobby -> match on the map and mode saved in server.cfg (at server start, or when a
    match fell back to the lobby), or the ones vote.gsc sent (they become the saved ones).
    False when the lobby didn't take the mode's playlist."""
    v = read_cfg()
    if nxt:
        v.update({"ui_mapname": nxt[0], "g_gametype": nxt[1], "ui_gametype": nxt[1]})
        save_cfg(v)
        for key in ("sv_lobby_next", "sv_vote_map", "sv_vote_mode", "sv_vote_next"):
            rcon(f"set {key} none")  # used up, as vote.gsc does when it switches maps itself
    return go_from_lobby(v.get("g_gametype", "war"))


# ---------- Telegram: who joins and leaves ----------
# With TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID set (README: "Join and leave messages in
# Telegram"), the poll loop posts to a Telegram group when a player joins or leaves the
# server; bots are left out. A player counts as gone after LEAVE_SECONDS away while the
# server answers, so a map change, or a game crash or server restart they come back
# from, posts nothing.

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_ON = bool(TELEGRAM_TOKEN and TELEGRAM_CHAT)
TELEGRAM_API = "https://api.telegram.org"
LEAVE_SECONDS = 60
# who is on, so that a restart of the web UI (a deploy) doesn't post them all again
PRESENCE_FILE = DATA_DIR / "presence.json"
PRESENCE_MAX_AGE = 600  # older than this when the web UI starts: not used


def humans_now(st: dict | None) -> dict[str, str] | None:
    """guid -> name of the players (not bots) on the server. None when that isn't known:
    no answer, or a lobby with people in it (IW4x can't list them)."""
    if st is None:
        return None
    if not st["running"]:
        return {}
    live = st["live"]
    if live and live["in_game"]:
        return {p["guid"]: p["name"] for p in live["players"] if not p["bot"] and p["ping"] != "ZMBI"}
    if live and live["lobby"] and live["lobby_count"] == 0:
        return {}
    return None


class Presence:
    """Turns the poll loop's player lists into joins and leaves."""

    def __init__(self, path: Path):
        self.path = path
        self.players: dict[str, str] = {}  # guid -> name: joined and not left yet
        self.away: dict[str, float] = {}  # guid -> seconds missing while the server answered
        self.known = False  # False: the next player list is taken as is, nothing posted
        self.last = 0.0
        self.saved = 0.0
        try:
            saved = json.loads(path.read_text())
            if time.time() - saved["time"] < PRESENCE_MAX_AGE:
                self.players, self.known = dict(saved["players"]), True
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def update(self, humans: dict[str, str] | None, now: float) -> tuple[list[str], list[str]]:
        """Names that joined and that left since the last call (now: time.monotonic())."""
        dt = min(now - self.last, 10.0) if self.last else 0.0
        self.last = now
        if humans is None:
            return [], []
        if not self.known:  # the web UI started with players already on: no news
            self.players, self.known = dict(humans), True
            self.save()
            return [], []
        before = dict(self.players)
        joined = [name for guid, name in humans.items() if guid not in self.players]
        left = []
        for guid in [g for g in self.players if g not in humans]:
            self.away[guid] = self.away.get(guid, 0.0) + dt
            if self.away[guid] >= LEAVE_SECONDS:
                del self.away[guid]
                left.append(self.players.pop(guid))
        for guid in humans:
            self.away.pop(guid, None)
        self.players.update(humans)  # also takes new names
        if self.players != before or time.time() - self.saved > 60:
            self.save()
        return joined, left

    def save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"time": time.time(), "players": self.players}))
            tmp.replace(self.path)
            self.saved = time.time()
        except OSError as e:
            print(f"telegram: can't save {self.path}: {e}", flush=True)


def presence_message(server: str, joined: list[str], left: list[str], playing: list[str]) -> str:
    def bold(names: list[str]) -> str:
        return ", ".join(f"<b>{html.escape(n)}</b>" for n in names)

    lines = []
    if joined:
        lines.append(f"🟢 {bold(joined)} joined {html.escape(server)}")
    if left:
        lines.append(f"🔴 {bold(left)} left {html.escape(server)}")
    playing = sorted(playing, key=str.lower)
    lines.append(f"Playing ({len(playing)}): {html.escape(', '.join(playing))}" if playing else "Nobody playing now")
    return "\n".join(lines)


presence = Presence(PRESENCE_FILE)
telegram_outbox: queue.Queue[tuple[str, bool]] = queue.Queue()
server_name = ""  # sv_hostname, kept for when the server doesn't answer


def report_presence(st: dict | None) -> None:
    global server_name
    if st and st["live"] and st["live"]["hostname"]:
        server_name = st["live"]["hostname"]
    joined, left = presence.update(humans_now(st), time.monotonic())
    if joined or left:
        print(f"players: joined {joined}, left {left}", flush=True)
        text = presence_message(server_name or JOIN_HOST or "the server", joined, left,
                                list(presence.players.values()))
        telegram_outbox.put((text, not joined))  # only leaves: no notification sound


def telegram(method: str, wait: float = 20, **params) -> dict:
    """Calls the Telegram Bot API. A failure comes back as {"ok": False, "description": ...}."""
    req = urllib.request.Request(f"{TELEGRAM_API}/bot{TELEGRAM_TOKEN}/{method}",
                                 data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=wait) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:  # Telegram says why in the body
        try:
            return json.load(e)
        except ValueError:
            return {"ok": False, "error_code": e.code, "description": str(e)}
    except (OSError, ValueError) as e:
        return {"ok": False, "description": str(e)}


def telegram_loop() -> None:
    """Sends the queued messages in order, trying again while Telegram can't be reached."""
    global TELEGRAM_CHAT
    me = telegram("getMe")
    if me.get("ok"):
        print(f"telegram: posting joins and leaves as @{me['result']['username']} to {TELEGRAM_CHAT}", flush=True)
    else:
        print(f"telegram: bot not usable ({me.get('description')}), check TELEGRAM_BOT_TOKEN", flush=True)
    while True:
        text, silent = telegram_outbox.get()
        for attempt in range(6):
            extra = {"reply_markup": button} if (button := app_button()) else {}
            r = telegram("sendMessage", chat_id=TELEGRAM_CHAT, text=text, parse_mode="HTML",
                         disable_notification=silent, **extra)
            if r.get("ok"):
                break
            params = r.get("parameters") or {}
            if params.get("migrate_to_chat_id"):  # the group became a supergroup, with a new id
                TELEGRAM_CHAT = str(params["migrate_to_chat_id"])
                print(f"telegram: the group has a new id, set TELEGRAM_CHAT_ID={TELEGRAM_CHAT} in .env", flush=True)
                continue
            print(f"telegram: message not sent: {r.get('description')}", flush=True)
            code = r.get("error_code", 0)
            if 400 <= code < 500 and code != 429:
                break  # e.g. a wrong chat id: sending it again won't help
            time.sleep(params.get("retry_after") or 5 * 2**attempt)


bot_app = {"checked": 0.0, "button": None}


def app_button() -> dict | None:
    """A button under the bot's messages that opens the mini app, once BotFather has it as the
    bot's main Mini App. Asks Telegram again after 10 minutes, so setting it up needs no restart."""
    if not bot_app["checked"] or time.monotonic() - bot_app["checked"] > 600:
        me = telegram("getMe")
        if me.get("ok"):
            bot = me["result"]
            bot_app["checked"] = time.monotonic()
            bot_app["button"] = {"inline_keyboard": [[
                {"text": "🎮 Servers", "url": f"https://t.me/{bot['username']}?startapp"}]]} if bot.get("has_main_web_app") else None
    return bot_app["button"]


# ---------- Telegram mini app: map, mode and bots from the group ----------
# tg.html, served at /tg/, opens inside Telegram (README: "Map, mode and bots from Telegram"). It shows
# the map, mode and players of each server in TELEGRAM_APP_SERVERS and lets members of the
# TELEGRAM_CHAT_ID group change map, mode and bots. Telegram signs who opened it (initData) with the
# bot token, which every server has, so the page calls each server's /tg/api itself: no web UI
# password involved, and a server only takes changes from people in the group.

TELEGRAM_APP_SERVERS = [
    s if s.startswith("http") else f"https://{s}"
    for s in os.environ.get("TELEGRAM_APP_SERVERS", "").replace(",", " ").split()
]
APP_MODES = {g: GAMETYPE_NAMES[g] for g in ("war", "dm", "dom", "sd", "koth", "sab", "ctf", "dd")}
# the gun games: Free-for-all with the Fun panel's preset of that name
GUN_GAMES = {"gungame": ("Gun Game", "Gun game"), "gungame_ext": ("Gun Game Extended", "Gun game extended")}
APP_MODES |= {mode: name for mode, (name, _) in GUN_GAMES.items()}
GUN_GAME_PRESETS = {mode: FUN_PRESETS["Weapons"][preset][1] for mode, (_, preset) in GUN_GAMES.items()}
GUN_GAME_WEAPONS = {dvars["sv_funweapons"]: mode for mode, dvars in GUN_GAME_PRESETS.items()}
NO_GUN_GAME = {key: FUN_RULES[key][1] for key in GUN_GAME_PRESETS["gungame"]}  # the game's defaults
INIT_DATA_MAX_AGE = 86400  # an app left open longer has to be opened again
TG_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Authorization, Content-Type",
           "Access-Control-Allow-Methods": "GET, POST", "Access-Control-Max-Age": "86400"}
THUMBS = DATA_DIR / "thumbs"
members: dict[int, tuple[float, bool]] = {}  # Telegram user id -> (when asked, in the group)
# sv_funweapons of the running match: read from server.cfg when a new map or mode shows up,
# right after vote.gsc or Start game ran exec server.cfg for it
match_weapons: dict = {"match": None, "value": "0"}


def track_match(st: dict | None) -> None:
    live = st and st["live"]
    if live and live["in_game"] and (live["map"], live["gametype"]) != match_weapons["match"]:
        match_weapons.update(match=(live["map"], live["gametype"]), value=read_cfg().get("sv_funweapons", "0"))


def in_group(user_id: int) -> bool:
    hit = members.get(user_id)
    if hit and time.monotonic() - hit[0] < (600 if hit[1] else 60):
        return hit[1]
    r = telegram("getChatMember", chat_id=TELEGRAM_CHAT, user_id=user_id)
    if not r.get("ok") and r.get("error_code") != 400:  # 400: not a member
        raise HTTPException(503, "Telegram can't be reached, try again")
    m = r.get("result") or {}
    ok = m.get("status") in ("creator", "administrator", "member") or bool(m.get("is_member"))
    members[user_id] = (time.monotonic(), ok)
    return ok


def telegram_user(request: Request) -> dict:
    """The Telegram user who opened the mini app, from the initData Telegram signed for this
    bot (header Authorization: tma <initData>), if they are in the group.
    On a server of the fleet (deploy/fleet.toml) the bastion serves the mini app: it checks the
    Telegram login itself and calls here with this server's web UI password, naming the user in
    X-Telegram-User (for the log). Such a server has no bot token."""
    if UI_PASSWORD and basic_auth_ok(request):
        try:
            user = json.loads(request.headers.get("x-telegram-user") or "{}")
        except ValueError:
            user = {}
        return user if isinstance(user, dict) else {}
    if not TELEGRAM_ON:
        raise HTTPException(503, "Telegram is not set up on this server")
    header = request.headers.get("authorization", "")
    if not header.startswith("tma "):
        raise HTTPException(401, "open this from Telegram")
    fields = dict(urllib.parse.parse_qsl(header[4:], keep_blank_values=True))
    signed = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()) if k != "hash")
    key = hmac.new(b"WebAppData", TELEGRAM_TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(key, signed.encode(), hashlib.sha256).hexdigest(), fields.get("hash", "")):
        raise HTTPException(401, "not signed by Telegram for this bot")
    if time.time() - int(fields.get("auth_date") or 0) > INIT_DATA_MAX_AGE:
        raise HTTPException(401, "open the app again from Telegram")
    user = json.loads(fields.get("user") or "{}")
    if not user.get("id") or not in_group(user["id"]):
        raise HTTPException(403, "only for members of the group")
    return user


def tg_mode(gametype: str, weapons: str) -> tuple[str, str]:
    """(mode id, name) as the app shows them: the gun games are modes of their own."""
    if gametype == "dm" and weapons in GUN_GAME_WEAPONS:
        return GUN_GAME_WEAPONS[weapons], APP_MODES[GUN_GAME_WEAPONS[weapons]]
    name = GAMETYPE_NAMES.get(gametype, gametype)
    if weapons != "0":  # a Fun panel weapons rule, e.g. "Team Deathmatch · snipers only"
        name += " · " + FUN_RULES["sv_funweapons"][3].get(weapons, f"weapons {weapons}")
    return gametype, name


@app.get("/tg/", response_class=HTMLResponse)
def tg_page():
    servers = TELEGRAM_APP_SERVERS or [""]  # empty: only this server
    # the Plan page of the planner bot (services/bot), behind the first server's /bot/
    return ((Path(__file__).parent / "tg.html").read_text().replace('["__SERVERS__"]', json.dumps(servers))
            .replace('"__PLAN__"', json.dumps(f"{servers[0]}/bot/")))


@app.get("/tg/api/state")
def tg_state(request: Request):
    telegram_user(request)
    with snapshot_lock:
        st = (snapshot["data"] or {}).get("state")
    live = st and st["live"]
    status = ("starting" if not st else "offline" if not st["running"] else "no answer" if not live
              else "match" if live["in_game"] else "lobby" if live["lobby"] else "no answer")
    mode, mode_name = "", ""
    if status == "match":
        weapons = (match_weapons["value"] if match_weapons["match"] == (live["map"], live["gametype"])
                   else read_cfg().get("sv_funweapons", "0"))  # until the poll loop sees the new match
        mode, mode_name = tg_mode(live["gametype"], weapons)
    players = live["players"] if status == "match" else []
    # people, not bots; not a slot that is leaving (ZMBI) or one without a name yet
    humans = [p for p in players if not p["bot"] and p["ping"] != "ZMBI" and p["name"].strip()]
    return {
        "name": (live and live["hostname"]) or server_name or JOIN_HOST or "IW4x",
        "address": st["address"] if st else "",
        "status": status,
        "map": live["map"] if status == "match" else "",
        "map_name": MAP_NAMES.get(live["map"], live["map"]) if status == "match" else "",
        "mode": mode,
        "mode_name": mode_name,
        "players": sorted((p["name"] for p in humans), key=str.lower),
        # guid -> name: the fleet's bastion tells joins and leaves apart by guid, not by name
        "humans": {p["guid"]: p["name"] for p in humans},
        # the players for the mini app's list, to kick from (no addresses)
        "roster": sorted(({k: p[k] for k in ("num", "guid", "name", "score", "ping")} for p in humans),
                         key=lambda p: p["name"].lower()),
        "bots": sum(p["bot"] for p in players),
        "lobby_count": live["lobby_count"] if status == "lobby" else 0,
        "maps": [{k: m[k] for k in ("id", "name", "stock", "dlc", "sd")} for m in (st["maps"] if st else [])],
        "modes": [{"id": k, "name": v} for k, v in APP_MODES.items()],
        "bot_settings": tg_bot_settings((st or {}).get("config") or config_view()),
        "rules": tg_rules_view(read_cfg()),
        "bot_skills": [{"id": k, "name": BOT_SKILL_NAMES.get(k, k)} for k in BOT_SKILLS],
    }


BOT_SKILL_NAMES = {"0": "Mixed", "9": "Random"}  # short names for BOT_SKILLS, the rest are 1 to 7


def tg_bot_settings(c: dict) -> dict:
    return {"fill": c["bots_fill"], "add": c["bots_fill_mode"] == "1", "skill": c["bots_skill"]}


def tg_rules_view(v: dict[str, str]) -> dict:
    """The saved rules, which the next match starts with."""
    return {"hardcore": v.get("scr_hardcore") == "1", "killcam": v.get("sv_hardcorekillcam", "1") == "1"}


class Bots(BaseModel):
    fill: int  # players to fill up to, or bots to add
    add: bool  # True: add that many bots on top of the players
    skill: str


class JoinPassword(BaseModel):
    password: str


@app.post("/api/join-password")
def set_join_password(j: JoinPassword):
    """The join password ("" = open to everyone), saved to server.cfg (the next match reads it
    again) and set right away for new joins; nobody playing gets kicked. The fleet's bastion
    calls it (deploy/README.md: GAME_JOIN_PASSWORD)."""
    v = read_cfg()
    v["g_password"] = clean(j.password)
    save_cfg(v)
    if server_pids():
        rcon(f'set g_password "{v["g_password"]}"')
    changed()
    print(f"join password {'set' if v['g_password'] else 'removed: open to everyone'}", flush=True)
    return {"ok": True}


class TgKick(BaseModel):
    num: int
    guid: str  # who the kick is for: the slot may have changed hands since the list was shown


@app.post("/tg/api/kick")
def tg_kick(k: TgKick, request: Request):
    """Kicks a player from the mini app's list, if that slot still holds them."""
    user = telegram_user(request)
    live = live_status()
    if not live or not live["in_game"]:
        raise HTTPException(409, "no match running")
    player = next((p for p in live["players"] if p["num"] == k.num and p["guid"] == k.guid), None)
    if not player:
        raise HTTPException(409, "they already left")
    rcon(f"clientkick {k.num}")
    changed()
    print(f"telegram app: {user.get('id')} {user.get('first_name')!r}: kicked {player['name']!r}", flush=True)
    return {"ok": True, "name": player["name"]}


@app.post("/tg/api/bots")
def tg_bots(b: Bots, request: Request):
    """The web UI's bot settings: saved to server.cfg, and set right away on a running
    server, where the bot mod applies them within seconds."""
    user = telegram_user(request)
    if not 0 <= b.fill <= 17 or b.skill not in BOT_SKILLS:
        raise HTTPException(400, "invalid bot settings")
    bots = {"bots_manage_fill": str(b.fill), "bots_manage_fill_mode": "1" if b.add else "0", "bots_skill": b.skill}
    v = read_cfg()
    v.update(bots, bots_manage_fill_kick="1", bots_main_waitForHostTime="0")  # as write_cfg
    save_cfg(v)
    if server_pids():
        for key, val in bots.items():
            rcon(f"set {key} {val}")
    changed()
    print(f"telegram app: {user.get('id')} {user.get('first_name')!r}: bots {bots}", flush=True)
    return {"ok": True}


@app.post("/tg/api/restart")
def tg_restart(request: Request):
    """Fast restart of the running match: same map and mode, scores reset, everyone stays. Unlike
    the web UI's Fast restart, it leaves the mode's limits as they are."""
    user = telegram_user(request)
    live = live_status()
    if not live or not live["in_game"]:
        raise HTTPException(409, "no match running")
    rcon("fast_restart")
    changed()
    print(f"telegram app: {user.get('id')} {user.get('first_name')!r}: fast restart on {live['map']}", flush=True)
    return {"ok": True}


class Rules(BaseModel):
    hardcore: bool
    killcam: bool  # the killcam while hardcore is on
    now: bool  # True: restart the running match with them, False: from the next match


@app.post("/tg/api/rules")
def tg_rules(r: Rules, request: Request):
    """Hardcore, and the killcam in it. The game reads them when a match starts."""
    user = telegram_user(request)
    if r.now and not ((live := live_status()) and live["in_game"]):
        raise HTTPException(409, "no match running")
    v = read_cfg()
    if r.hardcore != (v.get("scr_hardcore") == "1"):
        set_hardcore(v, r.hardcore)
    v["sv_hardcorekillcam"] = "1" if r.killcam else "0"
    if r.hardcore and r.killcam:
        v["scr_game_allowkillcam"] = "1"  # a Fun preset may have turned every killcam off
    save_cfg(v)  # the end of a match runs exec server.cfg
    if r.now:
        # only these: exec server.cfg would also bring the next match's mode
        for key in ("scr_hardcore", "sv_hardcorekillcam", "scr_game_allowkillcam", *HARDCORE_HEALTH):
            rcon(f"set {key} {v.get(key, FUN_RULES[key][1])}")
        rcon("fast_restart")
    changed()
    print(f"telegram app: {user.get('id')} {user.get('first_name')!r}: hardcore {r.hardcore}, "
          f"killcam in hardcore {r.killcam}, {'now' if r.now else 'next match'}", flush=True)
    return {"ok": True}


class Play(BaseModel):
    map: str
    mode: str
    now: bool  # False: the next match


@app.post("/tg/api/play")
def tg_play(p: Play, request: Request):
    user = telegram_user(request)
    if p.mode not in APP_MODES:
        raise HTTPException(400, "unknown mode")
    gametype = "dm" if p.mode in GUN_GAMES else p.mode
    maps = {m["id"]: m for m in installed_maps()}
    if p.map not in maps or (gametype == "sd" and not maps[p.map]["sd"]):
        raise HTTPException(400, "that map isn't available in this mode")
    v = read_cfg()
    if p.mode in GUN_GAMES:
        v.update(GUN_GAME_PRESETS[p.mode])
    elif v.get("sv_funweapons") in GUN_GAME_WEAPONS:  # out of gun game: classes again
        v.update(NO_GUN_GAME)
    save_cfg(v)  # read again by Start game; the end of a match runs exec server.cfg
    if p.now:
        # the mode's limits as they are (Start game resets the empty ones)
        start_game(Game(map=p.map, gametype=gametype, **{k: v.get(f"scr_{gametype}_{k}", "") for k in MODE_LIMITS}))
        match_weapons.update(match=(p.map, gametype), value=v.get("sv_funweapons", "0"))
    else:
        select(Pick(map=p.map, gametype=gametype))
    print(f"telegram app: {user.get('id')} {user.get('first_name')!r}: {p.map} {p.mode} {'now' if p.now else 'next'}",
          flush=True)
    return {"ok": True}


def iwi_image(raw: bytes) -> Image.Image:
    """Decodes an IW4 .iwi image (version 8 or 9): uncompressed BGRA or BGR, DXT1 or DXT5."""
    if raw[:3] != b"IWi" or len(raw) < 32:
        raise ValueError("not an iwi image")
    fmt, width, height = raw[8], *struct.unpack("<HH", raw[10:14])
    if fmt == 1:  # most of MW2's DLC maps' loading screens
        size = width * height * 4
        return Image.frombytes("RGBA", (width, height), raw[-size:], "raw", "BGRA").convert("RGB")
    if fmt == 2:
        size = width * height * 3
        return Image.frombytes("RGB", (width, height), raw[-size:], "raw", "BGR")
    if fmt in (11, 13):  # mipmaps go smallest first: the full image is at the end
        size = width * height // (2 if fmt == 11 else 1)
        dds = struct.pack("<4s7I44s2I4s5I5I", b"DDS ", 124, 0x81007, height, width, size, 0, 1, b"\0" * 44,
                          32, 4, b"DXT1" if fmt == 11 else b"DXT5", 0, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0)
        return Image.open(io.BytesIO(dds + raw[-size:])).convert("RGB")
    raise ValueError(f"iwi format {fmt}")


@cache
def loadscreens() -> dict[str, tuple[Path, str]]:
    """map -> (archive, file) of its loading screen image in the game files."""
    found = {}
    archives = [*sorted(GAME_DIR.glob("main/*.iwd")), *sorted(GAME_DIR.glob("main/iw4x/**/*.iwd")),
                *sorted(GAME_DIR.glob("usermaps/*/*.iwd"))]
    for iwd in archives:
        try:
            for info in zipfile.ZipFile(iwd).infolist():
                if (m := re.fullmatch(r"images/loadscreen_(mp_\w+)\.iwi", info.filename, re.IGNORECASE)) \
                        and info.file_size > 1024:  # not an empty placeholder
                    found[m[1].lower()] = (iwd, info.filename)
        except (zipfile.BadZipFile, OSError):
            continue
    return found


@app.get("/tg/thumb/{map_id}.jpg")
def tg_thumb(map_id: str):
    """A map's loading screen as a small JPEG, made once from the game files."""
    path = THUMBS / f"{map_id}.jpg"
    if not path.exists():
        if not re.fullmatch(r"mp_\w+", map_id) or not (src := loadscreens().get(map_id)):
            raise HTTPException(404)
        try:
            image = iwi_image(zipfile.ZipFile(src[0]).read(src[1])).resize((480, 270), Image.Resampling.LANCZOS)
        except (ValueError, OSError, zipfile.BadZipFile) as e:
            print(f"thumbnail of {map_id}: {e}", flush=True)
            raise HTTPException(404) from None
        THUMBS.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        image.save(tmp, "JPEG", quality=80)
        tmp.replace(path)
    return FileResponse(path, headers={"Cache-Control": "public, max-age=604800"})


# ---------- kills, for the fleet's stats ----------
# The game writes every death to userraw/logs/games_mp.log, a line at a time (g_logSync 1):
#   K;<victim guid>;<num>;<team>;<name>;<killer guid>;<num>;<team>;<name>;<weapon>;<damage>;<means of death>;<hit location>
# (killer num -1, team "world" and no guid: a fall, the map's kill zone; bots' guids are bot<n>).
# A bare "InitGame" starts every map, and every round of S&D, while the map is still loading: its
# map and mode come from the next rcon status that shows the match (the lines after it wait for
# that, INIT_WAIT at most). The end of a match isn't logged on a lobby server (ExitLevel only
# rarely), so a match ends when the next one starts, at its last line. A round goes on after a
# ShutdownGame; a server that stopped wrote none, so its next start is a new match.
# Time played: J;<guid>;<num>;<name> when a player loads into a map (every map), Q;... when they
# leave. A session runs from the first J to the Q, and goes to the bastion as "play" events: one
# when it starts, every SESSION_EVERY seconds while it lasts, at the end, and when the bastion asks
# for everything before a shutdown (final). A start of this app ends the sessions of the last run
# where they were (the game starts with it). The poll loop reads
# the new lines, drops bot-vs-bot kills, and adds who is a bot and each side's ping from the last
# rcon status (at most POLL_SECONDS old, IW4x's own log has neither). The kills and the matches
# they belong to go, numbered, into stats.jsonl in the data dir (the server's disk); the fleet's
# bastion asks for the ones it hasn't got yet (/api/stats/events) and keeps them for good.

# on the fleet's game servers only (deploy/node/docker-compose.yml): nobody else fetches the kills
STATS_ON = os.environ.get("STATS") == "1"
GAMES_LOG = GAME_DIR / "userraw" / "logs" / "games_mp.log"
STATS_KEPT_BYTES = 4 << 20  # stats.jsonl drops what the bastion has, once it grows past this
# modes that start every round over (InitGame again) on the same map: the match goes on
ROUND_MODES = {"sd", "sab", "dd", "arena", "ctf", "oneflag"}
INIT_WAIT = 30  # seconds an InitGame waits for the match to show in the rcon status
SESSION_EVERY = 60  # seconds between the "play" events of a session that goes on
JOIN_LINE = re.compile(r"(?P<kind>[JQ]);(?P<guid>[^;]*);(?P<num>-?\d+);(?P<name>.*)")
KILL_LINE = re.compile(
    r"K;(?P<vguid>[^;]*);(?P<vnum>-?\d+);(?P<vteam>[^;]*);(?P<vname>.*);"
    r"(?P<kguid>[^;]*);(?P<knum>-?\d+);(?P<kteam>allies|axis|free|none|spectator|world|[^;]*);(?P<kname>.*);"
    r"(?P<weapon>[^;]*);(?P<damage>-?\d+);(?P<means>MOD_\w+|[^;]*);(?P<hit>[^;]*)"
)


class Stats:
    def __init__(self, log_path: Path, out: Path, state: Path):
        self.log_path, self.out, self.state_path = log_path, out, state
        self.lock = threading.Lock()
        self.roster: dict[int, dict] = {}  # client num -> the last rcon status line of the player there
        self.game: tuple[str, str] = ("", "")  # map and gametype of the last rcon status of a match
        self.game_at = 0.0  # when that status was (time.monotonic())
        self.waiting: float | None = None  # since when an InitGame line waits for the status
        try:
            st = json.loads(state.read_text())
        except (OSError, ValueError):
            st = {}
        # log: this file's id, so the bastion notices a new one (a new disk) and starts over
        self.log_id = st.get("log") or secrets.token_hex(6)
        self.seq = int(st.get("seq", 0))
        self.inode = st.get("inode")
        self.match: dict | None = st.get("match")  # the open match: id, map, gametype
        self.match_id = int(st.get("match_id", 0))
        self.sessions: dict[str, dict] = st.get("sessions") or {}  # guid -> id, name, since, until
        self.session_id = int(st.get("session_id", 0))
        if "offset" in st:
            self.offset = int(st["offset"])
        else:  # first run: from here on, not the kills of earlier runs (no pings, no times)
            try:
                self.offset, self.inode = log_path.stat().st_size, log_path.stat().st_ino
            except OSError:
                self.offset = 0
        last = self.last_event()  # written, but the state after it wasn't saved
        if last and last["seq"] > self.seq:
            self.seq, self.offset = last["seq"], max(self.offset, last.get("off", 0))
        # the game starts with this app: who played in the last run left where they were last seen
        ended, self.sessions = list(self.sessions.items()), {}
        self.append([self.play(guid, sess) for guid, sess in ended])
        self.save()

    def last_event(self) -> dict | None:
        try:
            with self.out.open("rb") as f:
                f.seek(max(0, f.seek(0, os.SEEK_END) - 8192))
                lines = f.read().splitlines()
            return next((e for e in map(stats_line, reversed(lines)) if e), None)
        except OSError:
            return None

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"log": self.log_id, "seq": self.seq, "offset": self.offset, "inode": self.inode,
                                   "match": self.match, "match_id": self.match_id,
                                   "sessions": self.sessions, "session_id": self.session_id}))
        tmp.replace(self.state_path)

    def see(self, live: dict | None) -> None:
        """The players of the last rcon status, for who is a bot and their pings."""
        if live and live["in_game"]:
            with self.lock:
                self.game, self.game_at = (live["map"], live["gametype"]), time.monotonic()
                for p in live["players"]:
                    self.roster[p["num"]] = p

    def side(self, guid: str, num: str, team: str, name: str) -> dict | None:
        """One side of a kill; None for the world (falls, kill zones)."""
        if int(num) < 0:
            return None
        name = strip_colors(name)
        p = self.roster.get(int(num))
        known = p and (p["guid"].lower() == guid.lower() or p["name"] == name)
        ping = p["ping"] if known else ""
        return {
            "guid": guid.lower(), "name": name, "team": team,
            "bot": p["bot"] if known else guid.lower().startswith("bot"),
            "ping": int(ping) if ping.isdigit() else None,
        }

    def parse(self, line: str, at: int, off: int) -> list[dict]:
        """The events of one log line ("  12:34 K;..."): a match starts or ends, a kill."""
        _, _, body = line.strip().partition(" ")
        if body.startswith("ShutdownGame"):
            if self.match:
                self.match["shut"] = True  # a round or a map change, not the server stopping
            return []
        if body == "InitGame" or body.startswith("InitGame:"):
            info = body.split("\\")[1:]  # IW4x logs none; older games had the server info here
            kv = dict(zip(info[::2], info[1::2]))
            fresh = self.waiting is not None and self.game_at > self.waiting
            game = (kv["mapname"], kv.get("g_gametype", "")) if kv.get("mapname") else self.game if fresh else ("", "")
            self.waiting = None
            m = self.match
            if m and m.get("shut") and (m["map"], m["gametype"]) == game and game[1] in ROUND_MODES:
                m["shut"] = False
                return []  # the next round
            ended = [{"type": "end", "match": m["id"], "at": m.get("seen", at), "off": off}] if m else []
            self.match_id += 1
            self.match = {"id": self.match_id, "map": game[0], "gametype": game[1], "seen": at}
            # vote.gsc or Start game ran exec server.cfg for this match: its weapons rule
            weapons = read_cfg().get("sv_funweapons", "0")
            mode, _ = tg_mode(game[1], weapons)
            rule = FUN_RULES["sv_funweapons"][3].get(weapons, "") if weapons != "0" and mode == game[1] else ""
            return ended + [{"type": "match", "match": self.match_id, "at": at, "off": off, "map": game[0],
                     "map_name": MAP_NAMES.get(game[0], game[0]), "gametype": game[1], "mode": mode,
                     "mode_name": APP_MODES.get(mode) or GAMETYPE_NAMES.get(mode, mode), "rule": rule}]
        if body.startswith("ExitLevel"):
            ended, self.match = self.match, None
            return [{"type": "end", "match": ended["id"], "at": at, "off": off}] if ended else []
        if self.match:
            self.match["seen"] = at  # the match was still on
        if j := JOIN_LINE.fullmatch(body):
            guid = j["guid"].lower()
            p = self.roster.get(int(j["num"]))
            if not guid or guid.startswith("bot") or p and p["bot"] and p["guid"].lower() == guid:
                return []
            if j["kind"] == "Q":
                sess = self.sessions.pop(guid, None)
                if sess:
                    sess["until"] = at
                return [self.play(guid, sess)] if sess else []
            if guid in self.sessions:  # the next map
                self.sessions[guid]["name"] = strip_colors(j["name"])
                return []
            self.session_id += 1
            self.sessions[guid] = {"id": self.session_id, "name": strip_colors(j["name"]), "since": at, "until": at}
            return [self.play(guid, self.sessions[guid])]
        m = KILL_LINE.fullmatch(body)
        if not m:
            return []
        victim = self.side(m["vguid"], m["vnum"], m["vteam"], m["vname"])
        killer = self.side(m["kguid"], m["knum"], m["kteam"], m["kname"])
        if not victim or victim["bot"] and (killer is None or killer["bot"]):
            return []  # only kills with a person on at least one side
        return [{"type": "kill", "match": self.match and self.match["id"], "at": at, "off": off,
                 "victim": victim, "killer": killer, "weapon": m["weapon"], "damage": int(m["damage"]),
                 "means": m["means"], "hit": m["hit"]}]

    def wait(self, line: str) -> bool:
        """True while this line is an InitGame that waits for the status of its match."""
        if line.strip().partition(" ")[2] != "InitGame":
            return False
        if self.waiting is None:
            self.waiting = time.monotonic()
        return self.game_at <= self.waiting and time.monotonic() - self.waiting < INIT_WAIT

    @staticmethod
    def play(guid: str, sess: dict) -> dict:
        return {"type": "play", "session": sess["id"], "guid": guid, "name": sess["name"],
                "since": sess["since"], "until": sess["until"], "at": sess["until"]}

    def append(self, events: list[dict]) -> None:
        """Numbers the events and adds them to the file."""
        if not events:
            return
        numbered = []
        for e in events:
            self.seq += 1
            numbered.append({"seq": self.seq, **e})
        with self.out.open("a+b") as f:
            # a line cut short by a crash stays a line of its own (and is skipped)
            cut = False
            if size := f.seek(0, os.SEEK_END):
                f.seek(size - 1)
                cut = f.read(1) != b"\n"
            f.write((("\n" if cut else "") + "".join(json.dumps(e) + "\n" for e in numbered)).encode())

    def lines(self, now: int) -> list[dict]:
        """The events of the lines the game wrote since the last call."""
        try:
            st = self.log_path.stat()
        except OSError:
            return []
        if st.st_ino != self.inode or st.st_size < self.offset:  # a new file
            self.inode, self.offset = st.st_ino, 0
        if st.st_size == self.offset:
            return []
        with self.log_path.open("rb") as f:
            f.seek(self.offset)
            data = f.read(min(st.st_size - self.offset, 4 << 20))
        end = data.rfind(b"\n") + 1  # a line the game is still writing waits for the next call
        events, pos = [], self.offset
        for raw in data[:end].splitlines(keepends=True):
            line = raw.decode(errors="replace")
            if self.wait(line):
                break  # this line and the ones after it: on a later call
            pos += len(raw)
            events += self.parse(line, now, pos)
        self.offset = pos
        return events

    def read(self, final: bool = False) -> None:
        """Takes in the lines the game wrote since the last call, and how long the sessions that
        go on have lasted: every SESSION_EVERY seconds, or up to now (final)."""
        with self.lock:
            now = int(time.time())
            events = self.lines(now)
            for guid, sess in self.sessions.items():
                if now - sess["until"] >= (0 if final else SESSION_EVERY) and now > sess["until"]:
                    sess["until"] = now
                    events.append(self.play(guid, sess))
            self.append(events)
            self.save()

    def events(self, after: int, limit: int = 1000, final: bool = False) -> dict:
        """The events after number after, for the bastion; what it has (up to after) may go.
        final: the sessions that go on are taken up to now (the server is about to shut down)."""
        self.read(final)
        with self.lock:
            out, keep = [], []
            try:
                with self.out.open() as f:
                    for line in f:
                        e = stats_line(line)
                        if e and e["seq"] > after:
                            keep.append(line)
                            if len(out) < limit:
                                out.append(e)
                if self.out.stat().st_size > STATS_KEPT_BYTES:
                    tmp = self.out.with_suffix(".tmp")
                    tmp.write_text("".join(keep))
                    tmp.replace(self.out)
            except OSError:
                pass
            return {"log": self.log_id, "last": self.seq, "events": out}


def stats_line(line: str) -> dict | None:
    try:
        e = json.loads(line)
        return e if isinstance(e, dict) and isinstance(e.get("seq"), int) else None
    except ValueError:  # cut short by a crash
        return None


stats = Stats(GAMES_LOG, DATA_DIR / "stats.jsonl", DATA_DIR / "stats-state.json") if STATS_ON else None


@app.get("/api/stats/events")
def stats_events(after: int = 0, limit: int = 1000, final: int = 0):
    """Kills (with a person on at least one side), matches and who played how long, after event
    number after: for the fleet's bastion, which keeps them (services/control, control/stats.py).
    final=1 before it shuts the server down: the sessions that go on, up to now."""
    if not stats:
        raise HTTPException(404, "no stats here (STATS=1 is for the fleet's game servers)")
    return stats.events(after, max(1, min(limit, 5000)), bool(final))


# ---------- live updates ----------
# One background thread queries the server for every open page and pushes changes to
# them (SSE), instead of each page polling: rcon allows only one request per 500 ms.

POLL_SECONDS = 2.0
poked = threading.Event()  # set after an action: poll right away instead of waiting
snapshot_lock = threading.Lock()
snapshot: dict = {"version": 0, "data": None}


def changed() -> None:
    poked.set()


def poll_loop() -> None:
    while True:
        poked.clear()
        try:
            st = state()
            data = {"state": st, "log": log()["lines"]}
            track_match(st)
        except Exception as e:  # noqa: BLE001  keep pushing: one failed query must not stop live updates
            st, data = None, {"error": str(e)}
        if stats:
            try:
                stats.see(st and st["live"])
                stats.read()
            except Exception as e:  # noqa: BLE001  nor a failure here
                print(f"stats: {e!r}", flush=True)
        if TELEGRAM_ON:
            try:
                report_presence(st)
            except Exception as e:  # noqa: BLE001  nor a failure here
                print(f"telegram: {e!r}", flush=True)
        if server_pids() and time.monotonic() - last_alive > WATCHDOG_SECONDS:
            print(f"game server not answering for {WATCHDOG_SECONDS} s, restarting it", flush=True)
            stop_server()
            start_server()
        with snapshot_lock:
            if data != snapshot["data"]:
                snapshot["data"] = data
                snapshot["version"] += 1
        poked.wait(POLL_SECONDS)


@app.get("/api/events")
async def events(request: Request):
    async def stream():
        seen, idle = 0, 0.0
        while not await request.is_disconnected():
            with snapshot_lock:
                version, data = snapshot["version"], snapshot["data"]
            if version != seen and data is not None:
                seen, idle = version, 0.0
                yield f"data: {json.dumps(data)}\n\n"
            elif idle >= 15:  # keeps proxies from closing a quiet stream
                idle = 0.0
                yield ": ping\n\n"
            await asyncio.sleep(0.25)
            idle += 0.25

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- API ----------

@app.get("/api/state")
def state():
    global lobby_started, last_alive, lobby_since, lobby_start_at
    live = live_status()
    if live:
        last_alive = time.monotonic()
    lobby_since = (lobby_since or time.monotonic()) if live and live["lobby"] else 0.0
    if live and live["lobby"]:
        if lobby_started and time.monotonic() - lobby_start_at >= LOBBY_RETRY_SECONDS:
            print("still in the lobby after starting the match: starting it again", flush=True)
            lobby_started = False
        if not lobby_started and not starting_match.is_set() and lobby_start.acquire(blocking=False):
            try:
                # vote.gsc's next match with a new mode starts right away: the lobby is no map load
                nxt = lobby_next()
                if not lobby_started and (nxt or time.monotonic() - lobby_since >= LOBBY_CONFIRM_SECONDS):
                    print(f"in the lobby for {time.monotonic() - lobby_since:.0f} s: starting the match"
                          + (f" {nxt[0]} {nxt[1]} (vote)" if nxt else ""), flush=True)
                    lobby_started, lobby_start_at = True, time.monotonic()  # before: it takes a while
                    lobby_started = start_from_lobby(nxt)  # not started: try again on the next poll
            finally:
                lobby_start.release()
    elif not live or live["in_game"]:  # an unknown answer changes nothing
        lobby_started = False
    return {
        "running": bool(server_pids()),
        "live": live,
        # no ":port" with a name on the default port: "connect mw2.example.com"
        "address": JOIN_HOST if JOIN_HOST and PORT == 28960 else f"{JOIN_HOST or lan_ip()}:{PORT}",
        "config": config_view(),
        "maps": installed_maps(),
        "gametypes": gametypes(),
        "bot_skills": BOT_SKILLS,
        "auth": bool(UI_PASSWORD),
        "give_weapons": GIVE_WEAPONS,
        "fun_dvars": FUN_DVARS,
        "fun_rules": FUN_RULES,
        "fun_presets": {**FUN_PRESETS, "Custom": custom_presets()},
    }


# ---------- custom Fun presets ----------
# Saved from the Fun panel, in the data dir (a volume in Docker, so they survive rebuilds):
# name -> (hint, dvars that differ from the defaults), the same shape as FUN_PRESETS.

PRESETS_FILE = DATA_DIR / "presets.json"


def custom_presets() -> dict[str, tuple[str, dict[str, str]]]:
    try:
        return json.loads(PRESETS_FILE.read_text())
    except (OSError, ValueError):
        return {}


class CustomPreset(BaseModel):
    name: str
    fun: dict[str, str]


@app.post("/api/presets")
def save_preset(p: CustomPreset):
    """Saves the Fun fields as a preset; an existing custom preset with that name is overwritten."""
    name = clean(p.name)
    if not 0 < len(name) <= 24:
        raise HTTPException(400, "preset name: 1 to 24 characters")
    if any(name in group for group in FUN_PRESETS.values()):
        raise HTTPException(400, f"{name} is a built-in preset, pick another name")
    changes = {}
    for key, (_, default, *_) in {**FUN_DVARS, **FUN_RULES}.items():
        if (val := fun_value(key, p.fun.get(key, ""))) != default:
            changes[key] = val
    presets = custom_presets()
    presets[name] = ("your preset", changes)
    PRESETS_FILE.write_text(json.dumps(presets, indent=1))
    return {"presets": presets}


@app.delete("/api/presets/{name}")
def delete_preset(name: str):
    presets = custom_presets()
    presets.pop(name, None)
    PRESETS_FILE.write_text(json.dumps(presets, indent=1))
    return {"presets": presets}


@app.post("/api/config")
def save_config(c: Config):
    write_cfg(c)
    if live_status():
        rcon("exec server.cfg")
    changed()
    return {"ok": True}


@app.post("/api/server/{action}")
def server_action(action: str):
    if action == "start":
        start_server()
    elif action == "stop":
        stop_server()
    elif action == "restart":
        stop_server()
        start_server()
    else:
        raise HTTPException(404)
    changed()
    return {"ok": True}


class PlayerAction(BaseModel):
    num: int
    action: str
    weapon: str = ""


@app.post("/api/player")
def player_action(a: PlayerAction):
    """Runs a Players table action in the match through players.gsc."""
    if a.action not in PLAYER_ACTIONS or (a.action == "give" and a.weapon not in GIVE_WEAPONS.values()):
        raise HTTPException(400, "invalid action")
    live = live_status()
    if not live or not live["in_game"]:
        raise HTTPException(409, "no match running")
    rcon(f'set sv_uicmd "{a.action} {a.num} {a.weapon}"')
    changed()
    return {"ok": True}


class Kick(BaseModel):
    num: int


@app.post("/api/kick")
def kick(k: Kick):
    output = rcon(f"clientkick {k.num}")
    changed()
    return {"output": output}


class Pick(BaseModel):
    map: str
    gametype: str


def save_pick(p: Pick) -> dict[str, str]:
    if p.gametype not in gametypes() or p.map not in {m["id"] for m in installed_maps()}:
        raise HTTPException(400, "invalid map or gametype")
    v = read_cfg()
    v.update({"g_gametype": p.gametype, "ui_gametype": p.gametype, "ui_mapname": p.map})
    return v


@app.post("/api/select")
def select(p: Pick):
    """Saves the picked map and mode as the next match: vote.gsc announces it and loads it
    when the running match ends (the lobby at server start uses the saved ones)."""
    save_cfg(save_pick(p))
    live = live_status()
    if live and live["in_game"]:
        # back to back, no status poll between them: vote.gsc announces a change once it has
        # held for 1.5 s, so the map with the old mode doesn't show first
        with rcon_lock:
            rcon(f"set sv_vote_map {p.map}")
            rcon(f"set sv_vote_mode {p.gametype}")
    changed()
    return {"ok": True}


class Limits(BaseModel):
    scorelimit: str = ""
    timelimit: str = ""
    roundlimit: str = ""
    winlimit: str = ""
    roundswitch: str = ""
    numlives: str = ""


class Game(Pick, Limits):
    pass


@app.post("/api/game")
def start_game(g: Game):
    """Lobby or a running match -> match on the chosen map and mode.
    Everyone goes along, still connected."""
    global lobby_started, lobby_start_at
    v = save_pick(g)
    live = live_status()
    if not live:
        raise HTTPException(409, "server not running")
    if not live["in_game"] and not live["lobby"]:
        raise HTTPException(503, "the server didn't answer, try again")
    starting_match.set()  # keeps the poll loop from starting another match from the lobby
    try:
        return start_match(g, v, live)
    finally:
        # the match takes a while to load and the server reports "lobby" meanwhile: no
        # start from the lobby until it's seen in a match again (that resets lobby_started)
        lobby_started, lobby_start_at = True, time.monotonic()
        starting_match.clear()


def save_limits(gametype: str, limits: Limits, v: dict[str, str]) -> None:
    """Saves the mode's limits to server.cfg; the caller runs exec server.cfg to apply them."""
    if clean(limits.roundlimit) and not clean(limits.winlimit):
        # the mode's default win limit (S&D: 12) would end the match before the rounds are played
        limits = limits.model_copy(update={"winlimit": "0"})
    for limit in MODE_LIMITS:
        key, val = f"scr_{gametype}_{limit}", getattr(limits, limit)
        if clean(val):
            v[key] = clean(val)
        else:
            v.pop(key, None)
            rcon(f"reset {key}")  # back to the mode's default
    save_cfg(v)


def wait_for(what: str, seconds: int) -> bool:
    """Until the server reports a match ("in_game") or the lobby ("lobby")."""
    for _ in range(seconds):
        if (now := live_status()) and now[what]:
            return True
        time.sleep(1)
    return False


def start_match(g: Game, v: dict[str, str], live: dict) -> dict:
    save_limits(g.gametype, g, v)
    if live["in_game"]:
        rcon("set sv_vote_map none")  # in-game picks for the next match are used up
        rcon("set sv_vote_mode none")
    if live["in_game"] and dvar("sv_party_mode") == g.gametype:
        # same mode: switch the map straight to the new match, no scoreboard or lobby
        rcon("exec server.cfg")
        output = rcon(f"map {g.map}")
        time.sleep(5)  # the old match still answers for a moment
        wait_for("in_game", 40)
        changed()
        return {"output": output}
    if live["in_game"]:
        # a new mode: the loading screen and the scoreboard would still name the old one
        # (go_from_lobby), so the match ends straight into the lobby (lobby.gsc), no scoreboard,
        # which opens with the mode's playlist when it's switched before
        if not set_playlist(g.gametype, settle=0):
            raise HTTPException(503, "the server didn't switch to that mode, try again")
        rcon("set sv_tolobby 2")
        if not wait_for("lobby", 30):
            raise HTTPException(504, "the match didn't end, try again")
    if not go_from_lobby(g.gametype):
        raise HTTPException(503, "the server didn't switch to that mode, try again")
    changed()
    return {"output": ""}


@app.post("/api/lobby")
def end_match():
    """Ends the match through lobby.gsc: the scoreboard shows, then the next map loads (vote.gsc)."""
    live = live_status()
    if not live or not live["in_game"]:
        raise HTTPException(409, "no match running")
    output = rcon("sv_tolobby 1")
    changed()
    return {"output": output}


MATCH_COMMANDS = {
    "fast_restart": "fast_restart",  # restart the match on the same map, no reload
    "map_restart": "map_restart",  # reload the map, then restart the match
}


@app.post("/api/match/{action}")
def match_action(action: str, limits: Limits):
    """Restart the running match with the form's limits (rounds, side switch, ...); players stay connected."""
    if action not in MATCH_COMMANDS:
        raise HTTPException(404)
    live = live_status()
    if not live or not live["in_game"]:
        raise HTTPException(409, "no match running")
    if live["gametype"] in gametypes():
        save_limits(live["gametype"], limits, read_cfg())
        rcon("exec server.cfg")
    output = rcon(MATCH_COMMANDS[action])
    changed()
    return {"output": output}


class Command(BaseModel):
    cmd: str


@app.post("/api/rcon")
def raw_rcon(c: Command):
    output = rcon(c.cmd)
    changed()
    return {"output": output}


@app.get("/api/log")
def log():
    if not LOG.exists():
        return {"lines": ["(no log yet: start the server from this page to capture its console)"]}
    return {"lines": LOG.read_text(errors="replace").splitlines()[-300:]}


class Login(BaseModel):
    password: str


@app.post("/api/auth/login")
def login(c: Login, request: Request, response: Response):
    if not secrets.compare_digest(c.password.encode(), UI_PASSWORD.encode()):
        time.sleep(1)  # slows down guessing
        raise HTTPException(401, "wrong password")
    # Secure only over HTTPS (Caddy on the VPS), so plain http on the LAN still works
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(SESSION_COOKIE, session_cookie(), max_age=SESSION_DAYS * 86400,
                        httponly=True, secure=https, samesite="strict")
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return (Path(__file__).parent / "login.html").read_text()


@app.get("/", response_class=HTMLResponse)
def index():
    return (Path(__file__).parent / "index.html").read_text()


if __name__ == "__main__":
    install_lobby_gsc()
    if os.environ.get("AUTOSTART") == "1":
        start_server()
    if TELEGRAM_ON:
        threading.Thread(target=telegram_loop, daemon=True).start()
    elif TELEGRAM_TOKEN or TELEGRAM_CHAT:
        print("telegram: set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for join and leave messages", flush=True)
    threading.Thread(target=poll_loop, daemon=True).start()
    # an open live-update stream would otherwise keep the server from shutting down
    uvicorn.run(app, host=UI_HOST, port=UI_PORT, timeout_graceful_shutdown=2)
