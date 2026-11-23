"""Loopback-only foundation service for the EvoRacer Python core."""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import socket
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Final, cast
from urllib.parse import unquote, urlsplit

from evo_racer.episode_pool import default_episode_workers
from evo_racer.onboarding import validate_setup
from evo_racer.run_manager import RunManager
from evo_racer.track_generation import assist_track_closure_payload, generate_track_payload
from evo_racer.track_library import delete_track, library_payload, save_track_payload
from evo_racer.tracks import compiled_presets_payload, validate_track_payload

LOOPBACK_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765
MAX_REQUEST_BYTES: Final = 16_384
INVALID_REQUEST_BODY: Final[object] = object()
LOGGER: Final = logging.getLogger(__name__)
POST_PATHS: Final = frozenset(
    {
        "/v1/setup/validate",
        "/v1/runs/command",
        "/v1/runs/observe",
        "/v1/runs/resume",
        "/v1/runs/start",
        "/v1/tracks/compile",
        "/v1/tracks/generate",
        "/v1/tracks/assist-closure",
        "/v1/tracks/library",
    }
)


class EvoRacerServer(ThreadingHTTPServer):
    """Loopback server carrying the resolved local data root."""

    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind an occupied port and share it
    # unpredictably, so a running service must own its port exclusively there.
    allow_reuse_address = os.name != "nt"

    data_root: Path | None
    run_manager: RunManager
    static_root: Path | None

    def server_bind(self) -> None:
        """Refuse to share the port with another process where the platform allows it."""
        exclusive_option = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive_option is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive_option, 1)
        super().server_bind()

    def handle_error(self, request: object, client_address: object) -> None:
        """Keep a handler failure in the log; the packaged app has no stderr."""
        LOGGER.exception("Request handling failed")


class HealthHandler(BaseHTTPRequestHandler):
    """Serve versioned loopback-only application contracts."""

    def parse_request(self) -> bool:
        """Refuse any Host other than this loopback port, which blocks DNS rebinding."""
        if not super().parse_request():
            return False
        if self.headers.get("Host") not in self._local_hosts():
            self.send_error(HTTPStatus.FORBIDDEN)
            return False
        return True

    def _local_hosts(self) -> tuple[str, str]:
        """Return the two names a browser on this machine uses to reach the service."""
        port = self._app_server.server_port
        return (f"{LOOPBACK_HOST}:{port}", f"localhost:{port}")

    def do_GET(self) -> None:
        """Return local service data without contacting any external resource."""
        path = urlsplit(self.path).path
        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "contractVersion": 1,
                    "host": LOOPBACK_HOST,
                    "service": "evo-racer-core",
                    "status": "ready",
                },
            )
            return
        listings: dict[str, Callable[[], object]] = {
            "/v1/tracks/presets": compiled_presets_payload,
            "/v1/tracks/library": lambda: library_payload(self._app_server.data_root),
            "/v1/runs/library": lambda: self._app_server.run_manager.library(),
        }
        if path in listings:
            if not self._forbidden():
                self._send_json(HTTPStatus.OK, listings[path]())
            return
        run_prefix = "/v1/runs/library/"
        export_suffix = "/export"
        if path.startswith(run_prefix) and path.endswith(export_suffix):
            if self._forbidden():
                return
            run_id = unquote(path.removeprefix(run_prefix).removesuffix(export_suffix))
            if not run_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "RUN_ID_REQUIRED"})
                return
            self._send_json(HTTPStatus.OK, self._app_server.run_manager.export(run_id))
            return
        if self._serve_static(path):
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        """Handle local-only setup, simulation, and track commands."""
        path = urlsplit(self.path).path
        if path not in POST_PATHS:
            if path == "/v1/app/shutdown":
                self._request_shutdown()
                return
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self._forbidden():
            return

        payload = self._read_json()
        if payload is INVALID_REQUEST_BODY:
            return

        runs = self._app_server.run_manager
        if path == "/v1/setup/validate":
            response = validate_setup(payload)
        elif path == "/v1/runs/start":
            response = runs.start(payload)
        elif path == "/v1/runs/observe":
            response = runs.observe(payload)
        elif path == "/v1/runs/resume":
            response = runs.resume(payload)
        elif path == "/v1/runs/command":
            response = runs.command(payload)
        elif path == "/v1/tracks/compile":
            response = self._compile_request(payload)
        elif path == "/v1/tracks/generate":
            response = generate_track_payload(payload)
        elif path == "/v1/tracks/assist-closure":
            response = assist_track_closure_payload(payload)
        else:
            response = save_track_payload(payload, self._app_server.data_root)
        self._send_json(HTTPStatus.OK, response)

    def do_DELETE(self) -> None:
        """Delete exactly one local-library track or run by decoded identifier."""
        path = urlsplit(self.path).path
        track_prefix = "/v1/tracks/library/"
        run_prefix = "/v1/runs/library/"
        if not path.startswith((track_prefix, run_prefix)):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self._forbidden():
            return
        if path.startswith(track_prefix):
            record_id = unquote(path.removeprefix(track_prefix))
            label = "TRACK_ID_REQUIRED"
        else:
            record_id = unquote(path.removeprefix(run_prefix))
            label = "RUN_ID_REQUIRED"
        if not record_id:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": label})
            return
        response = (
            delete_track(record_id, self._app_server.data_root)
            if path.startswith(track_prefix)
            else self._app_server.run_manager.delete(record_id)
        )
        self._send_json(HTTPStatus.OK, response)

    def _read_json(self) -> object:
        content_length = self.headers.get("Content-Length")
        if content_length is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "CONTENT_LENGTH_REQUIRED"},
            )
            return INVALID_REQUEST_BODY

        try:
            request_bytes = int(content_length)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_CONTENT_LENGTH"})
            return INVALID_REQUEST_BODY

        if request_bytes < 0 or request_bytes > MAX_REQUEST_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "PAYLOAD_TOO_LARGE"})
            return INVALID_REQUEST_BODY

        try:
            payload: object = json.loads(self.rfile.read(request_bytes))
            return payload
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON"})
            return INVALID_REQUEST_BODY

    def _compile_request(self, payload: object) -> dict[str, object]:
        if not isinstance(payload, dict) or payload.get("contractVersion") != 1:
            return {
                "contractVersion": 1,
                "valid": False,
                "errors": [
                    {
                        "code": "UNSUPPORTED_COMPILE_VERSION",
                        "field": "contractVersion",
                        "message": "Compile contractVersion must be 1.",
                    }
                ],
            }
        return validate_track_payload(payload.get("track"))

    @property
    def _app_server(self) -> EvoRacerServer:
        return cast(EvoRacerServer, self.server)

    def _forbidden(self) -> bool:
        """Answer 403 and return True when the request comes from a foreign origin.

        The UI is served from this service, so a browser sends either no Origin or one of
        the local host names the Host check accepts.
        """
        origin = self.headers.get("Origin")
        if origin is None or origin in (f"http://{host}" for host in self._local_hosts()):
            return False
        self.send_error(HTTPStatus.FORBIDDEN)
        return True

    def _serve_static(self, request_path: str) -> bool:
        server = self._app_server
        if server.static_root is None or request_path.startswith(("/v1/", "/health")):
            return False

        relative_path = unquote(request_path).lstrip("/") or "index.html"
        candidate = (server.static_root / relative_path).resolve()
        if not candidate.is_relative_to(server.static_root):
            self.send_error(HTTPStatus.FORBIDDEN)
            return True
        if not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return True

        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self'; script-src 'self'; connect-src 'self'",
        )
        self.send_header(
            "Cache-Control",
            "no-cache" if candidate.name == "index.html" else "public, max-age=31536000, immutable",
        )
        self.end_headers()
        self.wfile.write(body)
        return True

    def _request_shutdown(self) -> None:
        if self._forbidden():
            return
        self._send_json(HTTPStatus.OK, {"contractVersion": 1, "status": "shutting-down"})
        Thread(target=self._app_server.shutdown, name="evo-racer-shutdown", daemon=True).start()

    def _send_json(self, status: HTTPStatus, payload: object) -> None:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_error(self, format: str, *args: object) -> None:
        # requestline is unset when the request line itself is too long to read.
        LOGGER.warning("%r: " + format, getattr(self, "requestline", ""), *args)

    def log_message(self, format: str, *args: object) -> None:
        """Skip the per-request access log; the UI polls several times a second."""


def create_server(
    port: int = DEFAULT_PORT,
    data_root: Path | None = None,
    static_root: Path | None = None,
    episode_workers: int = 0,
) -> EvoRacerServer:
    """Create a service that cannot bind beyond the IPv4 loopback interface."""
    server = EvoRacerServer((LOOPBACK_HOST, port), HealthHandler)
    server.data_root = data_root
    server.run_manager = RunManager(data_root, episode_workers=episode_workers)
    server.static_root = static_root.resolve() if static_root is not None else None
    return server


def run(port: int = DEFAULT_PORT) -> None:
    """Run the development service until interrupted; Vite proxies the UI's requests here."""
    server = create_server(port, episode_workers=default_episode_workers())
    print(f"EvoRacer local service listening on http://{LOOPBACK_HOST}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.run_manager.shutdown()
        server.server_close()


def main() -> None:
    """Run the command-line service entrypoint."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    run(port=parser.parse_args().port)


if __name__ == "__main__":
    main()
