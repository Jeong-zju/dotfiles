"""Read GNOME's per-URL proxy decisions and report routing changes to the app."""

import http.client
import json
import os
import socket
import sys
import threading
from pathlib import Path
from time import sleep

from gi.repository import Gio, GLib


loop = GLib.MainLoop()
resolver = Gio.ProxyResolver.get_default()
settings = Gio.Settings.new("org.gnome.system.proxy")
data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
verge_socket = data_home / "io.github.clash-verge-rev.clash-verge-rev/verge-mihomo.sock"
connected = threading.Event()


def emit(message):
    try:
        print(json.dumps(message), flush=True)
    except BrokenPipeError:
        loop.quit()


def lookup(request):
    def done(source, result):
        try:
            routes = source.lookup_finish(result)
        except GLib.Error:
            routes = []
        emit({"id": request["id"], "routes": routes})

    resolver.lookup_async(request["url"], None, done)
    return GLib.SOURCE_REMOVE


def read_queries():
    for line in sys.stdin:
        request = json.loads(line)
        if "active" in request:
            if request["active"]:
                connected.set()
            else:
                connected.clear()
        else:
            GLib.idle_add(lookup, request)
    GLib.idle_add(loop.quit)


def policy_changed(*_):
    emit({"changed": "desktop"})


class VergeAPI(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(1)
        self.sock.connect(str(verge_socket))


def verge_state():
    connection = VergeAPI("localhost")
    try:
        def get(path):
            connection.request("GET", path)
            reply = connection.getresponse()
            if reply.status != 200:
                raise OSError("Controller unavailable")
            return json.load(reply)

        config = get("/configs")
        groups = {g["name"]: g for g in get("/group")["proxies"]}
        mode = config["mode"]
        roots = ["GLOBAL"] if mode == "global" else []
        if mode == "rule":
            roots = [name for name, g in groups.items() if name != "GLOBAL" and g.get("type") == "Selector"]
        selections = {}
        for name in roots:
            while name in groups and name not in selections:
                name_now = groups[name].get("now")
                selections[name] = name_now
                name = name_now
        return {
            "mode": mode, "selections": selections,
            "ports": [config.get(k) for k in ("mixed-port", "port", "socks-port") if config.get(k)],
            "tun": bool(config.get("tun", {}).get("enable")),
        }
    finally:
        connection.close()


def watch_verge():
    initial = object()
    previous = initial
    while True:
        if not connected.is_set():
            previous = initial
            connected.wait()
        try:
            state = verge_state()
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            state = None
        if previous is not initial and state != previous:
            known = [s for s in (previous, state) if s is not None]
            GLib.idle_add(emit, {
                "changed": "clash",
                "ports": sorted({port for s in known for port in s["ports"]}),
                "tun": any(s["tun"] for s in known),
            })
        previous = state
        sleep(1)


# Reading each key also subscribes it to GSettings change notifications.
watched = [(settings, ("mode", "autoconfig-url", "ignore-hosts", "use-same-proxy"))]
watched.extend((settings.get_child(name), ("host", "port")) for name in ("http", "https", "ftp", "socks"))
for group, keys in watched:
    group.connect("changed", policy_changed)
    for key in keys:
        group.get_value(key)
network_monitor = Gio.NetworkMonitor.get_default()
network_monitor.connect("network-changed", policy_changed)

threading.Thread(target=read_queries, daemon=True).start()
threading.Thread(target=watch_verge, daemon=True).start()
emit({"ready": True})
loop.run()
