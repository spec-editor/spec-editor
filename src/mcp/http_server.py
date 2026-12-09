"""Bound HTTP connection threads before dispatching any core or plugin route."""

from __future__ import annotations

import logging
import threading
import time
from http.server import ThreadingHTTPServer
from typing import Any

from src.tracing import implements, implements_module

implements_module("REQ-225")


@implements("REQ-225")
class BoundedHTTPServer(ThreadingHTTPServer):
    """Admit at most 64 connections, including SSE and incomplete requests.

    ThreadingHTTPServer otherwise starts a new thread on every accept. Reject
    excess connections on the accept thread instead of starting threads that
    wait for a permit. Socket inactivity timeouts release stalled readers and
    writers; long-lived SSE streams keep their permits until they disconnect.


    """

    atlas_speech: Any
    max_connections = 64
    connection_timeout = 30.0

    def __init__(self, *args, **kwargs):
        self._connection_slots = threading.BoundedSemaphore(self.max_connections)
        self._last_limit_log = float("-inf")
        super().__init__(*args, **kwargs)
        logging.getLogger(__name__).info(
            "http_thread_budget connections=%d idle_timeout_s=%s",
            self.max_connections,
            self.connection_timeout,
        )

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            now = time.monotonic()
            if now - self._last_limit_log >= 5:
                logging.getLogger(__name__).warning(
                    "http_connection_limit limit=%d", self.max_connections
                )
                self._last_limit_log = now
            try:
                request.settimeout(0.1)
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n"
                    b"Access-Control-Allow-Origin: *\r\nRetry-After: 1\r\n\r\n"
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            request.settimeout(self.connection_timeout)
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()
