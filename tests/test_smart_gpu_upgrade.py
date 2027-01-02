"""Replay, export, highlight detection, search, and native game discovery."""

from __future__ import annotations

import ctypes
import io
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from clipz import autoclip, catalog, detector, edit, ffbuffer, games, recorder, sysinfo, tools
from clipz.config import DEFAULT_CONFIG
from clipz.games_live import screen

HAS_MEDIA = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def option(command, flag):
    return command[command.index(flag) + 1]


class Capture(unittest.TestCase):
    def test_gsr_auto_and_explicit_options(self):
        self.assertEqual(DEFAULT_CONFIG["recorder"]["gpu_eco_mode"], "auto")
        with tempfile.TemporaryDirectory() as folder:
            def command(**settings):
                return recorder.build_gsr_command({"recorder": settings}, Path(folder))

            eco = command(gpu_eco_mode="eco", codec="auto", low_power_amd=True)
            self.assertEqual(eco.count("-low-power"), 1)
            self.assertEqual([option(eco, arg) for arg in ("-low-power", "-k", "-fm", "-f")], ["yes", "h264", "content", "30"])
            self.assertEqual(option(command(gpu_eco_mode="eco", fps=24), "-f"), "24")
            auto = command()
            self.assertEqual([option(auto, arg) for arg in ("-k", "-fm", "-f")], ["h264", "content", "60"])
            quality = command(gpu_eco_mode="quality", codec="auto", bitrate_mode="auto", quality="20000")
            self.assertNotIn("-low-power", quality)
            self.assertEqual([option(quality, arg) for arg in ("-k", "-tune", "-f")], ["h264", "quality", "60"])
            self.assertNotIn("content", quality)
            for mode, level in (("cbr", "12500"), ("vbr", "high"), ("qp", "ultra")):
                explicit = command(gpu_eco_mode="eco", codec="h264", bitrate_mode=mode, quality=level)
                self.assertEqual([option(explicit, arg) for arg in ("-k", "-bm", "-q")], ["h264", mode, level])

    def test_probe_order_and_cache(self):
        with (
            mock.patch.object(ffbuffer, "_encoder_cache", {}),
            mock.patch.object(sysinfo, "IS_MACOS", False),
            mock.patch.object(ffbuffer, "_run_quiet") as probe,
        ):
            probe.side_effect = lambda cmd, **kw: mock.Mock(returncode=int("h264_amf" not in cmd))
            self.assertEqual(ffbuffer.choose_video_encoder(codec="h265"), "h264_amf")
            self.assertEqual(ffbuffer.choose_video_encoder(codec="hevc"), "h264_amf")
            self.assertEqual(ffbuffer.choose_video_encoder(), "h264_amf")
            self.assertEqual([option(call.args[0], "-c:v") for call in probe.call_args_list],
                             ["hevc_nvenc", "hevc_amf", "hevc_qsv", "h264_nvenc", "h264_amf"])
            self.assertEqual(ffbuffer.choose_video_encoder("libx264", "hevc"), "libx264")
            self.assertEqual(probe.call_count, 5)

    def test_mac_hevc_and_no_hardware(self):
        with (
            mock.patch.object(ffbuffer, "_encoder_cache", {}),
            mock.patch.object(sysinfo, "IS_MACOS", True),
            mock.patch.object(ffbuffer, "_run_quiet", return_value=mock.Mock(returncode=0)) as probe,
        ):
            self.assertEqual(ffbuffer.choose_video_encoder(codec="hevc"), "hevc_videotoolbox")
            ffbuffer._encoder_cache.clear()
            probe.return_value = None
            self.assertEqual(ffbuffer.choose_video_encoder(codec="hevc"), "libx264")

    def test_nvenc_and_other_rate_controls(self):
        default = ffbuffer._encoder_args("h264_nvenc", 8000, 60)
        self.assertEqual([option(default, arg) for arg in ("-preset", "-rc", "-b:v")], ["p4", "cbr", "8000k"])
        for codec in ("h264", "hevc"):
            for args in ({"eco_mode": "eco"}, {"bitrate_mode": "vbr"}, {"bitrate_mode": "qp"}):
                cmd = ffbuffer._encoder_args(codec + "_nvenc", 8000, 60, **args)
                self.assertEqual([option(cmd, arg) for arg in
                                  ("-preset", "-tune", "-rc", "-cq", "-b:v", "-maxrate", "-bufsize", "-g")],
                                 ["p2", "ull", "vbr", "25", "0", "8000k", "16000k", "120"])
            for driver in ("amf", "qsv", "videotoolbox"):
                name = f"{codec}_{driver}"
                cmd = ffbuffer._encoder_args(name, 8000, 30, eco_mode="eco")
                self.assertEqual([option(cmd, arg) for arg in ("-c:v", "-b:v", "-maxrate", "-g")],
                                 [name, "4000k", "8000k", "60"])
                if driver == "amf":
                    self.assertEqual(option(cmd, "-rc"), "vbr_peak")
        software = ffbuffer._encoder_args("libx264", 8000, 30, eco_mode="eco")
        self.assertEqual(option(software, "-crf"), "25")

    def test_replay_forwards_codec_and_eco_settings(self):
        cfg = {"recorder": {"ffmpeg_input": "-f lavfi -i testsrc", "codec": "auto", "gpu_eco_mode": "eco"}}
        with mock.patch.object(ffbuffer, "choose_video_encoder", return_value="h264_nvenc") as choose:
            cmd = ffbuffer.build_ffmpeg_buffer_command(cfg, Path("ring"), "custom")
        choose.assert_called_once_with("auto", "h264")
        self.assertEqual(option(cmd, "-preset"), "p2")

    def test_cue_limits_are_separate_from_recording(self):
        with mock.patch.object(sysinfo, "IS_LINUX", True), mock.patch.object(shutil, "which", return_value="gsr"):
            for size in ("0x0", "3840x2160", "1400x600", "1024x900", "960x540"):
                cfg = {"recorder": {"resolution": size, "backend": "gsr"}}
                [(cmd, _, _)] = screen._ways(cfg)
                self.assertEqual(option(cmd, "-s"), size if size == "960x540" else "1280x720")
                self.assertEqual(cfg["recorder"]["resolution"], size)
        with mock.patch.object(ffbuffer, "capture_methods", return_value=["x11grab", "screencapturekit"]):
            with mock.patch.object(ffbuffer, "build_helper_command", return_value=["helper"]) as helper:
                [(_, _, filters), _] = screen._ways({"recorder": {"backend": "ffmpeg"}})
                self.assertIn("min(iw,1280)", filters[-1])
                self.assertIn("min(ih,720)", filters[-1])
                self.assertEqual(helper.call_args.args[0]["recorder"]["resolution"], "1280x720")


class Export(unittest.TestCase):
    def run_export(self, run, output=edit.Output()):
        plan = edit._Plan(["-i", "source"], "graph", "video", "audio", 3)
        with mock.patch.object(edit, "_plan", return_value=plan), mock.patch.object(edit, "_run", run):
            edit._export_video(Path("source"), edit.Edit(3), {}, (1280, 720), 60, output, lambda _: [],
                               ["ffmpeg", "-y"], Path("target.mp4"), Path("."), lambda _: None, None)

    def test_hardware_success_failure_and_cancellation(self):
        with mock.patch.object(ffbuffer, "choose_video_encoder", return_value="h264_nvenc") as choose:
            run = mock.Mock()
            self.run_export(run)
            choose.assert_called_once_with("auto")
            self.assertEqual(option(run.call_args.args[0], "-c:v"), "h264_nvenc")
            self.assertNotIn("-crf", run.call_args.args[0])
            run = mock.Mock(side_effect=[RuntimeError("driver busy"), None])
            self.run_export(run)
            self.assertEqual([option(c.args[0], "-c:v") for c in run.call_args_list], ["h264_nvenc", "libx264"])
            self.assertEqual(option(run.call_args.args[0], "-crf"), "19")
            run = mock.Mock(side_effect=edit.Cancelled)
            with self.assertRaises(edit.Cancelled):
                self.run_export(run)
            self.assertEqual(run.call_count, 1)

    def test_software_opt_out_and_two_pass_skip_probe(self):
        with mock.patch.object(ffbuffer, "choose_video_encoder") as choose:
            run = mock.Mock()
            self.run_export(run, edit.Output(hw_accel=False))
            self.assertEqual(option(run.call_args.args[0], "-c:v"), "libx264")
            run = mock.Mock()
            with mock.patch.object(Path, "stat", return_value=mock.Mock(st_size=100)):
                self.run_export(run, edit.Output(max_mb=2))
            self.assertEqual([option(c.args[0], "-pass") for c in run.call_args_list], ["1", "2"])
            choose.assert_not_called()


class Microphone(unittest.TestCase):
    def setUp(self):
        self.engine = autoclip.AutoClipEngine({}, mock.Mock())
        self.stop = threading.Event()

    def test_baseline_and_crest(self):
        for floor, peak in ((-65, -34), (-22, -7), (-9, -2)):
            tracker = autoclip.AdaptiveLoudnessTracker(-40)
            self.assertFalse(any(tracker.update(floor) for _ in range(60)))
            self.assertTrue(all(tracker.update(peak) for _ in range(3)))
            self.assertFalse(tracker.update(floor))
        quiet = autoclip.AdaptiveLoudnessTracker(-20)
        self.assertFalse(any(quiet.update(level) for level in [-60] * 20 + [-21]), "not as loud as the user wants")
        tracker = autoclip.AdaptiveLoudnessTracker(-20)
        self.assertFalse(any(tracker.update(-3) for _ in range(100)))
        self.assertFalse(any(tracker.update(-30) for _ in range(60)))
        self.assertTrue(tracker.update(-20))

    def test_long_threshold_does_not_absorb_a_sustained_cheer(self):
        tracker = autoclip.AdaptiveLoudnessTracker(-30, hold_chunks=60)
        for _ in range(10):
            tracker.update(-50)
        for _ in range(60):
            tracker.update(-22)
        self.assertEqual(tracker.hot_chunks, 60)
        for _ in range(60):
            tracker.update(-22)
        self.assertEqual(tracker.hot_chunks, 0)

    def test_duration_gate_and_no_repeats(self):
        def samples(amplitude, count):
            return struct.pack("<h", amplitude) * 1600 * count
        self.engine.ac["audio_spike_threshold_db"] = -30
        data = samples(5, 10) + samples(1600, 2) + samples(5, 5) + samples(1600, 15)
        proc = mock.Mock(stdout=io.BytesIO(data), stdin=None)
        with mock.patch.object(subprocess, "Popen", return_value=proc), mock.patch.object(self.engine, "_hear_a_loud_moment") as hit:
            self.assertTrue(self.engine._read_microphone(["mic"], self.stop))
            hit.assert_called_once()
            proc.terminate.assert_called_once()
            self.assertTrue(proc.stdout.closed)

    def test_linux_sources_and_alsa_retry(self):
        with (
            mock.patch.multiple(sysinfo, IS_WINDOWS=False, IS_MACOS=False, IS_LINUX=True),
            mock.patch.object(shutil, "which", return_value=None) as which,
            mock.patch.object(ffbuffer, "ffmpeg_path", return_value="ffmpeg"),
        ):
            cmd = self.engine._microphone_command(self.stop)
            self.assertEqual(cmd[-11:], ["-f", "pulse", "-i", "default", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
            attempts = []
            with mock.patch.object(self.engine, "_read_microphone", side_effect=lambda c, _: attempts.append(option(c, "-f"))):
                self.engine._watch_audio_spikes(self.stop)
            self.assertEqual(attempts, ["pulse", "alsa"])
            for program in ("pw-record", "parec"):
                which.side_effect = lambda name: name if name == program else None
                self.assertEqual(self.engine._microphone_command(self.stop)[0], program)

    def test_windows_mic_and_loopback_exclusion(self):
        with (
            mock.patch.multiple(sysinfo, IS_WINDOWS=True, IS_MACOS=False),
            mock.patch.object(ffbuffer, "ffmpeg_path", return_value="ffmpeg.exe"),
            mock.patch.object(ffbuffer, "list_dshow_audio_devices", return_value=["Stereo Mix", "Desk Mic"]) as devices,
            mock.patch("clipz.win_audio.helper_path", return_value=None) as helper,
        ):
            cmd = self.engine._microphone_command(self.stop)
            self.assertEqual(option(cmd, "-f"), "dshow")
            self.assertEqual(option(cmd, "-i"), "audio=Desk Mic")
            devices.return_value = ["Stereo Mix"]
            self.assertFalse(self.engine._microphone_command(self.stop))
            self.engine.ac["audio_spike_source"] = "USB Mic"
            self.assertEqual(option(self.engine._microphone_command(self.stop), "-i"), "audio=USB Mic")
            self.engine.ac.pop("audio_spike_source")
            helper.return_value = "clipz-win-audio.exe"
            self.assertEqual(self.engine._microphone_command(self.stop)[0], "clipz-win-audio.exe")

    def test_mac_fallback_respects_permission(self):
        with (
            mock.patch.multiple(sysinfo, IS_MACOS=True, IS_WINDOWS=False),
            mock.patch.object(autoclip.macos, "helper_path", return_value=None),
            mock.patch.object(ffbuffer, "ffmpeg_path", return_value="ffmpeg"),
            mock.patch.object(self.engine, "_microphone_allowed", return_value=False) as allowed,
        ):
            self.assertFalse(self.engine._microphone_command(self.stop))
            allowed.return_value = True
            cmd = self.engine._microphone_command(self.stop)
            self.assertEqual((option(cmd, "-f"), option(cmd, "-i")), ("avfoundation", ":default"))


class ActionDetection(unittest.TestCase):
    def test_empty_and_invalid_clips(self):
        self.assertEqual(tools.detect_action_moments(Path("missing.mp4")), [])
        with mock.patch.object(tools, "probe_media") as probe:
            self.assertEqual(tools.detect_action_moments(Path("clip"), 0), [])
            probe.assert_not_called()

    def test_visual_only_and_peak_spacing(self):
        info = tools.MediaInfo(20, 0, 100, 100, 30, 0)
        frames = [(t, bytes([v] * 12)) for t, v in ((0, 0), (1, 90), (2, 0), (5, 130), (10, 255), (15, 40))]
        with (
            mock.patch.object(tools, "probe_media", return_value=info),
            mock.patch.object(tools, "_sample_frames", return_value=frames) as sample,
            mock.patch.object(tools, "_audio_surges") as audio,
        ):
            self.assertEqual(tools.detect_action_moments(Path("clip"), 4),
                             [(t, "ActionPeak") for t in (1, 5, 10, 15)])
            self.assertEqual(tools.detect_action_moments(Path("clip"), 1), [(15, "ActionPeak")])
            sample.return_value = [(0, frames[0][1]), (4, frames[0][1])]
            self.assertEqual(tools.detect_action_moments(Path("clip")), [])
            audio.assert_not_called()

    @unittest.skipUnless(HAS_MEDIA, "needs ffmpeg and ffprobe")
    def test_real_multitrack_audio_and_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "bursts.mkv")
            burst = r"aevalsrc=if(between(t\,2\,2.4)+between(t\,8\,8.4)\,0.7*sin(440*2*PI*t)\,0):s=8000:d=14"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=96x64:r=8:d=14",
                "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=14", "-f", "lavfi", "-i", burst,
                "-map", "0:v", "-map", "1:a", "-map", "2:a", "-vf", "drawbox=color=white:t=fill:enable='between(t,8,10)'",
                "-c:v", "libx264", "-g", "8", "-c:a", "pcm_s16le", str(path),
            ], check=True)
            self.assertEqual(tools.detect_action_moments(path), [(2.0, "ActionPeak"), (8.0, "ActionPeak")])
            self.assertEqual(tools.detect_action_moments(path, 1), [(8.0, "ActionPeak")])

    @unittest.skipUnless(HAS_MEDIA, "needs ffmpeg and ffprobe")
    def test_real_export_retries_unavailable_encoder(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder, "source.mp4"), Path(folder, "result.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=15:duration=1",
                            "-c:v", "libx264", str(source)], check=True)
            with mock.patch.object(ffbuffer, "choose_video_encoder", return_value="unavailable_hardware"):
                edit.export(source, edit.Edit(1), target)
            self.assertAlmostEqual(tools.probe_media(target).duration_sec, 1, delta=0.1)
            self.assertFalse(list(Path(folder).glob("*.part.mp4")))


class SmartSearch(unittest.TestCase):
    def setUp(self):
        self.library = catalog.Library([
            dict(id=1, game="cs2", trigger_type="Ace", favorite=True, duration_sec=61, height=2160),
            dict(id=2, game="cs2", trigger_type="QuadKill", viewed_at=1, duration_sec=60, height=1440),
            dict(id=3, game="cs2", trigger_type="TripleKill", viewed_at=2, duration_sec=30, height=1080),
            dict(id=4, game="Gold Rush", trigger_type="Manual", tags="silver", duration_sec=14, height=720),
            dict(id=5, game="cs2", trigger_type="Edited", viewed_at=2, duration_sec=120, height=900),
        ])

    def test_filters_and_bare_words(self):
        for query, ids in (
            ("is:fav", [1]), ("FAV", [1]), ("favorites", [1]), ("starred", [1]),
            ("is:new", [1, 4]), ("unwatched", [1, 4]), ("medal:gold", [1]), ("gold", [1, 4]),
            ("medal:silver", [2]), ("silver", [2, 4]), ("bronze", [3]), ("medal:bronze", [3]),
            ("has:medal", [1, 2, 3]), ("4k", [1]), ("1440p", [1, 2]), ("1080p", [3]), ("720p", [4, 5]), (">30", [1, 2, 5]),
            (">30s", [1, 2, 5]), ("<15s", [4]), (">=60s", [1, 2, 5]), (">1m", [1, 5]), ("<2m", [1, 2, 3, 4]),
            ("is:auto", [1, 2, 3]), ("highlights", [1, 2, 3]), ("is:manual", [4]), ("is:edited", [5]),
            ("counter is:auto >=0.5m <1m", [3]), ("is:fav gold 4K", [1]), ("gold rush silver", [4]),
        ):
            with self.subTest(query=query):
                self.assertEqual([c["id"] for c in self.library.browse(query=query)], ids)

    def test_strict_tokens_do_not_match_tags(self):
        library = catalog.Library([dict(trigger_type="Manual", duration_sec=5, tags="is:fav medal:gold >30s")])
        for token in ("is:fav", "medal:gold", ">30s"):
            self.assertEqual(library.browse(query=token), [])


class GameDiscovery(unittest.TestCase):
    def test_program_names_and_aliases(self):
        examples = {
            "Helldivers2": "Helldivers 2", "pathofexile2": "Path of Exile 2", 
            "project8": "Deadlock", "bg3_dx11": "Baldur's Gate 3", "bg3": "Baldur's Gate 3",
            "b1-win64-shipping": "Black Myth: Wukong", "MonsterHunterWilds": "Monster Hunter Wilds",
            "palworld-win64-shipping": "Palworld", "enshrouded": "Enshrouded", "lethal company": "Lethal Company",
            "phasmophobia": "Phasmophobia",
            "arkascended": "ARK: Survival Ascended", "terraria": "Terraria", "factorio": "Factorio",
            "factorygame-win64-shipping": "Satisfactory", "rimworldwin64": "RimWorld", "rimworldlinux": "RimWorld",
            "Stardew Valley": "Stardew Valley", "hades2": "Hades II", "noita": "Noita", "subnautica": "Subnautica",
            "acs": "Assetto Corsa", "beamng.drive.x64": "BeamNG.drive", "eurotrucks2": "Euro Truck Simulator 2",
            "splitfiction": "Split Fiction", "valorant": "VALORANT", "balatro": "Balatro", "sekiro": "Sekiro: Shadows Die Twice",
            "Starfield": "Starfield", "silksong": "Hollow Knight: Silksong", "re4": "Resident Evil 4",
            "Risk of Rain 2": "Risk of Rain 2", "hogwartslegacy": "Hogwarts Legacy", "bloonstd6": "Bloons TD 6",
        }
        for program, title in examples.items():
            with self.subTest(program=program):
                self.assertEqual(games.game_of_program(program + ".exe"), title)
                self.assertEqual(games.canonical_game(title.lower()), title)
        for shared in ("PathOfExileSteam", "KingdomCome", "Client-Win64-Shipping", "repo", "Discovery"):
            self.assertNotIn(shared.lower(), games._PROGRAMS, "other games have a program of this name too")
        self.assertEqual(games.canonical_game("BG3"), "Baldur's Gate 3")
        self.assertEqual(games.canonical_game("  HELLDIVERS™   2  "), "Helldivers 2")
        self.assertEqual(games.game_of_program("RimWorldLinux.x86_64"), "RimWorld")

    def test_headless_and_missing_x11(self):
        with mock.patch.dict(os.environ, DISPLAY=""), mock.patch.object(ctypes, "CDLL") as load:
            self.assertIsNone(detector._detect_x11_ctypes_window())
            load.assert_not_called()
        with (
            mock.patch.dict(os.environ, DISPLAY=":123"),
            mock.patch.object(ctypes.util, "find_library", return_value=None),
            mock.patch.object(ctypes, "CDLL", side_effect=OSError) as load,
        ):
            self.assertIsNone(detector._detect_x11_ctypes_window())
            load.assert_called_once_with("libX11.so.6")

    def test_native_window_properties_and_cleanup(self):
        lib = mock.Mock()
        lib.XOpenDisplay.return_value = 123
        lib.XDefaultRootWindow.return_value = 456
        values = {b"_NET_ACTIVE_WINDOW": (789,), b"WM_NAME": b"Game", b"WM_CLASS": b"instance\0BG3\0",
                  b"_NET_WM_STATE": (10, 11)}
        buffers = []

        def get_property(display, window, name, *args):
            if name not in values:
                return 0
            data = values[name]
            if isinstance(data, bytes):
                fmt, buf = 8, ctypes.create_string_buffer(data)
            else:
                fmt, buf = 32, (ctypes.c_ulong * len(data))(*data)
            buffers.append(buf)
            args[-4]._obj.value = fmt
            args[-3]._obj.value = len(data)
            args[-1]._obj.value = ctypes.addressof(buf)
            return 0

        lib.XInternAtom.side_effect = lambda display, name, flag: 11 if name == b"_NET_WM_STATE_FULLSCREEN" else name
        lib.XGetWindowProperty.side_effect = get_property
        with (
            mock.patch.dict(os.environ, DISPLAY=":123"),
            mock.patch.object(shutil, "which", return_value=None),
            mock.patch.object(ctypes.util, "find_library", return_value="libX11.so.6"),
            mock.patch.object(ctypes, "CDLL", return_value=lib),
        ):
            self.assertEqual(detector._detect_x11_window(), detector._Window("BG3", "Game", True))
            self.assertEqual(lib.XFree.call_count, 4)
            lib.XCloseDisplay.assert_called_once_with(123)
            values[b"_NET_WM_NAME"] = "ゲーム".encode()
            self.assertEqual(detector._detect_x11_window().title, "ゲーム")
            lib.XGetWindowProperty.side_effect = OSError
            self.assertIsNone(detector._detect_x11_window())
            self.assertEqual(lib.XCloseDisplay.call_count, 3)
            self.assertEqual(lib.XSetErrorHandler.call_count, 6)
            lib.XOpenDisplay.return_value = None
            self.assertIsNone(detector._detect_x11_window())
            self.assertEqual(lib.XCloseDisplay.call_count, 3)
