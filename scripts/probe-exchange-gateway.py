"""Run via stdin in the disposable Compose network before the real API is started."""
from base64 import b64encode
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

PREFIX = "/api/v1/exchange/"
COMMAND = PREFIX + "commands/" + str(uuid4())
UPGRADE = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
           "Sec-WebSocket-Key": b64encode(uuid4().bytes).decode()}


class Probe(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        status, data = self.server.health if self.path == "/health" else (200, self.server.name)
        self.send_response(status)
        self.end_headers()
        try:
            self.wfile.write(data.encode())
        except ConnectionError:
            # HAProxy can close the failed health check on the 503 status line.
            if status != 503:
                raise

    def do_POST(self):
        if self.path == PREFIX + "orders":
            # Drop an accepted POST before responding. Replaying would duplicate a write.
            self.server.orders += 1
            self.close_connection = True
            return
        self.do_GET()


def listen(port, name):
    server = ThreadingHTTPServer(("127.0.0.1", port), Probe)
    server.name, server.orders = name, 0
    server.health = (200, "local_paper")
    Thread(target=server.serve_forever, daemon=True).start()
    return server


def route(path, *, method="GET", headers=None, status=200):
    connection = HTTPConnection("127.0.0.1", 8080, timeout=4)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        assert response.status == status, (path, response.status)
        data = response.read().decode()
        if status == 200 and path.partition("?")[0] == COMMAND and method == "GET":
            expected = "writer" if data == "writer" else "reader-" + data
            assert response.getheader("X-FD-Read-Route") == expected
        return data
    finally:
        connection.close()


def wait_for(*targets):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        actual = {route(COMMAND) for _ in range(4)}
        if actual == set(targets):
            return
        sleep(.25)
    raise AssertionError((actual, targets))


if __name__ == "__main__":
    writer = listen(8081, "writer")
    a, b = listen(8082, "a"), listen(8083, "b")
    a.health = b.health = (200, "read_replica")
    wait_for("a", "b")
    assert route(PREFIX + "stream?symbol=BTCUSDT", headers=UPGRADE) in ("a", "b")
    assert route(COMMAND + "?probe=1") in ("a", "b")
    for path in ("/", PREFIX + "stream", PREFIX + "portfolio", COMMAND + "/other", PREFIX + "commands/no-id"):
        assert route(path) == "writer"
    assert route(COMMAND, method="POST") == "writer"
    route(PREFIX + "orders", method="POST", status=502)
    assert (writer.orders, a.orders, b.orders) == (1, 0, 0)
    # Reject a healthy process of the wrong role and a reader without a lease.
    a.health = (200, "local_paper")
    wait_for("b")
    b.health = (503, "read_replica")
    wait_for("writer")
    assert route(PREFIX + "stream", headers=UPGRADE) == "writer"
    a.health = b.health = (200, "read_replica")
    wait_for("a", "b")
    print("Gateway verified both readers, primary fallback, recovery and a single failed POST.")
