"""OBS viewer on the GPU studio (/ws/view in app/server.py): python deploy/vast/watchdog/test_obs_view.py
Runs the real server in hosted mode with a fake live session (no models or GPU needed)."""
import asyncio
import os
import struct
import sys
import threading
import time

os.environ["MAGIC_SESSION_SECRET"] = "test-secret-for-obs-view"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app import server  # noqa: E402

HEADER = struct.Struct("<BBI")


def pkt(key, fid):
    return HEADER.pack(1, 1 if key else 0, fid) + b"x" * 10


# ---- the viewer queue: starts at a keyframe, recovers from overflow ----
async def queue_rules():
    v = server.Viewer(asyncio.get_running_loop())
    v._put(pkt(False, 1), False)
    assert v.q.empty()                                    # can't start on a delta frame
    v._put(pkt(True, 2), True)
    v._put(pkt(False, 3), False)
    assert v.q.qsize() == 2
    for i in range(100):                                  # the viewer stops reading
        v._put(pkt(False, 10 + i), False)
    assert v.need_key and v.q.empty()                     # overflow: cleared, waits for the next keyframe
    v._put(pkt(False, 200), False)
    assert v.q.empty()
    v._put(pkt(True, 201), True)
    assert v.q.qsize() == 1 and not v.need_key
asyncio.run(queue_rules())


# ---- the endpoint ----
class FakeSession:
    def __init__(self):
        self.viewers, self.force_key = [], False

    def add_viewer(self, v):
        self.viewers.append(v)
        self.force_key = True

    def remove_viewer(self, v):
        self.viewers.remove(v)


client = TestClient(server.app)
exp = str(int(time.time()) + 600)

# a wrong token is refused before anything is sent
try:
    with client.websocket_connect(f"/ws/view?sid=s1&exp={exp}&t=00") as ws:
        ws.receive_bytes()
    raise AssertionError("bad token accepted")
except WebSocketDisconnect as e:
    assert e.code == 4403, e.code
# an expired token too
old = str(int(time.time()) - 5)
try:
    with client.websocket_connect(f"/ws/view?sid=s1&exp={old}&t={server.view_token('s1', old)}") as ws:
        ws.receive_bytes()
    raise AssertionError("expired token accepted")
except WebSocketDisconnect as e:
    assert e.code == 4403, e.code

# a valid token on a live session gets the same packets, from a keyframe on
sess = FakeSession()
server.LIVE["s1"] = sess
with client.websocket_connect(f"/ws/view?sid=s1&exp={exp}&t={server.view_token('s1', exp)}") as ws:
    for _ in range(50):
        if sess.viewers:
            break
        time.sleep(0.05)
    assert sess.viewers and sess.force_key                # joined, and asked the encoder for a keyframe
    v = sess.viewers[0]

    def encoder():                                         # the encoder thread offers packets
        v.offer(pkt(False, 1), False)
        v.offer(pkt(True, 2), True)
        v.offer(pkt(False, 3), False)
    threading.Thread(target=encoder).start()
    first, second = ws.receive_bytes(), ws.receive_bytes()
    assert HEADER.unpack_from(first)[1:] == (1, 2) and HEADER.unpack_from(second)[1:] == (0, 3)
    sess.force_key = False
    ws.send_text('{"t":"kf"}')
    for _ in range(50):
        if sess.force_key:
            break
        time.sleep(0.05)
    assert sess.force_key                                 # the OBS page can ask for a keyframe
    del server.LIVE["s1"]                                 # the user stops streaming
    try:
        ws.receive_bytes()
        raise AssertionError("still open after the session ended")
    except WebSocketDisconnect as e:
        assert e.code == 4410, e.code
assert not sess.viewers
print("obs view: all ok")
