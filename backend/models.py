import json
import secrets
from datetime import datetime
from backend.time_utils import vietnam_now
from backend.database import db


class AdminUser(db.Model):
    __tablename__ = 'admin_users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    display_name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(254), nullable=False, default='')
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='sales')
    active = db.Column(db.Boolean, nullable=False, default=True)
    receive_notifications = db.Column(db.Boolean, nullable=False, default=False)
    auth_epoch = db.Column(db.String(64), nullable=False, default=lambda: secrets.token_urlsafe(32))
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)


class QuoteDeletion(db.Model):
    """Retain only an opaque quote ID so a Sheets restore cannot undo deletion."""
    __tablename__ = 'quote_deletions'
    quote_id = db.Column(db.String(32), primary_key=True)
    deleted_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    deleted_by = db.Column(db.String(80), nullable=False)

class SiteSetting(db.Model):
    __tablename__ = 'site_settings'
    key = db.Column(db.String(80), primary_key=True)
    value_json = db.Column(db.Text, nullable=False, default='{}')


class PriceTier(db.Model):
    __tablename__ = 'price_tiers'

    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(50), nullable=False, index=True) # lanyard, pvc, holder, combo
    min_qty = db.Column(db.Integer, nullable=False)
    max_qty = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Integer, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'category': self.category,
            'min_qty': self.min_qty,
            'max_qty': self.max_qty,
            'unit_price': self.unit_price
        }

class Quote(db.Model):
    __tablename__ = 'quotes'

    id = db.Column(db.String(32), primary_key=True)
    created_at = db.Column(db.DateTime, default=vietnam_now)
    customer_name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20), nullable=False, index=True)
    category = db.Column(db.String(80), nullable=False, default='Dây đeo thẻ')
    quantity = db.Column(db.Integer, nullable=False)
    specs = db.Column(db.String(255), nullable=True)
    accessories = db.Column(db.Text, nullable=True) # JSON list or string
    unit_price = db.Column(db.Integer, nullable=False, default=0)
    total_price = db.Column(db.Integer, nullable=False, default=0)
    notes = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(50), nullable=False, default='Mới')
    include_vat = db.Column(db.Boolean, nullable=True, default=False)
    vat_amount = db.Column(db.Integer, nullable=True, default=0)
    punched_hole = db.Column(db.String(20), nullable=True, default='none') # none, round, capsule
    sync_status = db.Column(db.String(20), nullable=False, default='pending') # pending, synced, failed
    sync_error = db.Column(db.Text, nullable=True)
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    email = db.Column(db.String(254), nullable=True, default='')
    company = db.Column(db.String(160), nullable=True, default='')
    delivery_address = db.Column(db.String(500), nullable=True, default='')
    share_token = db.Column(db.String(40), nullable=True, default='', index=True)
    utm_source = db.Column(db.String(80), nullable=True, default='')
    utm_medium = db.Column(db.String(80), nullable=True, default='')
    utm_campaign = db.Column(db.String(120), nullable=True, default='')
    landing_page = db.Column(db.String(255), nullable=True, default='')
    referrer_host = db.Column(db.String(160), nullable=True, default='')
    admin_state = db.relationship('QuoteAdminState', uselist=False,
                                  cascade='all, delete-orphan', back_populates='quote')

    def to_dict(self):
        accs = []
        if self.accessories:
            try:
                accs = json.loads(self.accessories) if self.accessories.startswith('[') else [a.strip() for a in self.accessories.split(',') if a.strip()]
            except Exception:
                accs = [self.accessories]

        vat_amt = getattr(self, 'vat_amount', 0) or 0
        has_vat = bool(getattr(self, 'include_vat', False))
        subtotal = (self.total_price - vat_amt) if has_vat else self.total_price
        inferred_vat_rate = 0
        if has_vat:
            if vat_amt > 0 and subtotal > 0:
                est_pct = (vat_amt * 100.0) / subtotal
                inferred_vat_rate = int(round(est_pct)) if abs(est_pct - round(est_pct)) <= 0.6 else 10
            else:
                inferred_vat_rate = 10

        return {
            'id': self.id,
            'quote_id': self.id,
            'created_at': self.created_at.strftime('%d/%m/%Y %H:%M:%S') if self.created_at else '',
            'customer_name': self.customer_name,
            'phone': self.phone,
            'email': getattr(self, 'email', '') or '',
            'company': getattr(self, 'company', '') or '',
            'delivery_address': getattr(self, 'delivery_address', '') or '',
            'share_token': getattr(self, 'share_token', '') or '',
            'utm_source': getattr(self, 'utm_source', '') or '',
            'utm_medium': getattr(self, 'utm_medium', '') or '',
            'utm_campaign': getattr(self, 'utm_campaign', '') or '',
            'landing_page': getattr(self, 'landing_page', '') or '',
            'referrer_host': getattr(self, 'referrer_host', '') or '',
            'category': self.category,
            'quantity': self.quantity,
            'width': self.specs,
            'specs': self.specs,
            'accessories': accs,
            'unit_price': self.unit_price,
            'subtotal': subtotal,
            'include_vat': has_vat,
            'vat_rate': inferred_vat_rate,
            'vat_amount': vat_amt,
            'total_price': self.total_price,
            'notes': self.notes or '',
            'punched_hole': self.punched_hole or 'none',
            'status': self.status,
            'sync_status': self.sync_status,
            'sync_error': self.sync_error,
            'retry_count': self.retry_count,
            'idempotency_key': self.idempotency_key
        }

class CustomerProfile(db.Model):
    """Private CRM profile shared by manual leads and web quotes with the same phone."""
    __tablename__ = 'customer_profiles'
    phone = db.Column(db.String(20), primary_key=True)
    customer_name = db.Column(db.String(120), nullable=False)
    source = db.Column(db.String(20), nullable=False, default='zalo', index=True)
    status = db.Column(db.String(30), nullable=False, default='Đang tư vấn', index=True)
    company = db.Column(db.String(160), nullable=False, default='')
    email = db.Column(db.String(254), nullable=False, default='')
    address = db.Column(db.String(500), nullable=False, default='')
    needs = db.Column(db.Text, nullable=False, default='')
    notes = db.Column(db.Text, nullable=False, default='')
    owner = db.Column(db.String(80), nullable=False, default='')
    needed_on = db.Column(db.Date, nullable=True)
    follow_up_on = db.Column(db.Date, nullable=True, index=True)
    version = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_by = db.Column(db.String(80), nullable=False)


class QuoteAdminState(db.Model):
    """Private sales workflow; deliberately excluded from Quote.to_dict/public APIs."""
    __tablename__ = 'quote_admin_states'

    quote_id = db.Column(db.String(32), db.ForeignKey('quotes.id', ondelete='CASCADE'), primary_key=True)
    internal_notes = db.Column(db.Text, nullable=False, default='')
    owner = db.Column(db.String(80), nullable=False, default='')
    priority = db.Column(db.String(20), nullable=False, default='normal', index=True)
    follow_up_on = db.Column(db.Date, nullable=True, index=True)
    version = db.Column(db.Integer, nullable=False, default=1)
    updated_at = db.Column(db.DateTime, default=vietnam_now, nullable=False)
    updated_by = db.Column(db.String(80), nullable=False)
    quote = db.relationship('Quote', back_populates='admin_state')


class FollowUpDelivery(db.Model):
    """One reminder per appointment, recipient and Vietnam calendar day."""
    __tablename__ = 'follow_up_deliveries'
    id = db.Column(db.String(64), primary_key=True)
    kind = db.Column(db.String(12), nullable=False)
    target_id = db.Column(db.String(64), nullable=False, index=True)
    due_on = db.Column(db.Date, nullable=False)
    reminder_on = db.Column(db.Date, nullable=False, index=True)
    recipient = db.Column(db.String(254), nullable=False)
    status = db.Column(db.String(12), nullable=False, default='leased')
    lease_token = db.Column(db.String(64), nullable=False, index=True)
    lease_until = db.Column(db.DateTime, nullable=True)
    next_retry_at = db.Column(db.DateTime, nullable=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    sent_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.String(250), nullable=True)


class DemoRequest(db.Model):
    __tablename__ = 'demo_requests'

    id = db.Column(db.String(32), primary_key=True)
    created_at = db.Column(db.String(50), nullable=False)
    created_at_dt = db.Column(db.DateTime, default=vietnam_now, nullable=True, index=True)
    phone = db.Column(db.String(20), nullable=False)
    customer_name = db.Column(db.String(120), nullable=True)
    product_category = db.Column(db.String(50), nullable=False, default='lanyard')
    quantity_range = db.Column(db.String(50), nullable=False, default='10-20')
    notes = db.Column(db.Text, nullable=True)
    file_path = db.Column(db.String(255), nullable=True)
    original_filename = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(50), nullable=False, default='Chờ gửi demo')
    sync_status = db.Column(db.String(20), nullable=False, default='pending') # pending, synced, failed
    sync_error = db.Column(db.Text, nullable=True)
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)

    def to_dict(self):
        dt_str = self.created_at_dt.strftime('%d/%m/%Y %H:%M:%S') if self.created_at_dt else (self.created_at or '')
        return {
            'id': self.id,
            'created_at': dt_str,
            'phone': self.phone,
            'customer_name': self.customer_name,
            'product_category': self.product_category,
            'quantity_range': self.quantity_range,
            'notes': self.notes,
            'file_path': self.file_path,
            'original_filename': self.original_filename,
            'status': self.status,
            'sync_status': self.sync_status,
            'sync_error': self.sync_error,
            'retry_count': self.retry_count,
            'idempotency_key': self.idempotency_key
        }


class IdempotencyRecord(db.Model):
    __tablename__ = 'idempotency_records'

    key = db.Column(db.String(64), primary_key=True)
    request_id = db.Column(db.String(64), nullable=True, index=True)
    content_hash = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    status = db.Column(db.String(20), default='COMPLETED', nullable=False) # 'PROCESSING', 'COMPLETED', 'FAILED'
    response_json = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return json.loads(self.response_json) if self.response_json else {}


class SyncTask(db.Model):
    __tablename__ = 'sync_tasks'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    event_key = db.Column(db.String(64), unique=True, nullable=False, index=True)
    record_type = db.Column(db.String(20), nullable=False) # 'quote', 'demo'
    record_id = db.Column(db.String(50), nullable=False, index=True)
    payload = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), default='pending', nullable=False, index=True) # pending, processing, retry, succeeded, failed
    attempt_count = db.Column(db.Integer, default=0, nullable=False)
    next_retry_at = db.Column(db.DateTime, nullable=True, index=True)
    last_error = db.Column(db.Text, nullable=True)
    lease_until = db.Column(db.DateTime, nullable=True, index=True)
    worker_id = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'event_key': self.event_key,
            'record_type': self.record_type,
            'record_id': self.record_id,
            'payload': json.loads(self.payload) if self.payload else {},
            'status': self.status,
            'attempt_count': self.attempt_count,
            'next_retry_at': self.next_retry_at.strftime('%d/%m/%Y %H:%M:%S') if self.next_retry_at else None,
            'last_error': self.last_error,
            'lease_until': self.lease_until.strftime('%d/%m/%Y %H:%M:%S') if self.lease_until else None,
            'worker_id': self.worker_id,
            'created_at': self.created_at.strftime('%d/%m/%Y %H:%M:%S') if self.created_at else None,
            'updated_at': self.updated_at.strftime('%d/%m/%Y %H:%M:%S') if self.updated_at else None
        }


class SchemaMigration(db.Model):
    __tablename__ = 'schema_migrations'

    version = db.Column(db.String(50), primary_key=True)
    applied_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    timestamp = db.Column(db.DateTime, default=vietnam_now, nullable=False, index=True)
    admin_user = db.Column(db.String(80), nullable=False)
    action = db.Column(db.String(80), nullable=False) # e.g. update_status, update_price, delete_product, delete_request
    target_type = db.Column(db.String(50), nullable=False) # quote, product, demo_request
    target_id = db.Column(db.String(80), nullable=False)
    details = db.Column(db.Text, nullable=True) # JSON or descriptive string
    ip_address = db.Column(db.String(50), nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'timestamp': self.timestamp.strftime('%d/%m/%Y %H:%M:%S') if self.timestamp else '',
            'admin_user': self.admin_user,
            'action': self.action,
            'target_type': self.target_type,
            'target_id': self.target_id,
            'details': self.details or '',
            'ip_address': self.ip_address or ''
        }

class Product(db.Model):
    __tablename__ = 'products'

    id = db.Column(db.String(50), primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.Text, nullable=True)
    images_json = db.Column(db.Text, nullable=True)
    width = db.Column(db.String(100), nullable=True)
    material = db.Column(db.String(100), nullable=True)
    min_order = db.Column(db.Integer, default=10)
    price_type = db.Column(db.String(50), default='contact')
    price = db.Column(db.Integer, default=0)
    featured = db.Column(db.Boolean, default=True)
    visible = db.Column(db.Boolean, default=True)
    badge = db.Column(db.String(255), nullable=True)
    specs_json = db.Column(db.Text, nullable=True)

    @property
    def images(self):
        if self.images_json:
            try:
                return json.loads(self.images_json)
            except Exception:
                return []
        return []

    @images.setter
    def images(self, val):
        self.images_json = json.dumps(val, ensure_ascii=False)

    @property
    def display_badge(self):
        if self.badge and self.badge.strip():
            return self.badge.strip()
        if self.id == 'lan-1' or self.category == 'lanyard':
            return 'DÂY ĐEO THẺ IN THEO YÊU CẦU'
        elif self.id == 'acc-1' or 'pvc' in (self.name or '').lower():
            return 'THẺ NHỰA PVC CHUẨN ISO 7810'
        elif self.id == 'acc-2' or 'vỏ' in (self.name or '').lower() or 'holder' in (self.name or '').lower():
            return 'VỎ ĐỰNG THẺ (CARD HOLDER) CAO CẤP'
        return ''

    @property
    def specs(self):
        if self.specs_json:
            try:
                data = json.loads(self.specs_json)
                if isinstance(data, list) and len(data) > 0:
                    return data
            except Exception:
                pass
        # Default fallback
        if self.id == 'lan-1' or self.category == 'lanyard':
            return [
                {"icon": "ruler", "label": "Bản rộng:", "value": f"{self.width or '1.5 cm / 2.0 cm / 2.5 cm'} (1.5cm / 2.0cm / 2.5cm)"},
                {"icon": "layers", "label": "Chất liệu:", "value": self.material or "Lụa Satin Cao Cấp"},
                {"icon": "check-circle-2", "label": "Tiêu chuẩn in:", "value": "In chuyển nhiệt 2 mặt sắc nét, bền màu"},
                {"icon": "sparkles", "label": "Phụ kiện:", "value": "Móc cua kim loại, khóa an toàn, khóa nối"},
                {"icon": "box", "label": "Nhận in từ:", "value": f"{self.min_order or 10} dây"},
                {"icon": "clock", "label": "Thời gian sản xuất:", "value": "2–4 ngày làm việc"},
                {"icon": "pen-tool", "label": "Thiết kế demo:", "value": "Hỗ trợ thiết kế cơ bản 2D"},
                {"icon": "truck", "label": "Giao hàng:", "value": "Toàn quốc"},
                {"icon": "file-text", "label": "Hóa đơn:", "value": "Có VAT"}
            ]
        elif self.id == 'acc-1' or 'pvc' in (self.name or '').lower():
            return [
                {"icon": "ruler", "label": "Kích thước:", "value": "5.4 × 8.6 cm (chuẩn ISO), 7 × 11 cm, 9 × 12 cm"},
                {"icon": "layers", "label": "Chất liệu:", "value": "Nhựa PVC 4 lớp cao cấp (dày 0.76mm), chống nước 100%"},
                {"icon": "check-circle-2", "label": "Tiêu chuẩn in:", "value": "In full màu 2 mặt sắc nét, chuẩn hệ màu CMYK"},
                {"icon": "sparkles", "label": "Gia công:", "value": "Bo tròn 4 góc, đục lỗ hạt đậu / đục lỗ tròn đeo dây"},
                {"icon": "shield-check", "label": "Cán màng bảo vệ:", "value": "Cán bóng, cán mờ hoặc cán sần chống xước"},
                {"icon": "box", "label": "Nhận in từ:", "value": f"{self.min_order or 10} cái"},
                {"icon": "clock", "label": "Thời gian sản xuất:", "value": "2–4 ngày làm việc"},
                {"icon": "pen-tool", "label": "Thiết kế demo:", "value": "Hỗ trợ thiết kế cơ bản 2D"},
                {"icon": "truck", "label": "Giao hàng:", "value": "Toàn quốc"},
                {"icon": "file-text", "label": "Hóa đơn:", "value": "Có VAT"}
            ]
        elif self.id == 'acc-2' or 'vỏ' in (self.name or '').lower() or 'holder' in (self.name or '').lower():
            return [
                {"icon": "ruler", "label": "Kích thước lọt lòng:", "value": "5.4 × 8.6 cm (vừa vặn hoàn hảo thẻ nhựa ISO)"},
                {"icon": "layers", "label": "Chất liệu:", "value": "Nhựa ABS nguyên sinh cao cấp, chịu lực va đập"},
                {"icon": "palette", "label": "Màu sắc sẵn có:", "value": "Xanh dương, Đỏ, Đen, Xám, Trắng, Trong suốt"},
                {"icon": "check-circle-2", "label": "In ấn nhận diện:", "value": "Hỗ trợ in ấn UV logo, slogan trực tiếp lên mặt vỏ"},
                {"icon": "sparkles", "label": "Kết nối:", "value": "Dễ dàng gắn cùng dây đeo thẻ và yoyo co rút thông minh"},
                {"icon": "box", "label": "Nhận in từ:", "value": f"{self.min_order or 20} cái"},
                {"icon": "clock", "label": "Thời gian sản xuất:", "value": "2–4 ngày làm việc"},
                {"icon": "pen-tool", "label": "Thiết kế demo:", "value": "Hỗ trợ thiết kế cơ bản 2D"},
                {"icon": "truck", "label": "Giao hàng:", "value": "Toàn quốc"},
                {"icon": "file-text", "label": "Hóa đơn:", "value": "Có VAT"}
            ]
        return []

    @specs.setter
    def specs(self, val):
        self.specs_json = json.dumps(val, ensure_ascii=False) if val else "[]"

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'category': self.category,
            'description': self.description or '',
            'badge': self.badge or '',
            'display_badge': self.display_badge,
            'specs': self.specs,
            'specs_json': self.specs_json or json.dumps(self.specs, ensure_ascii=False),
            'images': self.images,
            'image': self.images[0] if self.images else '',
            'width': self.width,
            'material': self.material,
            'min_order': self.min_order,
            'price_type': self.price_type,
            'price': self.price,
            'featured': self.featured,
            'visible': self.visible
        }


class Accessory(db.Model):
    __tablename__ = 'accessories'

    id = db.Column(db.String(50), primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    category = db.Column(db.String(50), nullable=False)  # 'lanyard_acc', 'holder_orientation', 'holder_material'
    price = db.Column(db.Integer, nullable=False, default=0)
    image = db.Column(db.String(255), nullable=True)
    description = db.Column(db.Text, nullable=True)
    title = db.Column(db.String(255), nullable=True)
    sort_order = db.Column(db.Integer, default=0)
    visible = db.Column(db.Boolean, default=True)
    min_quantity = db.Column(db.Integer, default=0, nullable=False)

    @property
    def image_url(self):
        if not self.image:
            return ''
        if self.image.startswith('/') or self.image.startswith('http'):
            return self.image
        return f'/static/uploads/{self.image}'

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'category': self.category,
            'price': self.price,
            'image': self.image or '',
            'image_url': self.image_url,
            'description': self.description or '',
            'title': self.title or self.name,
            'sort_order': self.sort_order,
            'visible': self.visible,
            'min_quantity': self.min_quantity or 0
        }


class CustomerOrder(db.Model):
    """Production & sales order attached to a customer with mockup image and weekly supplier cost batching."""
    __tablename__ = 'customer_orders'

    id = db.Column(db.String(32), primary_key=True)
    customer_phone = db.Column(db.String(20), nullable=False, index=True)
    customer_name = db.Column(db.String(120), nullable=False)
    quote_id = db.Column(db.String(32), nullable=True, index=True)
    order_date = db.Column(db.Date, nullable=False, index=True)
    batch_key = db.Column(db.String(16), nullable=False, index=True)  # YYYY-MM-C1..C4
    manual_batch_override = db.Column(db.Boolean, nullable=False, default=False)
    product_type = db.Column(db.String(40), nullable=False, default='lanyard', index=True)
    product_spec = db.Column(db.String(255), nullable=False, default='')
    mockup_image = db.Column(db.String(300), nullable=True)
    quantity = db.Column(db.Integer, nullable=False, default=10)
    sell_unit_price = db.Column(db.Integer, nullable=False, default=0)
    sell_total = db.Column(db.Integer, nullable=False, default=0)
    cost_unit_price = db.Column(db.Integer, nullable=False, default=0)
    cost_extra = db.Column(db.Integer, nullable=False, default=0)
    cost_total = db.Column(db.Integer, nullable=False, default=0)
    manual_cost_override = db.Column(db.Boolean, nullable=False, default=False)
    accessories_json = db.Column(db.Text, nullable=False, default='[]')
    accessory_cost_unit = db.Column(db.Integer, nullable=False, default=0)
    accessory_sell_unit = db.Column(db.Integer, nullable=False, default=0)
    vat_status = db.Column(db.String(60), nullable=False, default='')
    order_status = db.Column(db.String(30), nullable=False, default='Đang sản xuất', index=True)
    supplier_paid = db.Column(db.Boolean, nullable=False, default=False, index=True)
    notes = db.Column(db.Text, nullable=False, default='')
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_by = db.Column(db.String(80), nullable=False, default='admin')

    @property
    def accessory_ids(self):
        try:
            vals = json.loads(self.accessories_json or '[]')
            return [str(v) for v in vals if str(v).strip()] if isinstance(vals, list) else []
        except Exception:
            return []

    @property
    def cost_subtotal(self):
        return max(0, int(self.quantity or 0)) * max(0, int(self.cost_unit_price or 0))

    @property
    def display_label(self):
        return (self.product_spec or '').strip() or (self.customer_name or self.id)

    @property
    def profit(self):
        return (self.sell_total or 0) - (self.cost_total or 0)

    @property
    def mockup_url(self):
        if not self.mockup_image:
            return ''
        if self.mockup_image.startswith('/') or self.mockup_image.startswith('http'):
            return self.mockup_image
        return f'/static/uploads/{self.mockup_image}'


class SupplierCostTier(db.Model):
    """Configurable wholesale supplier cost tiers applied by combined weekly batch volume."""
    __tablename__ = 'supplier_cost_tiers'

    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(40), nullable=False, index=True)  # lanyard, pvc, holder, combo
    min_qty = db.Column(db.Integer, nullable=False)
    max_qty = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Integer, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'category': self.category,
            'min_qty': self.min_qty,
            'max_qty': self.max_qty,
            'unit_price': self.unit_price,
        }


class AgentActionLog(db.Model):
    """Audit trail and 1-tap approval queue for TAGLUXE autonomous revenue agents."""
    __tablename__ = 'agent_action_logs'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    agent_role = db.Column(db.String(40), nullable=False, index=True)  # ceo, sales, cskh, ops
    action_type = db.Column(db.String(50), nullable=False, index=True)  # create_quote, sales_sprint, email_draft, update_quote, margin_ops
    target_type = db.Column(db.String(40), nullable=False, default='')
    target_id = db.Column(db.String(64), nullable=False, default='', index=True)
    status = db.Column(db.String(24), nullable=False, default='executed', index=True)  # executed, pending_approval, approved, rejected, failed
    estimated_revenue = db.Column(db.Integer, nullable=False, default=0)
    summary = db.Column(db.String(300), nullable=False, default='')
    payload_json = db.Column(db.Text, nullable=False, default='{}')
    ai_engine = db.Column(db.String(24), nullable=False, default='rule')  # gemini, rule, antigravity
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now, index=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    resolved_by = db.Column(db.String(80), nullable=False, default='')

    @property
    def payload(self):
        try:
            return json.loads(self.payload_json or '{}')
        except Exception:
            return {}

    def to_dict(self):
        return {
            'id': self.id,
            'agent_role': self.agent_role,
            'action_type': self.action_type,
            'target_type': self.target_type,
            'target_id': self.target_id,
            'status': self.status,
            'estimated_revenue': int(self.estimated_revenue or 0),
            'summary': self.summary,
            'payload': self.payload,
            'ai_engine': self.ai_engine,
            'created_at': self.created_at.strftime('%d/%m/%Y %H:%M:%S') if self.created_at else '',
            'resolved_at': self.resolved_at.strftime('%d/%m/%Y %H:%M:%S') if self.resolved_at else '',
            'resolved_by': self.resolved_by or '',
        }


class DailyTrafficMetric(db.Model):
    """Lightweight daily aggregated storefront traffic & conversion funnel counter (Supabase Free safe)."""
    __tablename__ = 'daily_traffic_metrics'
    __table_args__ = (
        db.UniqueConstraint('metric_date', 'event_name', 'path', 'utm_source', 'utm_campaign', name='uq_daily_traffic_metric'),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    metric_date = db.Column(db.Date, nullable=False, index=True)
    event_name = db.Column(db.String(40), nullable=False, index=True)
    path = db.Column(db.String(160), nullable=False, default='/')
    utm_source = db.Column(db.String(80), nullable=False, default='direct')
    utm_campaign = db.Column(db.String(100), nullable=False, default='')
    hits = db.Column(db.Integer, nullable=False, default=0)
    value_vnd = db.Column(db.BigInteger, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)


class OutboundProspect(db.Model):
    """B2B outbound prospects discovered via Agent Reach (social/web) for approved email outreach."""
    __tablename__ = 'outbound_prospects'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    source_platform = db.Column(db.String(40), nullable=False, default='agent_reach', index=True)
    source_url = db.Column(db.String(500), nullable=False, default='')
    company_or_org = db.Column(db.String(180), nullable=False)
    contact_name = db.Column(db.String(120), nullable=False, default='')
    email = db.Column(db.String(254), nullable=False, unique=True, index=True)
    phone = db.Column(db.String(30), nullable=False, default='')
    icp_segment = db.Column(db.String(40), nullable=False, default='su_kien', index=True)
    signal_summary = db.Column(db.Text, nullable=False, default='')
    recommended_product = db.Column(db.String(30), nullable=False, default='lanyard')
    estimated_qty = db.Column(db.Integer, nullable=False, default=100)
    estimated_value = db.Column(db.Integer, nullable=False, default=0)
    email_subject = db.Column(db.String(255), nullable=False, default='')
    email_body = db.Column(db.Text, nullable=False, default='')
    status = db.Column(db.String(30), nullable=False, default='pending_approval', index=True)
    gmail_message_id = db.Column(db.String(120), nullable=False, default='')
    sent_at = db.Column(db.DateTime, nullable=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    created_by = db.Column(db.String(80), nullable=False, default='agent:hunter')

    def to_dict(self):
        return {
            'id': self.id,
            'source_platform': self.source_platform,
            'source_url': self.source_url,
            'company_or_org': self.company_or_org,
            'contact_name': self.contact_name,
            'email': self.email,
            'phone': self.phone,
            'icp_segment': self.icp_segment,
            'signal_summary': self.signal_summary,
            'recommended_product': self.recommended_product,
            'estimated_qty': int(self.estimated_qty or 0),
            'estimated_value': int(self.estimated_value or 0),
            'email_subject': self.email_subject,
            'email_body': self.email_body,
            'status': self.status,
            'gmail_message_id': self.gmail_message_id,
            'sent_at': self.sent_at.strftime('%d/%m/%Y %H:%M') if self.sent_at else '',
            'created_at': self.created_at.strftime('%d/%m/%Y %H:%M') if self.created_at else '',
            'updated_at': self.updated_at.strftime('%d/%m/%Y %H:%M') if self.updated_at else '',
            'created_by': self.created_by,
        }


class BusinessDocument(db.Model):
    """Saved Vietnamese business documents: quotation ('quote'), contract ('contract'), handover ('handover')."""
    __tablename__ = 'business_documents'

    id = db.Column(db.String(32), primary_key=True)
    doc_type = db.Column(db.String(20), nullable=False, default='quote', index=True)
    doc_number = db.Column(db.String(80), nullable=False, default='')
    doc_date = db.Column(db.Date, nullable=False, index=True)
    customer_name = db.Column(db.String(200), nullable=False, default='')
    customer_phone = db.Column(db.String(30), nullable=False, default='', index=True)
    tax_code = db.Column(db.String(40), nullable=False, default='')
    source_quote_id = db.Column(db.String(32), nullable=True, index=True)
    source_order_id = db.Column(db.String(32), nullable=True, index=True)
    parent_doc_id = db.Column(db.String(32), nullable=True, index=True)
    subtotal = db.Column(db.Integer, nullable=False, default=0)
    vat_amount = db.Column(db.Integer, nullable=False, default=0)
    grand_total = db.Column(db.Integer, nullable=False, default=0)
    payload_json = db.Column(db.Text, nullable=False, default='{}')
    created_at = db.Column(db.DateTime, nullable=False, default=vietnam_now, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=vietnam_now)
    updated_by = db.Column(db.String(80), nullable=False, default='admin')

    @property
    def payload(self) -> dict:
        try:
            data = json.loads(self.payload_json or '{}')
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'doc_type': self.doc_type,
            'doc_number': self.doc_number or '',
            'doc_date': self.doc_date.isoformat() if self.doc_date else '',
            'doc_date_display': self.doc_date.strftime('%d/%m/%Y') if self.doc_date else '',
            'customer_name': self.customer_name or '',
            'customer_phone': self.customer_phone or '',
            'tax_code': self.tax_code or '',
            'source_quote_id': self.source_quote_id or '',
            'source_order_id': self.source_order_id or '',
            'parent_doc_id': self.parent_doc_id or '',
            'subtotal': int(self.subtotal or 0),
            'vat_amount': int(self.vat_amount or 0),
            'grand_total': int(self.grand_total or 0),
            'payload': self.payload,
            'created_at': self.created_at.strftime('%d/%m/%Y %H:%M') if self.created_at else '',
            'updated_at': self.updated_at.strftime('%d/%m/%Y %H:%M') if self.updated_at else '',
            'updated_by': self.updated_by or '',
        }
