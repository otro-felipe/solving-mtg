"""Use Playmat's existing OAuth consent for an interactive CLI upload."""

from base64 import urlsafe_b64encode
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener
import webbrowser

from .upload import _NoRedirect, _origin


SCOPES = ("library", "tournaments:manage")


def _exchange(origin, path, body, *, form=False):
    media = "application/x-www-form-urlencoded" if form else "application/json"
    encoded = (urlencode(body) if form else json.dumps(body)).encode()
    request = Request(origin + path, method="POST", data=encoded, headers={
        "Content-Type": media, "Accept": "application/json",
    })
    try:
        with build_opener(_NoRedirect()).open(request, timeout=20) as response:
            data = json.loads(response.read(64 * 1024))
    except HTTPError as error:
        status = error.code
        error.close()
        raise ValueError(f"Playmat rechazó la autorización (HTTP {status}).") from None
    except (URLError, TimeoutError, ValueError):
        raise ValueError("No se pudo completar la autorización con Playmat.") from None
    if not isinstance(data, dict):
        raise ValueError("Playmat devolvió una autorización inválida.")
    return data


class _Session:
    def __init__(self, origin, client_id):
        self.origin = origin
        self.client_id = client_id
        self.lock = Lock()

    def set_token(self, response):
        scopes = response.get("scope")
        if not isinstance(scopes, str) or not set(SCOPES).issubset(scopes.split()):
            raise ValueError("Autoriza biblioteca y administración de torneos en la conexión de cuenta.")
        access = response.get("access_token")
        expires = response.get("expires_in")
        if not isinstance(access, str) or not access or type(expires) is not int or expires <= 0:
            raise ValueError("Playmat devolvió una autorización incompleta.")
        self.access = access
        self.expires = time.monotonic() + expires
        self.refresh = response.get("refresh_token")

    def __call__(self):
        with self.lock:
            if self.refresh and self.expires - time.monotonic() < 30:
                self.set_token(_exchange(self.origin, "/oauth/token", {
                    "grant_type": "refresh_token", "refresh_token": self.refresh, "client_id": self.client_id,
                    "resource": self.origin + "/mcp",
                }, form=True))
            if self.expires <= time.monotonic():
                raise ValueError("La autorización de Playmat venció. Repite la carga.")
            return self.access


def browser_access_token(origin, *, open_browser=webbrowser.open, timeout=600):
    origin = _origin(origin)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    outcome = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def do_GET(self):
            parsed = urlsplit(self.path)
            fields = parse_qs(parsed.query, max_num_fields=12)
            valid = (parsed.path == "/callback" and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                     and fields.get("state") == [state] and fields.get("iss") == [origin])
            code = fields.get("code", [])
            if valid:
                if len(code) == 1 and "error" not in fields:
                    outcome.update(code=code[0])
                else:
                    outcome.update(denied=True)
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            page = "Vuelve a la terminal para continuar." if valid else "Solicitud inválida."
            self.wfile.write(page.encode())

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        registered = _exchange(origin, "/oauth/register", {
            "client_name": "Solving MTG local upload", "redirect_uris": [redirect],
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "scope": " ".join(SCOPES),
        })
        client_id = registered.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ValueError("Playmat no pudo registrar el cliente de carga.")
        authorization = origin + "/oauth/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "scope": " ".join(SCOPES),
            "resource": origin + "/mcp", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        })
        if not open_browser(authorization):
            raise ValueError("No se pudo abrir el navegador para autorizar Playmat.")
        deadline = time.monotonic() + timeout
        while not outcome and (remaining := deadline - time.monotonic()) > 0:
            server.timeout = min(remaining, 1.0)
            server.handle_request()
    if not outcome.get("code"):
        raise ValueError("La autorización de Playmat se canceló o venció.")
    session = _Session(origin, client_id)
    session.set_token(_exchange(origin, "/oauth/token", {
        "grant_type": "authorization_code", "code": outcome["code"], "client_id": client_id,
        "redirect_uri": redirect, "code_verifier": verifier, "resource": origin + "/mcp",
    }, form=True))
    return session
