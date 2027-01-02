"""Tests for Clipz 4.0 zero-dependency desktop integration, DBus wire protocol, Wayland & Windows helpers."""

from __future__ import annotations

import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from clipz import sysinfo


class TestDBusWireProtocol(unittest.TestCase):
    """Pure-Python DBus 1.0 wire marshaling, unmarshaling, and local UNIX-socket bus transport."""

    def test_marshal_and_unmarshal_complex_portal_types(self) -> None:
        from clipz.dbus_wire import ObjectPath, Signature, Variant, marshal_body, unmarshal_body

        # Mirrors org.freedesktop.portal.GlobalShortcuts.BindShortcuts: (o, a(sa{sv}), s, a{sv})
        sig = "oa(sa{sv})sa{sv}"
        session_path = ObjectPath("/org/freedesktop/portal/desktop/session/1_42/clipz_1")
        shortcuts = [
            (
                "save_clip",
                {
                    "description": Variant("s", "Save clip"),
                    "preferred_trigger": Variant("s", "ALT+F10"),
                },
            ),
            (
                "screenshot",
                {
                    "description": Variant("s", "Take a screenshot"),
                    "preferred_trigger": Variant("s", "ALT+F7"),
                },
            ),
        ]
        options = {"handle_token": Variant("s", "clipz_bind_1"), "interactive": Variant("b", True)}
        raw = marshal_body(sig, [session_path, shortcuts, "", options])
        decoded = unmarshal_body(sig, raw)
        self.assertEqual(decoded[0], "/org/freedesktop/portal/desktop/session/1_42/clipz_1")
        self.assertEqual(len(decoded[1]), 2)
        self.assertEqual(decoded[1][0][0], "save_clip")
        self.assertEqual(decoded[1][0][1]["preferred_trigger"], "ALT+F10")
        self.assertEqual(decoded[2], "")
        self.assertEqual(decoded[3]["handle_token"], "clipz_bind_1")
        self.assertIs(decoded[3]["interactive"], True)
        # Signature primitive round-trip too
        sig_raw = marshal_body("g", [Signature("a{sv}")])
        self.assertEqual(unmarshal_body("g", sig_raw), ["a{sv}"])

    def test_empty_arrays_respect_element_alignment(self) -> None:
        from clipz.dbus_wire import marshal_body, unmarshal_body

        # Empty array of 8-byte aligned structs/dicts followed by uint32 must pad properly.
        raw = marshal_body("a{sv}u", [{}, 99])
        decoded = unmarshal_body("a{sv}u", raw)
        self.assertEqual(decoded, [{}, 99])

    @unittest.skipIf(sysinfo.IS_WINDOWS, "AF_UNIX DBus transport is POSIX-only")
    def test_session_bus_handshake_method_call_and_signals(self) -> None:
        from clipz.dbus_wire import (
            MSG_METHOD_CALL,
            MSG_METHOD_RETURN,
            MSG_SIGNAL,
            ObjectPath,
            SessionBus,
            Variant,
            build_message,
            read_message,
        )

        with tempfile.TemporaryDirectory(prefix="clipz_dbus_") as tmp:
            sock_path = Path(tmp) / "bus"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(2)
            received_calls: list[tuple[str, str, list[object]]] = []

            def fake_daemon() -> None:
                conn, _ = server.accept()
                with conn:
                    first = conn.recv(1)
                    self.assertEqual(first, b"\x00")
                    buf = b""
                    while b"\r\n" not in buf:
                        buf += conn.recv(256)
                    self.assertTrue(buf.startswith(b"AUTH EXTERNAL "))
                    conn.sendall(b"OK 0123456789abcdef0123456789abcdef\r\n")
                    buf = b""
                    while b"BEGIN\r\n" not in buf:
                        buf += conn.recv(256)

                    # 1. Expect Hello()
                    msg = read_message(conn)
                    assert msg is not None
                    self.assertEqual(msg.msg_type, MSG_METHOD_CALL)
                    self.assertEqual(msg.member, "Hello")
                    conn.sendall(
                        build_message(
                            MSG_METHOD_RETURN,
                            serial=1,
                            reply_serial=msg.serial,
                            destination=":1.77",
                            signature="s",
                            args=[":1.77"],
                        )
                    )

                    # 2. Handle AddMatch / Notify / Portal calls
                    next_serial = 2
                    while True:
                        msg = read_message(conn)
                        if msg is None:
                            break
                        received_calls.append((msg.interface, msg.member, msg.args))
                        if msg.member == "AddMatch":
                            conn.sendall(
                                build_message(MSG_METHOD_RETURN, serial=next_serial, reply_serial=msg.serial)
                            )
                            next_serial += 1
                        elif msg.member == "Notify":
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN,
                                    serial=next_serial,
                                    reply_serial=msg.serial,
                                    signature="u",
                                    args=[42],
                                )
                            )
                            next_serial += 1
                        elif msg.member == "CreateSession":
                            token = msg.args[0]["handle_token"]
                            req_path = f"/org/freedesktop/portal/desktop/request/1_77/{token}"
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN,
                                    serial=next_serial,
                                    reply_serial=msg.serial,
                                    signature="o",
                                    args=[ObjectPath(req_path)],
                                )
                            )
                            next_serial += 1
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=next_serial,
                                    path=req_path,
                                    interface="org.freedesktop.portal.Request",
                                    member="Response",
                                    signature="ua{sv}",
                                    args=[
                                        0,
                                        {
                                            "session_handle": Variant(
                                                "s", "/org/freedesktop/portal/desktop/session/1_77/s1"
                                            )
                                        },
                                    ],
                                )
                            )
                            next_serial += 1
                        elif msg.member == "BindShortcuts":
                            token = msg.args[3]["handle_token"]
                            req_path = f"/org/freedesktop/portal/desktop/request/1_77/{token}"
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN,
                                    serial=next_serial,
                                    reply_serial=msg.serial,
                                    signature="o",
                                    args=[ObjectPath(req_path)],
                                )
                            )
                            next_serial += 1
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=next_serial,
                                    path=req_path,
                                    interface="org.freedesktop.portal.Request",
                                    member="Response",
                                    signature="ua{sv}",
                                    args=[0, {}],
                                )
                            )
                            next_serial += 1
                            # Emit an Activated hotkey press!
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=next_serial,
                                    path="/org/freedesktop/portal/desktop",
                                    interface="org.freedesktop.portal.GlobalShortcuts",
                                    member="Activated",
                                    signature="osta{sv}",
                                    args=[
                                        ObjectPath("/org/freedesktop/portal/desktop/session/1_77/s1"),
                                        "save_clip",
                                        123456789,
                                        {},
                                    ],
                                )
                            )
                            next_serial += 1
                        elif msg.member == "Close":
                            conn.sendall(
                                build_message(MSG_METHOD_RETURN, serial=next_serial, reply_serial=msg.serial)
                            )
                            next_serial += 1

            t = threading.Thread(target=fake_daemon, daemon=True)
            t.start()
            try:
                with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={sock_path}"}):
                    bus = SessionBus()
                    self.assertEqual(bus.unique_name, ":1.77")
                    reply = bus.call(
                        "org.freedesktop.Notifications",
                        "/org/freedesktop/Notifications",
                        "org.freedesktop.Notifications",
                        "Notify",
                        "susssasa{sv}i",
                        ["Clipz", 0, "clipz", "Clip saved", "Counter-Strike 2", [], {}, 3500],
                    )
                    self.assertEqual(reply, [42])
                    bus.close()
            finally:
                server.close()

    @unittest.skipIf(sysinfo.IS_WINDOWS, "XDG portal hotkeys are Linux-only")
    def test_global_shortcuts_portal_works_inside_appimage_without_python_dbus(self) -> None:
        """Even with APPIMAGE set and python-dbus/gi absent, GlobalShortcutsPortal binds and fires via dbus_wire."""
        try:
            from PyQt6 import QtCore
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        from clipz.dbus_wire import MSG_METHOD_RETURN, MSG_SIGNAL, ObjectPath, Variant, build_message, read_message
        from clipz.global_shortcuts import GlobalShortcutsPortal

        app = QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])
        with tempfile.TemporaryDirectory(prefix="clipz_portal_") as tmp:
            sock_path = Path(tmp) / "bus"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(2)

            def portal_server() -> None:
                conn, _ = server.accept()
                with conn:
                    conn.recv(1)
                    buf = b""
                    while b"\r\n" not in buf:
                        buf += conn.recv(256)
                    conn.sendall(b"OK fedcba9876543210fedcba9876543210\r\n")
                    buf = b""
                    while b"BEGIN\r\n" not in buf:
                        buf += conn.recv(256)
                    serial = 1
                    while True:
                        msg = read_message(conn)
                        if msg is None:
                            break
                        if msg.member == "Hello":
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN, serial=serial, reply_serial=msg.serial, signature="s", args=[":1.9"]
                                )
                            )
                        elif msg.member in ("AddMatch", "Close"):
                            conn.sendall(build_message(MSG_METHOD_RETURN, serial=serial, reply_serial=msg.serial))
                        elif msg.member == "CreateSession":
                            tok = msg.args[0]["handle_token"]
                            rpath = f"/org/freedesktop/portal/desktop/request/1_9/{tok}"
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN,
                                    serial=serial,
                                    reply_serial=msg.serial,
                                    signature="o",
                                    args=[ObjectPath(rpath)],
                                )
                            )
                            serial += 1
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=serial,
                                    path=rpath,
                                    interface="org.freedesktop.portal.Request",
                                    member="Response",
                                    signature="ua{sv}",
                                    args=[0, {"session_handle": Variant("s", "/org/freedesktop/portal/desktop/session/1_9/s")}],
                                )
                            )
                        elif msg.member == "BindShortcuts":
                            tok = msg.args[3]["handle_token"]
                            rpath = f"/org/freedesktop/portal/desktop/request/1_9/{tok}"
                            conn.sendall(
                                build_message(
                                    MSG_METHOD_RETURN,
                                    serial=serial,
                                    reply_serial=msg.serial,
                                    signature="o",
                                    args=[ObjectPath(rpath)],
                                )
                            )
                            serial += 1
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=serial,
                                    path=rpath,
                                    interface="org.freedesktop.portal.Request",
                                    member="Response",
                                    signature="ua{sv}",
                                    args=[0, {}],
                                )
                            )
                            serial += 1
                            conn.sendall(
                                build_message(
                                    MSG_SIGNAL,
                                    serial=serial,
                                    path="/org/freedesktop/portal/desktop",
                                    interface="org.freedesktop.portal.GlobalShortcuts",
                                    member="Activated",
                                    signature="osta{sv}",
                                    args=[
                                        ObjectPath("/org/freedesktop/portal/desktop/session/1_9/s"),
                                        "save_clip",
                                        999,
                                        {},
                                    ],
                                )
                            )
                        serial += 1

            threading.Thread(target=portal_server, daemon=True).start()
            env = {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={sock_path}", "APPIMAGE": "/tmp/Clipz.AppImage"}
            try:
                with mock.patch.dict(os.environ, env):
                    portal = GlobalShortcutsPortal()
                    registered: list[bool] = []
                    activated: list[str] = []
                    failed: list[str] = []
                    portal.registered.connect(lambda: registered.append(True))
                    portal.activated.connect(activated.append)
                    portal.failed.connect(failed.append)
                    portal.register({"save_clip": {"description": "Save clip", "preferred_trigger": "ALT+F10"}})
                    deadline = time.monotonic() + 4.0
                    while time.monotonic() < deadline and (not registered or not activated):
                        app.processEvents()
                        time.sleep(0.02)
                    portal.shutdown()
                    self.assertEqual(failed, [])
                    self.assertEqual(registered, [True])
                    self.assertEqual(activated, ["save_clip"])
            finally:
                server.close()


class TestZeroDepHelpers(unittest.TestCase):
    def test_windows_wasapi_helper_source_and_builder_exist(self) -> None:
        from clipz import win_audio

        root = Path(__file__).resolve().parents[1]
        cs_source = root / "packaging" / "windows" / "clipz_win_audio.cs"
        self.assertTrue(cs_source.is_file(), "Windows WASAPI loopback helper C# source must ship in packaging/windows")
        text = cs_source.read_text(encoding="utf-8")
        self.assertIn("AUDCLNT_STREAMFLAGS_LOOPBACK", text)
        self.assertIn("IMMDeviceEnumerator", text)
        self.assertTrue(callable(win_audio.helper_path))
        self.assertTrue(callable(win_audio.loopback_input_args))

    def test_qt_wayland_capture_helper_command(self) -> None:
        from clipz import cli, qt_capture

        cmd = qt_capture.build_capture_command({"recorder": {"fps": 60, "resolution": "1920x1080"}})
        self.assertIn("--fps", cmd)
        self.assertIn("60", cmd)
        self.assertIn("1920x1080", cmd)
        parsed = cli.build_parser().parse_args(["smart-trim", "demo.mp4", "--max-moments", "2"])
        self.assertEqual(parsed.command, "smart-trim")
        self.assertEqual(parsed.max_moments, 2)

    def test_bundled_ffmpeg_is_found_without_touching_the_libraries_of_others(self) -> None:
        with tempfile.TemporaryDirectory(prefix="clipz_bundle_") as tmp:
            root = Path(tmp)
            ff_bin = root / "ffmpeg" / "bin"
            ff_lib = root / "ffmpeg" / "lib"
            ff_bin.mkdir(parents=True)
            ff_lib.mkdir(parents=True)
            exe = ff_bin / ("ffmpeg.exe" if sysinfo.IS_WINDOWS else "ffmpeg")
            exe.write_bytes(b"#!/bin/sh\n")
            exe.chmod(0o755)
            with (
                mock.patch.object(sysinfo, "install_dir", return_value=root),
                mock.patch.dict(os.environ, {"PATH": "/usr/bin", "LD_LIBRARY_PATH": "/keep"}),
            ):
                sysinfo.setup_bundled_tools()
                self.assertTrue(os.environ["PATH"].startswith(str(ff_bin)))
                self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/keep")

        info = sysinfo.gpu_summary(max_age_sec=0.0)
        self.assertIsInstance(info, dict)

    def test_ffbuffer_uses_windows_wasapi_and_qt_wayland_when_external_tools_absent(self) -> None:
        from clipz import ffbuffer, recorder

        cfg = {
            "recorder": {
                "fps": 60,
                "resolution": "1920x1080",
                "audio_tracks": ["default_output"],
                "windows_system_audio": "auto",
            }
        }
        with (
            mock.patch.object(sysinfo, "IS_WINDOWS", True),
            mock.patch.object(sysinfo, "IS_LINUX", False),
            mock.patch.object(sysinfo, "IS_MACOS", False),
            mock.patch.object(ffbuffer, "list_dshow_audio_devices", return_value=["Realtek Microphone"]),
            mock.patch("clipz.win_audio.helper_path", return_value="C:/Clipz/ffmpeg/clipz-win-audio.exe"),
            mock.patch.object(ffbuffer, "choose_video_encoder", return_value="h264_nvenc"),
        ):
            cmds = ffbuffer.build_capture_commands(cfg, Path("ring"), "gdigrab")
            self.assertEqual(len(cmds), 2, "WASAPI loopback helper must pipe into ffmpeg when Stereo Mix is absent")
            self.assertEqual(cmds[0][:2], ["C:/Clipz/ffmpeg/clipz-win-audio.exe", "loopback"])
            self.assertIn("pipe:0", cmds[1])

        with (
            mock.patch.object(sysinfo, "IS_LINUX", True),
            mock.patch.object(sysinfo, "IS_WINDOWS", False),
            mock.patch.object(sysinfo, "IS_MACOS", False),
            mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ""}),
            mock.patch("clipz.qt_capture.can_capture_wayland", return_value=True),
            mock.patch("clipz.linux_capture.abilities", return_value=frozenset()),
            mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None),
            mock.patch.object(ffbuffer, "choose_video_encoder", return_value="libx264"),
        ):
            self.assertIsNone(recorder.recorder_unavailable_reason(cfg))
            self.assertEqual(ffbuffer.capture_methods(cfg), ["qt_wayland"])
            cmds = ffbuffer.build_capture_commands(cfg, Path("ring"), "qt_wayland")
            self.assertEqual(len(cmds), 2)
            self.assertIn("pipe:0", cmds[1])

    @unittest.skipIf(sysinfo.IS_WINDOWS, "AF_UNIX DBus portal screenshot is POSIX-only")
    def test_notify_dbus_and_portal_screenshot_end_to_end(self) -> None:
        from clipz.dbus_wire import MSG_METHOD_RETURN, MSG_SIGNAL, ObjectPath, Variant, build_message, notify_dbus, portal_screenshot, read_message

        with tempfile.TemporaryDirectory(prefix="clipz_shot_dbus_") as tmp:
            root = Path(tmp)
            sock_path = root / "bus"
            fake_png = root / "portal_raw.png"
            fake_png.write_bytes(b"\x89PNG\r\n\x1a\nclipz")
            dest_png = root / "out" / "saved.png"

            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(4)
            notified: list[tuple[str, str]] = []

            def serve() -> None:
                for _ in range(2):
                    conn, _ = server.accept()
                    with conn:
                        conn.recv(1)
                        buf = b""
                        while b"\r\n" not in buf:
                            buf += conn.recv(256)
                        conn.sendall(b"OK 11112222333344445555666677778888\r\n")
                        buf = b""
                        while b"BEGIN\r\n" not in buf:
                            buf += conn.recv(256)
                        serial = 1
                        while True:
                            msg = read_message(conn)
                            if msg is None:
                                break
                            if msg.member == "Hello":
                                conn.sendall(
                                    build_message(
                                        MSG_METHOD_RETURN, serial=serial, reply_serial=msg.serial, signature="s", args=[":1.5"]
                                    )
                                )
                            elif msg.member == "AddMatch":
                                conn.sendall(build_message(MSG_METHOD_RETURN, serial=serial, reply_serial=msg.serial))
                            elif msg.member == "Notify":
                                notified.append((str(msg.args[3]), str(msg.args[4])))
                                conn.sendall(
                                    build_message(
                                        MSG_METHOD_RETURN, serial=serial, reply_serial=msg.serial, signature="u", args=[7]
                                    )
                                )
                            elif msg.member == "Screenshot":
                                tok = msg.args[1]["handle_token"]
                                rpath = f"/org/freedesktop/portal/desktop/request/1_5/{tok}"
                                conn.sendall(
                                    build_message(
                                        MSG_METHOD_RETURN,
                                        serial=serial,
                                        reply_serial=msg.serial,
                                        signature="o",
                                        args=[ObjectPath(rpath)],
                                    )
                                )
                                serial += 1
                                conn.sendall(
                                    build_message(
                                        MSG_SIGNAL,
                                        serial=serial,
                                        path=rpath,
                                        interface="org.freedesktop.portal.Request",
                                        member="Response",
                                        signature="ua{sv}",
                                        args=[0, {"uri": Variant("s", fake_png.as_uri())}],
                                    )
                                )
                            serial += 1

            threading.Thread(target=serve, daemon=True).start()
            try:
                with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={sock_path}"}):
                    self.assertTrue(notify_dbus("Clip saved", "Counter-Strike 2"))
                    self.assertEqual(notified, [("Clip saved", "Counter-Strike 2")])
                    self.assertTrue(portal_screenshot(dest_png))
                    self.assertTrue(dest_png.is_file())
            finally:
                server.close()


if __name__ == "__main__":
    unittest.main()
