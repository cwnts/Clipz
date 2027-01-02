"""The listeners of clipz.games_live, against fake games: local servers, logs and replays made up here. No network."""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import hashlib
import http.server
import json
import os
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from unittest import mock

from clipz import ffbuffer
from clipz.games_live import PROFILES, Cue, GameSettings, files, profile_of, rocketleague, screen, siege, sources, warthunder
from clipz.games_live.base import Play, RunningGame, Source


class GameTest(unittest.TestCase):
    """Runs a listener against something that behaves like its game."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        places = {f"XDG_{each}_HOME": str(self.folder / each.lower()) for each in ("CONFIG", "DATA", "CACHE")}
        self.patch(mock.patch.dict(os.environ, {**places, "XDG_RUNTIME_DIR": str(self.folder)}))
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        # Never look at the Steam or the documents of whoever runs the tests.
        self.patch(mock.patch.object(files, "steam_root_candidates", return_value=[self.folder / "steam"]))
        self.patch(mock.patch.object(files, "steam_apps", return_value=[]))
        for module in ("rocketleague", "elite"):
            self.patch(mock.patch(f"clipz.games_live.{module}.user_folders", return_value=[self.folder / "documents"]))
        self.patch(mock.patch.object(files.LogFamily, "_LOOK_AGAIN", 0.02))
        self.plays: list[Play] = []

    def patch(self, patcher: Any) -> Any:
        self.addCleanup(patcher.stop)
        return patcher.start()

    def listen(self, name: str, *, me: str = "", folder: Path | None = None, pid: int = 0, **options: Any) -> Source:
        profile = profile_of(name)
        assert profile is not None
        profile = dataclasses.replace(profile, options={**profile.options, **options})
        source = sources.open_source(
            profile, GameSettings(name, player_name=me), RunningGame(name, pid=pid, folder=folder), self.plays.append
        )
        for wait in ("_POLL", "_TRY_AGAIN"):
            if hasattr(source, wait):
                setattr(source, wait, 0.02)
        self.addCleanup(source.join, 5.0)
        self.addCleanup(source.stop)
        source.start()
        return source

    def until(self, there: Callable[[], Any], what: str = "", patience: float = 8.0) -> None:
        deadline = time.monotonic() + patience
        while not there():
            if time.monotonic() > deadline:
                self.fail(f"{what or 'it'} did not happen, only {self.plays}")
            time.sleep(0.01)

    def expect(self, *keys: str) -> None:
        """These plays, in this order, and no other a moment later."""
        self.until(lambda: len(self.plays) >= len(keys), " ".join(keys))
        time.sleep(0.15)
        self.assertEqual([play.key for play in self.plays], list(keys))

    def write(self, path: str, text: str, *, more: bool = False) -> Path:
        file = self.folder / path
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a" if more else "w", encoding="utf-8", newline="") as log:
            log.write(text)
        return file

    def serve(self, server: socketserver.BaseServer) -> int:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return int(server.server_address[1])


class Website(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Answers with the JSON of `pages`. It never looks up the name of this computer, as HTTPServer would."""

    daemon_threads = True

    def __init__(self, pages: Callable[[str], Any], secure: ssl.SSLContext | None = None) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                page = pages(self.path)
                body = json.dumps(page).encode()
                self.send_response(404 if page is None else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: Any) -> None:
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        if secure:
            self.socket = secure.wrap_socket(self.socket, server_side=True)

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])

    def handle_error(self, *_args: Any) -> None:
        pass


# ------------------------------------------------------------------ files


class Files(GameTest):
    def test_a_log_is_read_from_where_it_ends(self) -> None:
        log = files.LogFile(self.write("game.log", "old\n"))
        self.assertEqual(log.new_lines(), [])
        self.write("game.log", "one\r\ntw", more=True)
        self.assertEqual(log.new_lines(), ["one"])
        self.write("game.log", "o\n", more=True)
        self.assertEqual(log.new_lines(), ["two"])
        self.write("game.log", "new\n")
        self.assertEqual(log.new_lines(), ["new"], "a file that started over is read from the top")

    def test_a_log_that_appears_later_is_new(self) -> None:
        log = files.LogFile(self.folder / "later.log")
        self.assertEqual(log.new_lines(), [])
        self.write("later.log", "first\n")
        self.assertEqual(log.new_lines(), ["first"])

    def test_the_newest_log_is_followed(self) -> None:
        old = self.write("logs/a.log", "old\n")
        os.utime(old, (1, 1))
        family = files.LogFamily([self.folder / "logs", self.folder / "missing"], "*.log")
        self.assertEqual(family.new_lines(), [])
        self.write("logs/a.log", "more\n", more=True)
        self.assertEqual(family.new_lines(), ["more"])
        time.sleep(0.05)
        os.utime(old, (1, 1))
        self.write("logs/b.log", "from the top\n")
        self.assertEqual(family.new_lines(), ["from the top"])

    def test_steam_says_who_plays(self) -> None:
        users = (
            '"users"\n{\n\t"76561190000000001"\n\t{\n\t\t"AccountName"\t"a"\n\t\t"PersonaName"\t"Old \\"One\\""\n\t\t"Timestamp"\t"1"\n\t}\n'
            '\t"76561190000000002"\n\t{\n\t\t"AccountName"\t"b"\n\t\t"PersonaName"\t"Newer"\n\t\t"Timestamp"\t"2"\n\t}\n}\n'
        )
        self.write("steam/config/loginusers.vdf", users)
        self.assertEqual([each.steam_id for each in files.steam_accounts()], ["76561190000000002", "76561190000000001"])
        self.assertEqual(list(files.player_names(""))[0], "Newer")
        self.assertEqual(list(files.player_names("Chosen"))[0], "Chosen")

    def test_the_folder_of_a_game_is_found_from_inside(self) -> None:
        self.write("game/TAGame/Config/x.ini", "")
        inside = self.folder / "game" / "Binaries" / "Win64"
        inside.mkdir(parents=True)
        found = files.install_folder(RunningGame("Rocket League", folder=inside), (), str(Path("TAGame", "Config")))
        self.assertEqual(found, self.folder / "game")


# ------------------------------------------------------------------ Rocket League

_STATS_INI = "[TAGame.MatchStatsExporter_TA]\r\nPort={port}\r\nPacketSendRate=0\r\nWebPort={web}\r\n\r\n[Other]\r\nKeep=1\r\n"


def _rl(event: str, data: dict[str, Any], *, as_text: bool = False) -> bytes:
    return json.dumps({"Event": event, "Data": json.dumps(data) if as_text else data}).encode()


def _car(name: str, team: int, number: str = "") -> dict[str, Any]:
    return {"Name": name, "Shortcut": len(name), "TeamNum": team, "PrimaryId": number or f"Epic|{name}|0"}


class RocketLeague(GameTest):
    ME, MATE, FOE = _car("Me", 0, "Steam|76561190000000002|0"), _car("Mate", 0), _car("Foe", 1)

    def setUp(self) -> None:
        super().setUp()
        account = files.SteamAccount("76561190000000002", "Somebody")
        self.patch(mock.patch("clipz.games_live.rocketleague.steam_accounts", return_value=[account]))
        self.messages: list[bytes] = []
        self.web = False
        test = self

        class Game(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                if test.web and not self.shake():
                    return
                for message in test.messages:
                    self.request.sendall(self.frame(message) if test.web else message)
                    time.sleep(0.005)
                test.closed.wait(8.0)

            def shake(self) -> bool:
                self.request.settimeout(1.0)
                try:
                    asked = self.request.recv(4096).decode()
                except OSError:
                    return False
                key = next(line.split(": ")[1] for line in asked.split("\r\n") if line.lower().startswith("sec-websocket-key"))
                proof = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                answer = f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {proof}\r\n\r\n"
                self.request.sendall(answer.encode())
                return True

            @staticmethod
            def frame(message: bytes) -> bytes:
                size = len(message)
                return b"\x81" + (bytes([size]) if size < 126 else b"\x7e" + struct.pack(">H", size)) + message

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

        self.closed = threading.Event()
        self.addCleanup(self.closed.set)
        self.port = self.serve(Server(("127.0.0.1", 0), Game))

    def start(self, *messages: bytes, web: bool = False, me: str = "") -> Source:
        self.messages, self.web = list(messages), web
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            nobody = unused.getsockname()[1]
        text = _STATS_INI.format(port=nobody if web else self.port, web=self.port if web else nobody)
        self.ini = self.write("rl/TAGame/Config/DefaultStatsAPI.ini", text)
        return self.listen("Rocket League", me=me, folder=self.folder / "rl" / "Binaries")

    def state(self, *players: dict[str, Any], replay: bool = False, target: str = "") -> bytes:
        game = {"bReplay": replay, "bHasTarget": bool(target), "Target": {"Name": target}}
        return _rl("UpdateState", {"Players": list(players or (self.ME, self.MATE, self.FOE)), "Game": game})

    @staticmethod
    def stat(name: str, who: dict[str, Any], *, as_text: bool = False) -> bytes:
        return _rl("StatfeedEvent", {"EventName": name, "Type": "übersetzt", "MainTarget": who}, as_text=as_text)

    def test_own_plays_only_and_every_goal_once(self) -> None:
        goal = _rl("GoalScored", {"GoalSpeed": 90, "Scorer": self.ME})
        self.start(
            self.state(), goal + self.stat("Goal", self.ME), self.stat("AerialGoal", self.ME, as_text=True),
            _rl("GoalScored", {"Scorer": self.FOE}), self.stat("Save", self.MATE), self.stat("epicsave", self.ME),
            self.stat("Demolish", self.ME)[:20], self.stat("Demolish", self.ME)[20:] + b"\n",
            self.stat("OwnGoal", self.ME), self.stat("HatTrick", self.ME),
            _rl("MatchEnded", {"WinnerTeamNum": 0}), self.stat("Win", self.ME),
        )  # fmt: skip
        self.expect("goal", "special_goal", "epic_save", "demo", "hattrick", "win")
        self.assertEqual(self.plays[1].label, "AerialGoal")
        self.assertTrue(self.plays[-1].final)
        self.assertIn("PacketSendRate=2", self.ini.read_text())

    def test_goal_replays_and_lost_matches_are_no_plays(self) -> None:
        goal = _rl("GoalScored", {"Scorer": self.ME})
        self.start(
            self.state(), self.state(replay=True), goal, self.state(), self.stat("Assist", self.ME),
            _rl("MatchEnded", {"WinnerTeamNum": 1}),
        )  # fmt: skip
        self.expect("assist")

    def test_training_is_not_worth_a_clip(self) -> None:
        self.start(self.state(self.ME), _rl("GoalScored", {"Scorer": self.ME}), self.state(), self.stat("Save", self.ME))
        self.expect("save")

    def test_the_websocket_works_as_well(self) -> None:
        source = self.start(self.state(), self.stat("Goal", self.ME), web=True)
        self.expect("goal")
        self.assertEqual(source.problem, "")

    def test_without_a_known_account_the_name_or_the_camera_tells(self) -> None:
        with mock.patch("clipz.games_live.rocketleague.steam_accounts", return_value=[]):
            self.start(self.state(target="Mate"), self.stat("Save", self.ME), self.stat("EpicSave", self.MATE))
            self.expect("epic_save")

    def test_the_chosen_name_wins_over_the_camera(self) -> None:
        with mock.patch("clipz.games_live.rocketleague.steam_accounts", return_value=[]):
            self.start(self.state(target="Mate"), self.stat("Save", self.ME), self.stat("EpicSave", self.MATE), me="me")
            self.expect("save")

    def test_turning_it_on_changes_one_line(self) -> None:
        for encoding in ("utf-8", "utf-16"):
            with self.subTest(encoding):
                file = self.write("other/TAGame/Config/DefaultStatsAPI.ini", "")
                before = _STATS_INI.format(port=1, web=2)
                file.write_bytes(before.encode(encoding))
                self.assertFalse(rocketleague.installed(self.folder / "other"))
                self.assertEqual(rocketleague.install(self.folder / "other"), file)
                after = file.read_bytes()
                self.assertEqual(after.decode(encoding), before.replace("PacketSendRate=0", "PacketSendRate=2"))
                self.assertTrue(rocketleague.installed(self.folder / "other"))
                rocketleague.install(self.folder / "other")
                self.assertEqual(file.read_bytes(), after)

    def test_a_chosen_rate_stays_and_the_own_file_comes_first(self) -> None:
        default = self.write("third/TAGame/Config/DefaultStatsAPI.ini", _STATS_INI.format(port=1, web=2))
        own = self.write("third/TAGame/Config/TAStatsAPI.ini", "[TAGame.MatchStatsExporter_TA]\nPacketSendRate=30\n")
        self.assertEqual(rocketleague.install(self.folder / "third"), own)
        self.assertIn("PacketSendRate=30", own.read_text())
        self.assertIn("PacketSendRate=0", default.read_text())
        with self.assertRaises(OSError):
            rocketleague.install(self.folder / "nothing")


# ------------------------------------------------------------------ League of Legends


class League(GameTest):
    def setUp(self) -> None:
        super().setUp()
        self.events: list[dict[str, Any]] = []
        self.clock = 600.0
        self.me: Any = "Me#EUW"

    def pages(self, path: str) -> Any:
        players = [{"riotId": "Me#EUW", "team": "CHAOS"}, {"riotId": "Foe#1", "team": "ORDER"}]
        return {
            "/liveclientdata/activeplayername": self.me,
            "/liveclientdata/eventdata": {"Events": list(self.events)},
            "/liveclientdata/gamestats": {"gameTime": self.clock},
            "/liveclientdata/playerlist": players,
        }.get(path)

    def add(self, name: str, at: float | None = None, **values: Any) -> None:
        self.events.append({"EventID": len(self.events), "EventName": name, "EventTime": self.clock if at is None else at, **values})

    def start(self, secure: ssl.SSLContext | None = None) -> Source:
        port = self.serve(Website(self.pages, secure))
        if secure is None:
            local_api = sources._listener("league").__init__.__globals__["LocalApi"]
            self.patch(mock.patch("clipz.games_live.league.LocalApi", lambda at, encrypted: local_api(at)))
        return self.listen("League of Legends", port=port)

    def test_own_plays(self) -> None:
        self.add("ChampionKill", at=100.0, KillerName="Me", VictimName="Foe", Assisters=[])  # long before Clipz listened
        self.start()
        self.until(lambda: self.events and time.sleep(0.1) is None)
        self.add("ChampionKill", at=598.0, KillerName="Me", VictimName="Foe", Assisters=[])
        self.add("Multikill", KillerName="Me", KillStreak=5)
        self.add("ChampionKill", KillerName="Mate", VictimName="Foe", Assisters=["Me"])
        self.add("ChampionKill", KillerName="Foe", VictimName="Me", Assisters=[])
        self.add("ChampionKill", KillerName="Foe", VictimName="Mate", Assisters=[])
        self.add("BaronKill", KillerName="Me", Stolen="True", Assisters=[])
        self.add("DragonKill", KillerName="Foe", Stolen="False", Assisters=[])
        self.add("Ace", Acer="Mate", AcingTeam="CHAOS")
        self.add("Ace", Acer="Foe", AcingTeam="ORDER")
        self.add("GameEnd", Result="Win")
        self.expect("kill", "penta", "assist", "death", "steal", "baron", "team_ace", "win")
        self.assertAlmostEqual(self.plays[0].at, time.time() - 2.0, delta=1.5)
        self.assertEqual(self.plays[4].label, "BaronSteal")
        self.assertTrue(self.plays[-1].final)

    def test_the_next_match_counts_from_the_start(self) -> None:
        self.add("GameStart", at=0.0)
        self.add("MinionsSpawning", at=65.0)
        source = self.start()
        self.until(lambda: source.heard_at)
        time.sleep(0.1)
        self.events, self.clock, self.me = [], 3.0, "Other#NA1"
        self.add("ChampionKill", KillerName="Other", VictimName="Foe", Assisters=[])
        self.expect("kill")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_the_certificate_of_the_game_is_its_own(self) -> None:
        key, certificate = self.folder / "key.pem", self.folder / "cert.pem"
        made = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=game",
             "-keyout", str(key), "-out", str(certificate)], capture_output=True, check=False,
        )  # fmt: skip
        if made.returncode:
            self.skipTest("this openssl can't make a certificate")
        secure = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        secure.load_cert_chain(certificate, key)
        self.add("ChampionKill", KillerName="Me", VictimName="Foe", Assisters=[])
        self.start(secure)
        self.expect("kill")


# ------------------------------------------------------------------ War Thunder


class WarThunder(GameTest):
    def setUp(self) -> None:
        super().setUp()
        self.lines: list[str] = []

    def pages(self, path: str) -> Any:
        after = int(path.rpartition("lastDmg=")[2])
        damage = [{"id": number, "msg": text, "sender": "", "enemy": False} for number, text in enumerate(self.lines, 1)]
        return {"events": [], "damage": [each for each in damage if each["id"] > after]}

    def begin(self) -> Source:
        source = self.listen("War Thunder", me="Me", port=self.serve(Website(self.pages)))
        self.until(lambda: source.heard_at)
        return source

    def test_kills_and_losses_in_every_language(self) -> None:
        self.lines = ["[ABC] Me (Spitfire) shot down Old (He 111)"]
        self.begin()
        self.lines += ["[ABC] Me (Spitfire) shot down [XYZ] Foe (Bf 109)", "Me (T-34) уничтожил Foe (Tiger)"]
        self.expect("kill", "kill", "double")
        self.lines += ["Foe (Bf 109) abgeschossen Mee (Fw 190)", "[XYZ] Foe (Bf 109) destroyed [ABC] Me (Spitfire)"]
        self.lines += ["[ABC] Me (Spitfire) has crashed.", "Foe (Bf 109) has crashed."]
        self.expect("kill", "kill", "double", "death")

    def test_a_new_battle_starts_over(self) -> None:
        self.lines = [f"Foe (Tiger) destroyed Other{number} (T-34)" for number in range(9)]
        self.begin()
        time.sleep(0.1)
        self.lines = ["Me (T-34) destroyed Foe (Tiger)"]
        self.expect("kill")

    def test_it_needs_a_name(self) -> None:
        source = self.listen("War Thunder")
        self.until(lambda: source.problem)
        self.assertIn("name", source.problem)

    def test_the_phrases_are_compared_in_lower_case(self) -> None:
        self.assertEqual([each for each in warthunder._LOST if each != each.casefold()], [])


# ------------------------------------------------------------------ games that write a log


class Logs(GameTest):
    def setUp(self) -> None:
        super().setUp()
        self.looks = 0
        look = files.LogFile.new_lines

        def counted(log: files.LogFile) -> list[str]:
            lines = look(log)
            self.looks += 1
            return lines

        self.patch(mock.patch.object(files.LogFile, "new_lines", counted))

    def log_is_followed(self) -> None:
        """What is written from here on is new, however slowly the source got going."""
        self.until(lambda: self.looks >= 2)

    def test_source_games(self) -> None:
        self.write("tf2/tf/console.log", "Me killed Old with knife.\n")
        source = self.listen("Team Fortress 2", me="Me", folder=self.folder / "tf2" / "bin")
        self.log_is_followed()
        self.write("tf2/tf/console.log", "Me killed Foe with rocketlauncher. (crit)\nMe Too killed Me with bat.\n", more=True)
        self.write("tf2/tf/console.log", "Foe : Me killed him\nMe killed Foe2 with scattergun.\nMe suicided.\n", more=True)
        self.expect("kill", "death", "kill", "double", "death")
        self.assertEqual(source.problem, "")

    def test_a_missing_console_log_is_explained(self) -> None:
        (self.folder / "gmod" / "garrysmod").mkdir(parents=True)
        with mock.patch("clipz.games_live.source_console.Listener._PATIENCE", 0.05):
            source = self.listen("Garry's Mod", me="Me", folder=self.folder / "gmod")
            self.until(lambda: source.problem)
        self.assertIn("-condebug", source.problem)

    def test_minecraft(self) -> None:
        pack = self.folder / "My Pack"
        self.write("My Pack/logs/latest.log", "[20:00:00] [Render thread/INFO]: Setting user: Me\n")
        with mock.patch("clipz.games_live.minecraft.sysinfo.process_argv", return_value=["java", "--gameDir", str(pack)]):
            self.listen("Minecraft", pid=999_999_999)
            time.sleep(0.15)
            chat, server = "[20:00:01] [Render thread/INFO]: [System] [CHAT] ", "[20:00:01] [Server thread/INFO]: "
            lines = [
                server + "Me has made the advancement [Stone Age]", chat + "Me has made the advancement [Stone Age]",
                chat + "Friend has made the advancement [Stone Age]", chat + "<Friend> Me has made the advancement [Lie]",
                chat + "Me has completed the challenge [Return to Sender]", chat + "Me has reached the goal [Sky's the Limit]",
                chat + "Friend was slain by Me using [Sword]", chat + "Friend was blown up by Creeper",
                chat + "Me hit the ground too hard while trying to escape Friend", chat + "Me fell asleep",
            ]  # fmt: skip
            self.write("My Pack/logs/latest.log", "\n".join(lines) + "\n", more=True)
            self.expect("advancement", "challenge", "advancement", "kill", "death")

    def test_warcraft(self) -> None:
        self.write("wow/_retail_/Logs/WoWCombatLog-1.txt", "")
        (self.folder / "wow" / "_classic_" / "Logs").mkdir(parents=True)
        source = self.listen("World of Warcraft", folder=self.folder / "wow" / "_retail_")
        self.until(lambda: "/combatlog" in source.problem)
        now = dt.datetime.now()
        stamp = f"{now.month}/{now.day}/{now.year} {now:%H:%M:%S}.1234  "
        nobody, me, foe = 'nil,nil,0x80000000,0x0', 'Player-1-A,"Me-Realm",0x511,0x0', 'Player-2-B,"Foe, the-Realm",0x548,0x0'
        lines = [
            f'{stamp}ENCOUNTER_END,2902,"Ulgrax, the Devourer",16,20,1,253489', f'{stamp}ENCOUNTER_END,2902,"Ulgrax",16,20,0,2534',
            f"{stamp}PARTY_KILL,{me},{foe},0", f"{stamp}PARTY_KILL,{foe},{me},0", f"{stamp}UNIT_DIED,{nobody},{me},0",
            f"{stamp}UNIT_DIED,{nobody},{me},1", f"{stamp}UNIT_DIED,{nobody},{foe},0", f"{stamp}CHALLENGE_MODE_END,2660,0,0,0,0,0",
            f"{stamp}CHALLENGE_MODE_END,2660,1,12,1712345,3.5,2500", "nonsense ENCOUNTER_END",
        ]  # fmt: skip
        self.write("wow/_classic_/Logs/WoWCombatLog-2.txt", "\r\n".join(lines) + "\r\n")
        self.expect("boss", "kill", "death", "keystone")
        self.assertAlmostEqual(self.plays[0].at, now.timestamp(), delta=1.0)
        self.assertEqual(source.problem, "")

    def test_elite_dangerous(self) -> None:
        journals = "documents/Frontier Developments/Elite Dangerous"
        self.write(f"{journals}/Journal.2026-12-26T190000.01.log", '{ "timestamp":"2026-12-26T19:00:00Z", "event":"Died" }\n')
        self.listen("Elite Dangerous")
        self.log_is_followed()
        lines = ['{ "timestamp":"2026-12-26T20:00:00Z", "event":"PVPKill", "Victim":"Foe", "CombatRank":5 }', '{ "Died": nonsense',
                 '{ "timestamp":"2026-12-26T20:01:00Z", "event":"SendText", "Message":"Died" }',
                 '{ "timestamp":"2026-12-26T20:02:00Z", "event":"Died" }']  # fmt: skip
        self.write(f"{journals}/Journal.2026-12-26T195900.01.log", "\r\n".join(lines) + "\r\n")
        self.expect("kill", "death")
        self.assertEqual(self.plays[0].at, dt.datetime(2026, 12, 26, 20, tzinfo=dt.UTC).timestamp())


class Formula1(GameTest):
    def test_events_of_the_own_car(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        source = self.listen("F1 25", port=port)

        def head(year: int, packet: int = 3, car: int = 7) -> bytes:
            if year >= 2023:
                return struct.pack("<HBBBBBQfIIBB", year, year % 100, 1, 0, 1, packet, 99, 1.5, 10, 10, car, 255)
            return struct.pack("<HBBBBQfIBB", year, 1, 0, 1, packet, 99, 1.5, 10, car, 255)

        packets = [
            head(2025) + b"OVTK" + bytes([7, 3]), head(2025) + b"OVTK" + bytes([3, 7]), head(2025) + b"FTLP" + bytes([7]) + b"\0\0\0\0",
            head(2025, packet=0) + b"OVTK" + bytes([7, 3]), head(2022) + b"RCWN" + bytes([7]), head(2024) + b"COLL" + bytes([1, 7]),
            head(2024) + b"COLL" + bytes([1, 2]), head(2025, car=255) + b"RCWN" + bytes([7]), b"\0", b"nonsense" * 9,
        ]  # fmt: skip
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            deadline = time.monotonic() + 8
            while not source.heard_at and time.monotonic() < deadline:
                game.sendto(head(2025, packet=1), ("127.0.0.1", port))
                time.sleep(0.02)
            for packet in packets:
                game.sendto(packet, ("127.0.0.1", port))
        self.expect("overtake", "fastest_lap", "win", "collision")

    def test_a_taken_port_is_a_problem(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            other.bind(("127.0.0.1", 0))
            source = self.listen("F1 24", port=other.getsockname()[1])
            self.until(lambda: source.problem)
            self.assertIn("telemetry", source.problem)
            source.stop()


# ------------------------------------------------------------------ Rainbow Six Siege

_TEAMS = {"Me": 0, "Mate1": 0, "Mate2": 0, "Mate3": 0, "Mate4": 0, "Foe1": 1, "Foe2": 1, "Foe3": 1, "Foe4": 1, "Foe5": 1}


def replay(
    kills: Iterable[tuple[float, str, str, bool]], *, won: bool = True, seconds: int = 120, began: float = 0.0, version: int = 8
) -> bytes:
    """The smallest replay that has everything the reader needs, 20 pictures a second."""

    def text(value: str) -> bytes:
        return struct.pack("<Q", len(value.encode())) + value.encode()

    match = [("version", "Y11S3"), ("recordingplayerid", "100"), ("brandnewkey", "1"), ("startingteamscore0", "1"),
             ("startingteamscore1", "2"), ("starttime", str(int(began * 1000))), ("teamscore0", "2" if won else "1"),
             ("teamscore1", "2" if won else "3")]  # fmt: skip
    pairs: list[tuple[str, str]] = []
    for number, (name, team) in enumerate(_TEAMS.items()):
        pairs += match if number == 5 else []
        pairs += [("playerid", str(100 + number)), ("playername", name), ("team", str(team)), ("rolename", "ASH")]
    first, last = 500, 500 + seconds * 20
    head = b"dissect\0" + struct.pack("<I", version) + text("a build") + struct.pack("<IIQ", first, last, len(pairs))
    head += b"".join(text(key) + text(value) for key, value in pairs) + struct.pack("<QI", 7, last - first + 1)
    head += b"".join(struct.pack("<Id", frame, 3.0 + (frame - first) / 20) for frame in range(first, last + 1))

    def envelope(at: float, killer: str, target: str, headshot: bool) -> bytes:
        names = [bytes([len(name.encode())]) + name.encode() for name in (killer, target)]
        data = b"\x59\x34\xe5\x8b\x04" + bytes(38) + b"\0\x22\xd9\x13\x3c\xba" + names[0] + bytes(15) + names[1] + bytes(56)
        data = b"other things" + data + bytes([headshot]) + b"more"
        return struct.pack("<III", first + round(at * 20), len(data), 0) + data

    def channel(envelopes: list[bytes]) -> bytes:
        header = bytearray(45)
        struct.pack_into("<I", header, 0, last)
        struct.pack_into("<I", header, 25, len(envelopes) + 2)
        return bytes(header) + b"".join(envelopes)

    noise = [struct.pack("<III", first + number, 300, 0) + bytes(300) for number in range(400)]
    reports = [envelope(*kill) for kill in kills]
    body = struct.pack("<II", 5, 0) + b"start" + struct.pack("<II", 3, 0) + b"abc" + struct.pack("<I", 0)
    body += channel(noise) + channel(reports + reports[:1]) + struct.pack("<III", last, 0, 0)
    middle = len(body) // 2
    return head + b"??" + siege.zstd.compress(body[:middle]) + b"\1\2\3\4" + siege.zstd.compress(body[middle:]) + b"end"


@unittest.skipIf(siege.zstd is None, "needs Python 3.14")
class Siege(GameTest):
    def keys(self, data: bytes) -> list[tuple[float, str]]:
        return [(round(at, 1), key) for at, key in siege.plays_of(siege.read_round(data))]

    def test_an_ace_with_headshots(self) -> None:
        plays = self.keys(replay([(10.0 * n, "Me", f"Foe{n}", n == 2) for n in range(1, 6)]))
        expected = [(10.0, "kill"), (20.0, "kill"), (20.0, "headshot"), (20.0, "double"), (30.0, "kill"), (30.0, "triple"),
                    (40.0, "kill"), (40.0, "quad"), (50.0, "kill"), (50.0, "ace")]  # fmt: skip
        self.assertEqual(plays, expected)

    def test_a_clutch_needs_two_opponents_and_the_round(self) -> None:
        alone = [(float(n), "Foe1", f"Mate{n}", False) for n in range(1, 5)]
        two = [(40.0, "Me", "Foe4", False), (41.0, "Me", "Foe5", False)]
        three = [(30.0 + n, "Mate1", f"Foe{n}", False) for n in (1, 2, 3)]
        self.assertIn((41.0, "clutch"), self.keys(replay(alone + two)))
        self.assertNotIn("clutch", [key for _at, key in self.keys(replay(alone + two, won=False))])
        late = [(35.0 + n, "Foe5", f"Mate{n}", False) for n in range(1, 5)]
        one_left = [(20.0, "Me", "Foe4", False), *three, *late, (45.0, "Me", "Foe5", False)]
        self.assertNotIn("clutch", [key for _at, key in self.keys(replay(one_left))])

    def test_team_kills_and_accidents(self) -> None:
        self.assertEqual(self.keys(replay([(5.0, "Me", "Mate1", False), (9.0, "", "Me", False)])), [(9.0, "death")])

    def test_what_is_no_replay(self) -> None:
        good = replay([(5.0, "Me", "Foe1", False)])
        for name, data in {
            "nothing": b"", "text": b"hello", "older": replay([], version=7), "cut off": good[: len(good) - 200],
            "only a head": good[:3000], "damaged": good[:-60] + bytes(60),
        }.items():  # fmt: skip
            with self.subTest(name), self.assertRaises(siege.UnknownFormat):
                siege.read_round(data)

    def test_rounds_are_reported_when_they_are_written(self) -> None:
        folder = self.folder / "siege" / "MatchReplay"
        self.write("siege/MatchReplay/Match-2026-12-26_20-00-00-1/Match-1-R01.rec", "from before")
        source = self.listen("Rainbow Six Siege", folder=self.folder / "siege")
        time.sleep(0.1)
        now = time.time()
        for number, (data, written) in enumerate(((replay([(30.0, "Me", "Foe1", False)]), now), (b"broken", now),
                                                  (replay([(20.0, "Foe1", "Me", False)], began=now - 125), now)), 2):  # fmt: skip
            path = folder / "Match-2026-12-26_20-00-00-1" / f"Match-1-R0{number}.rec"
            path.with_suffix(".tmp").write_bytes(data)
            os.utime(path.with_suffix(".tmp"), (written, written))
            path.with_suffix(".tmp").rename(path)
        self.expect("kill", "death")
        self.assertAlmostEqual(self.plays[0].at, now - 90, delta=0.5)
        self.assertAlmostEqual(self.plays[1].at, now - 105, delta=0.5)
        self.assertTrue(self.plays[0].final and self.plays[1].final)
        self.assertEqual(source.problem, "")

    def test_without_replays_the_player_is_told(self) -> None:
        (self.folder / "siege").mkdir()
        source = self.listen("Rainbow Six Siege", folder=self.folder / "siege")
        self.until(lambda: "Match Replay" in source.problem)


# ------------------------------------------------------------------ every other game


@unittest.skipUnless(shutil.which("ffmpeg") and ffbuffer.ffmpeg_has_filter("find_rect"), "needs an ffmpeg with find_rect")
class Screen(GameTest):
    """A made-up game: a busy picture, over which an icon appears at 1 s, at 5 s a bit lower, and twice from 6.5 s on."""

    ICON = (900, 100, 48, 36)  # x, y, width, height in a picture of 1280 x 720
    video: Path

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        icon, cls.video = Path(folder.name, "icon.ppm"), Path(folder.name, "clip.mp4")
        x, y, width, height = cls.ICON
        face = bytearray()
        for row in range(height):
            for column in range(width):
                ring = 90 < (column - 24) ** 2 + (row - 18) ** 2 < 260
                face += b"\xff\xf0\xe0" if ring or (row // 6 == 2 and column > 34) else b"\x18\x10\x20"
        icon.write_bytes(b"P6 %d %d 255\n" % (width, height) + face)
        graph = (
            f"[0:v]noise=alls=12:allf=t[game];[1:v]split=3[a][b][c];[game][a]overlay={x}:{y}:enable='between(t,1,3)'[one];"
            f"[one][b]overlay={x}:{y + 60}:enable='between(t,5,8)'[two];[two][c]overlay={x}:{y}:enable='between(t,6.5,8)'"
        )
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=9",
             "-loop", "1", "-i", str(icon), "-filter_complex", graph, "-t", "9", "-c:v", "mpeg4", "-q:v", "3", str(cls.video)],
            check=True,
        )  # fmt: skip

    def cue(self, seconds: float = 2.0, box: tuple[int, int, int, int] = ICON) -> Cue:
        x, y, width, height = box
        return screen.make_cue(self.video, seconds, (x / 1280, y / 720, width / 1280, height / 720), "Kill: me!")

    def test_every_appearance_is_found_once(self) -> None:
        cue, steps = self.cue(), []
        self.assertEqual(cue.name, "Kill: me!")
        self.assertTrue((screen.cues_folder() / cue.image).is_file())
        found = screen.test_cue(cue, self.video, steps.append)
        self.assertEqual(len(found), 3, found)
        for seconds, expected in zip(found, (1.0, 5.0, 6.5)):
            self.assertAlmostEqual(seconds, expected, delta=0.3)
        self.assertEqual(steps, sorted(steps))
        self.assertGreater(steps[-1], 0.9)

    def test_a_smaller_copy_of_the_clip_works_too(self) -> None:
        cue, small = self.cue(), self.folder / "small.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(self.video), "-vf", "scale=960:540", "-c:v", "mpeg4", "-q:v", "3",
                        str(small)], check=True)  # fmt: skip
        self.assertEqual(len(screen.test_cue(cue, small)), 3)

    def test_what_can_not_be_recognised(self) -> None:
        with self.assertRaisesRegex(ValueError, "too small"):
            self.cue(box=(900, 100, 9, 40))
        flat = self.folder / "flat.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=gray:size=320x180:duration=1", str(flat)], check=True)
        with self.assertRaisesRegex(ValueError, "one colour"):
            screen.make_cue(flat, 0.5, (0.1, 0.1, 0.5, 0.5), "Nothing")
        with self.assertRaises(ValueError):
            screen.make_cue(self.write("no.mp4", "no video"), 0.0, (0.1, 0.1, 0.5, 0.5), "Nothing")
        self.assertEqual(list(screen.cues_folder().glob("*")), [])

    def test_a_try_can_be_stopped(self) -> None:
        self.assertEqual(screen.test_cue(self.cue(), self.video, stopped=lambda: True), [])

    def test_forgetting_deletes_only_its_own_picture(self) -> None:
        cue, other = self.cue(), self.write("other.png", "keep")
        screen.forget_cue(dataclasses.replace(cue, image=str(other)))
        screen.forget_cue(dataclasses.replace(cue, image="../other.png"))
        screen.forget_cue(cue)
        self.assertEqual((other.is_file(), list(screen.cues_folder().glob("*"))), (True, []))
        with self.assertRaisesRegex(ValueError, "missing"):
            screen.test_cue(cue, self.video)

    def watch(self, *cues: Cue) -> Source:
        """Plays the made-up game in place of the screen."""
        playing = {"backend": "ffmpeg", "ffmpeg_input": f"-re -i {self.video.as_posix()}"}
        self.patch(mock.patch.object(screen, "load_config", return_value={"recorder": playing}))
        source = sources.open_screen(GameSettings("Some Game", cues=list(cues)), RunningGame("Some Game"), self.plays.append)
        assert source is not None
        self.addCleanup(source.join, 8.0)
        self.addCleanup(source.stop)
        source.start()
        return source

    def test_while_a_game_runs(self) -> None:
        other = self.cue(box=(200, 500, 60, 40))  # a piece of the background, which is there from the beginning
        source = self.watch(self.cue(), dataclasses.replace(other, on=False))
        began = time.time()
        self.until(lambda: len(self.plays) >= 2, patience=20.0)
        self.assertEqual({(play.key, play.label) for play in self.plays}, {("cue", "Kill: me!")})
        self.assertAlmostEqual(self.plays[1].at - self.plays[0].at, 4.0, delta=0.8)
        self.assertGreater(self.plays[0].at, began)
        programs = list(source._programs)  # type: ignore[attr-defined]
        source.stop()
        source.join(5.0)
        self.assertFalse(source.is_alive())
        self.assertTrue(programs and all(program.returncode is not None for program in programs))
        self.assertEqual(source.problem, "")

    def test_a_missing_picture_is_a_problem(self) -> None:
        source = self.watch(Cue("Win", "gone.png", (0.1, 0.1, 0.2, 0.1)))
        self.until(lambda: "Win" in source.problem)


# ------------------------------------------------------------------ which one listens


class Sources(GameTest):
    def test_every_game_has_a_listener(self) -> None:
        for profile in PROFILES:
            if profile.source == "valve":
                continue
            with self.subTest(profile.name):
                source = sources.open_source(profile, GameSettings(profile.name), RunningGame(profile.name), self.plays.append)
                self.assertFalse(source.is_alive())
        with self.assertRaises(LookupError):
            sources._listener("telepathy")

    def test_what_listens_together(self) -> None:
        cue = Cue("Win", "win.png", (0.1, 0.1, 0.2, 0.1))

        def kinds(game: str, **settings: Any) -> list[str]:
            found = sources.open_sources(GameSettings(game, **settings), RunningGame(game), self.plays.append)
            return [source.profile.source for source in found]

        self.assertEqual(kinds("Minecraft", plays={"death": True}), ["minecraft"])
        self.assertEqual(kinds("Minecraft", plays={"death": True}, cues=[cue]), ["minecraft", "screen"])
        self.assertEqual(kinds("Some New Game", cues=[cue]), ["screen"])
        self.assertEqual(kinds("Some New Game", cues=[dataclasses.replace(cue, on=False)]), [])
        self.assertEqual(kinds("Counter-Strike 2", plays={"kill": True}), [], "the engine listens to it")
        self.assertEqual(kinds("Minecraft", plays={"death": True}, cues=[cue], enabled=False), [])


if __name__ == "__main__":
    unittest.main()
