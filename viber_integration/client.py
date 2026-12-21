"""Small, dependency-free adapter for the official Channels Post API."""
import hashlib
import hmac
import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ConfigurationError(Exception):
    pass


class ViberError(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


@dataclass(frozen=True, repr=False)
class ChannelConfig:
    schema: str
    token: str
    origin: str
    sender_id: str = ''

    @property
    def fingerprint(self):
        return hmac.new(self.token.encode(), f'config:{self.schema}:{self.origin}:{self.sender_id}'.encode(), hashlib.sha256).hexdigest()

    @property
    def webhook_key(self):
        return hmac.new(self.token.encode(), f'webhook:{self.schema}:{self.origin}'.encode(), hashlib.sha256).hexdigest()


def parse_config(raw, schema):
    if not schema or schema == 'public':
        raise ConfigurationError('Viber is only available in a business tenant.')
    try:
        items = json.loads(raw or '{}')
    except (ValueError, TypeError):
        raise ConfigurationError('Invalid Viber server configuration.') from None
    if not isinstance(items, dict) or not isinstance(items.get(schema), dict):
        raise ConfigurationError('Viber has not been configured for this business.')
    item = items[schema]
    token, origin, sender_id = item.get('token'), item.get('origin'), item.get('sender_id', '')
    if not isinstance(token, str) or not token or len(token) > 2048 or any(c.isspace() for c in token):
        raise ConfigurationError('Invalid Viber token configuration.')
    if any(name != schema and isinstance(value, dict) and value.get('token') == token for name, value in items.items()):
        raise ConfigurationError('The same Viber token cannot be configured for multiple businesses.')
    if not isinstance(origin, str) or not isinstance(sender_id, str) or len(sender_id) > 255:
        raise ConfigurationError('Invalid Viber origin or sender configuration.')
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
            raise ValueError
    except ValueError:
        raise ConfigurationError('Use the tenant API HTTPS origin, without an API path.') from None
    if any(c.isspace() for c in origin):
        raise ConfigurationError('Invalid Viber API origin.')
    return ChannelConfig(schema, token, origin.rstrip('/'), sender_id)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_viber(config, action, fields=None):
    if action not in {'get_account_info', 'set_webhook', 'post'}:
        raise ValueError('Unsupported channel action')
    payload = {**(fields or {}), 'auth_token': config.token}
    req = Request(f'https://chatapi.viber.com/pa/{action}', data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers={'Content-Type':'application/json'}, method='POST')
    # Never follow redirects with credentials. TLS verification is the default.
    try:
        with build_opener(NoRedirect()).open(req, timeout=10) as response:
            data = response.read(65537)
        if len(data) > 65536:
            raise ValueError
        result = json.loads(data)
        if not isinstance(result, dict) or type(result.get('status')) is not int:
            raise ValueError
    except (URLError, TimeoutError, OSError, ValueError, UnicodeError, HTTPError):
        raise ViberError('No confirmed response from Viber. Check the channel before trying again.', uncertain=True) from None
    if result['status'] != 0:
        # Do not echo an upstream response or token into logs or to a client.
        raise ViberError(f'Viber rejected the request (status {result["status"]}).')
    return result


def account_info(config):
    info = call_viber(config, 'get_account_info')
    # Accept both the documented Channels API fields and the live id/name response.
    channel_id = info.get('Id') or info.get('id')
    name = info.get('chat_hostname') or info.get('name')
    if not isinstance(channel_id, str) or not channel_id or not isinstance(name, str) or not name or len(channel_id)>255 or len(name)>255:
        raise ViberError('Viber did not return valid channel information.')
    members = info.get('members')
    senders = sorted({m['id'] for m in members if isinstance(m,dict) and m.get('role') == 'superadmin'
                      and isinstance(m.get('id'),str) and 0 < len(m['id']) <= 255}) if isinstance(members,list) else []
    if not senders or (config.sender_id and config.sender_id not in senders):
        raise ViberError('No matching channel super admin was found.')
    return {'channel_id': channel_id, 'channel_name': name, 'sender_id': config.sender_id or senders[0]}
