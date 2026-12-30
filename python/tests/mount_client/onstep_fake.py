"""An OnStep or OnStepX controller on a TCP port, for the driver
indi_lx200_OnStep. It replies to the commands that the driver sends at the
connection and at each poll. The mount tracks, and it does not slew."""

import socket
import threading

# The mount types: the first character of :GW#, and the letter in :GU#.
ALTAZ = ("A", "A")
FORK = ("P", "K")
GEM = ("G", "E")


class FakeOnStep:
    """version: "10.24c" for OnStepX, "4.24s" for OnStep. gw: False for an old
    firmware, which has the mount type in :GU# only."""

    def __init__(self, mount_type=ALTAZ, version: str = "10.24c", gw: bool = True):
        align, status = mount_type
        self.commands: list[str] = []
        self.replies = {
            "GVD": "Mar 10 2025#",
            "GVT": "10:00:00#",
            "GVN": f"{version}#",
            "GVP": "OnStepX#" if version.startswith("10.") else "On-Step#",
            "GW": f"{align}T0#" if gw else "0",
            "GU": f"NpH{status}o230#",
            "GR": "05:00:00#",
            "GD": "+20*00:00#",
            "GRa": "05:00:00.0000#",
            "GDe": "+20*00:00.000#",
            "GM": "Site#",
            "Gc": "24#",
            "GT": "60.0#",
            "Gt": "+50*51#",
            "Gg": "355*39#",
            "GtH": "+50*51:00.000#",
            "GgH": "355*39:00.000#",
            "GG": "+00:00#",
            "GX98": "N#",
            "GXY0": "00000000#",
            "GL": "10:00:00#",
            "GC": "12/27/26#",
            "A?": "900#",
            "Go": "90*#",
            "Gh": "-10*#",
            "%BD": "0#",
            "%BR": "0#",
        }
        self._server = socket.create_server(("127.0.0.1", 0))
        self.address = f"127.0.0.1:{self._server.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._server.close()

    def _serve(self) -> None:
        while True:
            try:
                connection, _address = self._server.accept()
            except OSError:
                return
            with connection:
                self._talk(connection)

    def _talk(self, connection: socket.socket) -> None:
        text = ""
        while True:
            try:
                data = connection.recv(256)
                if not data:
                    return
                if b"\x06" in data:
                    connection.sendall(b"P")
                text += data.replace(b"\x06", b"").decode("latin-1")
                while "#" in text:
                    command, _hash, text = text.partition("#")
                    command = command.lstrip(":")
                    self.commands.append(command)
                    connection.sendall(self._reply(command).encode())
            except OSError:
                return

    def _reply(self, command: str) -> str:
        if command in self.replies:
            return self.replies[command]
        if command[:1] in "MQTR":
            return ""
        if command.startswith("GX"):
            return "0#"
        # A setting is accepted, an unknown query is not.
        return "1" if command[:1] == "S" else "0"
