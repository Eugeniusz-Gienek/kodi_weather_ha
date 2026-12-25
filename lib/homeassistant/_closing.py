"""Kodi can't close before the add-on's scripts have ended, and a script which waits for an answer can't
end. So every open connection is remembered here, and when Kodi closes, hang_up() ends them all: whoever
waits for one gets an ordinary connection error at once. Nothing new gets started after that."""
import socket
import threading
import weakref

_lock = threading.Lock()
_open = weakref.WeakSet()
_closing = threading.Event()


def closing() -> bool:
    return _closing.is_set()


def watch(connection: socket.socket) -> socket.socket:
    with _lock:
        _open.add(connection)
    if closing():
        end(connection)
    return connection


def end(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)   # unlike close() this also wakes up a thread waiting for it
    except (OSError, ValueError):
        pass                                    # already gone


def hang_up() -> None:
    _closing.set()
    with _lock:
        connections = list(_open)
    for connection in connections:
        end(connection)


def start_over() -> None:
    _closing.clear()
