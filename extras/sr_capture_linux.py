#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Blender-Recorder background capture helper for Linux (Wayland + X11).
Drop-in replacement for extras/SS_ServerApp.exe.

Opens ONE xdg-desktop-portal ScreenCast session and keeps a PipeWire stream
alive for the whole recording. Grabbing a still = read the last sample and
encode it. Blender never reads a framebuffer, so it never freezes.

The portal picker appears EVERY time recording starts, so you can choose a
screen or the Blender window each session. To change what you capture: stop
recording, start again, pick something else.

(The restore_token machinery that made this silent after the first run is
still in the file, commented out and tagged "DISABLED (always-ask)".)

stdin protocol (same as the Windows helper):
    SS|<filepath>|<png|jpg>|<quality 0-100>|<isolate 0/1>|<window title>
    Q                       -> quit
The last two fields are ignored: on Wayland you cannot pick another app's
window after the fact, that choice happens in the portal picker at startup.
"""

import argparse
import os
import sys
import threading

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib, Gst  # noqa: E402

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"

# --- DISABLED (always-ask): no token is written or read any more -----------
# TOKEN_PATH = os.path.join(GLib.get_user_config_dir(), "Blender-recorder", "restore_token")

SOURCE_TYPES = {"monitor": 1, "window": 2, "both": 3}


def log(*a):
    print("[sr-capture]", *a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Portal plumbing
# --------------------------------------------------------------------------
class Portal:
    """Thin wrapper over org.freedesktop.portal.ScreenCast.

    Portal methods don't return their result directly. They return a Request
    object path, and the real answer arrives later as a Response signal on
    that path. So: subscribe first, then call, then continue in the callback.
    """

    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.counter = 0
        self.session_handle = None

    def _token(self, prefix):
        self.counter += 1
        return "%s%d" % (prefix, self.counter)

    def request(self, method, fixed_args, options, on_done):
        token = self._token("srreq")
        options["handle_token"] = GLib.Variant("s", token)
        req_path = "/org/freedesktop/portal/desktop/request/%s/%s" % (self.sender, token)

        sub_id = []

        def _on_response(conn, sender, obj, iface, signal, params):
            if sub_id:
                self.bus.signal_unsubscribe(sub_id[0])
            code, results = params.unpack()
            on_done(code, results)

        sub_id.append(
            self.bus.signal_subscribe(
                PORTAL_BUS,
                "org.freedesktop.portal.Request",
                "Response",
                req_path,
                None,
                Gio.DBusSignalFlags.NONE,
                _on_response,
            )
        )

        args = list(fixed_args) + [options]
        self.bus.call_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST,
            method,
            GLib.Variant.new_tuple(*[_to_variant(a) for a in args]),
            GLib.VariantType("(o)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )

    def open_pipewire_remote(self):
        """Ask the portal for a file descriptor to the PipeWire daemon."""
        res, fdlist = self.bus.call_with_unix_fd_list_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST,
            "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session_handle, {})),
            GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )
        return fdlist.get(res.unpack()[0])


def _to_variant(value):
    if isinstance(value, GLib.Variant):
        return value
    if isinstance(value, dict):
        return GLib.Variant("a{sv}", value)
    if isinstance(value, str):
        # session handles are object paths, everything else is a plain string
        return GLib.Variant("o" if value.startswith("/") else "s", value)
    raise TypeError("unhandled arg %r" % (value,))


# --- DISABLED (always-ask): token persistence ------------------------------
# def load_token():
#     try:
#         with open(TOKEN_PATH, "r") as fh:
#             return fh.read().strip() or None
#     except OSError:
#         return None
#
#
# def save_token(token):
#     if not token:
#         return
#     os.makedirs(os.path.dirname(TOKEN_PATH), exist_ok=True)
#     with open(TOKEN_PATH, "w") as fh:
#         fh.write(token)


# --------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------
class Capture:
    def __init__(self, source="both", cursor=True):
        self.types = SOURCE_TYPES[source]
        self.cursor_mode = 2 if cursor else 1  # 2 = embedded, 1 = hidden
        self.portal = Portal()
        self.pipeline = None
        self.sink = None
        self.ready = threading.Event()
        self.loop = GLib.MainLoop()
        self.on_ready = None

    # CreateSession -> SelectSources -> Start -> OpenPipeWireRemote
    def start(self):
        opts = {"session_handle_token": GLib.Variant("s", "srsession")}
        self.portal.request("CreateSession", [], opts, self._on_session)

    def _on_session(self, code, results):
        if code != 0:
            log("CreateSession failed, code", code)
            return self.loop.quit()
        self.portal.session_handle = results["session_handle"]
        log("session:", self.portal.session_handle)

        opts = {
            "types": GLib.Variant("u", self.types),
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", self.cursor_mode),
            # --- DISABLED (always-ask): persist_mode 2 is what asked the
            # portal to remember the choice for next time.
            # "persist_mode": GLib.Variant("u", 2),  # persist until revoked
        }

        # --- DISABLED (always-ask): restoring skipped the picker, and it also
        # made "types" be ignored, so the picker could never be re-scoped.
        # token = load_token()
        # if token:
        #     opts["restore_token"] = GLib.Variant("s", token)
        #     log("reusing cached restore token (no picker expected)")

        self.portal.request(
            "SelectSources", [self.portal.session_handle], opts, self._on_sources
        )

    def _on_sources(self, code, results):
        if code != 0:
            log("SelectSources failed, code", code)
            return self.loop.quit()
        self.portal.request(
            "Start", [self.portal.session_handle, ""], {}, self._on_started
        )

    def _on_started(self, code, results):
        if code != 0:
            log("Start cancelled/failed, code", code)
            return self.loop.quit()

        # --- DISABLED (always-ask) ---
        # save_token(results.get("restore_token"))

        streams = results.get("streams") or []
        if not streams:
            log("portal returned no streams")
            return self.loop.quit()
        node_id = streams[0][0]
        log("pipewire node:", node_id)

        self._build_pipeline(self.portal.open_pipewire_remote(), node_id)

    def _build_pipeline(self, fd, node_id):
        # resend-last=true matters: when nothing on screen changes the
        # compositor stops sending frames, and we still want a valid sample.
        desc = (
            "pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=1000 "
            "resend-last=true ! videoconvert ! video/x-raw,format=RGB ! "
            "appsink name=sink sync=false max-buffers=1 drop=true "
            "enable-last-sample=true"
        ).format(fd=fd, node=node_id)
        self.pipeline = Gst.parse_launch(desc)
        self.sink = self.pipeline.get_by_name("sink")
        self.pipeline.set_state(Gst.State.PLAYING)
        self.ready.set()
        log("pipeline playing - ready for SS commands")
        if self.on_ready is not None:
            GLib.idle_add(self.on_ready)

    def save_frame(self, path, fmt, quality):
        if not self.ready.is_set() or self.sink is None:
            log("not ready yet, dropping frame for", path)
            return False

        sample = self.sink.get_property("last-sample")
        if sample is None:
            log("no sample available yet")
            return False

        caps = sample.get_caps().get_structure(0)
        width = caps.get_value("width")
        height = caps.get_value("height")
        buf = sample.get_buffer()

        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            log("buffer map failed")
            return False
        try:
            data = bytes(info.data)
        finally:
            buf.unmap(info)

        # GStreamer rounds RGB stride up to a multiple of 4
        stride = (width * 3 + 3) & ~3
        if len(data) < stride * height:
            stride = width * 3
            if len(data) < stride * height:
                log("short buffer: %d bytes for %dx%d" % (len(data), width, height))
                return False

        pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
            GLib.Bytes.new(data),
            GdkPixbuf.Colorspace.RGB,
            False,
            8,
            width,
            height,
            stride,
        )

        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".part"  # write then rename, so no half-written frames
        if fmt in ("jpg", "jpeg"):
            pixbuf.savev(tmp, "jpeg", ["quality"], [str(int(quality))])
        else:
            pixbuf.savev(tmp, "png", ["compression"], ["1"])
        os.replace(tmp, path)
        return True

    def stop(self):
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
        self.loop.quit()


# --------------------------------------------------------------------------
# stdin command loop
# --------------------------------------------------------------------------
class CommandQueue:
    """Hands SS commands from the stdin reader to the encoder thread.

    Reading stdin and encoding frames run on separate threads so the pipe is
    always drained. If encoding were done inline, a slow frame (big PNG,
    busy CPU while Blender is compositing) would let the 64 KiB pipe fill
    up, and then Blender's write() would block its main thread = freeze.

    Only the newest pending command is kept: the frame is grabbed when it is
    encoded, not when it was requested, so working through a backlog would
    just write many copies of the same picture.
    """

    def __init__(self):
        self.cond = threading.Condition()
        self.pending = None
        self.closed = False

    def put(self, cmd):
        with self.cond:
            if self.pending is not None:
                log("encoder busy, skipping frame", self.pending[0])
            self.pending = cmd
            self.cond.notify()

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify()

    def get(self):
        with self.cond:
            while self.pending is None and not self.closed:
                self.cond.wait()
            cmd, self.pending = self.pending, None
            return cmd


def parse_ss(line):
    parts = line.split("|")
    path = parts[1] if len(parts) > 1 else ""
    fmt = (parts[2] if len(parts) > 2 else "png").lower()
    try:
        quality = int(parts[3]) if len(parts) > 3 else 90
    except ValueError:
        quality = 90
    return path, fmt, quality


def stdin_worker(cap, commands):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        if line in ("Q", "QUIT", "EXIT"):
            log("quit requested")
            break
        if not line.startswith("SS|"):
            log("unknown command:", line)
            continue
        cmd = parse_ss(line)
        if cmd[0]:
            commands.put(cmd)
    else:
        log("stdin closed (Blender went away)")

    commands.close()
    GLib.idle_add(cap.stop)


def encoder_worker(cap, commands):
    while True:
        cmd = commands.get()
        if cmd is None:
            return
        path, fmt, quality = cmd
        try:
            if cap.save_frame(path, fmt, quality):
                log("wrote", path)
        except Exception as exc:  # one bad frame must not kill the helper
            log("save failed:", exc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=list(SOURCE_TYPES), default="both",
                    help="what the portal picker offers")
    ap.add_argument("--no-cursor", action="store_true", help="hide the mouse cursor")
    # --- DISABLED (always-ask): nothing is cached, so nothing to reset ------
    # ap.add_argument("--reset-token", action="store_true",
    #                 help="forget the saved permission and show the picker again")
    ap.add_argument("--selftest", metavar="OUT.png",
                    help="grab one frame after 2s and exit (no Blender needed)")
    args = ap.parse_args()

    # --- DISABLED (always-ask) ---
    # if args.reset_token:
    #     try:
    #         os.remove(TOKEN_PATH)
    #         log("restore token cleared")
    #     except OSError:
    #         pass

    Gst.init(None)
    cap = Capture(source=args.source, cursor=not args.no_cursor)
    cap.start()

    if args.selftest:
        def _shot():
            log("selftest OK ->" if cap.save_frame(args.selftest, "png", 90)
                else "selftest FAILED", args.selftest)
            cap.stop()
            return False

        def _armed():
            # only start counting once the stream is live, otherwise we race
            # the portal picker and shoot before anything is negotiated
            GLib.timeout_add_seconds(2, _shot)
            return False

        cap.on_ready = _armed
    else:
        commands = CommandQueue()
        threading.Thread(target=stdin_worker, args=(cap, commands), daemon=True).start()
        threading.Thread(target=encoder_worker, args=(cap, commands), daemon=True).start()

    try:
        cap.loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        if cap.pipeline is not None:
            cap.pipeline.set_state(Gst.State.NULL)


if __name__ == "__main__":
    main()