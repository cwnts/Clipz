"""Pure-Python DBus 1.0 wire-protocol client over UNIX domain sockets (zero external dependencies).

Eliminates python-dbus, PyGObject (gi.repository.GLib), notify-send (libnotify), and grim on Linux —
including inside frozen PyInstaller / AppImage binaries and the headless clipz-cli daemon.
"""

from __future__ import annotations

import os
import shutil
import socket
import struct
import threading
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MSG_METHOD_CALL = 1
MSG_METHOD_RETURN = 2
MSG_ERROR = 3
MSG_SIGNAL = 4

FLAG_NO_REPLY_EXPECTED = 0x1

FIELD_PATH = 1
FIELD_INTERFACE = 2
FIELD_MEMBER = 3
FIELD_ERROR_NAME = 4
FIELD_REPLY_SERIAL = 5
FIELD_DESTINATION = 6
FIELD_SENDER = 7
FIELD_SIGNATURE = 8


class ObjectPath(str):
    """Distinct marker for DBus 'o' object-path strings."""


class Signature(str):
    """Distinct marker for DBus 'g' type-signature strings."""


@dataclass(frozen=True)
class Variant:
    """Explicit DBus 'v' variant value carrying its wire type signature."""

    signature: str
    value: Any


class DBusError(RuntimeError):
    """Error reply returned by the DBus daemon or remote service."""

    def __init__(self, name: str, message: str = "") -> None:
        super().__init__(f"{name}: {message}" if message else name)
        self.error_name = name
        self.error_message = message


@dataclass
class DBusMessage:
    msg_type: int
    serial: int
    flags: int = 0
    path: str = ""
    interface: str = ""
    member: str = ""
    error_name: str = ""
    reply_serial: int = 0
    destination: str = ""
    sender: str = ""
    signature: str = ""
    args: list[Any] = field(default_factory=list)


# ------------------------------------------------------------------ signature parsing & alignment


def split_signatures(sig: str) -> list[str]:
    """Split a concatenated DBus signature string into single complete types."""
    out: list[str] = []
    i = 0
    n = len(sig)
    while i < n:
        end = _next_type_end(sig, i)
        out.append(sig[i:end])
        i = end
    return out


def _next_type_end(sig: str, start: int) -> int:
    ch = sig[start]
    if ch == "a":
        return _next_type_end(sig, start + 1)
    if ch in ("(", "{"):
        close = ")" if ch == "(" else "}"
        depth = 1
        i = start + 1
        while i < len(sig) and depth > 0:
            if sig[i] == ch:
                depth += 1
            elif sig[i] == close:
                depth -= 1
            i += 1
        if depth != 0:
            raise ValueError(f"Unbalanced DBus signature: {sig!r}")
        return i
    return start + 1


def alignment_of(single_type: str) -> int:
    ch = single_type[0]
    if ch in ("y", "g", "v"):
        return 1
    if ch in ("n", "q"):
        return 2
    if ch in ("b", "i", "u", "s", "o", "a"):
        return 4
    if ch in ("x", "t", "d", "(", "{"):
        return 8
    raise ValueError(f"Unsupported DBus type signature: {single_type!r}")


def _pad(buf: bytearray, align: int, base_offset: int = 0) -> None:
    rem = (base_offset + len(buf)) % align
    if rem:
        buf.extend(b"\x00" * (align - rem))


def _align_pos(pos: int, align: int) -> int:
    rem = pos % align
    return pos + (align - rem if rem else 0)


# ------------------------------------------------------------------ marshaling


def _infer_variant(value: Any) -> Variant:
    if isinstance(value, Variant):
        return value
    if isinstance(value, bool):
        return Variant("b", value)
    if isinstance(value, ObjectPath):
        return Variant("o", str(value))
    if isinstance(value, Signature):
        return Variant("g", str(value))
    if isinstance(value, int):
        return Variant("i", value)
    if isinstance(value, float):
        return Variant("d", value)
    if isinstance(value, str):
        return Variant("s", value)
    if isinstance(value, dict):
        return Variant("a{sv}", value)
    if isinstance(value, (list, tuple)):
        return Variant("as", [str(x) for x in value])
    raise TypeError(f"Cannot infer DBus variant type for {type(value).__name__}")


def _marshal_one(buf: bytearray, single_type: str, value: Any, base_offset: int = 0) -> None:
    _pad(buf, alignment_of(single_type), base_offset)
    ch = single_type[0]
    if ch == "y":
        buf.append(int(value) & 0xFF)
    elif ch == "b":
        buf.extend(struct.pack("<I", 1 if value else 0))
    elif ch == "n":
        buf.extend(struct.pack("<h", int(value)))
    elif ch == "q":
        buf.extend(struct.pack("<H", int(value)))
    elif ch == "i":
        buf.extend(struct.pack("<i", int(value)))
    elif ch == "u":
        buf.extend(struct.pack("<I", int(value)))
    elif ch == "x":
        buf.extend(struct.pack("<q", int(value)))
    elif ch == "t":
        buf.extend(struct.pack("<Q", int(value)))
    elif ch == "d":
        buf.extend(struct.pack("<d", float(value)))
    elif ch in ("s", "o"):
        encoded = str(value).encode("utf-8", errors="replace")
        buf.extend(struct.pack("<I", len(encoded)))
        buf.extend(encoded)
        buf.append(0)
    elif ch == "g":
        encoded = str(value).encode("ascii")
        if len(encoded) > 255:
            raise ValueError("DBus signature exceeds 255 bytes")
        buf.append(len(encoded))
        buf.extend(encoded)
        buf.append(0)
    elif ch == "v":
        var = _infer_variant(value)
        _marshal_one(buf, "g", var.signature, base_offset)
        _marshal_one(buf, var.signature, var.value, base_offset)
    elif ch == "a":
        elem_type = single_type[1:]
        elem_align = alignment_of(elem_type)
        len_pos = len(buf)
        buf.extend(b"\x00\x00\x00\x00")
        _pad(buf, elem_align, base_offset)
        data_start = len(buf)
        if elem_type.startswith("{"):
            key_sig, val_sig = split_signatures(elem_type[1:-1])
            items = value.items() if isinstance(value, dict) else value
            for k, v in items:
                _pad(buf, 8, base_offset)
                _marshal_one(buf, key_sig, k, base_offset)
                _marshal_one(buf, val_sig, v, base_offset)
        elif elem_type == "y" and isinstance(value, (bytes, bytearray)):
            buf.extend(value)
        else:
            for item in value:
                _marshal_one(buf, elem_type, item, base_offset)
        data_len = len(buf) - data_start
        buf[len_pos : len_pos + 4] = struct.pack("<I", data_len)
    elif ch == "(":
        member_types = split_signatures(single_type[1:-1])
        if len(member_types) != len(value):
            raise ValueError(f"Struct {single_type} expects {len(member_types)} items, got {len(value)}")
        for m_type, m_val in zip(member_types, value):
            _marshal_one(buf, m_type, m_val, base_offset)
    else:
        raise ValueError(f"Unsupported DBus marshal type: {single_type!r}")


def marshal_body(signature: str, args: list[Any] | tuple[Any, ...], *, base_offset: int = 0) -> bytes:
    types = split_signatures(signature)
    if len(types) != len(args):
        raise ValueError(f"Signature {signature!r} expects {len(types)} args, got {len(args)}")
    buf = bytearray()
    for t, a in zip(types, args):
        _marshal_one(buf, t, a, base_offset)
    return bytes(buf)


# ------------------------------------------------------------------ unmarshaling


#: What decoding something that is not valid DBus can raise.
_MALFORMED = (ValueError, TypeError, IndexError, struct.error, RecursionError)
_LONGEST_MESSAGE = 128 * 1024 * 1024  # as the DBus specification has it


def _text(data: bytes | memoryview, pos: int, length: int) -> bytes:
    if pos + length >= len(data) or data[pos + length] != 0:
        raise ValueError("DBus string does not end where it says")
    return bytes(data[pos : pos + length])


def _unmarshal_one(data: bytes | memoryview, pos: int, single_type: str, endian: str = "<") -> tuple[Any, int]:
    pos = _align_pos(pos, alignment_of(single_type))
    ch = single_type[0]
    if ch == "y":
        return data[pos], pos + 1
    if ch == "b":
        (val,) = struct.unpack_from(f"{endian}I", data, pos)
        return bool(val), pos + 4
    if ch == "n":
        (val,) = struct.unpack_from(f"{endian}h", data, pos)
        return val, pos + 2
    if ch == "q":
        (val,) = struct.unpack_from(f"{endian}H", data, pos)
        return val, pos + 2
    if ch == "i":
        (val,) = struct.unpack_from(f"{endian}i", data, pos)
        return val, pos + 4
    if ch in ("u", "h"):  # h: the number of a file descriptor that came along, which nothing here needs
        (val,) = struct.unpack_from(f"{endian}I", data, pos)
        return val, pos + 4
    if ch == "x":
        (val,) = struct.unpack_from(f"{endian}q", data, pos)
        return val, pos + 8
    if ch == "t":
        (val,) = struct.unpack_from(f"{endian}Q", data, pos)
        return val, pos + 8
    if ch == "d":
        (val,) = struct.unpack_from(f"{endian}d", data, pos)
        return val, pos + 8
    if ch in ("s", "o"):
        (length,) = struct.unpack_from(f"{endian}I", data, pos)
        pos += 4
        raw = _text(data, pos, length).decode("utf-8", errors="replace")
        text = ObjectPath(raw) if ch == "o" else raw
        return text, pos + length + 1
    if ch == "g":
        length = data[pos]
        pos += 1
        raw = _text(data, pos, length).decode("ascii", errors="replace")
        return Signature(raw), pos + length + 1
    if ch == "v":
        var_sig, pos = _unmarshal_one(data, pos, "g", endian)
        val, pos = _unmarshal_one(data, pos, str(var_sig), endian)
        return val, pos
    if ch == "a":
        elem_type = single_type[1:]
        (byte_len,) = struct.unpack_from(f"{endian}I", data, pos)
        pos += 4
        pos = _align_pos(pos, alignment_of(elem_type))
        end = pos + byte_len
        if end > len(data):
            raise ValueError("DBus array reaches past the end of its message")
        if elem_type.startswith("{"):
            key_sig, val_sig = split_signatures(elem_type[1:-1])
            out_dict: dict[Any, Any] = {}
            while pos < end:
                pos = _align_pos(pos, 8)
                k, pos = _unmarshal_one(data, pos, key_sig, endian)
                v, pos = _unmarshal_one(data, pos, val_sig, endian)
                out_dict[k] = v
            if pos != end:
                raise ValueError("DBus array is longer than it says")
            return out_dict, end
        out_list: list[Any] = []
        while pos < end:
            item, pos = _unmarshal_one(data, pos, elem_type, endian)
            out_list.append(item)
        if pos != end:
            raise ValueError("DBus array is longer than it says")
        return out_list, end
    if ch == "(":
        member_types = split_signatures(single_type[1:-1])
        items: list[Any] = []
        for m_type in member_types:
            val, pos = _unmarshal_one(data, pos, m_type, endian)
            items.append(val)
        return tuple(items), pos
    raise ValueError(f"Unsupported DBus unmarshal type: {single_type!r}")


def unmarshal_body(signature: str, data: bytes, *, endian: str = "<", offset: int = 0) -> list[Any]:
    types = split_signatures(signature)
    out: list[Any] = []
    pos = offset
    for t in types:
        val, pos = _unmarshal_one(data, pos, t, endian)
        out.append(val)
    return out


# ------------------------------------------------------------------ full wire messages


def build_message(
    msg_type: int,
    *,
    serial: int,
    flags: int = 0,
    path: str = "",
    interface: str = "",
    member: str = "",
    error_name: str = "",
    reply_serial: int = 0,
    destination: str = "",
    signature: str = "",
    args: list[Any] | tuple[Any, ...] = (),
) -> bytes:
    body = marshal_body(signature, args) if signature else b""
    fields: list[tuple[int, Variant]] = []
    if path:
        fields.append((FIELD_PATH, Variant("o", ObjectPath(path))))
    if interface:
        fields.append((FIELD_INTERFACE, Variant("s", interface)))
    if member:
        fields.append((FIELD_MEMBER, Variant("s", member)))
    if error_name:
        fields.append((FIELD_ERROR_NAME, Variant("s", error_name)))
    if reply_serial:
        fields.append((FIELD_REPLY_SERIAL, Variant("u", reply_serial)))
    if destination:
        fields.append((FIELD_DESTINATION, Variant("s", destination)))
    if signature:
        fields.append((FIELD_SIGNATURE, Variant("g", Signature(signature))))

    header = bytearray(struct.pack("<BBBBII", ord("l"), msg_type, flags, 1, len(body), serial))
    header.extend(marshal_body("a(yv)", [fields], base_offset=12))
    _pad(header, 8, 0)
    header.extend(body)
    return bytes(header)


def _recv_exact(sock: socket.socket, count: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < count:
        try:
            chunk = sock.recv(count - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_message(sock: socket.socket) -> DBusMessage | None:
    """Read and decode one complete DBus message from `sock`, or None on EOF."""
    prefix = _recv_exact(sock, 16)
    if prefix is None:
        return None
    endian = "<" if prefix[0] == ord("l") else ">"
    _, msg_type, flags, _version, body_len, serial, fields_len = struct.unpack(f"{endian}BBBBIII", prefix)
    if fields_len + body_len > _LONGEST_MESSAGE:
        raise ValueError("DBus message is too long")
    pad_len = (8 - ((16 + fields_len) % 8)) % 8
    rest = _recv_exact(sock, fields_len + pad_len + body_len)
    if rest is None:
        return None

    full_header = prefix + rest[: fields_len + pad_len]
    (fields,) = unmarshal_body("a(yv)", full_header, endian=endian, offset=12)
    msg = DBusMessage(msg_type=msg_type, serial=serial, flags=flags)
    for code, val in fields:
        if code == FIELD_PATH:
            msg.path = str(val)
        elif code == FIELD_INTERFACE:
            msg.interface = str(val)
        elif code == FIELD_MEMBER:
            msg.member = str(val)
        elif code == FIELD_ERROR_NAME:
            msg.error_name = str(val)
        elif code == FIELD_REPLY_SERIAL:
            msg.reply_serial = int(val)
        elif code == FIELD_DESTINATION:
            msg.destination = str(val)
        elif code == FIELD_SENDER:
            msg.sender = str(val)
        elif code == FIELD_SIGNATURE:
            msg.signature = str(val)

    if body_len and msg.signature:
        body = rest[fields_len + pad_len :]
        try:
            msg.args = unmarshal_body(msg.signature, body, endian=endian)
        except _MALFORMED as exc:  # the next message is fine again, only this one cannot be used
            msg.args = [str(exc)]
            msg.error_name = "org.freedesktop.DBus.Error.InconsistentMessage"
            if msg.msg_type == MSG_METHOD_RETURN:
                msg.msg_type = MSG_ERROR
            elif msg.msg_type == MSG_SIGNAL:
                msg.msg_type = 0  # nobody handles it
    return msg


# ------------------------------------------------------------------ SessionBus


def _resolve_session_bus_socket() -> bytes | str:
    raw = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip()
    if not raw:
        uid_bus = Path(f"/run/user/{os.getuid()}/bus")
        if uid_bus.exists():
            return str(uid_bus)
        raise DBusError("org.freedesktop.DBus.Error.NoServer", "DBUS_SESSION_BUS_ADDRESS is not set")
    for entry in raw.split(";"):
        if not entry.startswith("unix:"):
            continue
        params: dict[str, str] = {}
        for part in entry[5:].split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                params[k] = urllib.parse.unquote(v)
        if "path" in params:
            return params["path"]
        if "abstract" in params:
            return b"\x00" + params["abstract"].encode("utf-8")
    raise DBusError("org.freedesktop.DBus.Error.BadAddress", f"Unsupported DBus address: {raw}")


class SessionBus:
    """Thread-safe pure-Python DBus session bus connection with method calls and async signals."""

    def __init__(self, timeout: float = 5.0) -> None:
        if not hasattr(socket, "AF_UNIX"):
            raise DBusError("org.freedesktop.DBus.Error.NotSupported", "UNIX sockets unavailable on this platform")
        target = _resolve_session_bus_socket()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        try:
            self._sock.connect(target)
            self._authenticate()
        except (DBusError, OSError):
            self._sock.close()
            raise
        self._sock.settimeout(None)

        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._serial = 0
        self._closed = False
        self._pending: dict[int, tuple[threading.Event, list[DBusMessage]]] = {}
        self._signal_handlers: list[Callable[[DBusMessage], None]] = []

        self._reader = threading.Thread(target=self._read_loop, name="clipz-dbus-wire", daemon=True)
        self._reader.start()

        reply = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "Hello", timeout=timeout)
        self.unique_name: str = str(reply[0]) if reply else ""

    def _authenticate(self) -> None:
        uid_hex = str(os.getuid()).encode("ascii").hex().encode("ascii")
        self._sock.sendall(b"\x00AUTH EXTERNAL " + uid_hex + b"\r\n")
        line = bytearray()
        while not line.endswith(b"\r\n"):
            chunk = self._sock.recv(1)
            if not chunk:
                raise DBusError("org.freedesktop.DBus.Error.AuthFailed", "DBus closed during SASL handshake")
            line.extend(chunk)
        if not line.startswith(b"OK "):
            raise DBusError("org.freedesktop.DBus.Error.AuthFailed", line.decode("ascii", errors="replace").strip())
        self._sock.sendall(b"BEGIN\r\n")

    def _next_serial(self) -> int:
        with self._state_lock:
            self._serial += 1
            return self._serial

    @property
    def closed(self) -> bool:
        return self._closed

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                msg = read_message(self._sock)
                if msg is None:
                    break
                self._deliver(msg)
        except _MALFORMED:
            pass  # a broken header: nobody knows where the next message begins
        finally:
            self.close()
            with self._state_lock:
                for ev, _box in self._pending.values():
                    ev.set()
                self._pending.clear()

    def _deliver(self, msg: DBusMessage) -> None:
        if msg.msg_type in (MSG_METHOD_RETURN, MSG_ERROR) and msg.reply_serial:
            with self._state_lock:
                waiter = self._pending.pop(msg.reply_serial, None)
            if waiter is not None:
                waiter[1].append(msg)
                waiter[0].set()
        elif msg.msg_type == MSG_SIGNAL:
            with self._state_lock:
                handlers = list(self._signal_handlers)
            for handler in handlers:
                try:
                    handler(msg)
                except Exception:  # noqa: BLE001
                    pass

    def add_signal_handler(self, handler: Callable[[DBusMessage], None], match_rule: str = "") -> None:
        with self._state_lock:
            if handler not in self._signal_handlers:
                self._signal_handlers.append(handler)
        if match_rule:
            self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", [match_rule])

    def call(
        self,
        destination: str,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        args: list[Any] | tuple[Any, ...] = (),
        *,
        timeout: float = 5.0,
    ) -> list[Any]:
        serial = self._next_serial()
        payload = build_message(
            MSG_METHOD_CALL,
            serial=serial,
            destination=destination,
            path=path,
            interface=interface,
            member=member,
            signature=signature,
            args=args,
        )
        ev = threading.Event()
        box: list[DBusMessage] = []
        with self._state_lock:
            if self._closed:
                raise DBusError("org.freedesktop.DBus.Error.Disconnected", "DBus connection is closed")
            self._pending[serial] = (ev, box)
        try:
            with self._write_lock:
                self._sock.sendall(payload)
        except OSError as exc:
            with self._state_lock:
                self._pending.pop(serial, None)
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", str(exc)) from exc

        if not ev.wait(timeout):
            with self._state_lock:
                self._pending.pop(serial, None)
            raise DBusError("org.freedesktop.DBus.Error.Timeout", f"{interface}.{member} timed out")
        if not box:
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "DBus closed before replying")
        reply = box[0]
        if reply.msg_type == MSG_ERROR:
            detail = str(reply.args[0]) if reply.args else ""
            raise DBusError(reply.error_name or "org.freedesktop.DBus.Error.Failed", detail)
        return reply.args

    def fileno(self) -> int:
        return self._sock.fileno()

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def sender_token(unique_name: str) -> str:
    """ Portal request path sender segment: ':1.77' -> '1_77'."""
    return unique_name.lstrip(":").replace(".", "_")


# ------------------------------------------------------------------ Zero-dep Linux desktop helpers


def notify_dbus(title: str, body: str, *, app_name: str = "Clipz", icon: str = "clipz", timeout_ms: int = 3500) -> bool:
    """Send a desktop notification straight over DBus without notify-send / libnotify."""
    try:
        bus = SessionBus(timeout=2.0)
    except (DBusError, OSError):
        return False
    try:
        bus.call(
            "org.freedesktop.Notifications",
            "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications",
            "Notify",
            "susssasa{sv}i",
            [app_name, 0, icon, title, body, [], {}, int(timeout_ms)],
            timeout=2.0,
        )
        return True
    except (DBusError, OSError):
        return False
    finally:
        bus.close()


def portal_screenshot(output_path: Path, *, timeout: float = 15.0) -> bool:
    """Capture a Wayland/X11 screenshot via org.freedesktop.portal.Screenshot with zero external binaries."""
    try:
        bus = SessionBus(timeout=3.0)
    except (DBusError, OSError):
        return False
    done = threading.Event()
    result_uri: list[str] = []
    token = f"clipz_shot_{uuid.uuid4().hex[:12]}"
    expected_path = f"/org/freedesktop/portal/desktop/request/{sender_token(bus.unique_name)}/{token}"
    actual_paths = {expected_path}

    def on_signal(msg: DBusMessage) -> None:
        if msg.interface == "org.freedesktop.portal.Request" and msg.member == "Response" and msg.path in actual_paths:
            code = int(msg.args[0]) if msg.args else 2
            details = msg.args[1] if len(msg.args) > 1 and isinstance(msg.args[1], dict) else {}
            if code == 0 and details.get("uri"):
                result_uri.append(str(details["uri"]))
            done.set()

    try:
        bus.add_signal_handler(
            on_signal,
            "type='signal',sender='org.freedesktop.portal.Desktop',interface='org.freedesktop.portal.Request',member='Response'",
        )
        reply = bus.call(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Screenshot",
            "Screenshot",
            "sa{sv}",
            ["", {"handle_token": Variant("s", token), "interactive": Variant("b", False)}],
            timeout=5.0,
        )
        if reply:
            actual_paths.add(str(reply[0]))
        if not done.wait(timeout) or not result_uri:
            return False
        parsed = urllib.parse.urlparse(result_uri[0])
        if parsed.scheme != "file":
            return False
        source = Path(urllib.parse.unquote(parsed.path))
        if not source.is_file():
            return False
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(output_path))
        return output_path.is_file()
    except (DBusError, OSError):
        return False
    finally:
        bus.close()
