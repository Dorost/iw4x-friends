"""Hardcore in server.cfg: 30 health and no regen whenever it's on."""

import re
import sys
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(UI))
import app

ON = {"scr_hardcore": "1", "scr_player_maxhealth": "30", "scr_player_healthregentime": "0"}
OFF = {"scr_hardcore": "0", "scr_player_maxhealth": "100", "scr_player_healthregentime": "5"}
OLD = {**OFF, "scr_hardcore": "1"}  # hardcore from before it came with its health


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Writes a server.cfg; nothing reaches a game: no processes, no rcon, no Telegram."""
    monkeypatch.setattr(app, "GAME_DIR", tmp_path)
    monkeypatch.setattr(app, "CFG", tmp_path / "server.cfg")
    monkeypatch.setattr(app, "LOG", tmp_path / "server.log")
    monkeypatch.setattr(app, "server_pids", list)
    monkeypatch.setattr(app, "install_lobby_gsc", lambda: None)
    monkeypatch.setattr(app, "install_lobby_playlist", lambda: False)
    monkeypatch.setattr(app.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(app, "telegram_user", lambda request: {"id": 1, "first_name": "Test"})
    monkeypatch.setattr(app, "live_status", lambda: {"in_game": True})
    monkeypatch.setattr(app, "changed", lambda: None)

    def write(values):
        app.CFG.write_text("".join(f'set {k} "{v}"\n' for k, v in values.items()))

    return write


def has(want):
    got = app.read_cfg()
    return {k: got.get(k) for k in want} == want


def save_fun(**fun):
    app.write_cfg(app.Config(hostname="x", password="", rcon_password="x", maxclients=18, lan_only=True,
                             fun=fun, bots_fill=0, bots_fill_mode="0", bots_skill="0"))


def rules(hardcore, killcam=True, now=False):
    app.tg_rules(app.Rules(hardcore=hardcore, killcam=killcam, now=now), None)


# as after any save since voice for all: only hardcore's own values are out of date
@pytest.mark.parametrize("rest", [{}, {**app.VOICE, "scr_sd_winlimit": "12", "sv_hardcorekillcam": "0"}])
def test_an_old_config_gets_hardcores_health_at_server_start(cfg, rest):
    cfg({**OLD, **rest})
    app.start_server()
    assert has({**ON, "sv_hardcorekillcam": rest.get("sv_hardcorekillcam", "1")})
    before = app.CFG.read_text()
    app.start_server()
    assert app.CFG.read_text() == before


def test_server_start_leaves_health_alone_without_hardcore(cfg):
    tanks = {"scr_hardcore": "0", "scr_player_maxhealth": "300", "scr_player_healthregentime": "2"}
    cfg(tanks)
    app.start_server()
    assert has(tanks)


def test_saving_on_again_sets_the_health(cfg):
    cfg(OLD)
    rules(True, killcam=False)
    assert has({**ON, "sv_hardcorekillcam": "0"})
    cfg(OLD)
    save_fun(**OLD)
    assert has(ON)


def test_restart_now_sends_the_health(cfg, monkeypatch):
    sent = []
    monkeypatch.setattr(app, "rcon", sent.append)
    cfg(OLD)
    rules(True, now=True)
    assert {"set scr_player_maxhealth 30", "set scr_player_healthregentime 0"} <= set(sent)
    assert sent[-1] == "fast_restart"


def test_off_brings_the_normal_health_back(cfg):
    cfg({**ON, "sv_hardcorekillcam": "0"})
    rules(False, killcam=False)
    assert has({**OFF, "sv_hardcorekillcam": "0"})
    cfg(ON)
    save_fun(**{**ON, "scr_hardcore": "0"})  # the Fun panel's form
    assert has(OFF)


def test_off_keeps_the_health_of_a_preset(cfg):
    cfg(ON)
    save_fun(scr_player_maxhealth="300", scr_player_healthregentime="2")
    assert has({"scr_hardcore": "0", "scr_player_maxhealth": "300", "scr_player_healthregentime": "2"})


def test_every_match_start_sets_the_same_health():
    apply = re.search(r"^applyHardcore\(\)\n\{.*?^\}", (UI / "lobby.gsc").read_text(), re.MULTILINE | re.DOTALL)[0]
    on = apply[: apply.index("return;")]
    assert dict(re.findall(r'setDvar\( "(scr_\w+)", (\d+) \)', on)) == app.HARDCORE_HEALTH
