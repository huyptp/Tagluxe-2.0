
document.addEventListener('DOMContentLoaded', () => {
  if (window.lucide) lucide.createIcons();
  document.addEventListener('click', async event=>{
    if(!event.target.closest('[data-reminder-copy]'))return;
    try{await navigator.clipboard.writeText(document.getElementById('reminderSetup').value);window.adminSaveNotice('Đã sao chép thiết lập nhắc lịch.');}
    catch{window.adminSaveNotice('Hãy chọn và sao chép nội dung thiết lập trong ô bên trên.',true);}
  });
  const toggle = document.getElementById('menuToggle'), overlay = document.getElementById('sidebarOverlay');
  const closeBtn = document.getElementById('sidebarCloseBtn');
  const sidebar=document.getElementById('adminSidebar'); const mobile=matchMedia('(max-width:760px)');
  const setMenu = open => {if(sidebar)sidebar.inert=mobile.matches&&!open; document.body.classList.toggle('menu-open', open); if(toggle) toggle.setAttribute('aria-expanded',String(open)); if(overlay) overlay.hidden=!open;};
  if(sidebar)sidebar.inert=mobile.matches; mobile.addEventListener('change',()=>setMenu(false));
  toggle?.addEventListener('click', () => setMenu(!document.body.classList.contains('menu-open')));
  closeBtn?.addEventListener('click', () => { setMenu(false); toggle?.focus(); });
  overlay?.addEventListener('click', () => setMenu(false));
  document.addEventListener('keydown', e => {if(e.key==='Escape')setMenu(false);});
  document.querySelectorAll('.flash-dismiss').forEach(b => b.addEventListener('click', () => b.closest('.flash-message').remove()));
  document.querySelector('[data-password-toggle]')?.addEventListener('click', e => {
    const input=document.getElementById('password'); const show=input.type==='password'; input.type=show?'text':'password'; e.currentTarget.textContent=show?'Ẩn':'Hiện'; e.currentTarget.setAttribute('aria-pressed',String(show));
  });
  const all=document.getElementById('selectAllQuotes'), boxes=[...document.querySelectorAll('[name="quote_ids"]')], count=document.getElementById('selectedCount');
  const bulkForm=document.getElementById('bulkQuoteForm');
  const bulkStatus=bulkForm?.querySelector('select[name="status"]'), bulkButton=bulkForm?.querySelector('button[type="submit"],button:not([type])');
  const update=()=>{const selected=boxes.filter(b=>b.checked).length;
    boxes.forEach(b=>b.closest('tr')?.classList.toggle('selected-row',b.checked));
    if(bulkButton){bulkButton.disabled=selected===0||!bulkStatus?.value;bulkButton.textContent=selected?'Cập nhật '+selected+' báo giá':'Chọn báo giá để cập nhật';}
 if(count) count.textContent=selected; if(all){all.checked=selected>0&&selected===boxes.length;all.indeterminate=selected>0&&selected<boxes.length;}};
  all?.addEventListener('change',()=>{boxes.forEach(b=>b.checked=all.checked);update();});boxes.forEach(b=>b.addEventListener('change',update));bulkStatus?.addEventListener('change',update);update();
  document.getElementById('bulkQuoteForm')?.addEventListener('submit', e => {if(!boxes.some(b=>b.checked)){e.preventDefault();alert('Vui lòng chọn ít nhất một báo giá.');}else if(!confirm('Cập nhật trạng thái cho các báo giá đã chọn?'))e.preventDefault();});
  document.querySelectorAll('form[method="POST"],form[method="post"]').forEach(form => form.addEventListener('submit',e=>{if(e.defaultPrevented||!form.checkValidity())return;const button=e.submitter;if(button){setTimeout(()=>{if(!e.defaultPrevented&&form.dataset.saving!=='1'){button.disabled=true;button.setAttribute('aria-busy','true');}},0);}}));
  const productSearch=document.getElementById('productSearch');
  productSearch?.addEventListener('input',()=>{const term=productSearch.value.toLocaleLowerCase('vi'); document.querySelectorAll('[data-product-row]').forEach(row=>row.hidden=!row.textContent.toLocaleLowerCase('vi').includes(term));});
});

document.addEventListener('DOMContentLoaded', () => {
  document.querySelector('[data-print-quote]')?.addEventListener('click', () => window.print());
  document.querySelectorAll('[data-copy-text]').forEach(button => button.addEventListener('click', async () => {
    let feedback = document.getElementById('copyFeedback');if(!feedback){feedback=document.createElement('div');feedback.id='copyFeedback';feedback.setAttribute('role','status');feedback.setAttribute('aria-live','polite');document.body.append(feedback);}feedback.classList.add('feedback-toast');clearTimeout(feedback._timer);
    try { await navigator.clipboard.writeText(button.dataset.copyText); if(feedback) feedback.textContent='Đã sao chép số điện thoại.'; }
    catch { if(feedback) feedback.textContent='Không thể sao chép tự động. Bạn có thể chọn số điện thoại để sao chép.'; }
    feedback._timer=setTimeout(()=>{feedback.textContent='';},4500);
  }));
  const form=document.querySelector('[data-unsaved-form]');
  if(form){
    let dirty=false;
    const savebar=form.querySelector('.customer-savebar strong');
    const indicator=document.createElement('span');indicator.className='save-indicator';indicator.setAttribute('role','status');indicator.setAttribute('aria-live','polite');savebar?.append(indicator);
    const markDirty=()=>{dirty=true;indicator.textContent=' · Chưa lưu';};
    form.addEventListener('input',markDirty);form.addEventListener('change',markDirty);
    form.addEventListener('submit', e=>{if(!e.defaultPrevented && form.checkValidity())dirty=false;});
    form.addEventListener('admin:save-start',()=>{dirty=true;indicator.textContent=' · Đang lưu…';});
    form.addEventListener('admin:save-success',()=>{dirty=false;indicator.textContent=' · Đã lưu';});
    form.addEventListener('admin:save-error',()=>{dirty=true;indicator.textContent=' · Chưa lưu';});
    window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  }
});

// Status is always readable in text; color is supplementary.
document.addEventListener('DOMContentLoaded',()=>{
 document.querySelectorAll('.badge,.customer-state').forEach(el=>{el.dataset.status=el.textContent.trim();});
 document.addEventListener('keydown',e=>{if(e.key==='/'&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!e.target.closest('input,textarea,select,[contenteditable]')){const search=document.getElementById('quickCustomerSearch');if(search&&search.getClientRects().length){e.preventDefault();search.focus();}}});
 const toggle=document.getElementById('menuToggle'),sidebar=document.getElementById('adminSidebar');
 toggle?.addEventListener('click',()=>{if(toggle.getAttribute('aria-expanded')==='true')sidebar?.querySelector('a')?.focus();});
 sidebar?.addEventListener('keydown',e=>{if(e.key==='Tab'&&document.body.classList.contains('menu-open')){const links=[...sidebar.querySelectorAll('a,button')].filter(el=>el.getClientRects().length);const first=links[0],last=links[links.length-1];if(e.shiftKey&&document.activeElement===first){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&document.activeElement?.closest('#adminSidebar'))toggle?.focus();},true);
 window.addEventListener('pageshow',()=>{document.querySelectorAll('button[aria-busy="true"]').forEach(b=>{b.disabled=false;b.removeAttribute('aria-busy');});});
 if (!matchMedia('(prefers-reduced-motion: reduce)').matches && matchMedia('(pointer: fine)').matches) {
   document.addEventListener('pointermove', e => {
     const surface = e.target.closest?.('.admin-card, .kpi-card, .sales-shortcuts, .auth-card');
     if (!surface) return;
     const rect = surface.getBoundingClientRect();
     surface.style.setProperty('--mx', `${(e.clientX - rect.left).toFixed(1)}px`);
     surface.style.setProperty('--my', `${(e.clientY - rect.top).toFixed(1)}px`);
   }, { passive: true });
 }

 // Global Mockup Lightbox for checking customer artwork clearly
 const lb = document.getElementById('mockupLightbox');
 const lbImg = document.getElementById('mockupLightboxImg');
 const lbTitle = document.getElementById('mockupLightboxTitle');
 const lbOpen = document.getElementById('mockupLightboxOpen');
 const lbClose = document.getElementById('mockupLightboxClose');
 const closeLightbox = () => { if (lb) lb.hidden = true; if (lbImg) lbImg.src = ''; };
 document.addEventListener('click', e => {
   const trigger = e.target.closest?.('[data-mockup-preview]');
   if (trigger && lb && lbImg) {
     const url = trigger.dataset.mockupPreview;
     if (!url) return;
     lbImg.src = url;
     if (lbTitle) lbTitle.textContent = trigger.dataset.mockupTitle || 'Ảnh mockup đơn hàng';
     if (lbOpen) lbOpen.href = url;
     lb.hidden = false;
     return;
   }
   if (e.target === lb) closeLightbox();
 });
 lbClose?.addEventListener('click', closeLightbox);
 document.addEventListener('keydown', e => { if (e.key === 'Escape' && lb && !lb.hidden) closeLightbox(); });

 // Live order selling total calculator (quantity × unit price -> sell total)
 document.querySelectorAll('[data-order-calc-form]').forEach(form => {
   const qty = form.querySelector('[data-calc-qty]');
   const unit = form.querySelector('[data-calc-sell-unit]');
   const total = form.querySelector('[data-calc-sell-total]');
   if (!qty || !unit || !total) return;
   const syncTotal = () => {
     const q = parseInt(qty.value, 10) || 0;
     const u = parseInt(unit.value, 10) || 0;
     if (q > 0 && u > 0) total.value = String(q * u);
   };
   qty.addEventListener('input', syncTotal);
   unit.addEventListener('input', syncTotal);
 });

 // Instant local preview when attaching a mockup file
 document.querySelectorAll('[data-mockup-file-input]').forEach(input => {
   input.addEventListener('change', () => {
     const preview = input.closest('.mockup-upload-row')?.querySelector('[data-mockup-file-preview]');
     const file = input.files?.[0];
     if (!preview) return;
     if (file && file.type.startsWith('image/')) {
       const reader = new FileReader();
       reader.onload = ev => { preview.src = ev.target.result; preview.hidden = false; };
       reader.readAsDataURL(file);
     } else {
       preview.hidden = true;
       preview.src = '';
     }
   });
 });

 // Ensure modals sit directly on document.body so backdrop always covers sidebar & topbar
 document.querySelectorAll('.admin-container .modal-overlay').forEach(modal => {
   document.body.appendChild(modal);
 });
});
