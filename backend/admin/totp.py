"""Stdlib RFC 6238 TOTP 2FA & hashed recovery codes for TAGLUXE owner admin account."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
from urllib.parse import quote

from backend.database import db
from backend.models import SiteSetting
from backend.time_utils import vietnam_now

OWNER_TOTP_KEY = '_owner_totp_config'
_RECOVERY_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _normalize_secret(secret: str) -> str:
    return re.sub(r'[^A-Z2-7]', '', (secret or '').upper())


def generate_totp_secret() -> str:
    """Generates a 160-bit Base32 TOTP secret (RFC 6238 / Google Authenticator compatible)."""
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii').rstrip('=')


def totp_code(secret: str, step: int, digits: int = 6) -> str:
    clean = _normalize_secret(secret)
    pad = '=' * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad, casefold=True)
    msg = struct.pack('>Q', int(step))
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10 ** digits)).zfill(digits)


def verify_totp_code(secret: str, code: str, *, last_step: int | None = None, window: int = 1, period: int = 30) -> tuple[bool, int | None]:
    """Verifies a 6-digit TOTP code with ±1 time-step skew and replay protection."""
    clean_code = re.sub(r'\s+', '', str(code or ''))
    if not re.fullmatch(r'\d{6}', clean_code):
        return False, None
    clean_secret = _normalize_secret(secret)
    if len(clean_secret) < 16:
        return False, None
    now_step = int(time.time()) // period
    for delta in range(-window, window + 1):
        step = now_step + delta
        if last_step is not None and step <= int(last_step):
            continue
        expected = totp_code(clean_secret, step)
        if secrets.compare_digest(clean_code.encode('ascii'), expected.encode('ascii')):
            return True, step
    return False, None


def generate_recovery_codes(count: int = 8) -> list[str]:
    codes = []
    for _ in range(count):
        part1 = ''.join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        part2 = ''.join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
        codes.append(f'{part1}-{part2}')
    return codes


def _normalize_recovery_code(code: str) -> str:
    return re.sub(r'[^A-Z0-9]', '', str(code or '').upper())


def hash_recovery_code(code: str) -> str:
    norm = _normalize_recovery_code(code)
    salt = secrets.token_hex(12)
    digest = hashlib.sha256(f'{salt}:{norm}'.encode('utf-8')).hexdigest()
    return f'{salt}${digest}'


def verify_and_consume_recovery_code(hashes: list[str], supplied: str) -> tuple[bool, list[str]]:
    norm = _normalize_recovery_code(supplied)
    if len(norm) < 8:
        return False, list(hashes or [])
    remaining = []
    matched = False
    for entry in (hashes or []):
        if not matched and isinstance(entry, str) and '$' in entry:
            salt, expected_hex = entry.split('$', 1)
            actual_hex = hashlib.sha256(f'{salt}:{norm}'.encode('utf-8')).hexdigest()
            if secrets.compare_digest(actual_hex.encode('ascii'), expected_hex.encode('ascii')):
                matched = True
                continue
        remaining.append(entry)
    return matched, remaining


def build_otpauth_uri(secret: str, username: str, issuer: str = 'TAGLUXE Admin') -> str:
    label = f'{issuer}:{username}'
    return (
        f'otpauth://totp/{quote(label, safe="")}'
        f'?secret={_normalize_secret(secret)}'
        f'&issuer={quote(issuer, safe="")}'
        f'&algorithm=SHA1&digits=6&period=30'
    )


def totp_qr_svg(uri: str) -> str:
    """Renders an inline SVG QR code using the already-installed qrcode library (zero CDN)."""
    try:
        from backend.services.billing import qr_svg
        raw = qr_svg(uri)
        return raw.decode('utf-8') if isinstance(raw, bytes) else str(raw)
    except Exception:
        return ''


def _read_owner_totp_row() -> dict:
    row = db.session.get(SiteSetting, OWNER_TOTP_KEY)
    if not row or not row.value_json:
        return {'enabled': False, 'secret': '', 'recovery_hashes': [], 'last_step': None, 'enabled_at': ''}
    try:
        data = json.loads(row.value_json)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {'enabled': False, 'secret': '', 'recovery_hashes': [], 'last_step': None, 'enabled_at': ''}


def _write_owner_totp_row(cfg: dict) -> None:
    row = db.session.get(SiteSetting, OWNER_TOTP_KEY)
    payload = json.dumps(cfg, ensure_ascii=False)
    if row is None:
        db.session.add(SiteSetting(key=OWNER_TOTP_KEY, value_json=payload))
    else:
        row.value_json = payload
    db.session.commit()


def is_owner_totp_disabled_by_env() -> bool:
    return (os.environ.get('ADMIN_DISABLE_OWNER_2FA') or '').strip().lower() in ('1', 'true', 'yes')


def get_owner_totp_status() -> dict:
    """Returns safe non-secret metadata for rendering Owner 2FA settings."""
    if is_owner_totp_disabled_by_env():
        return {'enabled': False, 'source': 'env_disabled', 'recovery_remaining': 0, 'enabled_at': ''}
    env_secret = _normalize_secret(os.environ.get('ADMIN_OWNER_TOTP_SECRET', ''))
    if len(env_secret) >= 16:
        return {'enabled': True, 'source': 'env', 'recovery_remaining': 0, 'enabled_at': ''}
    cfg = _read_owner_totp_row()
    enabled = bool(cfg.get('enabled')) and len(_normalize_secret(cfg.get('secret', ''))) >= 16
    return {
        'enabled': enabled,
        'source': 'db' if enabled else 'none',
        'recovery_remaining': len(cfg.get('recovery_hashes') or []) if enabled else 0,
        'enabled_at': cfg.get('enabled_at') or '',
    }


def is_owner_totp_enabled() -> bool:
    return get_owner_totp_status()['enabled']


def enable_owner_totp(secret: str, verify_code: str) -> tuple[bool, list[str], str]:
    """Confirms a pending TOTP secret with a live 6-digit code and activates 2FA."""
    ok, step = verify_totp_code(secret, verify_code)
    if not ok:
        return False, [], 'Mã xác thực 6 chữ số chưa đúng hoặc đã hết hạn.'
    codes = generate_recovery_codes(8)
    cfg = {
        'enabled': True,
        'secret': _normalize_secret(secret),
        'recovery_hashes': [hash_recovery_code(c) for c in codes],
        'last_step': step,
        'enabled_at': vietnam_now().strftime('%d/%m/%Y %H:%M'),
    }
    _write_owner_totp_row(cfg)
    return True, codes, ''


def disable_owner_totp() -> None:
    cfg = {'enabled': False, 'secret': '', 'recovery_hashes': [], 'last_step': None, 'enabled_at': ''}
    _write_owner_totp_row(cfg)


def verify_owner_2fa(code: str) -> tuple[bool, str]:
    """Verifies owner login 2FA via 6-digit TOTP (with replay guard) or 1 recovery code."""
    if is_owner_totp_disabled_by_env():
        return True, 'bypass_env'
    env_secret = _normalize_secret(os.environ.get('ADMIN_OWNER_TOTP_SECRET', ''))
    if len(env_secret) >= 16:
        cfg = _read_owner_totp_row()
        ok, step = verify_totp_code(env_secret, code, last_step=cfg.get('last_step'))
        if ok:
            cfg['last_step'] = step
            _write_owner_totp_row(cfg)
            return True, 'totp'
        return False, ''

    cfg = _read_owner_totp_row()
    if not cfg.get('enabled') or not cfg.get('secret'):
        return True, 'not_enabled'

    ok, step = verify_totp_code(cfg['secret'], code, last_step=cfg.get('last_step'))
    if ok:
        cfg['last_step'] = step
        _write_owner_totp_row(cfg)
        return True, 'totp'

    rec_ok, remaining = verify_and_consume_recovery_code(cfg.get('recovery_hashes') or [], code)
    if rec_ok:
        cfg['recovery_hashes'] = remaining
        _write_owner_totp_row(cfg)
        return True, 'recovery'

    return False, ''
