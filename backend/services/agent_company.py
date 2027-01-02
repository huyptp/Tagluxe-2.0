"""TAGLUXE AI Revenue Company Engine — Hybrid Gemini API + Rule Playbook, Auto-Quote, Lead Hunter, CSKH & Margin Ops."""
import json
import logging
import os
import re
import secrets
import smtplib
import uuid
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend.database import db
from backend.models import (
    AgentActionLog,
    AuditLog,
    CustomerOrder,
    CustomerProfile,
    OutboundProspect,
    PriceTier,
    Quote,
    QuoteAdminState,
    SiteSetting,
)
from backend.services.billing import payment_reference, payment_settings
from backend.services.data_service import calculate_product_price, create_quote_with_idempotency
from backend.services.settings_storage import read_setting
from backend.security import generate_canonical_hash
from backend.time_utils import vietnam_now
from backend.validators import normalize_phone
from backend.admin.order_services import (
    PRODUCT_TYPES,
    batch_label,
    default_batch_key,
    ensure_default_supplier_tiers,
    generate_order_id,
    infer_product_type,
    lookup_supplier_tier_price,
    month_batches,
    recalculate_batch_costs,
    resolve_order_accessories,
)
from backend.admin.workspace_services import CLOSED_STATUSES, local_today

logger = logging.getLogger(__name__)

COMPANY_SETTINGS_KEY = 'agent_company_config'
AGENT_TOKEN_KEY = '_agent_company_token'

GEMINI_MODEL_CATALOG = [
    {
        'id': 'gemini-helium',
        'label': 'Gemini Helium — Mới nhất 12/2026 · Thông minh vượt trội (Miễn phí & Trả phí)',
        'tier': 'free_and_paid',
        'thinking_levels': ('minimal', 'low', 'medium', 'high', 'xhigh'),
    },
    {
        'id': 'gemini-4-neon',
        'label': 'Gemini 4 Neon — Tư duy cận đỉnh & tốc độ cao (Gói trả phí AI Studio)',
        'tier': 'paid',
        'thinking_levels': ('low', 'medium', 'high', 'xhigh'),
    },
    {
        'id': 'gemini-4-carbon',
        'label': 'Gemini 4 Carbon — Suy luận sâu nhất dòng Gemini 4 (Gói trả phí AI Studio)',
        'tier': 'paid',
        'thinking_levels': ('low', 'medium', 'high'),
    },
    {
        'id': 'gemini-3.8-flash',
        'label': 'Gemini 3.8 Flash — Ổn định cho tác vụ doanh nghiệp (Gói trả phí AI Studio)',
        'tier': 'paid',
        'thinking_levels': ('low', 'medium', 'high'),
    },
    {
        'id': 'gemini-3.5-flash-lite',
        'label': 'Gemini 3.5 Flash-Lite — Siêu nhanh & tiết kiệm (Miễn phí & Trả phí)',
        'tier': 'free_and_paid',
        'thinking_levels': ('minimal', 'low', 'medium', 'high'),
    },
]
ALLOWED_GEMINI_MODELS = {m['id'] for m in GEMINI_MODEL_CATALOG}
FREE_TIER_GEMINI_MODELS = {m['id'] for m in GEMINI_MODEL_CATALOG if m['tier'] == 'free_and_paid'}
LEGACY_GEMINI_MODEL_MAP = {
    'gemini-2.5-flash': 'gemini-helium',
    'gemini-2.5-pro': 'gemini-helium',
    'gemini-2.0-flash': 'gemini-helium',
    'gemini-2.0-flash-lite': 'gemini-3.5-flash-lite',
    'gemini-4-hydrogen': 'gemini-helium',
    'gemini-4-argon': 'gemini-4-carbon',
    'gemini-3.7-flash': 'gemini-3.8-flash',
}
DEFAULT_GEMINI_MODEL = 'gemini-helium'


def normalize_gemini_model(model_name: str) -> str:
    """Upgrades retired/legacy Gemini 2.x/Hydrogen model IDs to current Gemini Helium / Gemini 4."""
    clean = str(model_name or '').strip()
    if clean in ALLOWED_GEMINI_MODELS:
        return clean
    if clean in LEGACY_GEMINI_MODEL_MAP:
        return LEGACY_GEMINI_MODEL_MAP[clean]
    return DEFAULT_GEMINI_MODEL


DEFAULT_COMPANY_CONFIG = {
    'company_enabled': True,
    'monthly_revenue_target': 50_000_000,
    'max_auto_order_value': 15_000_000,
    'max_auto_discount_pct': 5,
    'min_gross_margin_pct': 25,
    'auto_create_quotes': True,
    'auto_update_status': True,
    'auto_recalc_batches': True,
    'auto_send_email': True,
    'auto_hunt_prospects': True,
    'require_outreach_approval': True,
    'max_daily_outreach_emails': 15,
    'max_daily_prospects_discovered': 8,
    'min_lead_score': 65,
    'min_event_lead_days': 10,
    'hotline_phone': '0343 019 097',
    'secondary_hotline': '0355 314 012',
    'gemini_model': DEFAULT_GEMINI_MODEL,
    'gemini_thinking_level': 'medium',
}

AGENT_ROLES = {
    'ceo': {
        'name': 'CEO · Giám đốc Doanh thu',
        'short': 'CEO Doanh thu',
        'mission': 'Giữ mục tiêu tối thượng là doanh thu, theo dõi tỷ lệ chốt đơn, duyệt ngoại lệ và điều phối toàn bộ 5 phòng ban AI.',
        'authority': 'Toàn quyền tổng hợp số liệu, lập mục tiêu ngày/tuần và điều phối Săn khách · Sale · CSKH · Xưởng.',
        'skill': 'tagluxe-ceo-revenue',
    },
    'hunter': {
        'name': 'Chuyên viên Săn Khách (Agent Reach)',
        'short': 'Săn khách MXH',
        'mission': 'Dùng Agent Reach & bộ lọc chất lượng tìm doanh nghiệp, trường học, bệnh viện tư nhân và sự kiện SẮP DIỄN RA (≥ 10 ngày tới) có khả năng mua thật, soạn email ngắn gọn kèm ảnh sản phẩm.',
        'authority': 'Chỉ nạp khách đạt điểm mua ≥ ngưỡng trong giới hạn ngày (chặn sự kiện cũ, cơ quan nhà nước & đối thủ) và chờ chủ shop duyệt trước khi gửi.',
        'skill': 'tagluxe-lead-hunter',
    },
    'sales': {
        'name': 'Trưởng phòng Sale & Tạo Báo Giá',
        'short': 'Sale & Báo giá',
        'mission': 'Chấm điểm lead nóng, tự tạo báo giá chuẩn theo bảng giá thật kèm gợi ý bậc số lượng tiết kiệm và gửi kịch bản chốt đơn Zalo/Email.',
        'authority': 'Tự tạo báo giá, tự gợi ý bậc số lượng tối ưu, tự nâng trạng thái tư vấn & gửi email trong ngưỡng an toàn.',
        'skill': 'tagluxe-sales-closer',
    },
    'cskh': {
        'name': 'Chuyên viên CSKH & Tái Đặt Hàng',
        'short': 'CSKH & Tái đặt',
        'mission': 'Không để lọt khách quá hạn chăm sóc, bám đuổi báo giá mở theo nhịp 1–3–7 ngày và gọi lại khách cũ sau 30–120 ngày.',
        'authority': 'Tự đặt lịch chăm sóc, soạn tin nhắn bám đuổi/tái đặt hàng và cập nhật ghi chú CRM.',
        'skill': 'tagluxe-cskh-retention',
    },
    'ops': {
        'name': 'Quản lý Xưởng & Bảo Vệ Biên Lãi',
        'short': 'Xưởng & Biên lãi',
        'mission': 'Gom cụm tuần (1–8, 9–16, 17–24, 25–cuối), giữ biên lãi gộp ≥ ngưỡng, cảnh báo thiếu mockup và chuẩn bị quyết toán NCC.',
        'authority': 'Tự tính lại đơn giá nhập cụm (đơn không khóa tay) và cảnh báo biên lãi thấp trước sản xuất.',
        'skill': 'tagluxe-ops-margin',
    },
}


# ---------------------------------------------------------------------------
# Configuration, Token Auth, Email Transport & Gemini Hybrid AI Brain
# ---------------------------------------------------------------------------

def get_email_transport_status() -> dict:
    """Checks server-side email transports, preferring HTTPS-443 APIs (never blocked on Render Free)."""
    brevo_key = (os.environ.get('BREVO_API_KEY') or '').strip()
    if brevo_key:
        sender = (os.environ.get('BREVO_FROM') or os.environ.get('SMTP_USER') or 'Dhuy5585@gmail.com').strip()
        return {
            'configured': True,
            'provider': 'brevo',
            'host': 'api.brevo.com',
            'port': 443,
            'sender': sender,
        }
    resend_key = (os.environ.get('RESEND_API_KEY') or '').strip()
    resend_from = (os.environ.get('RESEND_FROM') or '').strip()
    if resend_key and resend_from:
        return {
            'configured': True,
            'provider': 'resend',
            'host': 'api.resend.com',
            'port': 443,
            'sender': resend_from,
        }
    mail_webhook = (os.environ.get('OUTREACH_MAIL_WEBHOOK_URL') or '').strip()
    if mail_webhook:
        sender = (os.environ.get('SMTP_USER') or 'Dhuy5585@gmail.com').strip()
        return {
            'configured': True,
            'provider': 'apps_script',
            'host': 'script.google.com',
            'port': 443,
            'sender': sender,
        }
    smtp_user = (os.environ.get('SMTP_USER') or '').strip()
    smtp_pass = re.sub(r'\s+', '', os.environ.get('SMTP_PASS') or '')
    if smtp_user and smtp_pass:
        host = (os.environ.get('SMTP_HOST') or 'smtp.gmail.com').strip()
        port_raw = (os.environ.get('SMTP_PORT') or '465').strip()
        try:
            port = int(port_raw)
        except ValueError:
            port = 465
        sender = (os.environ.get('SMTP_FROM') or smtp_user).strip()
        return {
            'configured': True,
            'provider': 'smtp',
            'host': host,
            'port': port,
            'sender': sender,
        }
    return {'configured': False, 'provider': 'none', 'host': '', 'port': 0, 'sender': ''}


def get_company_config() -> dict:
    raw = read_setting(COMPANY_SETTINGS_KEY)
    cfg = dict(DEFAULT_COMPANY_CONFIG)
    if isinstance(raw, dict):
        for k, default_val in DEFAULT_COMPANY_CONFIG.items():
            if k not in raw:
                continue
            val = raw[k]
            if isinstance(default_val, bool):
                cfg[k] = bool(val)
            elif isinstance(default_val, int):
                try:
                    cfg[k] = max(0, int(val))
                except (TypeError, ValueError):
                    pass
            elif isinstance(default_val, str) and isinstance(val, str) and val.strip():
                cfg[k] = val.strip()[:80]
    cfg['gemini_model'] = normalize_gemini_model(cfg.get('gemini_model'))
    if cfg.get('gemini_thinking_level') not in ('low', 'medium', 'high'):
        cfg['gemini_thinking_level'] = 'medium'
    cfg['gemini_configured'] = bool((os.environ.get('GEMINI_API_KEY') or '').strip())
    cfg['email_transport'] = get_email_transport_status()
    return cfg


def save_company_config(data: dict) -> dict:
    cur = get_company_config()
    cur.pop('gemini_configured', None)
    cur.pop('email_transport', None)

    def _int_val(key, min_v, max_v):
        if key in data:
            raw = str(data.get(key) or '').replace('.', '').replace(',', '').strip()
            try:
                cur[key] = max(min_v, min(max_v, int(raw)))
            except ValueError:
                pass

    _int_val('monthly_revenue_target', 1_000_000, 10_000_000_000)
    _int_val('max_auto_order_value', 500_000, 1_000_000_000)
    _int_val('max_auto_discount_pct', 0, 30)
    _int_val('min_gross_margin_pct', 5, 80)
    _int_val('max_daily_outreach_emails', 1, 100)
    _int_val('max_daily_prospects_discovered', 1, 30)
    _int_val('min_lead_score', 40, 95)
    _int_val('min_event_lead_days', 3, 60)

    for bkey in (
        'company_enabled',
        'auto_create_quotes',
        'auto_update_status',
        'auto_recalc_batches',
        'auto_send_email',
        'auto_hunt_prospects',
        'require_outreach_approval',
    ):
        if bkey in data:
            v = data.get(bkey)
            cur[bkey] = (v is True or str(v).lower() in ('1', 'true', 'on', 'yes'))

    for skey in ('hotline_phone', 'secondary_hotline'):
        if skey in data:
            cleaned_phone = re.sub(r'[^0-9 .+\-]', '', str(data.get(skey) or '').strip())[:30]
            if cleaned_phone or skey == 'secondary_hotline':
                cur[skey] = cleaned_phone

    model_name = (data.get('gemini_model') or '').strip()
    if model_name:
        cur['gemini_model'] = normalize_gemini_model(model_name)

    thinking_lvl = (data.get('gemini_thinking_level') or '').strip().lower()
    if thinking_lvl in ('low', 'medium', 'high'):
        cur['gemini_thinking_level'] = thinking_lvl

    row = db.session.get(SiteSetting, COMPANY_SETTINGS_KEY)
    if row is None:
        row = SiteSetting(key=COMPANY_SETTINGS_KEY)
        db.session.add(row)
    row.value_json = json.dumps(cur, ensure_ascii=False)
    db.session.commit()
    return get_company_config()


import hashlib as _hashlib

AGENT_TOKENS_V2_KEY = '_agent_company_tokens_v2'
AGENT_TOKEN_SCOPES = ('read', 'sales', 'ops', 'outreach')
AGENT_SCOPE_LABELS = {
    'read': 'Đọc dữ liệu & PDF',
    'sales': 'Sale & báo giá',
    'ops': 'Vận hành & đơn xưởng',
    'outreach': 'Săn khách & email',
}
_SCOPED_ENV_MAP = (
    ('TAGLUXE_AGENT_TOKEN_READ', ('read',)),
    ('TAGLUXE_AGENT_TOKEN_SALES', ('read', 'sales')),
    ('TAGLUXE_AGENT_TOKEN_OPS', ('read', 'ops')),
    ('TAGLUXE_AGENT_TOKEN_OUTREACH', ('read', 'outreach')),
)


def _hash_agent_token(raw_token: str) -> str:
    return _hashlib.sha256((raw_token or '').encode('utf-8')).hexdigest()


def _mask_token_preview(raw_token: str) -> str:
    tok = (raw_token or '').strip()
    if len(tok) <= 12:
        return '****'
    return f'{tok[:10]}…{tok[-4:]}'


def _normalize_scopes(scopes) -> list[str]:
    if isinstance(scopes, str):
        scopes = [s.strip().lower() for s in scopes.split(',') if s.strip()]
    clean = [s for s in (scopes or []) if s in AGENT_TOKEN_SCOPES]
    return list(dict.fromkeys(clean)) or ['read']


def _save_tokens_v2(entries: list[dict]) -> None:
    payload = json.dumps(entries, ensure_ascii=False)
    row = db.session.get(SiteSetting, AGENT_TOKENS_V2_KEY)
    if row is None:
        db.session.add(SiteSetting(key=AGENT_TOKENS_V2_KEY, value_json=payload))
    else:
        row.value_json = payload
    db.session.commit()


def _load_hashed_tokens_v2() -> list[dict]:
    """Loads hashed DB tokens and transparently migrates/wipes any legacy plaintext DB token."""
    entries = []
    row_v2 = db.session.get(SiteSetting, AGENT_TOKENS_V2_KEY)
    if row_v2 and (row_v2.value_json or '').strip():
        try:
            parsed = json.loads(row_v2.value_json)
            if isinstance(parsed, list):
                entries = [e for e in parsed if isinstance(e, dict) and e.get('sha256')]
        except Exception:
            entries = []

    legacy_row = db.session.get(SiteSetting, AGENT_TOKEN_KEY)
    legacy_raw = (legacy_row.value_json or '').strip() if legacy_row else ''
    if legacy_raw:
        legacy_hash = _hash_agent_token(legacy_raw)
        if not any(e.get('sha256') == legacy_hash for e in entries):
            entries.append({
                'id': 'legacy-' + secrets.token_hex(4),
                'label': 'Token cũ (đã băm SHA-256)',
                'prefix': _mask_token_preview(legacy_raw),
                'sha256': legacy_hash,
                'scopes': list(AGENT_TOKEN_SCOPES),
                'created_at': vietnam_now().strftime('%d/%m/%Y %H:%M'),
                'last_used_at': '',
            })
        try:
            db.session.delete(legacy_row)
            _save_tokens_v2(entries)
        except Exception:
            db.session.rollback()
    return entries


def create_scoped_agent_token(label: str, scopes) -> tuple[str, dict]:
    """Creates a scoped bearer token; stores ONLY its SHA-256 digest in DB and returns plaintext ONCE."""
    entries = _load_hashed_tokens_v2()
    if len(entries) >= 20:
        raise ValueError('Tối đa 20 API token. Hãy thu hồi token cũ trước khi tạo mới.')
    clean_label = (label or 'Agent Token').strip()[:80] or 'Agent Token'
    clean_scopes = _normalize_scopes(scopes)
    raw = 'tlx_ag_' + secrets.token_urlsafe(36)
    meta = {
        'id': secrets.token_hex(6),
        'label': clean_label,
        'prefix': _mask_token_preview(raw),
        'sha256': _hash_agent_token(raw),
        'scopes': clean_scopes,
        'created_at': vietnam_now().strftime('%d/%m/%Y %H:%M'),
        'last_used_at': '',
    }
    entries.insert(0, meta)
    _save_tokens_v2(entries)
    return raw, {k: v for k, v in meta.items() if k != 'sha256'}


def revoke_agent_token(token_id: str) -> bool:
    entries = _load_hashed_tokens_v2()
    kept = [e for e in entries if e.get('id') != token_id]
    if len(kept) == len(entries):
        return False
    _save_tokens_v2(kept)
    return True


def list_agent_tokens_safe() -> dict:
    """Returns masked metadata for env & DB tokens — NEVER returns raw secrets or hashes."""
    env_tokens = []
    main_env = (os.environ.get('TAGLUXE_AGENT_TOKEN') or '').strip()
    if main_env:
        env_scopes = _normalize_scopes(os.environ.get('TAGLUXE_AGENT_TOKEN_SCOPES') or list(AGENT_TOKEN_SCOPES))
        env_tokens.append({
            'env_var': 'TAGLUXE_AGENT_TOKEN',
            'prefix': _mask_token_preview(main_env),
            'scopes': env_scopes,
        })
    for var_name, scopes in _SCOPED_ENV_MAP:
        val = (os.environ.get(var_name) or '').strip()
        if val:
            env_tokens.append({
                'env_var': var_name,
                'prefix': _mask_token_preview(val),
                'scopes': list(scopes),
            })
    db_tokens = [
        {
            'id': e.get('id', ''),
            'label': e.get('label', 'Agent Token'),
            'prefix': e.get('prefix', 'tlx_ag_…'),
            'scopes': list(e.get('scopes') or []),
            'created_at': e.get('created_at', ''),
            'last_used_at': e.get('last_used_at', ''),
        }
        for e in _load_hashed_tokens_v2()
    ]
    return {'env_tokens': env_tokens, 'db_tokens': db_tokens}


def get_or_create_agent_token() -> str:
    """Deprecated plaintext accessor kept only as masked summary; never returns raw DB secret."""
    info = list_agent_tokens_safe()
    if info['env_tokens']:
        return info['env_tokens'][0]['prefix']
    if info['db_tokens']:
        return info['db_tokens'][0]['prefix']
    return ''


def rotate_agent_token() -> str:
    """Revokes all DB-stored agent tokens and mints a fresh hashed token (returned ONCE)."""
    _save_tokens_v2([])
    legacy_row = db.session.get(SiteSetting, AGENT_TOKEN_KEY)
    if legacy_row is not None:
        db.session.delete(legacy_row)
        db.session.commit()
    raw, _meta = create_scoped_agent_token('Master Token (xoay vòng)', list(AGENT_TOKEN_SCOPES))
    return raw


def authorize_agent_request(auth_header: str, required_scope: str | None = None) -> tuple[bool, bool, dict]:
    """Validates Bearer token via constant-time hash comparison and checks scope.
    Returns (authenticated, scope_allowed, metadata).
    """
    if not auth_header or len(auth_header) > 512 or not auth_header.startswith('Bearer '):
        return False, False, {}
    supplied = auth_header[7:].strip()
    if not supplied:
        return False, False, {}
    supplied_hash = _hash_agent_token(supplied)

    # 1. Scoped environment tokens
    for var_name, scopes in _SCOPED_ENV_MAP:
        env_val = (os.environ.get(var_name) or '').strip()
        if env_val and secrets.compare_digest(supplied_hash, _hash_agent_token(env_val)):
            allowed = (required_scope is None) or (required_scope in scopes)
            return True, allowed, {'source': var_name, 'scopes': list(scopes)}

    # 2. Primary environment token (optionally scope-restricted via TAGLUXE_AGENT_TOKEN_SCOPES)
    main_env = (os.environ.get('TAGLUXE_AGENT_TOKEN') or '').strip()
    if main_env and secrets.compare_digest(supplied_hash, _hash_agent_token(main_env)):
        env_scopes = _normalize_scopes(os.environ.get('TAGLUXE_AGENT_TOKEN_SCOPES') or list(AGENT_TOKEN_SCOPES))
        allowed = (required_scope is None) or (required_scope in env_scopes)
        return True, allowed, {'source': 'TAGLUXE_AGENT_TOKEN', 'scopes': env_scopes}

    # 3. SHA-256 hashed DB tokens
    entries = _load_hashed_tokens_v2()
    for entry in entries:
        stored_hash = str(entry.get('sha256') or '')
        if stored_hash and secrets.compare_digest(supplied_hash, stored_hash):
            tok_scopes = list(entry.get('scopes') or [])
            allowed = (required_scope is None) or (required_scope in tok_scopes)
            now_hour = vietnam_now().strftime('%d/%m/%Y %H:00')
            if allowed and entry.get('last_used_at') != now_hour:
                entry['last_used_at'] = now_hour
                try:
                    _save_tokens_v2(entries)
                except Exception:
                    db.session.rollback()
            return True, allowed, {'source': f"db:{entry.get('id', '')}", 'scopes': tok_scopes}

    return False, False, {}


def verify_agent_token(auth_header: str, required_scope: str | None = None) -> bool:
    authed, allowed, _ = authorize_agent_request(auth_header, required_scope=required_scope)
    return authed and allowed


def _build_gemini_payload(
    system_prompt: str,
    user_prompt: str,
    *,
    thinking_level: str = 'medium',
    max_output_tokens: int = 4096,
    response_mime_type: str = '',
) -> dict:
    """Builds a Gemini Helium / Gemini 4 / Gemini 3 compliant generateContent payload."""
    level = thinking_level if thinking_level in ('low', 'medium', 'high') else 'medium'
    gen_cfg = {
        'maxOutputTokens': max(512, min(16384, int(max_output_tokens or 4096))),
        'thinkingConfig': {'thinkingLevel': level},
    }
    if response_mime_type:
        gen_cfg['responseMimeType'] = response_mime_type
    return {
        'system_instruction': {'parts': [{'text': system_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
        'generationConfig': gen_cfg,
    }


def _extract_gemini_text(body: dict) -> str:
    """Extracts final visible answer text while excluding internal thought summary parts."""
    candidates = body.get('candidates') if isinstance(body, dict) else None
    if not candidates or not isinstance(candidates, list):
        return ''
    parts = (candidates[0].get('content') or {}).get('parts') or []
    visible = [
        p.get('text', '')
        for p in parts
        if isinstance(p, dict) and not p.get('thought') and p.get('text')
    ]
    return ''.join(visible).strip()


def _call_gemini_text(
    system_prompt: str,
    user_prompt: str,
    cfg: dict = None,
    *,
    thinking_level: str = None,
    max_output_tokens: int = 4096,
    response_mime_type: str = '',
    model_override: str = '',
    return_error: bool = False,
):
    """Calls Gemini REST API (Helium / Gemini 4 / Gemini 3) if GEMINI_API_KEY is configured.

    Returns (text, 'gemini:<model>') on success or (None, 'rule') on fallback.
    When return_error=True, returns (text_or_none, engine_or_model, error_message).
    """
    api_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not api_key:
        return (None, 'rule', 'Chưa cấu hình biến môi trường GEMINI_API_KEY trên Render.') if return_error else (None, 'rule')

    cfg = cfg or get_company_config()
    requested_model = normalize_gemini_model(model_override or cfg.get('gemini_model'))
    eff_thinking = (thinking_level or cfg.get('gemini_thinking_level') or 'medium').strip().lower()
    if eff_thinking not in ('low', 'medium', 'high'):
        eff_thinking = 'medium'

    models_to_try = [requested_model]
    if requested_model != DEFAULT_GEMINI_MODEL:
        # Auto-fallback to Gemini Helium (Free & Paid) if Paid-only model rejects Free key
        models_to_try.append(DEFAULT_GEMINI_MODEL)
    if 'gemini-3.5-flash-lite' not in models_to_try:
        # Secondary Free-tier fallback if Gemini Helium hits free-tier rate limits (HTTP 429)
        models_to_try.append('gemini-3.5-flash-lite')

    payload = _build_gemini_payload(
        system_prompt,
        user_prompt,
        thinking_level=eff_thinking,
        max_output_tokens=max_output_tokens,
        response_mime_type=response_mime_type,
    )
    headers = {
        'Content-Type': 'application/json',
        'x-goog-api-key': api_key,
    }
    last_err = ''
    try:
        import requests
        for idx, model in enumerate(models_to_try):
            url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
            resp = requests.post(url, headers=headers, json=payload, timeout=(6, 25))
            if resp.status_code == 200:
                text = _extract_gemini_text(resp.json())
                if text:
                    return (text, model, '') if return_error else (text, model)
                last_err = f'Model {model} trả về nội dung rỗng.'
                continue

            err_detail = ''
            try:
                err_json = resp.json()
                err_detail = str((err_json.get('error') or {}).get('message') or '')[:220]
            except Exception:
                err_detail = (resp.text or '')[:180]
            last_err = f'HTTP {resp.status_code} ({model}): {err_detail or "Lỗi API Gemini"}'
            logger.warning('[AGENT_GEMINI] %s', last_err)
            # Retry next free-tier fallback model on quota/permission/not-found or transient 5xx high-demand spikes
            if idx < len(models_to_try) - 1 and resp.status_code in (400, 403, 404, 429, 500, 502, 503, 504):
                continue
            break
    except Exception as exc:
        last_err = str(exc)[:220]
        logger.warning('[AGENT_GEMINI] Fallback to rule engine: %s', exc)

    return (None, 'rule', last_err) if return_error else (None, 'rule')


def agent_test_gemini_connection(model_override: str = '', thinking_override: str = '') -> dict:
    """Tests live Gemini API connectivity and returns latency + sample reply for Admin HQ."""
    import time as _time

    cfg = get_company_config()
    req_model = normalize_gemini_model(model_override or cfg.get('gemini_model'))
    req_thinking = (thinking_override or cfg.get('gemini_thinking_level') or 'low').strip().lower()
    if req_thinking not in ('low', 'medium', 'high'):
        req_thinking = 'low'

    if not cfg.get('gemini_configured'):
        return {
            'success': False,
            'configured': False,
            'requested_model': req_model,
            'used_model': '',
            'thinking_level': req_thinking,
            'latency_ms': 0,
            'reply': '',
            'error': 'Server chưa có biến môi trường GEMINI_API_KEY. Lấy key miễn phí tại https://aistudio.google.com/apikey rồi thêm vào Render → Environment → GEMINI_API_KEY.',
        }

    t0 = _time.monotonic()
    text, engine, err = _call_gemini_text(
        system_prompt='Bạn là trợ lý kinh doanh xưởng in TAGLUXE. Trả lời đúng 1 câu tiếng Việt thân thiện, ngắn gọn (< 25 chữ).',
        user_prompt='Xác nhận kết nối thành công và chào chủ shop TAGLUXE.',
        cfg=cfg,
        thinking_level='low',
        max_output_tokens=1024,
        model_override=req_model,
        return_error=True,
    )
    latency_ms = int((_time.monotonic() - t0) * 1000)
    if text and engine.startswith('gemini'):
        used_model = engine
        note = ''
        if used_model != req_model:
            note = f' ({req_model} đang quá tải tạm thời hoặc cần gói trả phí nên đã tự chuyển sang {used_model} miễn phí)'
        return {
            'success': True,
            'configured': True,
            'requested_model': req_model,
            'used_model': used_model,
            'thinking_level': req_thinking,
            'latency_ms': latency_ms,
            'reply': text[:240],
            'message': f'Kết nối {used_model} thành công ({latency_ms}ms){note}.',
        }
    return {
        'success': False,
        'configured': True,
        'requested_model': req_model,
        'used_model': '',
        'thinking_level': req_thinking,
        'latency_ms': latency_ms,
        'reply': '',
        'error': err or 'Không nhận được phản hồi từ Gemini API.',
    }


def ai_verify_prospect_with_gemini(candidate: dict, page_text: str = '', cfg: dict = None) -> dict | None:
    """Optional Gemini Helium/4 buyer-intent verification for live discovered B2B leads.

    Returns None when GEMINI_API_KEY is not configured or API fails (safe fallback to hard rules).
    Returns {'approved': bool, 'score': int, 'reason': str, 'model': str} when AI responds cleanly.
    """
    cfg = cfg or get_company_config()
    if not cfg.get('gemini_configured'):
        return None

    company = str(candidate.get('company_or_org') or '').strip()
    email = str(candidate.get('email') or '').strip()
    icp = str(candidate.get('icp_segment') or 'doanh_nghiep').strip()
    source_url = str(candidate.get('source_url') or candidate.get('website') or '').strip()
    signal = str(candidate.get('signal_summary') or '').strip()
    snippet = re.sub(r'\s+', ' ', str(page_text or ''))[:1400]

    today_str = vietnam_now().strftime('%Y-%m-%d')
    system_prompt = (
        'Bạn là Chuyên gia thẩm định khách hàng B2B cho xưởng in TAGLUXE (bán Dây đeo thẻ lụa satin, Thẻ nhựa PVC, Vỏ đựng thẻ). '
        f'Hôm nay là ngày {today_str}. Nhiệm vụ: thẩm định xem đơn vị dưới đây có PHẢI khách hàng có khả năng mua thật qua email hay không.\n'
        'PHẢI TỪ CHỐI (approved=false) nếu gặp bất kỳ dấu hiệu nào:\n'
        '1. Cơ quan nhà nước, bộ/sở/ban/ngành, UBND, công an, quân đội, bệnh viện CÔNG LẬP (như BV Từ Dũ, BV Thống Nhất, BV Chợ Rẫy, BV đa khoa tỉnh...).\n'
        '2. Email kỹ thuật/quản trị web không mua hàng (web.admin@, webmaster@, it@, noreply@).\n'
        '3. Sự kiện đã diễn ra trong quá khứ hoặc sắp diễn ra quá gấp (< 10 ngày kể từ hôm nay).\n'
        '4. Đối thủ cùng ngành in ấn/quà tặng hoặc nhóm sinh viên/dự án bài tập nhỏ.\n'
        'Trả về JSON hợp lệ đúng 3 khóa: {"approved": true/false, "score": 0-100, "reason": "<lý do ngắn <= 140 ký tự tiếng Việt>"}.'
    )
    user_prompt = (
        f'Tên đơn vị: {company}\n'
        f'Email: {email}\n'
        f'Nhóm ngành: {icp}\n'
        f'Website: {source_url}\n'
        f'Tín hiệu: {signal}\n'
        f'Trích đoạn web: {snippet or "(không có)"}'
    )
    ai_raw, engine = _call_gemini_text(
        system_prompt,
        user_prompt,
        cfg=cfg,
        thinking_level='low',
        max_output_tokens=1024,
        response_mime_type='application/json',
    )
    if not ai_raw or not engine.startswith('gemini'):
        return None
    cleaned = ai_raw.strip()
    if cleaned.startswith('```'):
        cleaned = cleaned.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and 'approved' in parsed:
            return {
                'approved': bool(parsed.get('approved')),
                'score': max(0, min(100, int(parsed.get('score') or 0))),
                'reason': str(parsed.get('reason') or '').strip()[:180],
                'model': engine,
            }
    except Exception:
        pass
    return None


def _log_agent_action(
    agent_role: str,
    action_type: str,
    summary: str,
    status: str = 'executed',
    target_type: str = '',
    target_id: str = '',
    estimated_revenue: int = 0,
    payload: dict = None,
    ai_engine: str = 'rule',
    resolved_by: str = '',
) -> AgentActionLog:
    now = vietnam_now()
    rec = AgentActionLog(
        agent_role=agent_role[:40],
        action_type=action_type[:50],
        target_type=target_type[:40],
        target_id=str(target_id or '')[:64],
        status=status[:24],
        estimated_revenue=max(0, int(estimated_revenue or 0)),
        summary=summary[:300],
        payload_json=json.dumps(payload or {}, ensure_ascii=False),
        ai_engine=ai_engine[:24],
        created_at=now,
        resolved_at=now if status in ('executed', 'approved', 'rejected') else None,
        resolved_by=resolved_by[:80],
    )
    db.session.add(rec)
    return rec


def _fmt_vnd(amount) -> str:
    return f'{int(round(amount or 0)):,} đ'.replace(',', '.')


# ---------------------------------------------------------------------------
# Smart Quote Preview, Upsell Generator & Auto-Quote Creation
# ---------------------------------------------------------------------------

def _next_volume_tier(category_key: str, current_qty: int):
    tier = PriceTier.query.filter(
        PriceTier.category == category_key,
        PriceTier.min_qty > current_qty,
    ).order_by(PriceTier.min_qty.asc()).first()
    return tier


def _normalize_category_key(raw: str) -> str:
    low = (raw or 'lanyard').strip().lower()
    if 'pvc' in low or 'thẻ nhựa' in low or 'the nhua' in low:
        return 'pvc'
    if 'holder' in low or 'vỏ' in low or 'vo' in low or 'bao' in low:
        return 'holder'
    return 'lanyard'


def build_sales_scripts(customer_name: str, quote_id: str, pricing: dict, upsells: list, cfg: dict, discount_pct: int = 0):
    """Generates ready-to-send Vietnamese Zalo script + Email subject/body via Gemini API or Rule Playbook."""
    cat_label = pricing.get('category', 'Dây đeo thẻ')
    qty = int(pricing.get('quantity', 0))
    unit_p = int(pricing.get('unit_price', 0))
    total_p = int(pricing.get('total_price', 0))
    specs = pricing.get('specs') or pricing.get('width') or ''
    vat_rate = int(pricing.get('vat_rate') or 10)
    vat_note = f' (đã gồm VAT {vat_rate}%: {_fmt_vnd(pricing.get("vat_amount", 0))})' if pricing.get('include_vat') else ' (chưa gồm VAT)'

    upsell_lines = []
    for u in upsells:
        upsell_lines.append(f"- {u['title']}: {_fmt_vnd(u['total_price'])} ({_fmt_vnd(u['unit_price'])}/cái) — {u['pitch']}")
    upsell_block = '\n'.join(upsell_lines)

    bank = payment_settings()
    pay_line = ''
    if bank and quote_id:
        ref = payment_reference(quote_id)
        deposit = int(round(total_p * 0.5))
        pay_line = f"Cọc sản xuất 50% ({_fmt_vnd(deposit)}) qua {bank['bank_name']} · STK {bank['account_number']} ({bank['account_name']}) · Nội dung: {ref}"

    system_prompt = (
        'Bạn là Trưởng phòng Sale của TAGLUXE (xưởng in dây đeo thẻ, thẻ nhựa PVC, vỏ đựng thẻ cao cấp tại TP.HCM — KHÔNG nhắc tới Combo). '
        'Mục tiêu tối thượng là CHỐT ĐƠN nhanh và TĂNG DOANH THU bằng gợi ý bậc số lượng tiết kiệm tự nhiên, lịch sự, chuyên nghiệp. '
        'Luôn trả lời bằng JSON hợp lệ với đúng 3 khóa: "zalo_script", "email_subject", "email_body". Không bọc markdown.'
    )
    user_prompt = (
        f"Khách hàng: {customer_name}\n"
        f"Mã báo giá: {quote_id or 'Dự thảo'}\n"
        f"Sản phẩm: {cat_label} ({specs}) × {qty} cái\n"
        f"Đơn giá: {_fmt_vnd(unit_p)}/cái · Tổng cộng: {_fmt_vnd(total_p)}{vat_note}\n"
        f"Chiết khấu áp dụng: {discount_pct}%\n"
        f"Gợi ý nâng giá trị đơn (Upsell):\n{upsell_block or 'Không có'}\n"
        f"Thông tin đặt cọc: {pay_line or 'Cọc 50% sau khi duyệt mockup miễn phí'}\n"
        "Hãy viết:\n"
        "1) zalo_script: tin nhắn Zalo ngắn gọn, ấm áp, nhấn mạnh duyệt mockup miễn phí trước khi in, giao nhanh, kèm 1 gợi ý upsell hấp dẫn để chốt ngay.\n"
        "2) email_subject: tiêu đề email báo giá chuyên nghiệp có mã báo giá.\n"
        "3) email_body: nội dung email báo giá rõ ràng, có bảng tóm tắt giá, phương án upsell và bước chốt mockup."
    )

    ai_raw, engine = _call_gemini_text(
        system_prompt,
        user_prompt,
        cfg,
        response_mime_type='application/json',
    )
    if ai_raw:
        cleaned = ai_raw.strip()
        if cleaned.startswith('```'):
            cleaned = cleaned.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
        try:
            parsed = json.loads(cleaned)
            if all(isinstance(parsed.get(k), str) and parsed.get(k).strip() for k in ('zalo_script', 'email_subject', 'email_body')):
                return {
                    'zalo_script': parsed['zalo_script'].strip(),
                    'email_subject': parsed['email_subject'].strip(),
                    'email_body': parsed['email_body'].strip(),
                    'ai_engine': engine,
                }
        except Exception:
            pass

    # Deterministic High-Converting Vietnamese Revenue Playbook Fallback
    upsell_zalo = ''
    if upsells:
        top_u = upsells[0]
        upsell_zalo = f"\n\nGợi ý tiết kiệm hơn cho team mình: {top_u['title']} chỉ {_fmt_vnd(top_u['unit_price'])}/bộ (tổng {_fmt_vnd(top_u['total_price'])}) — {top_u['pitch']}."

    zalo_script = (
        f"Chào anh/chị {customer_name}, em gửi anh/chị báo giá từ xưởng TAGLUXE"
        f"{' (Mã #' + quote_id + ')' if quote_id else ''} ạ:\n"
        f"• Sản phẩm: {cat_label}{(' · ' + specs) if specs else ''}\n"
        f"• Số lượng: {qty:,} cái · Đơn giá: {_fmt_vnd(unit_p)}/cái\n"
        f"• Tổng cộng: {_fmt_vnd(total_p)}{vat_note}"
        f"{upsell_zalo}\n\n"
        "Bên em hỗ trợ lên file mockup theo logo hoàn toàn MIỄN PHÍ trước khi in. "
        "Anh/chị gửi em xin file logo để em lên demo gửi mình duyệt luôn trong hôm nay nhé!"
    )

    email_subject = f"[TAGLUXE] Báo giá {cat_label} ({qty} cái){' - #' + quote_id if quote_id else ''}"
    email_body = (
        f"Kính gửi anh/chị {customer_name},\n\n"
        f"Cảm ơn anh/chị đã quan tâm đến sản phẩm in ấn thẻ & dây đeo của TAGLUXE. "
        f"Em xin gửi chi tiết báo giá như sau:\n\n"
        f"- Mã báo giá: {quote_id or 'Dự thảo'}\n"
        f"- Hạng mục: {cat_label}{(' (' + specs + ')') if specs else ''}\n"
        f"- Số lượng: {qty:,} cái\n"
        f"- Đơn giá: {_fmt_vnd(unit_p)}/cái\n"
        f"- Thành tiền: {_fmt_vnd(total_p)}{vat_note}\n"
    )
    if upsell_block:
        email_body += f"\nPhương án tối ưu chi phí & đồng bộ nhận diện:\n{upsell_block}\n"
    if pay_line:
        email_body += f"\nThông tin đặt cọc sản xuất:\n{pay_line}\n"
    email_body += (
        "\nQuy trình nhanh tại TAGLUXE:\n"
        "1. Gửi logo / yêu cầu màu sắc -> TAGLUXE thiết kế mockup miễn phí.\n"
        "2. Duyệt mẫu & sản xuất nhanh đúng tiến độ sự kiện.\n\n"
        "Anh/chị phản hồi email này hoặc nhắn Zalo để em lên mockup ngay ạ.\n"
        "Trân trọng,\nĐội ngũ Tư vấn Doanh nghiệp TAGLUXE · https://tagluxe.store"
    )

    return {
        'zalo_script': zalo_script,
        'email_subject': email_subject,
        'email_body': email_body,
        'ai_engine': 'rule',
    }


def preview_smart_quote(params: dict) -> dict:
    """Calculates real TAGLUXE price + Combo/Volume Upsell packages + Estimated Supplier Margin + Guardrail verdict."""
    ensure_default_supplier_tiers()
    cfg = get_company_config()

    cat_key = _normalize_category_key(params.get('category', 'lanyard'))
    try:
        qty = max(1, min(1_000_000, int(params.get('quantity', 50))))
    except (TypeError, ValueError):
        qty = 50
    try:
        discount_pct = max(0, min(50, int(params.get('discount_pct', 0) or 0)))
    except (TypeError, ValueError):
        discount_pct = 0

    width = str(params.get('width') or '2.0').strip()
    accessories = params.get('accessories') or []
    if isinstance(accessories, str):
        accessories = [a.strip() for a in accessories.split(',') if a.strip()]
    include_vat = bool(params.get('include_vat', False))

    pricing = calculate_product_price(
        category=cat_key,
        quantity=qty,
        width=width,
        accessories=accessories,
        finish=params.get('finish', 'matte'),
        effects=params.get('effects') or [],
        orientation=params.get('orientation', 'vertical'),
        printed_logo=params.get('printed_logo', True),
        holder_type=params.get('holder_type'),
        include_vat=include_vat,
        size=params.get('size'),
        punched_hole=params.get('punched_hole', 'none'),
    )

    base_total = int(pricing.get('total_price', 0))
    discount_amount = int(round(base_total * (discount_pct / 100.0))) if discount_pct > 0 else 0
    final_total = max(0, base_total - discount_amount)
    final_unit = int(round(final_total / qty)) if qty > 0 else 0
    pricing['discount_pct'] = discount_pct
    pricing['discount_amount'] = discount_amount
    pricing['original_total'] = base_total
    pricing['total_price'] = final_total
    pricing['unit_price'] = final_unit if discount_pct > 0 else int(pricing.get('unit_price', 0))

    # Estimate supplier wholesale cost & gross margin
    est_cost_unit = lookup_supplier_tier_price(cat_key, qty)
    holder_type_low = str(params.get('holder_type') or '').strip().lower()
    if cat_key == 'holder' and (
        holder_type_low in ('holder_plain', 'holder_silicone')
        or params.get('printed_logo') is False
        or int(pricing.get('unit_price', 0)) <= 6000
    ):
        est_cost_unit = min(est_cost_unit, int(round(int(pricing.get('unit_price', 4000)) * 0.55)))
    est_cost_total = est_cost_unit * qty
    revenue_ex_vat = int(pricing.get('subtotal', final_total)) - discount_amount
    est_profit = revenue_ex_vat - est_cost_total
    est_margin_pct = round((est_profit / revenue_ex_vat) * 100, 1) if revenue_ex_vat > 0 else 0.0

    # Volume tier upsell
    upsells = []
    next_tier = _next_volume_tier(cat_key, qty)
    if next_tier and next_tier.min_qty <= int(qty * 2.2) + 20:
        up_qty = int(next_tier.min_qty)
        up_p = calculate_product_price(
            category=cat_key, quantity=up_qty, width=width, accessories=accessories, include_vat=include_vat
        )
        if up_p.get('unit_price', 0) < int(pricing.get('unit_price', 0)):
            saved_per_unit = int(pricing['unit_price']) - int(up_p['unit_price'])
            extra_rev = int(up_p['total_price']) - final_total
            upsells.append({
                'kind': 'volume_upsell',
                'title': f'Nâng lên bậc {up_qty} cái (thêm {up_qty - qty} cái dự phòng)',
                'quantity': up_qty,
                'unit_price': up_p['unit_price'],
                'total_price': up_p['total_price'],
                'revenue_lift': max(0, extra_rev),
                'pitch': f'Giảm ngay {_fmt_vnd(saved_per_unit)}/cái khi chạm mốc {up_qty} cái',
            })

    # Safety Guardrails check
    guardrail_reasons = []
    if not cfg['company_enabled']:
        guardrail_reasons.append('Công ty AI đang ở chế độ tạm dừng.')
    if not cfg['auto_create_quotes']:
        guardrail_reasons.append('Quyền tự tạo báo giá đang tắt.')
    if final_total > cfg['max_auto_order_value']:
        guardrail_reasons.append(f'Giá trị báo giá ({_fmt_vnd(final_total)}) vượt ngưỡng tự động ({_fmt_vnd(cfg["max_auto_order_value"])}).')
    if discount_pct > cfg['max_auto_discount_pct']:
        guardrail_reasons.append(f'Mức giảm giá ({discount_pct}%) vượt ngưỡng tự động ({cfg["max_auto_discount_pct"]}%).')
    if est_cost_unit > 0 and est_margin_pct < cfg['min_gross_margin_pct']:
        guardrail_reasons.append(f'Biên lãi gộp ước tính ({est_margin_pct}%) thấp hơn ngưỡng an toàn ({cfg["min_gross_margin_pct"]}%).')

    customer_name = (params.get('customer_name') or 'Quý khách').strip()[:120]
    scripts = build_sales_scripts(customer_name, '', pricing, upsells, cfg, discount_pct=discount_pct)

    return {
        'category_key': cat_key,
        'pricing': pricing,
        'margin': {
            'est_cost_unit': est_cost_unit,
            'est_cost_total': est_cost_total,
            'est_profit': est_profit,
            'est_margin_pct': est_margin_pct,
        },
        'upsells': upsells,
        'guardrails': {
            'auto_allowed': len(guardrail_reasons) == 0,
            'reasons': guardrail_reasons,
        },
        'scripts': scripts,
    }


def _upsert_customer_for_quote(phone: str, name: str, company: str, email: str, needs: str, follow_up_days: int, actor: str):
    now = vietnam_now()
    follow_date = local_today() + timedelta(days=max(1, follow_up_days))
    profile = db.session.get(CustomerProfile, phone)
    if profile is None:
        profile = CustomerProfile(
            phone=phone,
            customer_name=name,
            source='agent',
            status='Đang tư vấn',
            company=company[:160],
            email=email[:254],
            needs=needs[:1000],
            notes=f'[{now.strftime("%d/%m %H:%M")}] AI Sale tạo báo giá tự động.',
            owner=actor,
            follow_up_on=follow_date,
            version=1,
            created_at=now,
            updated_at=now,
            updated_by=actor,
        )
        db.session.add(profile)
    else:
        if company and not profile.company:
            profile.company = company[:160]
        if email and not profile.email:
            profile.email = email[:254]
        if needs:
            profile.needs = needs[:1000]
        if not profile.follow_up_on or profile.follow_up_on > follow_date:
            profile.follow_up_on = follow_date
        profile.updated_at = now
        profile.updated_by = actor
        profile.version = int(profile.version or 1) + 1
    return profile


def agent_create_quote(params: dict, actor: str = 'agent:sales', force_execute: bool = False) -> dict:
    """
    Creates an official TAGLUXE quote (real pricing DB + CustomerProfile + QuoteAdminState + Sheets sync)
    within safety guardrails, or queues for 1-Tap Owner Approval when over limits.
    """
    raw_phone = str(params.get('phone') or '').strip()
    phone = normalize_phone(raw_phone)
    name = str(params.get('customer_name') or '').strip()[:120]
    if not phone:
        return {'success': False, 'error': 'Vui lòng cung cấp số điện thoại Việt Nam hợp lệ.'}
    if len(name) < 2:
        return {'success': False, 'error': 'Vui lòng nhập tên khách hàng từ 2 ký tự trở lên.'}

    cfg = get_company_config()
    preview = preview_smart_quote(params)
    pricing = preview['pricing']
    final_total = int(pricing['total_price'])
    discount_pct = int(pricing.get('discount_pct', 0))
    cat_key = preview['category_key']
    company = str(params.get('company') or '').strip()[:160]
    email = str(params.get('email') or '').strip()[:254]
    notes = str(params.get('notes') or '').strip()[:1000]

    # Guardrail Gate
    if not force_execute and not preview['guardrails']['auto_allowed']:
        pending_payload = {
            'params': {
                'customer_name': name,
                'phone': phone,
                'company': company,
                'email': email,
                'category': cat_key,
                'quantity': pricing['quantity'],
                'width': params.get('width', '2.0'),
                'accessories': params.get('accessories') or [],
                'include_vat': bool(params.get('include_vat', False)),
                'discount_pct': discount_pct,
                'notes': notes,
            },
            'preview_total': final_total,
            'est_margin_pct': preview['margin']['est_margin_pct'],
            'reasons': preview['guardrails']['reasons'],
            'scripts': preview['scripts'],
        }
        log_rec = _log_agent_action(
            agent_role='sales',
            action_type='create_quote',
            target_type='customer',
            target_id=phone,
            status='pending_approval',
            estimated_revenue=final_total,
            summary=f'Chờ duyệt tạo báo giá {name} ({pricing["quantity"]} {pricing["category"]} · {_fmt_vnd(final_total)})',
            payload=pending_payload,
            ai_engine=preview['scripts']['ai_engine'],
        )
        db.session.commit()
        return {
            'success': True,
            'status': 'pending_approval',
            'action_id': log_rec.id,
            'reasons': preview['guardrails']['reasons'],
            'preview': preview,
            'message': 'Báo giá vượt ngưỡng tự động — đã chuyển vào Hàng chờ duyệt 1 chạm của chủ shop.',
        }

    # Execute official quote creation atomically via TAGLUXE's core idempotent pipeline
    clean_notes = notes
    if discount_pct > 0:
        tag = f'[Ưu đãi {discount_pct}%: -{_fmt_vnd(pricing["discount_amount"])}]'
        clean_notes = f'{clean_notes} {tag}'.strip() if clean_notes else tag

    clean_data = {
        'customer_name': name,
        'phone': phone,
        'email': email,
        'company': company,
        'delivery_address': str(params.get('delivery_address') or '').strip()[:300],
        'category': cat_key,
        'quantity': pricing['quantity'],
        'width': str(params.get('width') or '2.0'),
        'accessories': params.get('accessories') if isinstance(params.get('accessories'), list) else [],
        'finish': params.get('finish', 'matte'),
        'effects': params.get('effects') if isinstance(params.get('effects'), list) else [],
        'orientation': params.get('orientation', 'vertical'),
        'printed_logo': params.get('printed_logo', True),
        'holder_type': params.get('holder_type'),
        'include_vat': bool(params.get('include_vat', False)),
        'size': params.get('size'),
        'punched_hole': params.get('punched_hole', 'none'),
        'notes': clean_notes,
        'utm_source': 'agent',
    }
    req_id = f'agent-{uuid.uuid4().hex[:12]}'
    c_hash = generate_canonical_hash(clean_data)
    idemp_key = f'agent_{uuid.uuid4().hex[:20]}'

    status_code, resp = create_quote_with_idempotency(clean_data, idemp_key, req_id, c_hash)
    if status_code not in (200, 201) or not resp.get('success'):
        return {'success': False, 'error': resp.get('message', 'Không thể tạo báo giá trong cơ sở dữ liệu.')}

    quote_data = resp.get('quote') or resp.get('data') or {}
    quote_id = quote_data.get('id') or quote_data.get('quote_id') or resp.get('quote_id')
    if not quote_id:
        return {'success': False, 'error': 'Không nhận được mã báo giá sau khi lưu.'}

    try:
        # Apply approved discount if any & set CRM state
        q_obj = db.session.get(Quote, quote_id)
        if q_obj and discount_pct > 0:
            q_obj.total_price = final_total
            q_obj.unit_price = pricing['unit_price']

        priority = 'urgent' if final_total >= 5_000_000 else ('high' if final_total >= 2_000_000 else 'normal')
        follow_days = 1 if final_total >= 2_000_000 else 2
        now = vietnam_now()

        state = db.session.get(QuoteAdminState, quote_id)
        if state is None:
            state = QuoteAdminState(
                quote_id=quote_id,
                internal_notes=f'[{now.strftime("%d/%m %H:%M")}] {actor} tạo báo giá tự động (Biên lãi ước tính {preview["margin"]["est_margin_pct"]}%).',
                owner=actor,
                priority=priority,
                follow_up_on=local_today() + timedelta(days=follow_days),
                version=1,
                updated_at=now,
                updated_by=actor,
            )
            db.session.add(state)

        _upsert_customer_for_quote(
            phone=phone,
            name=name,
            company=company,
            email=email,
            needs=f'{pricing["category"]} × {pricing["quantity"]} ({_fmt_vnd(final_total)})',
            follow_up_days=follow_days,
            actor=actor,
        )

        # Regenerate final closing scripts with the official quote_id & VietQR ref
        scripts = build_sales_scripts(name, quote_id, pricing, preview['upsells'], cfg, discount_pct=discount_pct)
        bank = payment_settings()
        vietqr_info = None
        if bank and quote_id:
            vietqr_info = {
                'bank_name': bank['bank_name'],
                'account_number': bank['account_number'],
                'account_name': bank['account_name'],
                'reference': payment_reference(quote_id),
                'deposit_50_pct': int(round(final_total * 0.5)),
            }

        log_rec = _log_agent_action(
            agent_role='sales',
            action_type='create_quote',
            target_type='quote',
            target_id=quote_id,
            status='executed',
            estimated_revenue=final_total,
            summary=f'Đã tạo báo giá #{quote_id} cho {name} ({pricing["quantity"]} {pricing["category"]} · {_fmt_vnd(final_total)})',
            payload={
                'quote_id': quote_id,
                'phone': phone,
                'email': email,
                'total_price': final_total,
                'est_margin_pct': preview['margin']['est_margin_pct'],
                'upsells': preview['upsells'],
                'scripts': scripts,
                'vietqr': vietqr_info,
            },
            ai_engine=scripts['ai_engine'],
            resolved_by=actor,
        )
        db.session.add(AuditLog(
            admin_user=actor,
            action='agent_create_quote',
            target_type='quote',
            target_id=quote_id,
            details=f'AI Sale tạo báo giá #{quote_id} · {name} · {_fmt_vnd(final_total)}',
            ip_address='agent',
        ))
        db.session.commit()

        return {
            'success': True,
            'status': 'executed',
            'action_id': log_rec.id,
            'quote_id': quote_id,
            'quote': q_obj.to_dict() if q_obj else quote_data,
            'share_url': resp.get('share_url', ''),
            'pdf_url': resp.get('pdf_url', ''),
            'margin': preview['margin'],
            'upsells': preview['upsells'],
            'scripts': scripts,
            'vietqr': vietqr_info,
            'message': f'Đã tạo báo giá chính thức #{quote_id} ({_fmt_vnd(final_total)}) kèm kịch bản chốt đơn.',
        }
    except SQLAlchemyError as exc:
        db.session.rollback()
        logger.exception('[AGENT_CREATE_QUOTE_ERROR] %s', exc)
        return {'success': False, 'error': 'Lỗi lưu trạng thái báo giá.'}


# ---------------------------------------------------------------------------
# Revenue & Pipeline Briefing (North Star = DOANH THU)
# ---------------------------------------------------------------------------

def _score_quote_lead(q: Quote, now):
    score = 20
    val = int(q.total_price or 0)
    qty = int(q.quantity or 0)
    if val >= 10_000_000:
        score += 40
    elif val >= 5_000_000:
        score += 32
    elif val >= 2_000_000:
        score += 22
    elif val >= 1_000_000:
        score += 12

    if qty >= 200:
        score += 18
    elif qty >= 100:
        score += 12
    elif qty >= 50:
        score += 6

    if q.status == 'Mới':
        score += 15
    if q.created_at:
        age_hours = max(0, (now - q.created_at).total_seconds() / 3600.0)
        if age_hours <= 4:
            score += 10  # Speed-to-lead bonus!
        elif age_hours <= 24:
            score += 6
    tier = 'HOT' if score >= 65 else ('WARM' if score >= 42 else 'COLD')
    return min(100, score), tier


def compute_revenue_briefing() -> dict:
    """Computes live executive revenue briefing across Orders, Quotes, CSKH, Repeat Buyers & Margin Ops."""
    ensure_default_supplier_tiers()
    cfg = get_company_config()
    now = vietnam_now()
    today = local_today()
    ym_str = f'{today.year:04d}-{today.month:02d}'

    # 1. Month-to-date confirmed order revenue & margin
    month_orders = CustomerOrder.query.filter(
        CustomerOrder.batch_key.like(f'{ym_str}-C%'),
        CustomerOrder.order_status != 'Đã hủy',
    ).all()
    mtd_order_revenue = sum(int(o.sell_total or 0) for o in month_orders)
    mtd_order_cost = sum(int(o.cost_total or 0) for o in month_orders)
    mtd_order_profit = mtd_order_revenue - mtd_order_cost
    mtd_margin_pct = round((mtd_order_profit / mtd_order_revenue) * 100, 1) if mtd_order_revenue > 0 else 0.0
    linked_quote_ids = {o.quote_id for o in month_orders if o.quote_id}

    # Closed web quotes this month not already linked to an order
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    closed_quotes = Quote.query.filter(
        Quote.created_at >= month_start,
        Quote.status.in_(('Đã chốt', 'Đã xong')),
    ).all()
    unlinked_closed_rev = sum(int(q.total_price or 0) for q in closed_quotes if q.id not in linked_quote_ids)
    mtd_revenue = mtd_order_revenue + unlinked_closed_rev

    target = max(1, int(cfg['monthly_revenue_target']))
    target_pct = round((mtd_revenue / target) * 100, 1)
    revenue_gap = max(0, target - mtd_revenue)

    # 2. Open Pipeline & Scored Hot Leads (exclude won/completed/cancelled; report won-unconverted separately)
    all_linked_quote_ids = {
        r[0] for r in db.session.query(CustomerOrder.quote_id).filter(
            CustomerOrder.quote_id.isnot(None),
            CustomerOrder.order_status != 'Đã hủy',
        ).all()
    }
    closed_all_statuses = set(CLOSED_STATUSES) | {'Đã chốt', 'Đã xong', 'Đã hủy'}
    open_quotes = Quote.query.filter(
        Quote.status.notin_(tuple(closed_all_statuses))
    ).order_by(Quote.created_at.desc()).limit(60).all()

    won_quotes_all = Quote.query.filter(
        Quote.status == 'Đã chốt'
    ).order_by(Quote.created_at.desc()).limit(40).all()
    closed_unconverted_quotes = [
        {
            'quote_id': q.id,
            'customer_name': q.customer_name,
            'phone': q.phone,
            'category': q.category,
            'quantity': int(q.quantity or 0),
            'total_price': int(q.total_price or 0),
            'created_at': q.created_at.strftime('%d/%m/%Y') if q.created_at else '',
        }
        for q in won_quotes_all
        if q.id not in all_linked_quote_ids
    ]
    closed_unconverted_value = sum(item['total_price'] for item in closed_unconverted_quotes)

    phone_set = {q.phone for q in open_quotes if q.phone}
    profiles_by_phone = {
        p.phone: p for p in CustomerProfile.query.filter(CustomerProfile.phone.in_(phone_set)).all()
    } if phone_set else {}

    scored_leads = []
    open_pipeline_value = 0
    new_quotes_count = 0
    for q in open_quotes:
        val = int(q.total_price or 0)
        open_pipeline_value += val
        if q.status == 'Mới':
            new_quotes_count += 1
        sc, tier = _score_quote_lead(q, now)
        prof = profiles_by_phone.get(q.phone)
        st = q.admin_state
        age_h = round(max(0, (now - q.created_at).total_seconds() / 3600.0), 1) if q.created_at else 0
        scored_leads.append({
            'quote_id': q.id,
            'customer_name': q.customer_name,
            'phone': q.phone,
            'email': (getattr(q, 'email', '') or (prof.email if prof else '') or ''),
            'company': (getattr(q, 'company', '') or (prof.company if prof else '') or ''),
            'category': q.category,
            'quantity': int(q.quantity or 0),
            'total_price': val,
            'status': q.status,
            'score': sc,
            'tier': tier,
            'age_hours': age_h,
            'priority': st.priority if st else 'normal',
            'follow_up_on': st.follow_up_on.isoformat() if (st and st.follow_up_on) else '',
            'utm_source': getattr(q, 'utm_source', '') or '',
            'utm_campaign': getattr(q, 'utm_campaign', '') or '',
            'created_at': q.created_at.strftime('%d/%m/%Y %H:%M') if q.created_at else '',
        })
    scored_leads.sort(key=lambda x: (-x['score'], -x['total_price']))

    # 3. Due / Overdue CSKH follow-ups (merged from CustomerProfile + QuoteAdminState)
    due_customers = CustomerProfile.query.filter(
        CustomerProfile.follow_up_on.isnot(None),
        CustomerProfile.follow_up_on <= today,
        CustomerProfile.status.notin_(('Đã chốt', 'Chưa chốt', 'Tạm dừng')),
    ).order_by(CustomerProfile.follow_up_on.asc()).limit(25).all()
    due_map = {}
    for c in due_customers:
        due_map[c.phone] = {
            'phone': c.phone,
            'customer_name': c.customer_name,
            'company': c.company,
            'email': c.email,
            'status': c.status,
            'needs': c.needs,
            'follow_up_on': c.follow_up_on.isoformat() if c.follow_up_on else '',
            'days_overdue': (today - c.follow_up_on).days if c.follow_up_on else 0,
            'source': 'crm',
        }

    due_quote_states = (
        db.session.query(Quote, QuoteAdminState)
        .join(QuoteAdminState, Quote.id == QuoteAdminState.quote_id)
        .filter(
            QuoteAdminState.follow_up_on.isnot(None),
            QuoteAdminState.follow_up_on <= today,
            Quote.status.notin_(tuple(closed_all_statuses)),
        )
        .order_by(QuoteAdminState.follow_up_on.asc())
        .limit(25)
        .all()
    )
    for q, st in due_quote_states:
        if q.phone not in due_map:
            due_map[q.phone] = {
                'phone': q.phone,
                'customer_name': q.customer_name,
                'company': getattr(q, 'company', '') or '',
                'email': getattr(q, 'email', '') or '',
                'status': q.status,
                'needs': f'Báo giá #{q.id}: {q.category} × {q.quantity} ({_fmt_vnd(q.total_price)})',
                'follow_up_on': st.follow_up_on.isoformat() if st.follow_up_on else '',
                'days_overdue': (today - st.follow_up_on).days if st.follow_up_on else 0,
                'quote_id': q.id,
                'source': 'quote',
            }
    due_followups = sorted(due_map.values(), key=lambda x: (-x['days_overdue'], x['follow_up_on']))[:25]

    # 4. Repeat Buyer Reactivation Candidates (ordered OR closed quote 30-150 days ago, none in last 30 days)
    recent_cutoff = today - timedelta(days=30)
    old_cutoff = today - timedelta(days=150)
    recent_cutoff_dt = now - timedelta(days=30)
    old_cutoff_dt = now - timedelta(days=150)

    recent_phones = {
        r[0] for r in db.session.query(CustomerOrder.customer_phone).filter(
            CustomerOrder.order_date >= recent_cutoff,
            CustomerOrder.order_status != 'Đã hủy',
        ).distinct().all()
    }
    recent_phones.update(
        r[0] for r in db.session.query(Quote.phone).filter(
            Quote.created_at >= recent_cutoff_dt,
            Quote.status.in_(('Mới', 'Đang tư vấn', 'Đã gửi mẫu', 'Đã chốt', 'Đã xong')),
        ).distinct().all()
    )

    past_orders = db.session.query(
        CustomerOrder.customer_phone,
        func.max(CustomerOrder.customer_name).label('cname'),
        func.max(CustomerOrder.order_date).label('last_dt'),
        func.count(CustomerOrder.id).label('cnt'),
        func.sum(CustomerOrder.sell_total).label('rev'),
    ).filter(
        CustomerOrder.order_date >= old_cutoff,
        CustomerOrder.order_date < recent_cutoff,
        CustomerOrder.order_status != 'Đã hủy',
        CustomerOrder.customer_phone != '0900000000',
    ).group_by(CustomerOrder.customer_phone).order_by(func.sum(CustomerOrder.sell_total).desc()).limit(10).all()

    repeat_map = {}
    for r in past_orders:
        if r.customer_phone and r.customer_phone not in recent_phones:
            repeat_map[r.customer_phone] = {
                'phone': r.customer_phone,
                'customer_name': r.cname,
                'last_order_date': r.last_dt.isoformat() if r.last_dt else '',
                'past_orders': int(r.cnt or 0),
                'past_revenue': int(r.rev or 0),
            }

    past_won_quotes = db.session.query(
        Quote.phone,
        func.max(Quote.customer_name).label('cname'),
        func.max(Quote.created_at).label('last_dt'),
        func.count(Quote.id).label('cnt'),
        func.sum(Quote.total_price).label('rev'),
    ).filter(
        Quote.created_at >= old_cutoff_dt,
        Quote.created_at < recent_cutoff_dt,
        Quote.status.in_(('Đã chốt', 'Đã xong')),
        Quote.phone.notin_(('0900000000', '0999999999')),
    ).group_by(Quote.phone).order_by(func.sum(Quote.total_price).desc()).limit(10).all()

    for r in past_won_quotes:
        if r.phone and r.phone not in recent_phones and r.phone not in repeat_map:
            repeat_map[r.phone] = {
                'phone': r.phone,
                'customer_name': r.cname,
                'last_order_date': r.last_dt.date().isoformat() if r.last_dt else '',
                'past_orders': int(r.cnt or 0),
                'past_revenue': int(r.rev or 0),
            }

    repeat_candidates = sorted(repeat_map.values(), key=lambda x: -x['past_revenue'])[:10]

    # 5. Margin & Cluster Ops Health
    missing_mockups = [
        {'id': o.id, 'label': o.display_label, 'customer_name': o.customer_name, 'qty': int(o.quantity or 0)}
        for o in month_orders
        if not o.mockup_image and o.order_status in ('Chờ duyệt mockup', 'Đang sản xuất')
    ][:10]
    low_margin_orders = []
    for o in month_orders:
        st = int(o.sell_total or 0)
        ct = int(o.cost_total or 0)
        if st > 0:
            mp = round(((st - ct) / st) * 100, 1)
            if mp < cfg['min_gross_margin_pct']:
                low_margin_orders.append({
                    'id': o.id,
                    'label': o.display_label,
                    'sell_total': st,
                    'cost_total': ct,
                    'margin_pct': mp,
                })

    pending_approvals_count = AgentActionLog.query.filter_by(status='pending_approval').count()
    current_batch = default_batch_key(today)

    from backend.services.telemetry import get_traffic_funnel_summary
    traffic_funnel = get_traffic_funnel_summary(days=7)

    # 6. Outbound Lead Hunter (Agent Reach + Email Outreach)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hunter_total = OutboundProspect.query.count()
    hunter_pending = OutboundProspect.query.filter_by(status='pending_approval').count()
    hunter_approved = OutboundProspect.query.filter_by(status='approved').count()
    hunter_sent_total = OutboundProspect.query.filter(OutboundProspect.status.in_(('sent', 'replied'))).count()
    hunter_replied = OutboundProspect.query.filter_by(status='replied').count()
    hunter_opted_out = OutboundProspect.query.filter_by(status='opted_out').count()
    hunter_sent_today = OutboundProspect.query.filter(
        OutboundProspect.sent_at.isnot(None),
        OutboundProspect.sent_at >= today_start,
    ).count()
    hunter_discovered_today = OutboundProspect.query.filter(
        OutboundProspect.created_at >= today_start,
    ).count()
    recent_prospects = OutboundProspect.query.order_by(OutboundProspect.created_at.desc()).limit(25).all()
    daily_limit = max(1, int(cfg.get('max_daily_outreach_emails', 15)))
    max_daily_discover = max(1, int(cfg.get('max_daily_prospects_discovered', 8)))
    hunt_meta = read_setting('_hunter_discovery_state')
    if not isinstance(hunt_meta, dict):
        hunt_meta = {}

    return {
        'generated_at': now.strftime('%d/%m/%Y %H:%M:%S'),
        'month': ym_str,
        'current_batch': current_batch,
        'current_batch_label': batch_label(current_batch),
        'config': cfg,
        'north_star': {
            'monthly_revenue_target': target,
            'mtd_revenue': mtd_revenue,
            'mtd_order_revenue': mtd_order_revenue,
            'mtd_order_profit': mtd_order_profit,
            'mtd_margin_pct': mtd_margin_pct,
            'target_pct': target_pct,
            'revenue_gap': revenue_gap,
            'open_pipeline_value': open_pipeline_value,
            'open_quotes_count': len(open_quotes),
            'closed_unconverted_count': len(closed_unconverted_quotes),
            'closed_unconverted_value': closed_unconverted_value,
            'new_quotes_count': new_quotes_count,
            'due_followups_count': len(due_followups),
            'pending_approvals_count': pending_approvals_count,
        },
        'traffic_funnel': traffic_funnel,
        'outbound_hunter': {
            'total_prospects': hunter_total,
            'pending_approval': hunter_pending,
            'approved_ready': hunter_approved,
            'sent_today': hunter_sent_today,
            'sent_total': hunter_sent_total,
            'replied_total': hunter_replied,
            'opted_out_total': hunter_opted_out,
            'daily_limit': daily_limit,
            'remaining_today': max(0, daily_limit - hunter_sent_today),
            'discovered_today': hunter_discovered_today,
            'max_daily_prospects_discovered': max_daily_discover,
            'min_lead_score': int(cfg.get('min_lead_score', 65)),
            'min_event_lead_days': int(cfg.get('min_event_lead_days', 10)),
            'last_hunt_at': hunt_meta.get('last_hunt_at', ''),
            'last_hunt_summary': hunt_meta.get('last_hunt_summary', ''),
            'total_hunts': int(hunt_meta.get('total_hunts') or 0),
            'recent_prospects': [_serialize_prospect(p) for p in recent_prospects],
        },
        'hot_leads': scored_leads[:12],
        'closed_unconverted_quotes': closed_unconverted_quotes[:10],
        'due_followups': due_followups,
        'repeat_candidates': repeat_candidates,
        'ops_alerts': {
            'missing_mockups': missing_mockups,
            'low_margin_orders': low_margin_orders[:10],
            'unpaid_supplier_total': sum(int(o.cost_total or 0) for o in month_orders if not o.supplier_paid),
        },
    }


# ---------------------------------------------------------------------------
# Autonomous Department Sprints (Sale/CSKH & Margin Ops)
# ---------------------------------------------------------------------------

def run_sales_cskh_sprint(actor: str = 'agent:sales', max_quotes: int = 10) -> dict:
    """
    Autonomous Sale & CSKH Sprint:
    - Scores every uncontacted ('Mới') web quote
    - Generates tailored Zalo & Email closing scripts (with Combo/Volume Upsells)
    - Within safety guardrails: advances status 'Mới' -> 'Đang tư vấn', assigns priority & next follow-up
    - Over threshold: escalates to Owner 1-Tap Approval queue
    - Also gathers due CSKH follow-ups, stale consulting quotes (>3d) & ready-to-send email dispatches!
    """
    cfg = get_company_config()
    if not cfg['company_enabled']:
        return {'success': False, 'message': 'Công ty AI đang tạm dừng trong cấu hình.'}

    now = vietnam_now()
    today = local_today()
    new_quotes = Quote.query.filter_by(status='Mới').order_by(Quote.total_price.desc(), Quote.created_at.asc()).limit(max_quotes).all()

    processed = []
    pending_count = 0
    auto_count = 0
    email_dispatches = []
    engine_used = 'rule'

    for q in new_quotes:
        score, tier = _score_quote_lead(q, now)
        val = int(q.total_price or 0)
        cat_key = _normalize_category_key(q.category)
        prof = db.session.get(CustomerProfile, q.phone)
        cust_email = (getattr(q, 'email', '') or (prof.email if prof else '') or '').strip()

        preview = preview_smart_quote({
            'customer_name': q.customer_name,
            'category': cat_key,
            'quantity': q.quantity,
            'width': q.specs or '2.0',
            'include_vat': bool(q.include_vat),
        })
        scripts = build_sales_scripts(q.customer_name, q.id, preview['pricing'], preview['upsells'], cfg)
        engine_used = scripts['ai_engine']

        priority = 'urgent' if score >= 70 else ('high' if score >= 48 else 'normal')
        follow_days = 1 if tier == 'HOT' else 2
        next_follow = today + timedelta(days=follow_days)

        within_guardrail = cfg['auto_update_status'] and (val <= cfg['max_auto_order_value'])
        if within_guardrail:
            q.status = 'Đang tư vấn'
            st = db.session.get(QuoteAdminState, q.id)
            if st is None:
                st = QuoteAdminState(
                    quote_id=q.id,
                    internal_notes='',
                    owner=actor,
                    priority=priority,
                    follow_up_on=next_follow,
                    version=1,
                    updated_at=now,
                    updated_by=actor,
                )
                db.session.add(st)
            else:
                st.priority = priority
                if not st.follow_up_on:
                    st.follow_up_on = next_follow
                st.updated_at = now
                st.updated_by = actor
                st.version = int(st.version or 1) + 1
            note_stamp = f'[{now.strftime("%d/%m %H:%M")}] AI Sale chấm {score}/100 ({tier}) · đặt lịch chăm sóc {next_follow.strftime("%d/%m")}.'
            st.internal_notes = f'{st.internal_notes}\n{note_stamp}'.strip()

            _upsert_customer_for_quote(
                phone=q.phone,
                name=q.customer_name,
                company=(getattr(q, 'company', '') or (prof.company if prof else '')),
                email=cust_email,
                needs=f'Báo giá #{q.id}: {q.category} × {q.quantity} ({_fmt_vnd(val)})',
                follow_up_days=follow_days,
                actor=actor,
            )

            _log_agent_action(
                agent_role='sales',
                action_type='triage_quote',
                target_type='quote',
                target_id=q.id,
                status='executed',
                estimated_revenue=val,
                summary=f'Chấm {tier} ({score}đ) & chuyển Đang tư vấn cho #{q.id} ({q.customer_name} · {_fmt_vnd(val)})',
                payload={'score': score, 'tier': tier, 'upsells': preview['upsells'], 'scripts': scripts, 'email': cust_email},
                ai_engine=scripts['ai_engine'],
                resolved_by=actor,
            )
            db.session.add(AuditLog(
                admin_user=actor,
                action='agent_triage_quote',
                target_type='quote',
                target_id=q.id,
                details=f'AI Sale phân loại {tier} ({score}đ) -> Đang tư vấn',
                ip_address='agent',
            ))
            auto_count += 1
            if cust_email and cfg['auto_send_email']:
                email_dispatches.append({
                    'quote_id': q.id,
                    'to': cust_email,
                    'customer_name': q.customer_name,
                    'subject': scripts['email_subject'],
                    'body': scripts['email_body'],
                })
        else:
            reason = f'Giá trị {_fmt_vnd(val)} vượt ngưỡng tự động ({_fmt_vnd(cfg["max_auto_order_value"])})' if val > cfg['max_auto_order_value'] else 'Chế độ tự cập nhật trạng thái đang tắt'
            _log_agent_action(
                agent_role='sales',
                action_type='triage_quote',
                target_type='quote',
                target_id=q.id,
                status='pending_approval',
                estimated_revenue=val,
                summary=f'Lead VIP #{q.id} ({q.customer_name} · {_fmt_vnd(val)}) cần chủ shop duyệt chốt',
                payload={'quote_id': q.id, 'score': score, 'tier': tier, 'reason': reason, 'upsells': preview['upsells'], 'scripts': scripts, 'email': cust_email},
                ai_engine=scripts['ai_engine'],
            )
            pending_count += 1

        processed.append({
            'quote_id': q.id,
            'customer_name': q.customer_name,
            'phone': q.phone,
            'email': cust_email,
            'total_price': val,
            'score': score,
            'tier': tier,
            'action': 'executed' if within_guardrail else 'pending_approval',
            'upsells': preview['upsells'],
            'zalo_script': scripts['zalo_script'],
            'email_subject': scripts['email_subject'],
        })

    # Count due CSKH follow-ups (CRM + QuoteAdminState) and stale consulting quotes (>3 days)
    due_crm = CustomerProfile.query.filter(
        CustomerProfile.follow_up_on.isnot(None),
        CustomerProfile.follow_up_on <= today,
        CustomerProfile.status.notin_(('Đã chốt', 'Chưa chốt', 'Tạm dừng')),
    ).count()
    due_qstate = (
        db.session.query(Quote.id)
        .join(QuoteAdminState, Quote.id == QuoteAdminState.quote_id)
        .filter(
            QuoteAdminState.follow_up_on.isnot(None),
            QuoteAdminState.follow_up_on <= today,
            Quote.status.notin_(('Đã chốt', 'Đã xong', 'Đã hủy')),
        )
        .count()
    )
    due_cnt = max(due_crm, due_qstate)
    stale_cutoff = now - timedelta(days=3)
    stale_consulting = Quote.query.filter(
        Quote.status == 'Đang tư vấn',
        Quote.created_at <= stale_cutoff,
    ).order_by(Quote.total_price.desc()).limit(10).all()

    if not new_quotes:
        _log_agent_action(
            agent_role='cskh',
            action_type='sales_sprint',
            target_type='pipeline',
            target_id=today.isoformat(),
            status='executed',
            estimated_revenue=sum(int(q.total_price or 0) for q in stale_consulting),
            summary=f'Quét pipeline sạch: 0 báo giá mới tồn · {due_cnt} lịch hẹn CSKH · {len(stale_consulting)} báo giá Đang tư vấn quá 3 ngày.',
            payload={
                'due_followups': due_cnt,
                'stale_consulting_ids': [q.id for q in stale_consulting],
            },
            ai_engine=engine_used,
            resolved_by=actor,
        )

    db.session.commit()
    return {
        'success': True,
        'ai_engine': engine_used,
        'processed_count': len(processed),
        'auto_executed': auto_count,
        'pending_approval': pending_count,
        'due_followups_count': due_cnt,
        'stale_consulting_count': len(stale_consulting),
        'stale_consulting_ids': [q.id for q in stale_consulting],
        'items': processed,
        'email_dispatches': email_dispatches,
    }


def run_margin_ops_sprint(actor: str = 'agent:ops') -> dict:
    """Recalculates current month's 4 weekly clusters (non-manual orders) and flags margin/mockup risks."""
    cfg = get_company_config()
    if not cfg['company_enabled']:
        return {'success': False, 'message': 'Công ty AI đang tạm dừng.'}

    today = local_today()
    ym_str = f'{today.year:04d}-{today.month:02d}'
    updated_orders = 0

    if cfg['auto_recalc_batches']:
        for b in month_batches(today.year, today.month):
            res = recalculate_batch_costs(b['key'], include_manual=False)
            updated_orders += sum(info.get('updated', 0) for info in res.values())

    month_orders = CustomerOrder.query.filter(
        CustomerOrder.batch_key.like(f'{ym_str}-C%'),
        CustomerOrder.order_status != 'Đã hủy',
    ).all()
    missing_mockups = [o.id for o in month_orders if not o.mockup_image and o.order_status in ('Chờ duyệt mockup', 'Đang sản xuất')]
    low_margin = [
        {'id': o.id, 'label': o.display_label, 'margin_pct': round(((o.sell_total - o.cost_total) / o.sell_total) * 100, 1)}
        for o in month_orders
        if (o.sell_total or 0) > 0 and (((o.sell_total - o.cost_total) / o.sell_total) * 100) < cfg['min_gross_margin_pct']
    ]
    unpaid_total = sum(int(o.cost_total or 0) for o in month_orders if not o.supplier_paid)

    _log_agent_action(
        agent_role='ops',
        action_type='margin_ops',
        target_type='month',
        target_id=ym_str,
        status='executed',
        estimated_revenue=sum(int(o.sell_total or 0) for o in month_orders),
        summary=f'Đối soát cụm tháng {today.month:02d}/{today.year}: cập nhật {updated_orders} đơn · {len(missing_mockups)} thiếu mockup · {len(low_margin)} biên lãi thấp.',
        payload={
            'updated_orders': updated_orders,
            'missing_mockups': missing_mockups,
            'low_margin': low_margin,
            'unpaid_supplier_total': unpaid_total,
        },
        ai_engine='rule',
        resolved_by=actor,
    )
    db.session.commit()
    return {
        'success': True,
        'month': ym_str,
        'updated_orders': updated_orders,
        'missing_mockups_count': len(missing_mockups),
        'low_margin_count': len(low_margin),
        'low_margin': low_margin,
        'unpaid_supplier_total': unpaid_total,
    }


def agent_update_quote(quote_id: str, data: dict, actor: str = 'agent:sales') -> dict:
    """Allows Antigravity agents to update quote status, priority, follow_up_on, and internal notes safely."""
    q = db.session.get(Quote, quote_id)
    if not q:
        return {'success': False, 'error': 'Không tìm thấy báo giá.'}
    cfg = get_company_config()
    now = vietnam_now()

    allowed_statuses = ('Mới', 'Đang tư vấn', 'Đã gửi mẫu', 'Đã chốt', 'Đã xong', 'Đã hủy')
    new_status = (data.get('status') or '').strip()
    if new_status and new_status in allowed_statuses:
        if new_status == 'Đã hủy' and int(q.total_price or 0) > cfg['max_auto_order_value']:
            return {'success': False, 'error': 'Báo giá vượt ngưỡng tự động — cần chủ shop tự thao tác hủy.'}
        q.status = new_status

    st = db.session.get(QuoteAdminState, quote_id)
    if st is None:
        st = QuoteAdminState(quote_id=quote_id, internal_notes='', owner=actor, priority='normal', version=1, updated_at=now, updated_by=actor)
        db.session.add(st)

    if data.get('priority') in ('normal', 'high', 'urgent'):
        st.priority = data['priority']
    if data.get('follow_up_on'):
        from datetime import date as _date
        try:
            parsed_follow = _date.fromisoformat(str(data['follow_up_on']).strip())
            st.follow_up_on = parsed_follow
            prof = db.session.get(CustomerProfile, q.phone)
            if prof:
                prof.follow_up_on = parsed_follow
                prof.updated_at = now
                prof.updated_by = actor
        except ValueError:
            pass
    if data.get('note'):
        entry = f'[{now.strftime("%d/%m %H:%M")}] {actor}: {str(data["note"]).strip()[:500]}'
        st.internal_notes = f'{st.internal_notes}\n{entry}'.strip()

    st.updated_at = now
    st.updated_by = actor
    st.version = int(st.version or 1) + 1

    _log_agent_action(
        agent_role='sales',
        action_type='update_quote',
        target_type='quote',
        target_id=quote_id,
        status='executed',
        estimated_revenue=int(q.total_price or 0),
        summary=f'Cập nhật báo giá #{quote_id} -> {q.status} (ưu tiên {st.priority})',
        payload={'status': q.status, 'priority': st.priority},
        ai_engine='antigravity',
        resolved_by=actor,
    )
    db.session.add(AuditLog(
        admin_user=actor, action='agent_update_quote', target_type='quote',
        target_id=quote_id, details=f'Agent cập nhật #{quote_id} -> {q.status}', ip_address='agent',
    ))
    db.session.commit()
    return {'success': True, 'quote': q.to_dict(), 'priority': st.priority}


def agent_convert_quote_to_order(quote_id: str, actor: str = 'agent:sales') -> dict:
    """Converts a closed quote into a real CustomerOrder inside the active weekly cluster."""
    q = db.session.get(Quote, quote_id)
    if not q:
        return {'success': False, 'error': 'Không tìm thấy báo giá.'}

    existing = CustomerOrder.query.filter_by(quote_id=quote_id).first()
    if existing:
        return {'success': True, 'order_id': existing.id, 'already_exists': True, 'message': f'Báo giá #{quote_id} đã có đơn #{existing.id}.'}

    now = vietnam_now()
    today = local_today()
    bkey = default_batch_key(today)
    ptype = infer_product_type(q.category)
    qty = max(1, int(q.quantity or 10))
    sell_total = int(q.total_price or 0)
    sell_unit = int(q.unit_price or 0) or (round(sell_total / qty) if qty > 0 else 0)
    q_dict = q.to_dict()
    vat_status = f"VAT {q_dict.get('vat_rate') or 10}%" if q.include_vat else ''
    spec = f'{q.specs or q.category} · {q.customer_name}'[:255]
    acc_ids, acc_cost_u, acc_sell_u, _acc_names = resolve_order_accessories(
        q_dict.get('accessories') or [], ptype
    )

    order = CustomerOrder(
        id=generate_order_id(),
        customer_phone=q.phone,
        customer_name=q.customer_name,
        quote_id=q.id,
        order_date=today,
        batch_key=bkey,
        manual_batch_override=False,
        product_type=ptype,
        product_spec=spec,
        quantity=qty,
        sell_unit_price=sell_unit,
        sell_total=sell_total,
        cost_unit_price=0,
        cost_extra=0,
        cost_total=0,
        manual_cost_override=False,
        accessories_json=json.dumps(acc_ids, ensure_ascii=False),
        accessory_cost_unit=acc_cost_u,
        accessory_sell_unit=acc_sell_u,
        vat_status=vat_status,
        order_status='Chờ duyệt mockup',
        supplier_paid=False,
        notes=(q.notes or '')[:1000],
        created_at=now,
        updated_at=now,
        updated_by=actor,
    )
    q.status = 'Đã chốt'
    db.session.add(order)
    db.session.flush()
    recalculate_batch_costs(bkey, include_manual=False)

    _log_agent_action(
        agent_role='sales',
        action_type='convert_to_order',
        target_type='order',
        target_id=order.id,
        status='executed',
        estimated_revenue=sell_total,
        summary=f'Chuyển báo giá #{quote_id} thành đơn #{order.id} ({qty} cái · {_fmt_vnd(sell_total)}) vào {batch_label(bkey, short=True)}',
        payload={'quote_id': quote_id, 'order_id': order.id, 'batch_key': bkey},
        ai_engine='antigravity',
        resolved_by=actor,
    )
    db.session.add(AuditLog(
        admin_user=actor, action='agent_convert_order', target_type='order',
        target_id=order.id, details=f'Chuyển #{quote_id} -> đơn #{order.id}', ip_address='agent',
    ))
    db.session.commit()
    return {'success': True, 'order_id': order.id, 'batch_key': bkey, 'sell_total': sell_total, 'cost_total': order.cost_total}


def resolve_agent_action(action_id: int, decision: str, actor: str = 'admin') -> dict:
    """Owner 1-Tap Approve or Reject for escalated actions in AgentActionLog."""
    rec = db.session.get(AgentActionLog, action_id)
    if not rec:
        return {'success': False, 'error': 'Không tìm thấy yêu cầu duyệt.'}
    if rec.status != 'pending_approval':
        return {'success': False, 'error': 'Yêu cầu này đã được xử lý trước đó.'}

    now = vietnam_now()
    if decision == 'reject':
        rec.status = 'rejected'
        rec.resolved_at = now
        rec.resolved_by = actor
        if rec.action_type == 'outbound_email' and rec.target_id.isdigit():
            prospect = db.session.get(OutboundProspect, int(rec.target_id))
            if prospect and prospect.status == 'pending_approval':
                prospect.status = 'rejected'
                prospect.updated_at = now
        db.session.commit()
        return {'success': True, 'status': 'rejected', 'message': f'Đã từ chối đề xuất #{action_id}.'}

    payload = rec.payload
    if rec.action_type == 'create_quote' and isinstance(payload.get('params'), dict):
        res = agent_create_quote(payload['params'], actor=f'owner:{actor}', force_execute=True)
        if not res.get('success'):
            return res
        rec.status = 'approved'
        rec.target_id = res.get('quote_id', rec.target_id)
        rec.resolved_at = now
        rec.resolved_by = actor
        db.session.commit()
        return {'success': True, 'status': 'approved', 'quote_id': res.get('quote_id'), 'message': f'Đã duyệt & tạo báo giá #{res.get("quote_id")}.'}

    if rec.action_type == 'triage_quote' and rec.target_id:
        q = db.session.get(Quote, rec.target_id)
        if q and q.status == 'Mới':
            q.status = 'Đang tư vấn'
        rec.status = 'approved'
        rec.resolved_at = now
        rec.resolved_by = actor
        db.session.commit()
        return {'success': True, 'status': 'approved', 'message': f'Đã duyệt chăm sóc lead VIP #{rec.target_id}.'}

    if rec.action_type == 'outbound_email' and rec.target_id.isdigit():
        prospect_id = int(rec.target_id)
        transport = get_email_transport_status()
        if transport['configured']:
            send_res = agent_send_prospect_now(prospect_id, actor=f'owner:{actor}', auto_approve=True)
            if send_res.get('success'):
                return send_res
            # Even if SMTP failed, keep prospect approved and surface honest error
            prospect = db.session.get(OutboundProspect, prospect_id)
            if prospect and prospect.status == 'pending_approval':
                prospect.status = 'approved'
                prospect.updated_at = now
            rec.status = 'approved'
            rec.resolved_at = now
            rec.resolved_by = actor
            db.session.commit()
            return {'success': False, 'error': f'Đã duyệt bản nháp nhưng gửi email thất bại: {send_res.get("error")}'}
        prospect = db.session.get(OutboundProspect, prospect_id)
        if prospect and prospect.status == 'pending_approval':
            prospect.status = 'approved'
            prospect.updated_at = now
        rec.status = 'approved'
        rec.resolved_at = now
        rec.resolved_by = actor
        db.session.commit()
        target_email = prospect.email if prospect else rec.target_id
        return {
            'success': True,
            'status': 'approved',
            'sent': False,
            'message': (
                f'Đã duyệt bản nháp email tới {target_email} (CHƯA gửi tự động vì web chưa cài SMTP_USER/SMTP_PASS '
                f'và chưa kết nối Gmail Antigravity). Hãy bấm "Mở Gmail soạn sẵn" ở mục Săn Khách hoặc cấu hình SMTP/Gmail.'
            ),
        }

    rec.status = 'approved'
    rec.resolved_at = now
    rec.resolved_by = actor
    db.session.commit()
    return {'success': True, 'status': 'approved', 'message': f'Đã duyệt đề xuất #{action_id}.'}


# ---------------------------------------------------------------------------
# Employee #5: Social Lead Hunter (Agent Reach -> Dedup -> B2B Email Outreach)
# ---------------------------------------------------------------------------

_OUTREACH_EMAIL_RE = re.compile(r'^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$')
_BLOCKED_LOCAL_PREFIXES = (
    'noreply', 'no-reply', 'donotreply', 'do-not-reply',
    'mailer-daemon', 'postmaster', 'bounce', 'notifications',
)
_ALLOWED_PLATFORMS = {
    'facebook', 'linkedin', 'instagram', 'twitter', 'tiktok',
    'youtube', 'reddit', 'github', 'web', 'agent_reach', 'manual',
}
_ICP_LABELS = {
    'su_kien': 'Sự kiện / Hội thảo',
    'doanh_nghiep': 'Doanh nghiệp / Văn phòng',
    'truong_hoc': 'Trường học / Đại học',
    'benh_vien': 'Bệnh viện / Phòng khám',
    'clb_fandom': 'CLB / Cộng đồng',
}
_HUNTER_PRODUCT_NAMES = {
    'lanyard': 'Dây đeo thẻ lụa satin in chuyển nhiệt 2 mặt',
    'pvc': 'Thẻ nhựa PVC 4 lớp chuẩn ISO 7810',
    'holder': 'Vỏ / Bao đựng thẻ ABS in UV logo',
}
_HUNTER_SAMPLE_IMAGES = {
    'lanyard': [
        ('media_1789714507972.jpg', 'Mẫu dây đeo thẻ lụa satin & yoyo thực tế'),
        ('media_1789714507975.jpg', 'Mẫu dây đeo thẻ doanh nghiệp in 2 mặt'),
        ('media_1789714507982.jpg', 'Mẫu dây đeo thẻ sự kiện / trường học'),
    ],
    'pvc': [
        ('media_1789319927667.jpg', 'Mẫu thẻ nhựa PVC 4 lớp sự kiện'),
        ('media_1789319983784.jpg', 'Mẫu thẻ nhựa PVC in 2 mặt sắc nét'),
        ('media_1789287481503.jpg', 'Mẫu thẻ nhựa PVC nhân viên chuẩn ATM'),
    ],
    'holder': [
        ('media_1789317114085.jpg', 'Mẫu vỏ đựng thẻ ABS đứng in UV'),
        ('media_1789287073763.jpg', 'Mẫu vỏ đựng thẻ ABS ngang in UV'),
        ('media_1789320043265.jpg', 'Mẫu vỏ đựng thẻ thực tế tại xưởng'),
    ],
}
_OPTOUT_FOOTER = (
    'Nếu đơn vị hiện chưa có nhu cầu, Anh/Chị chỉ cần phản hồi "Không nhận tin" để bên em ngừng liên hệ.'
)


def _validate_outreach_email(raw_email: str) -> str:
    email = str(raw_email or '').strip().lower()
    if not email or len(email) > 254 or not _OUTREACH_EMAIL_RE.match(email):
        return ''
    local_part = email.split('@', 1)[0]
    if any(local_part == p or local_part.startswith(p + '+') or local_part.startswith(p + '.') for p in _BLOCKED_LOCAL_PREFIXES):
        return ''
    return email


def _normalize_hunter_product(raw_cat: str) -> str:
    val = str(raw_cat or '').strip().lower()
    if val in ('pvc', 'the', 'thẻ', 'the_nhua', 'card'):
        return 'pvc'
    if val in ('holder', 'vo', 'vỏ', 'bao', 'card_holder'):
        return 'holder'
    return 'lanyard'


def get_outreach_sample_images(raw_cat: str, site_origin: str = 'https://tagluxe.store') -> list:
    """Returns 3 curated real workshop product sample photos for the given product category."""
    cat = _normalize_hunter_product(raw_cat)
    origin = (site_origin or 'https://tagluxe.store').rstrip('/')
    uploads_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', '..', 'frontend', 'storefront', 'static', 'uploads')
    )
    items = []
    for filename, label in _HUNTER_SAMPLE_IMAGES.get(cat, _HUNTER_SAMPLE_IMAGES['lanyard']):
        local_path = os.path.join(uploads_dir, filename)
        items.append({
            'filename': filename,
            'label': label,
            'local_path': local_path if os.path.isfile(local_path) else '',
            'url': f'{origin}/static/uploads/{filename}',
        })
    return items


def _serialize_prospect(rec: OutboundProspect, site_origin: str = 'https://tagluxe.store') -> dict:
    d = rec.to_dict()
    d['sample_images'] = get_outreach_sample_images(rec.recommended_product, site_origin=site_origin)
    return d


def build_outreach_email(prospect: dict, cfg: dict = None, site_origin: str = 'https://tagluxe.store') -> dict:
    """Drafts a short, polite Vietnamese B2B price-introduction email with attached workshop product photos (NO Demo 2D tool links)."""
    cfg = cfg or get_company_config()
    origin = (site_origin or 'https://tagluxe.store').rstrip('/')
    hotline = (cfg.get('hotline_phone') or '0343 019 097').strip()
    secondary_hotline = (cfg.get('secondary_hotline') or '').strip()
    hotline_sig = f'{hotline} (Quốc Huy)'
    if secondary_hotline and secondary_hotline != hotline:
        hotline_sig += f' · {secondary_hotline} (Thanh Thảo)'

    company = str(prospect.get('company_or_org') or 'Quý Đơn Vị').strip()[:180]
    contact = str(prospect.get('contact_name') or '').strip()[:120]
    icp = str(prospect.get('icp_segment') or 'su_kien').strip().lower()
    if icp not in _ICP_LABELS:
        icp = 'su_kien'
    cat = _normalize_hunter_product(prospect.get('recommended_product'))
    try:
        qty = max(10, min(100_000, int(prospect.get('estimated_qty') or 100)))
    except (TypeError, ValueError):
        qty = 100

    pricing = calculate_product_price(category=cat, quantity=qty, width='2.0', include_vat=False)
    unit_price = int(pricing.get('unit_price') or 0)
    total_price = int(pricing.get('total_price') or (unit_price * qty))
    prod_short = {
        'lanyard': 'Dây đeo thẻ lụa satin',
        'pvc': 'Thẻ nhựa PVC 4 lớp',
        'holder': 'Vỏ đựng thẻ ABS in UV',
    }[cat]
    sample_images = get_outreach_sample_images(cat, site_origin=origin)

    greeting = f'Kính gửi {contact} — {company},' if contact else f'Kính gửi Anh/Chị phụ trách tại {company},'

    if icp == 'truong_hoc':
        subject = f'[{company}] Chào giá xưởng in {prod_short} cho trường / sự kiện — TAGLUXE'
    elif icp == 'su_kien':
        subject = f'[{company}] Chào giá xưởng in {prod_short} cho sự kiện — TAGLUXE'
    else:
        subject = f'[{company}] Chào giá xưởng in {prod_short} — TAGLUXE'

    body = (
        f'{greeting}\n\n'
        f'TAGLUXE là xưởng in trực tiếp dây đeo thẻ lụa satin, thẻ nhựa PVC và vỏ đựng thẻ theo yêu cầu (nhận từ 10 cái, có xuất hóa đơn VAT 10%).\n\n'
        f'Em xin gửi mức giá xưởng tham khảo cho hạng mục {prod_short}:\n'
        f'• Mốc {qty} cái: {_fmt_vnd(unit_price)}/cái (tạm tính {_fmt_vnd(total_price)} chưa VAT)\n\n'
        f'Em có gửi kèm một vài ảnh sản phẩm thực tế tại xưởng để Anh/Chị tham khảo chất lượng in. '
        f'Rất mong có cơ hội được hợp tác cùng {company} trong các chương trình sắp tới.\n\n'
        f'Trân trọng,\n'
        f'TAGLUXE · {origin}\n'
        f'Zalo / Hotline: {hotline_sig}\n\n'
        f'{_OPTOUT_FOOTER}'
    )

    ai_engine = 'rule'
    ai_text, engine_used = _call_gemini_text(
        system_prompt=(
            'Bạn là nhân viên kinh doanh xưởng in TAGLUXE (chỉ có 3 sản phẩm: Dây đeo thẻ lụa satin, Thẻ nhựa PVC 4 lớp, Vỏ đựng thẻ ABS; '
            'KHÔNG nhắc tới Combo, KHÔNG nhắc tên công ty Đức Anh hay MST). '
            'Viết 1 email chào hàng tiếng Việt THẬT NGẮN GỌN (< 85 chữ), lịch sự, tinh tế: '
            'CHỈ chào giá tham khảo, nhắc có đính kèm vài ảnh sản phẩm thực tế và bày tỏ mong muốn hợp tác. '
            'TUYỆT ĐỐI KHÔNG đưa link công cụ Demo 2D / Mockup hay nhiều đường link công cụ rườm rà. '
            f'Dùng ĐÚNG số Zalo/Hotline {hotline_sig} và giữ câu từ chối nhận tin ở cuối. Trả về đúng định dạng:\n'
            'SUBJECT: <tiêu đề>\nBODY:\n<nội dung>'
        ),
        user_prompt=(
            f'Đơn vị: {company}\nNgười nhận: {contact or "Anh/Chị phụ trách"}\n'
            f'Sản phẩm: {prod_short} × {qty} cái ({_fmt_vnd(unit_price)}/cái, tạm tính {_fmt_vnd(total_price)} chưa VAT)\n'
            f'Website: {origin}\nZalo/Hotline bắt buộc: {hotline_sig}\n'
            f'Footer bắt buộc: {_OPTOUT_FOOTER}'
        ),
        cfg=cfg,
    )
    if ai_text and 'SUBJECT:' in ai_text and 'BODY:' in ai_text:
        try:
            subj_part, body_part = ai_text.split('BODY:', 1)
            parsed_subj = subj_part.replace('SUBJECT:', '').strip().splitlines()[0].strip()[:240]
            parsed_body = body_part.strip()
            low_body = parsed_body.lower()
            forbidden = ('tao-mockup-mien-phi', 'demo 2d', 'mockup', 'combo', 'đức anh', '0101547663', '0394.467.856')
            if parsed_subj and 45 <= len(parsed_body) <= 900 and not any(bad in low_body for bad in forbidden):
                if 'Không nhận tin' not in parsed_body:
                    parsed_body = f'{parsed_body}\n\n{_OPTOUT_FOOTER}'
                if hotline not in parsed_body:
                    parsed_body = f'{parsed_body}\nZalo / Hotline: {hotline_sig}'
                subject = parsed_subj
                body = parsed_body
                ai_engine = engine_used
        except Exception:
            pass

    return {
        'subject': subject[:255],
        'body': body,
        'recommended_product': cat,
        'estimated_qty': qty,
        'unit_price': unit_price,
        'estimated_value': total_price,
        'sample_images': sample_images,
        'ai_engine': ai_engine,
    }


def send_outbound_email_direct(to_email: str, subject: str, body: str, sample_images: list = None) -> tuple:
    """Sends a real email from the server via HTTPS-443 APIs (Brevo/Resend/Apps Script) or SMTP.

    Returns (ok: bool, message_id_or_error: str, provider: str).
    """
    transport = get_email_transport_status()
    if not transport['configured']:
        return False, 'Chưa cấu hình BREVO_API_KEY, RESEND_API_KEY, OUTREACH_MAIL_WEBHOOK_URL hoặc SMTP trên server.', 'none'

    from_name = (os.environ.get('SMTP_FROM_NAME') or 'TAGLUXE · Xưởng In Dây Đeo Thẻ').strip()

    if transport['provider'] == 'brevo':
        try:
            import base64
            import requests
            api_key = (os.environ.get('BREVO_API_KEY') or '').strip()
            payload = {
                'sender': {'name': from_name, 'email': transport['sender']},
                'to': [{'email': to_email}],
                'replyTo': {'email': transport['sender']},
                'subject': subject,
                'textContent': body,
            }
            attachments = []
            for img in (sample_images or [])[:3]:
                lpath = img.get('local_path') or ''
                if lpath and os.path.isfile(lpath):
                    with open(lpath, 'rb') as fp:
                        attachments.append({
                            'name': img.get('filename') or os.path.basename(lpath),
                            'content': base64.b64encode(fp.read()).decode('ascii'),
                        })
            if attachments:
                payload['attachment'] = attachments
            resp = requests.post(
                'https://api.brevo.com/v3/smtp/email',
                headers={'api-key': api_key, 'Content-Type': 'application/json', 'Accept': 'application/json'},
                json=payload,
                timeout=(5, 22),
            )
            if 200 <= resp.status_code < 300:
                mid = (resp.json() or {}).get('messageId') or f'brevo:{uuid.uuid4().hex[:12]}'
                return True, str(mid), 'brevo'
            return False, f'Lỗi Brevo HTTP {resp.status_code}: {resp.text[:200]}', 'brevo'
        except Exception as exc:
            logger.warning('[OUTBOUND_BREVO_ERROR] to=%s err=%s', to_email, exc)
            return False, f'Lỗi kết nối Brevo ({exc})', 'brevo'

    if transport['provider'] == 'resend':
        try:
            import requests
            api_key = (os.environ.get('RESEND_API_KEY') or '').strip()
            resp = requests.post(
                'https://api.resend.com/emails',
                headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                json={
                    'from': transport['sender'],
                    'to': [to_email],
                    'subject': subject,
                    'text': body,
                },
                timeout=(5, 18),
            )
            if 200 <= resp.status_code < 300:
                rid = (resp.json() or {}).get('id') or f'resend:{uuid.uuid4().hex[:12]}'
                return True, str(rid), 'resend'
            return False, f'Lỗi Resend HTTP {resp.status_code}: {resp.text[:200]}', 'resend'
        except Exception as exc:
            logger.warning('[OUTBOUND_RESEND_ERROR] to=%s err=%s', to_email, exc)
            return False, f'Lỗi Resend ({exc})', 'resend'

    if transport['provider'] == 'apps_script':
        try:
            import requests
            url = (os.environ.get('OUTREACH_MAIL_WEBHOOK_URL') or '').strip()
            secret = (os.environ.get('OUTREACH_MAIL_WEBHOOK_SECRET') or os.environ.get('GOOGLE_SHEET_SECRET') or '').strip()
            resp = requests.post(
                url,
                json={
                    'action': 'send_outreach_email',
                    'secret': secret,
                    'to': to_email,
                    'subject': subject,
                    'body': body,
                    'from_name': from_name,
                },
                timeout=(5, 20),
            )
            if resp.status_code == 200:
                j = {}
                try:
                    j = resp.json()
                except Exception:
                    pass
                if j.get('status') == 'success' or j.get('sent') is True:
                    return True, str(j.get('message_id') or f'gas:{uuid.uuid4().hex[:10]}'), 'apps_script'
                return False, f'Apps Script từ chối: {j.get("message") or resp.text[:160]}', 'apps_script'
            return False, f'Apps Script HTTP {resp.status_code}: {resp.text[:160]}', 'apps_script'
        except Exception as exc:
            logger.warning('[OUTBOUND_GAS_ERROR] to=%s err=%s', to_email, exc)
            return False, f'Lỗi Apps Script ({exc})', 'apps_script'

    if transport['provider'] == 'smtp':
        smtp_user = (os.environ.get('SMTP_USER') or '').strip()
        smtp_pass = re.sub(r'\s+', '', os.environ.get('SMTP_PASS') or '')
        from_addr = transport['sender']
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = formataddr((from_name, from_addr))
        msg['To'] = to_email
        msg['Reply-To'] = from_addr
        msg_id = make_msgid(domain='tagluxe.store')
        msg['Message-ID'] = msg_id
        msg.set_content(body, subtype='plain', charset='utf-8')
        for img in (sample_images or [])[:3]:
            lpath = img.get('local_path') or ''
            if lpath and os.path.isfile(lpath):
                with open(lpath, 'rb') as fp:
                    msg.add_attachment(
                        fp.read(),
                        maintype='image',
                        subtype='jpeg',
                        filename=img.get('filename') or os.path.basename(lpath),
                    )
        host = transport['host']
        port = transport['port']
        try:
            if port == 465:
                with smtplib.SMTP_SSL(host, port, timeout=8) as srv:
                    srv.login(smtp_user, smtp_pass)
                    srv.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=8) as srv:
                    srv.ehlo()
                    srv.starttls()
                    srv.ehlo()
                    srv.login(smtp_user, smtp_pass)
                    srv.send_message(msg)
            return True, msg_id, 'smtp'
        except (TimeoutError, OSError) as exc:
            logger.warning('[OUTBOUND_SMTP_NET_ERROR] host=%s port=%s err=%s', host, port, exc)
            return (
                False,
                f'Không kết nối được {host}:{port} ({exc}). '
                'LƯU Ý: Render gói Free CHẶN cổng SMTP 25/465/587! Để gửi trực tiếp từ web trên Render Free, '
                'hãy thêm biến BREVO_API_KEY (miễn phí 300 mail/ngày qua HTTPS 443, dùng được Gmail của bạn) hoặc dùng Nhân viên AI Antigravity gửi qua Gmail đã kết nối.',
                'smtp',
            )
        except Exception as exc:
            logger.warning('[OUTBOUND_SMTP_ERROR] to=%s err=%s', to_email, exc)
            return False, f'Lỗi SMTP ({exc})', 'smtp'

    return False, 'Không tìm thấy cổng gửi email hợp lệ.', 'none'


def agent_send_test_email(to_email: str, actor: str = 'admin') -> dict:
    """Admin Test Mode: sends a real diagnostic email through the server's active mail transport."""
    clean_to = _validate_outreach_email(to_email)
    if not clean_to:
        return {'success': False, 'error': 'Địa chỉ email test không hợp lệ.'}
    cfg = get_company_config()
    transport = get_email_transport_status()
    hotline = cfg.get('hotline_phone') or '0343 019 097'
    now_str = vietnam_now().strftime('%d/%m/%Y %H:%M:%S')
    subject = f'[TEST TAGLUXE] Kiểm tra gửi email tự động ({now_str})'
    body = (
        f'Xin chào chủ shop TAGLUXE,\n\n'
        f'Đây là email TEST từ Chế độ Test Admin tại https://tagluxe.store/admin/ai-company.\n'
        f'• Cổng gửi: {transport.get("provider", "none").upper()} ({transport.get("host")}:{transport.get("port")})\n'
        f'• Người gửi: {transport.get("sender")}\n'
        f'• Hotline / Zalo đang áp dụng trong email AI: {hotline}\n'
        f'• Thời gian test (giờ VN): {now_str}\n\n'
        f'Nếu bạn nhận được thư này nghĩa là cổng gửi email tự động trên trang Admin đã hoạt động 100%!'
    )
    ok, msg_or_err, provider = send_outbound_email_direct(clean_to, subject, body)
    return {
        'success': ok,
        'provider': provider,
        'transport': transport,
        'to': clean_to,
        'message_id': msg_or_err if ok else '',
        'message': f'✓ Đã gửi email TEST thành công qua {provider.upper()} tới {clean_to}! (Mã: {msg_or_err})' if ok else msg_or_err,
        'error': '' if ok else msg_or_err,
    }


def _today_outreach_sent_count() -> int:
    now = vietnam_now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return OutboundProspect.query.filter(
        OutboundProspect.sent_at.isnot(None),
        OutboundProspect.sent_at >= today_start,
    ).count()


def agent_ingest_prospects(
    prospects: list,
    actor: str = 'agent:hunter',
    site_origin: str = 'https://tagluxe.store',
    bypass_qualification: bool = False,
) -> dict:
    """Ingests public B2B leads, enforcing strict buyer-intent qualification, future-event dates, daily cap & CRM dedup."""
    from backend.services.lead_qualification import evaluate_prospect_qualification

    cfg = get_company_config()
    if not cfg['company_enabled'] or not cfg.get('auto_hunt_prospects', True):
        return {'success': False, 'error': 'Phòng Săn Khách (Lead Hunter) đang tạm tắt trong cấu hình.'}

    if isinstance(prospects, dict):
        prospects = [prospects]
    if not isinstance(prospects, list) or not prospects:
        return {'success': False, 'error': 'Danh sách khách tiềm năng trống.'}

    now = vietnam_now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    daily_limit = max(1, int(cfg.get('max_daily_outreach_emails', 15)))
    max_daily_discover = max(1, int(cfg.get('max_daily_prospects_discovered', 8)))
    min_lead_score = max(40, int(cfg.get('min_lead_score', 65)))
    min_event_lead_days = max(3, int(cfg.get('min_event_lead_days', 10)))
    require_approval = bool(cfg.get('require_outreach_approval', True))

    discovered_today = OutboundProspect.query.filter(OutboundProspect.created_at >= today_start).count()

    # Preload existing emails in CRM / Quotes / OutboundProspects for strict dedup
    existing_prospect_emails = {
        (r[0] or '').strip().lower()
        for r in db.session.query(OutboundProspect.email).all()
        if r[0]
    }
    existing_crm_emails = {
        (r[0] or '').strip().lower()
        for r in db.session.query(CustomerProfile.email).filter(CustomerProfile.email != '').all()
        if r[0]
    }
    existing_quote_emails = {
        (r[0] or '').strip().lower()
        for r in db.session.query(Quote.email).filter(Quote.email != '').all()
        if r[0]
    }
    seen_in_batch = set()

    sent_or_approved_today = _today_outreach_sent_count() + OutboundProspect.query.filter_by(status='approved').count()

    created_items = []
    skipped_duplicates = []
    skipped_invalid = []
    skipped_unqualified = []

    for raw in prospects[:50]:
        if not isinstance(raw, dict):
            skipped_invalid.append({'reason': 'Định dạng không hợp lệ'})
            continue

        email = _validate_outreach_email(raw.get('email', ''))
        company = str(raw.get('company_or_org') or raw.get('company') or '').strip()[:180]
        if not email:
            skipped_invalid.append({'company': company, 'email': str(raw.get('email') or ''), 'reason': 'Email không hợp lệ hoặc là địa chỉ noreply'})
            continue
        if len(company) < 2:
            skipped_invalid.append({'email': email, 'reason': 'Thiếu tên công ty / tổ chức'})
            continue

        if email in seen_in_batch or email in existing_prospect_emails or email in existing_crm_emails or email in existing_quote_emails:
            skipped_duplicates.append({'email': email, 'company_or_org': company})
            continue

        platform = str(raw.get('source_platform') or 'agent_reach').strip().lower()[:40]
        if platform not in _ALLOWED_PLATFORMS:
            platform = 'agent_reach'
        icp = str(raw.get('icp_segment') or 'su_kien').strip().lower()[:40]
        if icp not in _ICP_LABELS:
            icp = 'su_kien'
        cat = _normalize_hunter_product(raw.get('recommended_product'))
        try:
            qty = max(10, min(100_000, int(raw.get('estimated_qty') or 100)))
        except (TypeError, ValueError):
            qty = 100

        # Hard Guardrail: enforce daily discovery cap & strict buyer-intent qualification for all automated ingests
        qual_score = 0
        qual_reason = ''
        if not bypass_qualification:
            if (discovered_today + len(created_items)) >= max_daily_discover:
                skipped_unqualified.append({
                    'company_or_org': company,
                    'email': email,
                    'score': 0,
                    'reason': f'Đã chạm giới hạn cào khách mới hôm nay ({max_daily_discover} khách/ngày)',
                })
                continue
            qual = evaluate_prospect_qualification(
                {
                    'company_or_org': company,
                    'email': email,
                    'source_url': raw.get('source_url', ''),
                    'website': raw.get('website', '') or raw.get('source_url', ''),
                    'source_platform': platform,
                    'icp_segment': icp,
                    'signal_summary': raw.get('signal_summary', ''),
                    'event_date': raw.get('event_date', ''),
                    'estimated_qty': qty,
                },
                today=now.date(),
                min_event_lead_days=min_event_lead_days,
                min_lead_score=min_lead_score,
            )
            if not qual['qualified']:
                skipped_unqualified.append({
                    'company_or_org': company,
                    'email': email,
                    'score': qual['score'],
                    'reason': qual['reason'],
                })
                continue
            qual_score = qual['score']
            qual_reason = qual['reason']

        seen_in_batch.add(email)

        raw_signal = str(raw.get('signal_summary') or '').strip()
        if qual_score and not raw_signal.startswith('[Điểm mua'):
            final_signal = f'[Điểm mua {qual_score}/100] {raw_signal or qual_reason}'[:1000]
        else:
            final_signal = raw_signal[:1000]

        draft = build_outreach_email(
            {
                'company_or_org': company,
                'contact_name': raw.get('contact_name', ''),
                'icp_segment': icp,
                'signal_summary': final_signal,
                'recommended_product': cat,
                'estimated_qty': qty,
            },
            cfg=cfg,
            site_origin=site_origin,
        )

        custom_subj = str(raw.get('email_subject') or '').strip()[:255]
        custom_body = str(raw.get('email_body') or '').strip()
        final_subject = custom_subj or draft['subject']
        final_body = custom_body or draft['body']
        if 'Không nhận tin' not in final_body:
            final_body = f'{final_body}\n\n{_OPTOUT_FOOTER}'

        # Guardrail: require approval by default or if daily outreach cap is already reached
        over_cap = sent_or_approved_today >= daily_limit
        initial_status = 'pending_approval' if (require_approval or over_cap) else 'approved'
        if initial_status == 'approved':
            sent_or_approved_today += 1

        rec = OutboundProspect(
            source_platform=platform,
            source_url=str(raw.get('source_url') or '').strip()[:500],
            company_or_org=company,
            contact_name=str(raw.get('contact_name') or '').strip()[:120],
            email=email,
            phone=str(raw.get('phone') or '').strip()[:30],
            icp_segment=icp,
            signal_summary=final_signal,
            recommended_product=draft['recommended_product'],
            estimated_qty=draft['estimated_qty'],
            estimated_value=draft['estimated_value'],
            email_subject=final_subject,
            email_body=final_body,
            status=initial_status,
            created_at=now,
            updated_at=now,
            created_by=actor[:80],
        )
        db.session.add(rec)
        db.session.flush()

        reasons = []
        if require_approval:
            reasons.append('Bật chế độ chủ shop duyệt 1 chạm trước khi gửi email chào hàng.')
        if over_cap:
            reasons.append(f'Đã chạm hạn mức gửi trong ngày ({daily_limit} email/ngày).')

        _log_agent_action(
            agent_role='hunter',
            action_type='outbound_email',
            target_type='outbound_prospect',
            target_id=str(rec.id),
            status='pending_approval' if initial_status == 'pending_approval' else 'executed',
            estimated_revenue=rec.estimated_value,
            summary=f'Săn khách [{platform}] {company} ({email}) · gợi ý {qty} {cat} (~{_fmt_vnd(rec.estimated_value)})',
            payload={
                'prospect_id': rec.id,
                'email': email,
                'company_or_org': company,
                'source_platform': platform,
                'email_subject': final_subject,
                'reasons': reasons,
            },
            ai_engine=draft['ai_engine'],
            resolved_by='' if initial_status == 'pending_approval' else actor,
        )
        created_items.append(_serialize_prospect(rec, site_origin=site_origin))

    db.session.commit()
    return {
        'success': True,
        'created_count': len(created_items),
        'skipped_duplicates_count': len(skipped_duplicates),
        'skipped_invalid_count': len(skipped_invalid),
        'skipped_unqualified_count': len(skipped_unqualified),
        'prospects': created_items,
        'skipped_duplicates': skipped_duplicates,
        'skipped_invalid': skipped_invalid,
        'skipped_unqualified': skipped_unqualified,
        'discovered_today': discovered_today + len(created_items),
        'max_daily_prospects_discovered': max_daily_discover,
        'daily_limit': daily_limit,
        'sent_today': _today_outreach_sent_count(),
    }


def agent_list_prospects(status: str = '', limit: int = 30) -> dict:
    """Lists outbound prospects filtered by status along with daily send quota."""
    cfg = get_company_config()
    daily_limit = max(1, int(cfg.get('max_daily_outreach_emails', 15)))
    sent_today = _today_outreach_sent_count()
    q = OutboundProspect.query
    st = str(status or '').strip().lower()
    if st in ('pending_approval', 'approved', 'sent', 'replied', 'opted_out', 'rejected'):
        q = q.filter_by(status=st)
    limit = max(1, min(100, int(limit or 30)))
    rows = q.order_by(OutboundProspect.created_at.desc()).limit(limit).all()
    return {
        'success': True,
        'daily_limit': daily_limit,
        'sent_today': sent_today,
        'remaining_today': max(0, daily_limit - sent_today),
        'email_transport': get_email_transport_status(),
        'count': len(rows),
        'prospects': [_serialize_prospect(r) for r in rows],
    }


def agent_send_prospect_now(prospect_id: int, actor: str = 'admin', auto_approve: bool = False) -> dict:
    """Actually transmits an outreach email via server SMTP/Resend, enforcing opt-out & daily limits."""
    rec = db.session.get(OutboundProspect, prospect_id)
    if not rec:
        return {'success': False, 'error': 'Không tìm thấy khách tiềm năng này.'}
    if rec.status == 'opted_out':
        return {'success': False, 'error': f'Email {rec.email} đã từ chối nhận tin (opted_out) — tuyệt đối không gửi lại.'}
    if rec.status == 'rejected':
        return {'success': False, 'error': 'Khách tiềm năng này đã bị từ chối duyệt.'}
    if rec.status == 'pending_approval' and not auto_approve:
        return {'success': False, 'error': 'Bản nháp này chưa được chủ shop duyệt.'}

    cfg = get_company_config()
    daily_limit = max(1, int(cfg.get('max_daily_outreach_emails', 15)))
    sent_today = _today_outreach_sent_count()
    if sent_today >= daily_limit and rec.status != 'sent':
        return {'success': False, 'error': f'Đã đạt hạn mức gửi tối đa {daily_limit} email chào hàng hôm nay.'}

    # Ensure hotline in body never contains accidental placeholder
    if '0394.467.856' in (rec.email_body or ''):
        rec.email_body = rec.email_body.replace('0394.467.856', cfg.get('hotline_phone') or '0343 019 097')

    transport = get_email_transport_status()
    now = vietnam_now()
    if not transport['configured']:
        if rec.status == 'pending_approval' and auto_approve:
            rec.status = 'approved'
            rec.updated_at = now
            for log in AgentActionLog.query.filter_by(action_type='outbound_email', target_id=str(rec.id), status='pending_approval').all():
                log.status = 'approved'
                log.resolved_at = now
                log.resolved_by = actor
            db.session.commit()
        return {
            'success': False,
            'needs_transport': True,
            'error': (
                'Web chưa cấu hình cổng gửi email tự động (SMTP_USER + SMTP_PASS trên Render) nên email CHƯA gửi đi. '
                'Bạn hãy bấm "Mở Gmail soạn sẵn" ngay cạnh để gửi trong 1 chạm, hoặc cài Gmail App Password trên Render / kết nối Gmail trong Antigravity.'
            ),
        }

    ok, result_or_err, provider = send_outbound_email_direct(
        rec.email,
        rec.email_subject,
        rec.email_body,
        sample_images=get_outreach_sample_images(rec.recommended_product),
    )
    if not ok:
        if rec.status == 'pending_approval' and auto_approve:
            rec.status = 'approved'
            rec.updated_at = now
            db.session.commit()
        return {'success': False, 'error': f'Không gửi được email qua {provider.upper()}: {result_or_err}'}

    rec.status = 'sent'
    rec.sent_at = now
    rec.updated_at = now
    rec.gmail_message_id = str(result_or_err)[:120]
    for log in AgentActionLog.query.filter_by(action_type='outbound_email', target_id=str(rec.id), status='pending_approval').all():
        log.status = 'approved'
        log.resolved_at = now
        log.resolved_by = actor
    _log_agent_action(
        agent_role='hunter',
        action_type='outbound_email_sent',
        target_type='outbound_prospect',
        target_id=str(rec.id),
        status='executed',
        estimated_revenue=rec.estimated_value,
        summary=f'Đã gửi email thật ({provider.upper()}) tới {rec.company_or_org} ({rec.email})',
        payload={'prospect_id': rec.id, 'email': rec.email, 'provider': provider, 'message_id': rec.gmail_message_id},
        ai_engine=provider,
        resolved_by=actor,
    )
    db.session.commit()
    return {
        'success': True,
        'sent': True,
        'provider': provider,
        'prospect': rec.to_dict(),
        'message': f'Đã gửi email THẬT thành công qua {provider.upper()} tới {rec.email}!',
    }


def agent_refresh_unsent_drafts(actor: str = 'admin', site_origin: str = 'https://tagluxe.store') -> dict:
    """Regenerates drafts for all pending_approval / approved prospects using current real hotline & DB pricing."""
    cfg = get_company_config()
    now = vietnam_now()
    rows = OutboundProspect.query.filter(OutboundProspect.status.in_(('pending_approval', 'approved'))).all()
    refreshed = 0
    for rec in rows:
        draft = build_outreach_email(
            {
                'company_or_org': rec.company_or_org,
                'contact_name': rec.contact_name,
                'icp_segment': rec.icp_segment,
                'signal_summary': rec.signal_summary,
                'recommended_product': rec.recommended_product,
                'estimated_qty': rec.estimated_qty,
            },
            cfg=cfg,
            site_origin=site_origin,
        )
        rec.email_subject = draft['subject']
        rec.email_body = draft['body']
        rec.estimated_value = draft['estimated_value']
        rec.updated_at = now
        refreshed += 1
    db.session.commit()
    return {'success': True, 'refreshed_count': refreshed, 'hotline_phone': cfg.get('hotline_phone')}


def agent_update_prospect_status(
    prospect_id: int,
    action: str,
    gmail_message_id: str = '',
    actor: str = 'admin',
    site_origin: str = 'https://tagluxe.store',
) -> dict:
    """Updates an OutboundProspect lifecycle state (approve, approve_and_send, send_now, redraft, reopen, reject, mark_sent, replied, opt_out)."""
    rec = db.session.get(OutboundProspect, prospect_id)
    if not rec:
        return {'success': False, 'error': 'Không tìm thấy khách tiềm năng này.'}

    now = vietnam_now()
    cfg = get_company_config()
    daily_limit = max(1, int(cfg.get('max_daily_outreach_emails', 15)))
    act = str(action or '').strip().lower()

    if rec.status == 'opted_out' and act in ('approve', 'approve_and_send', 'send_now', 'mark_sent', 'reopen'):
        return {'success': False, 'error': f'Email {rec.email} đã từ chối nhận tin (opted_out) — tuyệt đối không gửi lại.'}

    if act == 'approve_and_send':
        return agent_send_prospect_now(prospect_id, actor=actor, auto_approve=True)

    if act == 'send_now':
        return agent_send_prospect_now(prospect_id, actor=actor, auto_approve=False)

    if act == 'redraft':
        draft = build_outreach_email(
            {
                'company_or_org': rec.company_or_org,
                'contact_name': rec.contact_name,
                'icp_segment': rec.icp_segment,
                'signal_summary': rec.signal_summary,
                'recommended_product': rec.recommended_product,
                'estimated_qty': rec.estimated_qty,
            },
            cfg=cfg,
            site_origin=site_origin,
        )
        rec.email_subject = draft['subject']
        rec.email_body = draft['body']
        rec.estimated_value = draft['estimated_value']
        rec.updated_at = now
        db.session.commit()
        return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã soạn lại nội dung email với số Zalo/Hotline {cfg.get("hotline_phone")} cho {rec.company_or_org}.'}

    if act == 'reopen':
        rec.status = 'approved'
        rec.sent_at = None
        rec.gmail_message_id = ''
        rec.updated_at = now
        db.session.commit()
        return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã đưa {rec.company_or_org} ({rec.email}) quay lại hàng chờ gửi.'}

    if act == 'approve':
        rec.status = 'approved'
        rec.updated_at = now
        for log in AgentActionLog.query.filter_by(action_type='outbound_email', target_id=str(rec.id), status='pending_approval').all():
            log.status = 'approved'
            log.resolved_at = now
            log.resolved_by = actor
        db.session.commit()
        transport = get_email_transport_status()
        if transport['configured']:
            msg = f'Đã duyệt bản nháp cho {rec.company_or_org} ({rec.email}). Bấm "Gửi Mail Ngay" để gửi tự động qua {transport["provider"].upper()}.'
        else:
            msg = (
                f'Đã duyệt bản nháp cho {rec.company_or_org} ({rec.email}). '
                'Lưu ý: email CHƯA tự gửi đi vì web chưa cấu hình cổng SMTP/Gmail — hãy bấm "Mở Gmail soạn sẵn" để gửi trong 1 chạm, '
                'hoặc cài SMTP_USER/SMTP_PASS trên Render / kết nối Gmail trong Antigravity.'
            )
        return {'success': True, 'prospect': rec.to_dict(), 'message': msg}

    if act == 'reject':
        rec.status = 'rejected'
        rec.updated_at = now
        for log in AgentActionLog.query.filter_by(action_type='outbound_email', target_id=str(rec.id), status='pending_approval').all():
            log.status = 'rejected'
            log.resolved_at = now
            log.resolved_by = actor
        db.session.commit()
        return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã từ chối gửi email cho {rec.company_or_org}.'}

    if act == 'mark_sent':
        if rec.status == 'rejected':
            return {'success': False, 'error': 'Khách tiềm năng này đã bị từ chối duyệt.'}
        sent_today = _today_outreach_sent_count()
        if sent_today >= daily_limit and rec.status != 'sent':
            return {'success': False, 'error': f'Đã đạt hạn mức gửi tối đa {daily_limit} email chào hàng hôm nay.'}
        rec.status = 'sent'
        rec.sent_at = now
        rec.updated_at = now
        if gmail_message_id:
            rec.gmail_message_id = str(gmail_message_id).strip()[:120]
        _log_agent_action(
            agent_role='hunter',
            action_type='outbound_email_sent',
            target_type='outbound_prospect',
            target_id=str(rec.id),
            status='executed',
            estimated_revenue=rec.estimated_value,
            summary=f'Ghi nhận đã gửi email chào hàng tới {rec.company_or_org} ({rec.email})',
            payload={'prospect_id': rec.id, 'email': rec.email, 'gmail_message_id': rec.gmail_message_id},
            ai_engine='antigravity' if gmail_message_id else 'manual',
            resolved_by=actor,
        )
        db.session.commit()
        return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã ghi nhận gửi email tới {rec.email}.'}

    if act == 'replied':
        rec.status = 'replied'
        rec.updated_at = now
        note_clean = str(gmail_message_id or '').strip()[:300]
        _log_agent_action(
            agent_role='hunter',
            action_type='outbound_reply_received',
            target_type='outbound_prospect',
            target_id=str(rec.id),
            status='executed',
            estimated_revenue=rec.estimated_value,
            summary=f'🔥 Khách phản hồi email: {rec.company_or_org} ({rec.email})' + (f' — {note_clean[:120]}' if note_clean else ''),
            payload={'prospect_id': rec.id, 'email': rec.email, 'reply_note': note_clean},
            ai_engine='antigravity',
            resolved_by=actor,
        )
        db.session.commit()
        return {'success': True, 'prospect': _serialize_prospect(rec), 'message': f'Tuyệt vời! Đã đánh dấu {rec.company_or_org} đã phản hồi email.'}

    if act == 'opt_out':
        rec.status = 'opted_out'
        rec.updated_at = now
        for log in AgentActionLog.query.filter_by(action_type='outbound_email', target_id=str(rec.id), status='pending_approval').all():
            log.status = 'rejected'
            log.resolved_at = now
            log.resolved_by = actor
        db.session.commit()
        return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã đưa {rec.email} vào danh sách chặn gửi vĩnh viễn.'}

    return {'success': False, 'error': 'Thao tác không hợp lệ.'}


def agent_opt_out_email(email: str, actor: str = 'agent:hunter') -> dict:
    """Permanently opts out an email address (even if not previously ingested)."""
    clean = _validate_outreach_email(email)
    if not clean:
        return {'success': False, 'error': 'Địa chỉ email không hợp lệ.'}
    now = vietnam_now()
    rec = OutboundProspect.query.filter_by(email=clean).first()
    if rec:
        return agent_update_prospect_status(rec.id, 'opt_out', actor=actor)
    rec = OutboundProspect(
        source_platform='manual',
        company_or_org='Danh sách từ chối nhận tin',
        email=clean,
        status='opted_out',
        created_at=now,
        updated_at=now,
        created_by=actor[:80],
    )
    db.session.add(rec)
    db.session.commit()
    return {'success': True, 'prospect': rec.to_dict(), 'message': f'Đã lưu {clean} vào danh sách không gửi email.'}


