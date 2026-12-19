"""Talking to somebody else's server, at an address a hospital typed in.

That last part is the danger. This runs inside our network, so a gateway "at"
169.254.169.254 or 10.0.0.5 would have us fetch things nobody outside can reach. So: https
only, the name is looked up once and refused unless every address it has is a public one, and
the connection goes to the very address that was checked. Redirects are not followed.
"""

import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

TIMEOUT = 15
MOST_BYTES = 64 * 1024


class WireError(Exception):
    """It did not get through. `maybe` is True when it may have arrived all the same."""

    def __init__(self, message, maybe=False):
        super().__init__(message)
        self.maybe = maybe


@dataclass
class Answer:
    status: int
    text: str

    @property
    def ok(self):
        return 200 <= self.status < 300

    def json(self):
        try:
            found = json.loads(self.text)
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}


def public_address(host, port):
    """The address to connect to, or an error if any of the name's addresses is ours."""
    try:
        found = {row[4][0] for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as exc:
        raise WireError(_("There is no server called %(host)s.") % {"host": host}) from exc
    for address in found:
        if not ipaddress.ip_address(address.split("%")[0]).is_global:
            raise WireError(_("%(host)s is not a public address.") % {"host": host})
    return sorted(found, key=lambda address: ":" in address)[0]


def check_url(url):
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValidationError(_("It has to start with https:// and have no password in it."))
    return parts


class _Pinned(http.client.HTTPSConnection):
    """Connects to the address that was checked, and still asks for the name's certificate."""

    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def request(method, url, *, fields=None, text=None, headers=None):
    """Send `fields` as a form, or in the address for a GET, or `text` as JSON. Returns an `Answer`."""
    try:
        parts = check_url(url)
    except ValidationError as exc:
        raise WireError(exc.messages[0]) from exc
    port = parts.port or 443
    address = public_address(parts.hostname, port)
    path, body = parts.path or "/", None
    query, headers = parts.query, {"User-Agent": "hms/1.0", "Accept": "application/json", **(headers or {})}
    if fields and method == "GET":
        query = "&".join(filter(None, [query, urlencode(fields)]))
    elif text is not None:
        body = text.encode()
        headers["Content-Type"] = "application/json"
    elif fields is not None:
        body = urlencode(fields)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    connection = _Pinned(parts.hostname, port, address)
    started = False
    try:
        connection.connect()
        started = True
        connection.request(method, f"{path}?{query}" if query else path, body=body, headers=headers)
        answer = connection.getresponse()
        return Answer(answer.status, answer.read(MOST_BYTES).decode("utf-8", errors="replace"))
    except (OSError, http.client.HTTPException) as exc:
        raise WireError(str(exc) or type(exc).__name__, maybe=started) from exc
    finally:
        connection.close()
