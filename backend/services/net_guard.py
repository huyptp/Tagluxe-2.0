"""Shared SSRF protection utilities for outbound HTTP requests (company lookup, lead hunter)."""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import requests

_BLOCKED_HOSTS = frozenset({'localhost', 'localhost.localdomain', '127.0.0.1', '0.0.0.0', '::1', 'metadata.google.internal'})
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


def _host_allowed(host: str, allowed_hosts) -> bool:
    if not allowed_hosts:
        return True
    h = host.lower().strip('.')
    for dom in allowed_hosts:
        d = str(dom or '').lower().strip('.')
        if d and (h == d or h.endswith('.' + d)):
            return True
    return False


def is_safe_public_url(url: str, *, allowed_hosts=None) -> bool:
    """Allows only public http/https URLs whose resolved IPs are all globally routable."""
    try:
        parsed = urlsplit(str(url or '').strip())
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return False
        if parsed.username or parsed.password:
            return False
        host = parsed.hostname.lower().strip('.')
        if not host or host in _BLOCKED_HOSTS or host.endswith(('.local', '.internal', '.localhost')):
            return False
        if not _host_allowed(host, allowed_hosts):
            return False
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if port not in (80, 443):
            return False
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos[:6]:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return False
        return True
    except Exception:
        return False


def safe_request(
    method: str,
    url: str,
    *,
    session: requests.Session | None = None,
    allowed_hosts=None,
    max_redirects: int = 3,
    **kwargs,
) -> requests.Response:
    """Executes an HTTP request with SSRF validation on the initial URL and every redirect hop."""
    kwargs = dict(kwargs)
    kwargs['allow_redirects'] = False
    requester = session.request if session is not None else requests.request

    cur_url = str(url or '').strip()
    cur_method = (method or 'GET').upper()
    hops = 0
    while True:
        if not is_safe_public_url(cur_url, allowed_hosts=allowed_hosts):
            raise ValueError(f'Blocked unsafe outbound URL: {cur_url[:120]}')
        resp = requester(cur_method, cur_url, **kwargs)
        if resp.status_code in _REDIRECT_CODES and resp.headers.get('Location'):
            if hops >= max_redirects:
                resp.close()
                raise ValueError('Too many redirects')
            next_url = urljoin(cur_url, resp.headers['Location'].strip())
            resp.close()
            if resp.status_code in (301, 302, 303) and cur_method == 'POST':
                cur_method = 'GET'
                kwargs.pop('data', None)
                kwargs.pop('json', None)
            kwargs.pop('params', None)
            cur_url = next_url
            hops += 1
            continue
        return resp
