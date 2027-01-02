"""Server-side admin identity, revocation and least-privilege role presets."""
import os
import secrets
import time
from flask import current_app, g, session, request, redirect, url_for, abort
from werkzeug.security import check_password_hash
from backend.database import db
from backend.models import AdminUser, SiteSetting
from backend.config import ADMIN_USERNAME

ROLE_LABELS = {'manager':'Quản lý vận hành', 'sales':'Tư vấn khách hàng', 'content':'Nội dung & hình ảnh'}
ROLE_PERMISSIONS = {'manager':{'quotes','catalog','pricing','content'},
                    'sales':{'quotes'}, 'content':{'catalog','content'}}
OWNER_ONLY = {'admin_staff','admin_staff_edit','admin_notifications','admin_notification_edit',
              'admin_system','admin_migration_backup','admin_restore_sheet_quotes','admin_activity',
              'admin_export_quotes','admin_delete_quote','admin_delete_customer','admin_delete_product','admin_delete_accessory',
              'admin_order_delete','admin_document_delete','admin_payments','admin_reminders',
              'admin_ai_company','admin_ai_company_config','admin_ai_company_run',
              'admin_ai_company_quote_preview','admin_ai_company_quote_create','admin_ai_company_quote_pdf',
              'admin_ai_company_resolve','admin_ai_company_rotate_token',
              'admin_ai_company_create_token','admin_ai_company_revoke_token',
              'admin_owner_2fa_setup','admin_owner_2fa_enable','admin_owner_2fa_disable',
              'admin_owner_revoke_sessions'}


def epoch_matches(value, expected):
    return isinstance(value,str) and secrets.compare_digest(value.encode('utf-8'),expected.encode('utf-8'))


def owner_epoch():
    row = db.session.get(SiteSetting, '_owner_session_epoch')
    if not row:
        # Atomic insert: concurrent owner logins must not invalidate one another.
        from sqlalchemy.exc import IntegrityError
        row = SiteSetting(key='_owner_session_epoch',value_json=secrets.token_urlsafe(32))
        db.session.add(row)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            row = db.session.get(SiteSetting, '_owner_session_epoch')
    return row.value_json


def revoke_owner_sessions():
    """Rotates the owner session epoch so all other owner browsers are logged out immediately."""
    new_epoch = secrets.token_urlsafe(32)
    row = db.session.get(SiteSetting, '_owner_session_epoch')
    if row is None:
        db.session.add(SiteSetting(key='_owner_session_epoch', value_json=new_epoch))
    else:
        row.value_json = new_epoch
    db.session.commit()
    if session.get('_auth_kind') == 'owner':
        session['_auth_epoch'] = new_epoch
    return new_epoch


def staff_credentials(username, password):
    user = AdminUser.query.filter_by(username=username.casefold()).first()
    # Run a password hash even for unknown usernames to reduce account probing.
    from werkzeug.security import generate_password_hash
    dummy = getattr(staff_credentials, '_dummy', None)
    if dummy is None:
        dummy = staff_credentials._dummy = generate_password_hash(secrets.token_urlsafe(32))
    valid = check_password_hash(user.password_hash if user else dummy, password)
    return user if user and valid and user.active and user.role in ROLE_PERMISSIONS else None


try:
    _max_hours = max(1, min(168, int(os.environ.get('ADMIN_SESSION_MAX_HOURS', '24'))))
except ValueError:
    _max_hours = 24
try:
    _idle_hours = max(1, min(_max_hours, int(os.environ.get('ADMIN_SESSION_IDLE_HOURS', '4'))))
except ValueError:
    _idle_hours = min(4, _max_hours)

ADMIN_SESSION_MAX_AGE_SECONDS = _max_hours * 3600    # 24h absolute lifetime (was 7 days)
ADMIN_SESSION_IDLE_SECONDS = _idle_hours * 3600      # 4h inactivity timeout (was 12 hours)


def start_admin_session(user=None):
    session.clear()
    now = int(time.time())
    session.permanent = True
    session.update(
        logged_in=True,
        _admin_csrf_token=secrets.token_hex(24),
        _session_created_at=now,
        _session_last_seen=now,
    )
    if user:
        session.update(_auth_kind='staff', staff_user_id=user.id, _auth_epoch=user.auth_epoch,
                       admin_username=user.username)
    else:
        session.update(_auth_kind='owner', _auth_epoch=owner_epoch(), admin_username=ADMIN_USERNAME)


def load_identity():
    g.admin_identity = None
    if not session.get('logged_in'):
        return
    kind = session.get('_auth_kind')
    now = int(time.time())
    if kind in ('staff', 'owner'):
        created_at = session.get('_session_created_at')
        last_seen = session.get('_session_last_seen')
        if (
            (isinstance(created_at, int) and now - created_at > ADMIN_SESSION_MAX_AGE_SECONDS)
            or (isinstance(last_seen, int) and now - last_seen > ADMIN_SESSION_IDLE_SECONDS)
        ):
            session.clear()
            return
    if kind == 'staff':
        uid = session.get('staff_user_id')
        user = db.session.get(AdminUser, uid) if type(uid) is int else None
        if user and user.active and user.role in ROLE_PERMISSIONS and epoch_matches(
                session.get('_auth_epoch',''),user.auth_epoch):
            g.admin_identity = {'owner':False,'name':user.display_name,'username':user.username,
                                'role':user.role,'user':user,'permissions':ROLE_PERMISSIONS[user.role]}
    elif kind == 'owner':
        row = db.session.get(SiteSetting, '_owner_session_epoch')
        if row and epoch_matches(session.get('_auth_epoch',''),row.value_json):
            g.admin_identity = {'owner':True,'name':'Chủ shop','username':ADMIN_USERNAME,'role':'owner','permissions':set()}
    elif current_app.testing:
        # Historical test fixtures only; production sessions must carry a DB seal.
        g.admin_identity = {'owner':True,'name':'Chủ shop','username':ADMIN_USERNAME,'role':'owner','permissions':set()}
    if g.admin_identity:
        session['admin_username'] = g.admin_identity['username']
        if kind in ('staff', 'owner'):
            last_seen = session.get('_session_last_seen')
            if not isinstance(last_seen, int) or now - last_seen >= 300:
                session['_session_last_seen'] = now
    else:
        session.clear()


def can_access(endpoint):
    identity = getattr(g,'admin_identity',None)
    if not identity:
        return False
    if identity['owner']:
        return True
    name = (endpoint or '').split('.')[-1]
    if name in OWNER_ONLY:
        return False
    if name in ('admin_logout','admin_account_password'):
        return True
    if name == 'admin_dashboard':
        return 'quotes' in identity['permissions']
    if name == 'admin_crm':
        return 'quotes' in identity['permissions']
    if name.startswith(('admin_quote','admin_bulk_quote','admin_update_quote','admin_retry_quote','admin_customer','admin_order','admin_document')):
        return 'quotes' in identity['permissions']
    if name in ('admin_accessories','admin_update_pricing') or name.startswith(('admin_supplier','admin_batch')):
        return 'pricing' in identity['permissions']
    if 'accessory' in name:
        return 'pricing' in identity['permissions']
    if name.startswith(('admin_product','admin_add_product','admin_edit_product','admin_update_product','admin_delete_product')):
        return 'catalog' in identity['permissions']
    if any(term in name for term in ('demo_image','campaign_banner')):
        return 'content' in identity['permissions']
    return False


def landing_endpoint():
    return 'admin.admin_dashboard' if can_access('admin.admin_dashboard') else 'admin.admin_products'


def enforce_admin_access():
    if request.endpoint == 'admin.static':
        return
    load_identity()
    if request.endpoint in ('admin.admin_login', 'admin.admin_login_2fa'):
        return
    if not g.admin_identity:
        return redirect(url_for('admin.admin_login'))
    if not can_access(request.endpoint):
        abort(403)
