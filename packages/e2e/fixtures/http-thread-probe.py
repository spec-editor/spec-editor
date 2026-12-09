"""Exercise real HTTP connection threads without opening a listener.

@implements REQ-225

Socket pairs represent connections the listener has already accepted. This
also runs in environments that deny binding TCP ports; the Playwright
@stand-threads test exercises the full stand over TCP.
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil

from src.mcp.http_server import BoundedHTTPServer


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        with self.server.ready:
            self.server.started += 1
            self.server.ready.notify_all()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def exercise(server_type, connections, rounds):
    process = psutil.Process()
    baseline = process.num_threads()
    peaks = []
    rejected = []
    # No TCP listener is required to test admission and request dispatch.
    with server_type(("127.0.0.1", 0), Handler, bind_and_activate=False) as server:
        server.ready = threading.Condition()
        server.started = 0
        admitted = min(connections, getattr(server, "max_connections", connections))
        for round_index in range(rounds):
            clients = []
            try:
                for index in range(connections):
                    client, accepted = socket.socketpair()
                    client.settimeout(2)
                    clients.append(client)
                    client.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n")
                    server.process_request(accepted, ("127.0.0.1", index))
                with server.ready:
                    assert server.ready.wait_for(
                        lambda: server.started == (round_index + 1) * admitted,
                        timeout=2,
                    ), "admitted handlers did not start"
                peak = process.num_threads()
                peaks.append(peak)
                assert baseline + admitted <= peak < 300, (baseline, admitted, peak)
                overflow = 0
                for index, client in enumerate(clients):
                    if index < admitted:
                        client.sendall(b"\r\n")
                        expected = b"HTTP/1.0 200"
                    else:
                        expected = b"HTTP/1.1 503"
                        overflow += 1
                    response = b""
                    while chunk := client.recv(4096):
                        response += chunk
                    assert response.startswith(expected), response
                rejected.append(overflow)
            finally:
                for client in clients:
                    client.close()
            deadline = time.monotonic() + 3
            while process.num_threads() != baseline and time.monotonic() < deadline:
                time.sleep(0.01)
            assert process.num_threads() == baseline, (
                "connection threads leaked after disconnect"
            )
    return {"baseline": baseline, "peaks": peaks, "rejected": rejected}


if __name__ == "__main__":
    print(
        json.dumps(
            {
                # A small uncapped control reproduces linear growth without risking
                # the machine's thread limit. The bounded server faces larger bursts.
                "uncapped": exercise(ThreadingHTTPServer, 96, 1),
                "bounded": exercise(BoundedHTTPServer, 320, 2),
            }
        )
    )
