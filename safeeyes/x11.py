# Safe Eyes is a utility to remind you to take break frequently
# to protect your eyes from eye strain.

# Copyright (C) 2026  Archisman Panigrahi

# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Minimal X11 client for the few requests that GTK does not expose.

This calls libxcb directly. GTK itself needs libxcb to run on X11, so this does not
add a dependency.
"""

import ctypes
import struct
import typing
from ctypes import c_char_p, c_int, c_uint8, c_uint16, c_uint32, c_void_p


class _Cookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class _ScreenIterator(ctypes.Structure):
    # The root window is the first member of xcb_screen_t
    _fields_ = [
        ("root", ctypes.POINTER(c_uint32)),
        ("rem", c_int),
        ("index", c_int),
    ]


# name: (return type, argument types)
_FUNCTIONS: dict[str, tuple] = {
    "xcb_connect": (c_void_p, c_char_p, ctypes.POINTER(c_int)),
    "xcb_connection_has_error": (c_int, c_void_p),
    "xcb_disconnect": (None, c_void_p),
    "xcb_get_setup": (c_void_p, c_void_p),
    "xcb_setup_roots_iterator": (_ScreenIterator, c_void_p),
    "xcb_screen_next": (None, ctypes.POINTER(_ScreenIterator)),
    "xcb_request_check": (c_void_p, c_void_p, _Cookie),
    "xcb_poll_for_event": (c_void_p, c_void_p),
    "xcb_intern_atom": (_Cookie, c_void_p, c_uint8, c_uint16, c_char_p),
    "xcb_intern_atom_reply": (c_void_p, c_void_p, _Cookie, c_void_p),
    "xcb_get_property": (_Cookie, c_void_p, c_uint8, *[c_uint32] * 5),
    "xcb_get_property_reply": (c_void_p, c_void_p, _Cookie, c_void_p),
    "xcb_grab_keyboard": (
        _Cookie,
        c_void_p,
        c_uint8,
        c_uint32,
        c_uint32,
        c_uint8,
        c_uint8,
    ),
    "xcb_grab_keyboard_reply": (c_void_p, c_void_p, _Cookie, c_void_p),
    "xcb_ungrab_keyboard_checked": (_Cookie, c_void_p, c_uint32),
    "xcb_send_event_checked": (
        _Cookie,
        c_void_p,
        c_uint8,
        c_uint32,
        c_uint32,
        c_char_p,
    ),
}

_CURRENT_TIME = 0
_GRAB_MODE_ASYNC = 1
_GRAB_SUCCESS = 0
_KEY_PRESS = 2
_CLIENT_MESSAGE = 33
_SUBSTRUCTURE_NOTIFY_MASK = 1 << 19
_SUBSTRUCTURE_REDIRECT_MASK = 1 << 20


class X11Connection:
    """A connection to the X server. It may be shared between threads.

    Raises OSError if libxcb or the X server is not available.
    """

    def __init__(self) -> None:
        self._xcb = ctypes.CDLL("libxcb.so.1")
        for name, (restype, *argtypes) in _FUNCTIONS.items():
            function = getattr(self._xcb, name)
            function.restype = restype
            function.argtypes = argtypes
        self._free = ctypes.CDLL(None).free
        self._free.argtypes = [c_void_p]

        screen = c_int()
        self._connection = self._xcb.xcb_connect(None, ctypes.byref(screen))
        if self._xcb.xcb_connection_has_error(self._connection):
            self.close()
            raise ConnectionError("Cannot connect to the X server")

        screens = self._xcb.xcb_setup_roots_iterator(
            self._xcb.xcb_get_setup(self._connection)
        )
        for _ in range(screen.value):
            self._xcb.xcb_screen_next(ctypes.byref(screens))
        self.root: int = screens.root[0]

    def close(self) -> None:
        self._xcb.xcb_disconnect(self._connection)

    def get_atom(self, name: str) -> int:
        reply = self._request("xcb_intern_atom", False, len(name), name.encode())
        return struct.unpack_from("=I", reply, 8)[0] if reply else 0

    def get_property(self, window: int, name: str) -> bytes:
        """Return the raw value, which is empty if the window or property is gone."""
        reply = self._request(
            "xcb_get_property", False, window, self.get_atom(name), 0, 0, 1024
        )
        if not reply:
            return b""
        bits_per_item = reply[1]
        (item_count,) = struct.unpack_from("=I", reply, 16)
        return reply[32 : 32 + item_count * bits_per_item // 8]

    def get_property_ids(self, window: int, name: str) -> list[int]:
        """Return the value of a property that holds windows or atoms."""
        return [
            item
            for (item,) in struct.iter_unpack("=I", self.get_property(window, name))
        ]

    def change_wm_state(self, window: int, add: bool, *states: str) -> None:
        """Ask the window manager to add or remove up to two _NET_WM_STATE atoms.

        The property cannot be set directly, see
        https://specifications.freedesktop.org/wm-spec/1.3/ar01s05.html#id-1.6.8
        """
        first, second = [*map(self.get_atom, states), 0][:2]
        event = struct.pack(
            "=BBHII5I",
            _CLIENT_MESSAGE,
            32,  # bits per data item
            0,  # sequence number, set by the server
            window,
            self.get_atom("_NET_WM_STATE"),
            add,
            first,
            second,
            1,  # source indication
            0,
        )
        self._execute(
            "xcb_send_event_checked",
            False,
            self.root,
            _SUBSTRUCTURE_REDIRECT_MASK | _SUBSTRUCTURE_NOTIFY_MASK,
            event,
        )

    def grab_keyboard(self) -> bool:
        """Redirect all keyboard input to this connection, return whether it worked."""
        reply = self._request(
            "xcb_grab_keyboard",
            True,
            self.root,
            _CURRENT_TIME,
            _GRAB_MODE_ASYNC,
            _GRAB_MODE_ASYNC,
        )
        return reply is not None and reply[1] == _GRAB_SUCCESS

    def ungrab_keyboard(self) -> None:
        self._execute("xcb_ungrab_keyboard_checked", _CURRENT_TIME)

    def next_key_press(self) -> typing.Optional[int]:
        """Return the keycode of the next pending key press, without waiting."""
        while event := self._xcb.xcb_poll_for_event(self._connection):
            event_type, keycode = ctypes.string_at(event, 2)
            self._free(event)
            if event_type & 0x7F == _KEY_PRESS:
                return keycode
        return None

    def _request(self, name: str, *args) -> typing.Optional[bytes]:
        """Send a request and return its reply, or None if it failed."""
        cookie = getattr(self._xcb, name)(self._connection, *args)
        reply = getattr(self._xcb, name + "_reply")(self._connection, cookie, None)
        if not reply:
            return None
        # Replies are 32 bytes, plus the number of 4-byte units stored at offset 4
        (extra_length,) = struct.unpack_from("=I", ctypes.string_at(reply, 8), 4)
        data = ctypes.string_at(reply, 32 + extra_length * 4)
        self._free(reply)
        return data

    def _execute(self, name: str, *args) -> None:
        """Send a request that has no reply, and wait until it is processed."""
        cookie = getattr(self._xcb, name)(self._connection, *args)
        self._free(self._xcb.xcb_request_check(self._connection, cookie))
