import os
import time
import threading
import urllib.request
import jinja2
from flask import Flask, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix
from backend.config import (
    BASE_DIR, STOREFRONT_TEMPLATES, ADMIN_TEMPLATES, LEGACY_TEMPLATES,
    STOREFRONT_STATIC, ADMIN_STATIC, LEGACY_STATIC,
    UPLOAD_FOLDER, MAX_CONTENT_LENGTH, SECRET_KEY,
    FACEBOOK_PIXEL_ID, GOOGLE_SITE_VERIFICATION, GOOGLE_ANALYTICS_ID, GOOGLE_TAG_MANAGER_ID, RENDER, IS_PRODUCTION, site_origin,
    SESSION_COOKIE_HTTPONLY, SESSION_COOKIE_SAMESITE, SESSION_COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME
)
from backend.storefront.routes import storefront_bp
from backend.admin.routes import admin_bp
from backend.api.routes import api_bp

def _keep_alive_worker():
    """
    Background thread: ping the app's own public URL every 10 minutes
    so Render's free tier never sleeps. Only runs on Render (RENDER env var set).
    """
    site_url = site_origin()
    ping_url = f'{site_url}/ping'
    time.sleep(120)
    while True:
        try:
            with urllib.request.urlopen(ping_url, timeout=15) as resp:
                pass
        except Exception:
            pass
        time.sleep(600)

def create_app(test_config=None):
    app = Flask(
        __name__,
        static_folder=STOREFRONT_STATIC,
        static_url_path='/static'
    )

    # Multi-source Jinja ChoiceLoader for isolated Storefront and Admin templates
    app.jinja_loader = jinja2.ChoiceLoader([
        jinja2.FileSystemLoader(STOREFRONT_TEMPLATES),
        jinja2.PrefixLoader({
            'admin': jinja2.FileSystemLoader(ADMIN_TEMPLATES)
        }),
        jinja2.FileSystemLoader(LEGACY_TEMPLATES)  # fallback
    ])

    app.secret_key = SECRET_KEY
    app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
    app.config['MAX_CONTENT_LENGTH'] = MAX_CONTENT_LENGTH
    app.config['FACEBOOK_PIXEL_ID'] = FACEBOOK_PIXEL_ID
    app.config['GOOGLE_SITE_VERIFICATION'] = GOOGLE_SITE_VERIFICATION
    app.config['GOOGLE_ANALYTICS_ID'] = GOOGLE_ANALYTICS_ID
    app.config['GOOGLE_TAG_MANAGER_ID'] = GOOGLE_TAG_MANAGER_ID
    app.config['SESSION_COOKIE_HTTPONLY'] = SESSION_COOKIE_HTTPONLY
    app.config['SESSION_COOKIE_SAMESITE'] = SESSION_COOKIE_SAMESITE
    app.config['SESSION_COOKIE_SECURE'] = SESSION_COOKIE_SECURE
    app.config['PERMANENT_SESSION_LIFETIME'] = PERMANENT_SESSION_LIFETIME

    # Wrap WSGI app with ProxyFix to safely parse X-Forwarded headers behind reverse proxies (Render, Nginx)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    if test_config:
        app.config.update(test_config)

    # Khởi tạo Database (SQLite cục bộ hoặc PostgreSQL trên Render)
    from backend.services.media_storage import media_bp, storage_config
    from backend.config import MEDIA_STORAGE
    if MEDIA_STORAGE == 'supabase':
        storage_config()
        if RENDER and not os.environ.get('DATABASE_URL', '').startswith(('postgres://', 'postgresql://', 'postgresql+psycopg2://')):
            raise RuntimeError('External persistence requires PostgreSQL DATABASE_URL on Render.')
    elif MEDIA_STORAGE != 'local':
        raise RuntimeError('Unknown MEDIA_STORAGE provider.')
    from backend.database import init_db
    init_db(app)

    # Đăng ký Blueprints
    app.register_blueprint(storefront_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(media_bp)

    # Context processors & middleware
    @app.context_processor
    def seo_context():
        from backend.services.data_service import get_campaign_banner_config
        return {
            'site_url': site_origin(),
            'asset_v': '20261224_admin_lg2',
            'campaign_banner': get_campaign_banner_config()
        }

    @app.errorhandler(404)
    def page_not_found(e):
        return render_template('404.html'), 404

    @app.errorhandler(500)
    def server_error(e):
        from backend.database import db
        try:
            db.session.rollback()
        except Exception:
            pass
        if request.path.startswith('/api/'):
            return {'success': False, 'message': 'Máy chủ đang bận xử lý. Vui lòng thử lại sau ít giây.'}, 500
        return render_template('500.html'), 500

    ADMIN_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'self'; "
        "form-action 'self'"
    )
    STOREFRONT_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com https://www.googletagmanager.com https://www.google-analytics.com https://connect.facebook.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https://www.google-analytics.com https://*.google-analytics.com https://analytics.google.com https://*.analytics.google.com https://www.googletagmanager.com https://www.google.com https://stats.g.doubleclick.net https://connect.facebook.net; "
        "frame-src 'self' https://www.googletagmanager.com; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'self'; "
        "form-action 'self'"
    )

    @app.after_request
    def add_seo_headers(response):
        if request.path.startswith('/admin') or request.path == '/ping' or response.status_code >= 400:
            response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        if response.status_code >= 400:
            response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
        elif '/static/' in response.headers.get('Content-Type', '') or request.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'public, max-age=2592000'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=(), payment=(), usb=()'
        if 'Content-Security-Policy' not in response.headers:
            response.headers['Content-Security-Policy'] = (
                ADMIN_CSP if request.path.startswith('/admin') else STOREFRONT_CSP
            )
        if IS_PRODUCTION or request.is_secure:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    if RENDER:
        _t = threading.Thread(target=_keep_alive_worker, daemon=True)
        _t.start()

    if not (test_config and test_config.get('TESTING')):
        try:
            from backend.services.sync_worker import start_background_sync_worker
            start_background_sync_worker(app)
        except Exception as e:
            app.logger.warning(f"Could not start sync worker: {e}")

    return app
