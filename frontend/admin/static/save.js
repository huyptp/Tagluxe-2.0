/* Save the current editor without navigating away, reloading, or jumping to top. */
window.adminInPlaceSave = true;
window.adminSaveNotice = (message, error = false) => {
  let toast = document.getElementById('adminSaveNotice');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'adminSaveNotice';
    toast.className = 'admin-save-notice';
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    document.body.append(toast);
  }
  clearTimeout(toast.timer);
  toast.classList.toggle('is-error', error);
  toast.textContent = message;
  toast.hidden = false;
  toast.timer = setTimeout(() => { toast.hidden = true; }, error ? 12000 : 5000);
};

async function fetchCleanAdminDocument(url = location.pathname + location.search) {
  const response = await fetch(url, {headers: {'Accept': 'text/html'}, cache: 'no-store'});
  if (!response.ok || response.redirected) throw new Error('refresh');
  return new DOMParser().parseFromString(await response.text(), 'text/html');
}

function swapFragmentFromDoc(documentCopy, selector) {
  const fresh = documentCopy.querySelector(selector);
  const current = document.querySelector(selector);
  if (!fresh || !current) return false;
  current.replaceChildren(...[...fresh.childNodes].map(node => document.importNode(node, true)));
  return true;
}

function flashSavedRow(orderId) {
  if (!orderId) return;
  const row = document.querySelector(`[data-sheet-row="${CSS.escape(String(orderId))}"]`);
  if (!row) return;
  row.classList.remove('is-just-saved');
  void row.offsetWidth;
  row.classList.add('is-just-saved');
  setTimeout(() => row.classList.remove('is-just-saved'), 1800);
}

function clearFormMockupPreview(form) {
  form.querySelectorAll('[data-mockup-file-preview]').forEach(img => {
    img.hidden = true;
    img.src = '';
  });
}

async function refreshSupplierBatchPage({refreshDrawer = false} = {}) {
  const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
  const prevScrollWrap = document.querySelector('.sheet-scroll-wrap');
  const prevTableScrollLeft = prevScrollWrap ? prevScrollWrap.scrollLeft : 0;
  const activeComboMode = document.querySelector('[data-combo-mode][aria-pressed="true"]')?.getAttribute('data-combo-mode') || 'clusters';
  const drawerEl = document.getElementById('costingToolsDrawer');
  const drawerWasOpen = Boolean(drawerEl?.open);

  const doc = await fetchCleanAdminDocument(location.pathname + location.search);
  swapFragmentFromDoc(doc, '#supplierDashShell');
  const freshData = doc.getElementById('supplierDashboardData');
  const curData = document.getElementById('supplierDashboardData');
  if (freshData && curData) curData.textContent = freshData.textContent;
  const freshTierData = doc.getElementById('supplierTierData');
  const curTierData = document.getElementById('supplierTierData');
  if (freshTierData && curTierData) curTierData.textContent = freshTierData.textContent;
  swapFragmentFromDoc(doc, '#supplierSheetSection');
  swapFragmentFromDoc(doc, '#customerPhoneList');
  if (refreshDrawer) {
    swapFragmentFromDoc(doc, '#costingToolsDrawer');
    swapFragmentFromDoc(doc, '#quickOrderTypeWrap');
    swapFragmentFromDoc(doc, '#quickOrderAccWrap');
    const refreshedDrawer = document.getElementById('costingToolsDrawer');
    if (refreshedDrawer) refreshedDrawer.open = drawerWasOpen;
    const qoForm = document.getElementById('quickOrderForm');
    const qoSell = document.getElementById('qoSellUnit');
    if (qoForm && qoSell && qoSell.dataset.autoSell !== '0') {
      qoForm.dispatchEvent(new CustomEvent('order-calc:autofill', {detail: {forceReset: false}}));
    }
  }
  window.initSupplierBatchUI?.(activeComboMode);
  window.lucide?.createIcons();

  const newScrollWrap = document.querySelector('.sheet-scroll-wrap');
  if (newScrollWrap && prevTableScrollLeft) newScrollWrap.scrollLeft = prevTableScrollLeft;
  window.scrollTo(scrollPos);
}

window.refreshAdminFragment = async (selector, url = location.pathname + location.search) => {
  const documentCopy = await fetchCleanAdminDocument(url);
  if (!swapFragmentFromDoc(documentCopy, selector)) throw new Error('refresh');
  if (selector === '#accessoryRows') {
    swapFragmentFromDoc(documentCopy, '.acc-stats-grid');
    const tab = document.querySelector('.pricing-page-tabs .badge'), freshTab = documentCopy.querySelector('.pricing-page-tabs .badge');
    if (tab && freshTab) tab.textContent = freshTab.textContent;
  }
  window.lucide?.createIcons();
};

document.addEventListener('DOMContentLoaded', () => {
  const savePath = /^\/admin\/(?:products\/(?:add|edit\/[^/]+|update-specs)|pricing\/update|accessories\/(?:add|edit\/[^/]+)|demo-images\/update|campaign-banner\/update|customers\/(?:new|[^/]+\/edit)|quotes\/(?:[^/]+|status\/[^/]+)|payments|staff(?:\/\d+)?|notifications(?:\/[^/]+)?|account\/password|reminders|orders\/(?:create|[^/]+\/(?:edit|quick-update|delete))|supplier-batches\/(?:recalculate|apply-rate|mark-paid|autofill-sell-prices)|supplier-tiers\/update|supplier-types\/(?:add|delete)|supplier-accessories\/(?:update|add|delete)|documents\/(?:save|issuer|[^/]+\/delete)|ai-company\/(?:quote-create|config))$/;
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented || form.method.toLowerCase() !== 'post') return;
    const rawAction = event.submitter?.getAttribute('formaction') || form.getAttribute('action') || location.href;
    const url = new URL(rawAction, location.href);
    if (url.origin !== location.origin || !savePath.test(url.pathname)) return;
    if (!event.submitter?.formNoValidate && !form.checkValidity()) return;
    event.preventDefault();
    if (form.dataset.saving === '1') return;
    const payload = new FormData(form);
    if (event.submitter?.name) payload.append(event.submitter.name, event.submitter.value);
    const controls = [...form.elements].filter(el => 'disabled' in el).map(el => [el, el.disabled]);
    const focus = document.activeElement;
    const focusedRowField = (focus instanceof HTMLElement && focus.getAttribute('form') === form.id)
      ? focus.getAttribute('name')
      : null;
    const button = event.submitter, buttonText = button?.innerHTML;
    const isCompactIconBtn = Boolean(button?.classList.contains('sheet-act-btn'));
    const chosenQuickBatch = form.id === 'quickAddRowForm' ? form.elements.namedItem('batch_key')?.value : null;
    const chosenQuickType = form.id === 'quickAddRowForm' ? form.elements.namedItem('product_type')?.value : null;
    const preservedOrderDate = (form.id === 'quickOrderForm' || form.id === 'addOrderForm') ? form.elements.namedItem('order_date')?.value : null;
    const preservedOrderBatch = (form.id === 'quickOrderForm' || form.id === 'addOrderForm') ? form.elements.namedItem('batch_key')?.value : null;
    const preservedOrderType = (form.id === 'quickOrderForm' || form.id === 'addOrderForm') ? form.elements.namedItem('product_type')?.value : null;
    let nextFocus = null;
    form.dataset.saving = '1';
    form.dispatchEvent(new CustomEvent('admin:save-start'));
    controls.forEach(([el]) => { el.disabled = true; });
    if (button) {
      button.textContent = isCompactIconBtn ? '…' : 'Đang lưu…';
      button.setAttribute('aria-busy', 'true');
    }
    let saved = false, result;
    try {
      const response = await fetch(url, {
        method: 'POST', body: payload, credentials: 'same-origin', redirect: 'error',
        headers: {'Accept': 'application/json', 'X-Admin-Save': '1'},
      });
      if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('unconfirmed');
      result = await response.json();
      if (!response.ok || !result.success) {
        window.adminSaveNotice(result.message || 'Chưa lưu được thay đổi. Nội dung vẫn được giữ để bạn thử lại.', true);
        return;
      }
      saved = true;
      if (result.quote_statuses) document.querySelectorAll('[data-quote-status]').forEach(label => {
        const status = result.quote_statuses[label.dataset.quoteStatus];
        if (status) { label.textContent = status; label.dataset.status = status; }
      });
      if (result.version !== undefined && form.elements.namedItem('version')) form.elements.namedItem('version').value = result.version;
      if (result.form_action) {
        const action = new URL(result.form_action, location.origin);
        if (action.origin === location.origin && action.pathname.startsWith('/admin/')) {
          form.action = action.pathname;
          if (url.pathname === '/admin/accessories/add' && button) button.dataset.savedLabel = 'Lưu thay đổi';
          if (/^\/admin\/(customers\/new|products\/add)$/.test(location.pathname)) {
            history.replaceState(null, '', action.pathname);
            const headingEl = document.querySelector('.page-heading h1');
            if (headingEl) headingEl.textContent = result.phone ? 'Chỉnh hồ sơ khách' : 'Chỉnh sửa sản phẩm';
            if (button && buttonText) button.dataset.savedLabel = result.phone ? 'Lưu hồ sơ' : 'Lưu thông tin';
          }
        }
      }
      if (result.phone) {
        const phone = form.elements.namedItem('phone');
        if (phone) { phone.value = result.phone; phone.readOnly = true; }
        const nextOrderLink = document.getElementById('customerDetailNextLink');
        if (nextOrderLink) {
          nextOrderLink.href = `/admin/customers/${encodeURIComponent(result.phone)}?new_order=1#addOrderSection`;
          nextOrderLink.hidden = false;
        }
      }
      if (result.images) updateSavedProductImages(form, result);
      if (result.data && url.pathname === '/admin/demo-images/update') {
        Object.entries(result.data).forEach(([key, value]) => {
          const input = form.elements.namedItem('url_' + key);
          if (input && value.image) input.value = value.image;
        });
      }
      form.querySelectorAll('input[type=file],input[type=password]').forEach(input => { input.value = ''; });

      let customNotice = null;
      try {
        if (url.pathname === '/admin/orders/create') {
          if (form.id === 'quickAddRowForm' && document.getElementById('supplierSheetSection')) {
            await refreshSupplierBatchPage();
            const newBatchSel = document.querySelector('select[form="quickAddRowForm"][name="batch_key"]');
            if (newBatchSel && chosenQuickBatch && [...newBatchSel.options].some(o => o.value === chosenQuickBatch)) {
              newBatchSel.value = chosenQuickBatch;
            }
            const newTypeSel = document.querySelector('select[form="quickAddRowForm"][name="product_type"]');
            if (newTypeSel && chosenQuickType && [...newTypeSel.options].some(o => o.value === chosenQuickType)) {
              newTypeSel.value = chosenQuickType;
              newTypeSel.dataset.ptype = chosenQuickType;
              newTypeSel.dataset.userPicked = '1';
              newTypeSel.dispatchEvent(new Event('change', {bubbles: true}));
            } else if (newBatchSel) {
              newBatchSel.dispatchEvent(new Event('change', {bubbles: true}));
            }
            flashSavedRow(result.order_id);
            document.querySelector('.sheet-quick-add-row')?.scrollIntoView({block: 'nearest', behavior: 'instant'});
            nextFocus = document.getElementById('quickAddSpec');
            customNotice = (result.message || 'Đã lưu đơn hàng.') + ' Sẵn sàng nhập dòng tiếp theo.';
          } else if (form.id === 'quickOrderForm' && document.getElementById('supplierSheetSection')) {
            const afterSave = button?.value || 'continue';
            await refreshSupplierBatchPage();
            flashSavedRow(result.order_id);
            form.reset();
            form.querySelectorAll('input[name="accessories[]"]').forEach(cb => { cb.checked = false; });
            clearFormMockupPreview(form);
            const dateEl = form.elements.namedItem('order_date');
            if (dateEl && preservedOrderDate) dateEl.value = preservedOrderDate;
            const batchEl = form.elements.namedItem('batch_key');
            if (batchEl && preservedOrderBatch !== null && [...batchEl.options].some(o => o.value === preservedOrderBatch)) {
              batchEl.value = preservedOrderBatch;
            }
            const typeEl = form.elements.namedItem('product_type');
            if (typeEl && preservedOrderType && [...typeEl.options].some(o => o.value === preservedOrderType)) {
              typeEl.value = preservedOrderType;
              typeEl.dataset.userPicked = '0';
            }
            const sellUnitEl = form.elements.namedItem('sell_unit_price');
            if (sellUnitEl) {
              sellUnitEl.dataset.autoSell = '1';
              sellUnitEl.dataset.lastAccSell = '0';
            }
            const allowEmptyEl = form.elements.namedItem('allow_empty_sell');
            if (allowEmptyEl) allowEmptyEl.value = '0';
            if (typeEl) {
              typeEl.dispatchEvent(new Event('change', {bubbles: true}));
            } else {
              form.dispatchEvent(new CustomEvent('order-calc:autofill'));
            }
            window.updateQuickOrderCostHint?.();
            if (afterSave === 'close') {
              window.closeQuickOrderModal?.();
            } else {
              const modalBody = form.querySelector('.modal-body');
              if (modalBody) modalBody.scrollTop = 0;
              nextFocus = document.getElementById('qoPhone');
              customNotice = (result.message || 'Đã lưu đơn hàng.') + ' Sẵn sàng nhập đơn tiếp theo.';
            }
          } else if (form.id === 'addOrderForm' && document.getElementById('customerOrdersWrap')) {
            const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
            const doc = await fetchCleanAdminDocument(location.pathname);
            swapFragmentFromDoc(doc, '#customerOrderKpis');
            swapFragmentFromDoc(doc, '#customerOrdersWrap');
            const freshTier = doc.getElementById('orderTierCalcData');
            const curTier = document.getElementById('orderTierCalcData');
            if (freshTier && curTier) curTier.textContent = freshTier.textContent;
            window.lucide?.createIcons();
            form.reset();
            form.querySelectorAll('input[name="accessories[]"]').forEach(cb => { cb.checked = false; });
            clearFormMockupPreview(form);
            // Clear any quote-prefilled defaults so the composer is clean for the next order
            ['product_spec', 'sell_unit_price', 'sell_total', 'cost_unit_price', 'notes'].forEach(name => {
              const el = form.elements.namedItem(name);
              if (el) el.value = '';
            });
            const qtyEl = form.elements.namedItem('quantity');
            if (qtyEl) qtyEl.value = '50';
            const extraEl = form.elements.namedItem('cost_extra');
            if (extraEl) extraEl.value = '0';
            const dateEl = form.elements.namedItem('order_date');
            if (dateEl && preservedOrderDate) dateEl.value = preservedOrderDate;
            const batchEl = form.elements.namedItem('batch_key');
            if (batchEl && preservedOrderBatch !== null && [...batchEl.options].some(o => o.value === preservedOrderBatch)) {
              batchEl.value = preservedOrderBatch;
            }
            const typeEl = form.elements.namedItem('product_type');
            if (typeEl && preservedOrderType && [...typeEl.options].some(o => o.value === preservedOrderType)) {
              typeEl.value = preservedOrderType;
            }
            const sellUnitEl = form.elements.namedItem('sell_unit_price');
            if (sellUnitEl) {
              sellUnitEl.dataset.autoSell = '1';
              sellUnitEl.dataset.lastAccSell = '0';
            }
            const allowEmptyEl = form.elements.namedItem('allow_empty_sell');
            if (allowEmptyEl) allowEmptyEl.value = '0';
            form.dispatchEvent(new CustomEvent('order-calc:autofill'));
            const quoteHidden = form.querySelector('input[name="quote_id"]');
            if (quoteHidden) quoteHidden.remove();
            const detailsEl = document.getElementById('addOrderDetails');
            if (detailsEl) {
              detailsEl.open = true;
              const headingEl = document.getElementById('addOrderHeading');
              if (headingEl && detailsEl.dataset.customerName) {
                headingEl.textContent = `Ghi đơn hàng mới cho ${detailsEl.dataset.customerName}`;
              }
            }
            if (location.search.includes('from_quote=')) {
              history.replaceState(null, '', location.pathname + '?new_order=1#addOrderSection');
            }
            window.scrollTo(scrollPos);
            nextFocus = document.getElementById('orderSpec');
            customNotice = (result.message || 'Đã lưu đơn hàng.') + ' Sẵn sàng nhập đơn tiếp theo.';
          }
        } else if (/^\/admin\/orders\/[^/]+\/(?:quick-update|delete)$/.test(url.pathname)) {
          if (document.getElementById('supplierSheetSection')) {
            await refreshSupplierBatchPage();
            if (url.pathname.endsWith('/quick-update') && result.order_id) {
              flashSavedRow(result.order_id);
              if (focusedRowField) {
                nextFocus = document.querySelector(
                  `[form="rowForm-${CSS.escape(String(result.order_id))}"][name="${CSS.escape(focusedRowField)}"]`
                );
              }
            }
          } else if (document.getElementById('customerOrdersWrap')) {
            const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
            const doc = await fetchCleanAdminDocument(location.pathname);
            swapFragmentFromDoc(doc, '#customerOrderKpis');
            swapFragmentFromDoc(doc, '#customerOrdersWrap');
            window.lucide?.createIcons();
            window.scrollTo(scrollPos);
          }
        } else if (/^\/admin\/(?:supplier-batches\/(?:recalculate|apply-rate|mark-paid|autofill-sell-prices)|supplier-tiers\/update|supplier-types\/(?:add|delete)|supplier-accessories\/(?:update|add|delete))$/.test(url.pathname)) {
          if (document.getElementById('supplierSheetSection')) {
            const needDrawer = url.pathname === '/admin/supplier-tiers/update'
              || url.pathname.startsWith('/admin/supplier-types/')
              || url.pathname.startsWith('/admin/supplier-accessories/');
            await refreshSupplierBatchPage({refreshDrawer: needDrawer});
            if (url.pathname === '/admin/supplier-types/add') {
              document.getElementById('addSupplierTypeForm')?.reset();
              nextFocus = document.getElementById('newTypeName');
            } else if (url.pathname === '/admin/supplier-accessories/add') {
              document.getElementById('addSupplierAccForm')?.reset();
              nextFocus = document.getElementById('newAccName');
            }
          }
        } else if (/^\/admin\/orders\/[^/]+\/edit$/.test(url.pathname)) {
          const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
          const doc = await fetchCleanAdminDocument(location.pathname + location.search);
          swapFragmentFromDoc(doc, '#orderEditHeading');
          swapFragmentFromDoc(doc, '#orderEditMockupWrap');
          const freshTier = doc.getElementById('orderTierCalcData');
          const curTier = document.getElementById('orderTierCalcData');
          if (freshTier && curTier) curTier.textContent = freshTier.textContent;
          if (result.sell_unit_price !== undefined && form.elements.namedItem('sell_unit_price')) {
            form.elements.namedItem('sell_unit_price').value = String(result.sell_unit_price);
          }
          if (result.sell_total !== undefined && form.elements.namedItem('sell_total')) {
            form.elements.namedItem('sell_total').value = String(result.sell_total);
          }
          if (result.cost_unit_price !== undefined && form.elements.namedItem('cost_unit_price')) {
            form.elements.namedItem('cost_unit_price').value = String(result.cost_unit_price);
          }
          const preview = form.querySelector('[data-order-profit-preview]');
          if (preview) {
            const qtyVal = form.elements.namedItem('quantity')?.value;
            if (qtyVal) preview.dataset.editOrigQty = String(qtyVal);
            if (result.product_type) preview.dataset.editOrigPtype = String(result.product_type);
            if (result.batch_key) preview.dataset.editOrigBatch = String(result.batch_key);
            if (result.cost_unit_price !== undefined) preview.dataset.editOrigCostUnit = String(result.cost_unit_price);
            if (result.sell_unit_price !== undefined) preview.dataset.editOrigSellUnit = String(result.sell_unit_price);
            if (result.sell_total !== undefined) preview.dataset.editOrigSellTotal = String(result.sell_total);
            if (result.accessory_cost_unit !== undefined) preview.dataset.editOrigAccCost = String(result.accessory_cost_unit);
            if (result.accessory_sell_unit !== undefined) preview.dataset.editOrigAccSell = String(result.accessory_sell_unit);
          }
          clearFormMockupPreview(form);
          window.lucide?.createIcons();
          window.scrollTo(scrollPos);
        } else if (url.pathname === '/admin/ai-company/quote-create') {
          const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
          const doc = await fetchCleanAdminDocument(location.pathname + location.search);
          swapFragmentFromDoc(doc, '#aiCompanySideStack');
          window.lucide?.createIcons();
          ['customer_name', 'phone', 'email', 'company', 'delivery_address', 'custom_unit_price', 'item_description'].forEach(name => {
            const el = form.elements.namedItem(name);
            if (el) el.value = '';
          });
          window.scrollTo(scrollPos);
          nextFocus = document.getElementById('aqName');
          customNotice = (result.message || 'Đã tạo báo giá.') + ' Sẵn sàng nhập khách tiếp theo.';
        } else if (/^\/admin\/documents\/(?:save|issuer|[^/]+\/delete)$/.test(url.pathname)) {
          const scrollPos = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
          if (url.pathname === '/admin/documents/save' && result.doc_id) {
            const idEl = document.getElementById('docIdInput');
            if (idEl) idEl.value = result.doc_id;
            const numEl = document.getElementById('docNumber');
            if (numEl && result.doc_number && !numEl.value.trim()) numEl.value = result.doc_number;
            const badge = document.getElementById('docEditingBadge');
            const lbl = document.getElementById('docEditingIdLabel');
            if (badge && lbl) { lbl.textContent = result.doc_id; badge.hidden = false; }
          }
          if (url.pathname.endsWith('/delete') && result.deleted_doc_id) {
            const idEl = document.getElementById('docIdInput');
            if (idEl && idEl.value === result.deleted_doc_id) {
              idEl.value = '';
              const badge = document.getElementById('docEditingBadge');
              if (badge) badge.hidden = true;
            }
          }
          if (document.getElementById('savedDocsSection')) {
            const doc = await fetchCleanAdminDocument(location.pathname + location.search);
            swapFragmentFromDoc(doc, '#savedDocsSection');
            if (url.pathname === '/admin/documents/issuer') {
              const drawer = document.getElementById('docIssuerDrawer');
              const freshSummary = doc.querySelector('#docIssuerDrawer summary');
              if (drawer && freshSummary) drawer.querySelector('summary')?.replaceWith(document.importNode(freshSummary, true));
            }
            window.lucide?.createIcons();
          }
          window.scrollTo(scrollPos);
        } else if (url.pathname === '/admin/pricing/update') {
          const group = document.querySelector('[data-price-group][aria-pressed="true"]')?.dataset.priceGroup;
          const scroll = {top: window.scrollY, left: window.scrollX, behavior: 'instant'};
          await refreshAdminFragment('#pricingMatrixForm', '/admin/accessories?tab=pricing');
          if (group) window.choosePriceGroup?.(group);
          window.scrollTo(scroll);
        } else if (url.pathname.startsWith('/admin/accessories/')) {
          await refreshAdminFragment('#accessoryRows', '/admin/accessories?tab=accessories');
          window.applyAccessoryFilters?.();
        } else if (url.pathname === '/admin/staff') {
          await refreshAdminFragment('#staffMembers');
          form.reset();
        } else if (/^\/admin\/staff\/\d+$/.test(url.pathname)) {
          const member = form.closest('details');
          const doc = await fetchCleanAdminDocument(location.pathname + location.search);
          const freshForm = [...doc.forms].find(item => item.getAttribute('action') === url.pathname);
          const summary = freshForm?.closest('details')?.querySelector('summary');
          if (summary && member) member.querySelector('summary').replaceWith(document.importNode(summary, true));
          const toggle = form.querySelector('[value="toggle"]'), freshToggle = freshForm?.querySelector('[value="toggle"]');
          if (toggle && freshToggle) toggle.textContent = freshToggle.textContent;
        } else if (url.pathname.startsWith('/admin/notifications')) {
          await refreshAdminFragment('#notificationRecipients');
          if (url.pathname === '/admin/notifications') form.reset();
        } else if (url.pathname === '/admin/reminders') {
          await refreshAdminFragment('#reminderConnection');
        } else if (/^\/admin\/quotes\/[^/]+$/.test(url.pathname) && document.getElementById('reminderStatus')) {
          await refreshAdminFragment('#reminderStatus');
        }
        window.adminSaveNotice(customNotice || result.message || 'Đã lưu thành công.');
      } catch {
        result.ui_refreshed = false;
        window.adminSaveNotice(url.pathname === '/admin/pricing/update' ?
          'Đã lưu bảng giá vào cơ sở dữ liệu. Hãy tải lại trang trước khi chỉnh tiếp để tránh tạo trùng bậc giá.' :
          'Đã lưu vào cơ sở dữ liệu. Một số thông tin hiển thị chưa làm mới được đầy đủ.');
      }
    } catch {
      window.adminSaveNotice(saved ? 'Đã lưu vào cơ sở dữ liệu. Màn hình chưa làm mới được đầy đủ.' :
        'Chưa xác nhận được kết quả do mất kết nối. Nội dung vẫn còn; hãy kiểm tra dữ liệu đã lưu trước khi thử lại.', !saved);
    } finally {
      controls.forEach(([el, disabled]) => { el.disabled = disabled; });
      if (button) { button.innerHTML = button.dataset.savedLabel || buttonText; button.removeAttribute('aria-busy'); }
      delete form.dataset.saving;
      form.dispatchEvent(new CustomEvent(saved ? 'admin:save-success' : 'admin:save-error', {detail: result}));
      const targetFocus = (nextFocus && nextFocus.isConnected) ? nextFocus : (focus?.isConnected ? focus : null);
      if (targetFocus && typeof targetFocus.focus === 'function') targetFocus.focus({preventScroll: true});
    }
  });
});

function updateSavedProductImages(form, result) {
  let marker = form.elements.namedItem('kept_images_present');
  if (!marker) { marker = document.createElement('input'); marker.type = 'hidden'; marker.name = 'kept_images_present'; form.append(marker); }
  marker.value = '1';
  const grid = document.getElementById('existingImagesGrid');
  grid.replaceChildren();
  result.images.forEach(name => {
    const item = document.createElement('div'); item.className = 'existing-img-item'; item.dataset.img = name;
    const hidden = document.createElement('input'); hidden.type = 'hidden'; hidden.name = 'kept_images[]'; hidden.value = name;
    const image = document.createElement('img'); image.src = '/static/uploads/' + encodeURIComponent(name); image.alt = 'Ảnh sản phẩm đã lưu';
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '✕ Xóa ảnh';
    remove.addEventListener('click', () => window.removeExistingProductImage(remove, result.product_id, name));
    item.append(hidden, image, remove); grid.append(item);
  });
  document.getElementById('newProductImagesPreviewWrap').style.display = 'none';
}
