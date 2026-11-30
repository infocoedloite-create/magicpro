"""A fixed local address for OBS Studio: http://127.0.0.1:47860/ shows only the swapped video.

The studio runs on a port the native host (MagicPro.exe) picks fresh at every start, so an OBS
Browser Source pointed at it would break after each restart. This small second server keeps one
address for OBS. It answers only this PC (127.0.0.1, Host header checked against DNS rebinding) and
only while the studio itself may run (licence valid, setup done): the same rules as desktop/gate.py.
Everything stays on this PC's GPU; nothing goes to the cloud.

    /            the page OBS shows: the video fitted to the source, black around it, nothing else
    /video.mjpg  the swapped output (the studio's own full-size preview stream)

MAGIC_OBS_PORT sets the preferred port; when it is taken, the next free one of the following ten.
"""
import os
import socket
import threading

from starlette.responses import HTMLResponse, PlainTextResponse, StreamingResponse

PREFERRED = int(os.environ.get("MAGIC_OBS_PORT", "47860"))
NO_STORE = {"Cache-Control": "no-store"}

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Magic Pro · OBS</title>
<style>
  html, body { margin: 0; height: 100%; background: #000; overflow: hidden; }
  img { position: fixed; inset: 0; width: 100%; height: 100%; object-fit: contain; }
  #w { position: fixed; inset: 0; display: grid; place-items: center; color: #6b7076;
       font: 15px system-ui, sans-serif; text-align: center; padding: 24px; }
  [hidden] { display: none !important; }
</style></head>
<body>
  <img id="v" alt="">
  <div id="w">Waiting for Magic Pro: start the camera in the studio.</div>
  <script>
    // The swapped video from Magic Pro on this PC. Reconnects by itself when the studio restarts.
    const v = document.getElementById("v"), w = document.getElementById("w");
    let last = 0;
    function connect() { v.src = "/video.mjpg?t=" + Date.now(); }
    v.onerror = () => { w.hidden = false; v.hidden = true; setTimeout(connect, 2000); };
    setInterval(() => {
      if (v.naturalWidth > 0) { w.hidden = true; v.hidden = false; last = Date.now(); }
    }, 500);
    connect();
  </script>
</body></html>
"""


def _free(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


class ObsServer:
    def __init__(self, gate):
        self.gate = gate
        self.port = None
        self.hosts = set()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/" if self.port else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
        if host not in self.hosts:
            return await PlainTextResponse("Wrong host.", 421)(scope, receive, send)
        path = scope.get("path", "")
        if path in ("/", "/index.html"):
            return await HTMLResponse(PAGE, headers=NO_STORE)(scope, receive, send)
        if path == "/video.mjpg":
            if self.gate.blocker() or self.gate.engine is None:
                return await PlainTextResponse("Magic Pro isn't ready: activate it or let it finish setting up.", 503,
                                               headers=NO_STORE)(scope, receive, send)
            resp = StreamingResponse(self.gate.engine.mjpeg(True), headers=NO_STORE,
                                     media_type="multipart/x-mixed-replace; boundary=frame")
            # the same guard as the studio's own stream: it ends when the licence lapses
            return await resp(scope, self.gate._guard(receive, send, "http.disconnect"), send)
        return await PlainTextResponse("Not found.", 404)(scope, receive, send)

    def start(self):
        """Listen on the preferred port (or the next free one); -> the port, or None."""
        import uvicorn

        port = next((p for p in range(PREFERRED, PREFERRED + 11) if _free(p)), None)
        if port is None:
            print(f"[obs] no free port from {PREFERRED}: the OBS link is off", flush=True)
            return None
        self.port, self.hosts = port, {f"127.0.0.1:{port}", f"localhost:{port}"}
        server = uvicorn.Server(uvicorn.Config(self, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
        threading.Thread(target=server.run, name="obs", daemon=True).start()
        print(f"[obs] OBS Browser Source link: {self.url}", flush=True)
        return port
