/* TAGLUXE First-Party Growth Telemetry + GA4 + Meta Pixel + UTM Attribution Bridge */
(function () {
  var ATTR_KEY = 'tlx_attr_v1';
  var FT_KEY = 'tlx_ft_attr_v1';

  function safeParse(str) {
    try { return JSON.parse(str || '{}') || {}; } catch (_e) { return {}; }
  }

  function inferSourceFromReferrer() {
    try {
      if (!document.referrer) return 'direct';
      var host = new URL(document.referrer).hostname.replace(/^www\./, '').toLowerCase();
      if (!host || host === window.location.hostname.replace(/^www\./, '').toLowerCase()) return '';
      if (host.indexOf('google.') !== -1) return 'google_organic';
      if (host.indexOf('coccoc.') !== -1) return 'coccoc_organic';
      if (host.indexOf('bing.') !== -1) return 'bing_organic';
      if (host.indexOf('facebook.') !== -1 || host.indexOf('fb.') !== -1) return 'facebook';
      if (host.indexOf('zalo.') !== -1) return 'zalo';
      if (host.indexOf('tiktok.') !== -1) return 'tiktok';
      if (host.indexOf('threads.') !== -1) return 'threads';
      if (host.indexOf('linkedin.') !== -1) return 'linkedin';
      if (host.indexOf('chatgpt.') !== -1 || host.indexOf('perplexity.') !== -1 || host.indexOf('gemini.') !== -1) return 'ai_search';
      return host.slice(0, 60);
    } catch (_e) {
      return 'direct';
    }
  }

  function captureAttribution() {
    var existing = safeParse(sessionStorage.getItem(ATTR_KEY));
    var params = new URLSearchParams(window.location.search || '');
    var utmSource = (params.get('utm_source') || '').trim();
    var utmMedium = (params.get('utm_medium') || '').trim();
    var utmCampaign = (params.get('utm_campaign') || '').trim();
    var gclid = (params.get('gclid') || '').trim();
    var fbclid = (params.get('fbclid') || '').trim();
    var refHost = '';
    try {
      if (document.referrer) refHost = new URL(document.referrer).hostname.slice(0, 120);
    } catch (_e) {}

    if (!utmSource && gclid) { utmSource = 'google_ads'; utmMedium = utmMedium || 'cpc'; }
    if (!utmSource && fbclid) { utmSource = 'facebook_ads'; utmMedium = utmMedium || 'paid_social'; }

    var next = {
      utm_source: utmSource || existing.utm_source || inferSourceFromReferrer() || 'direct',
      utm_medium: utmMedium || existing.utm_medium || '',
      utm_campaign: utmCampaign || existing.utm_campaign || '',
      landing_page: existing.landing_page || window.location.pathname || '/',
      referrer_host: existing.referrer_host || refHost || ''
    };

    try {
      sessionStorage.setItem(ATTR_KEY, JSON.stringify(next));
      if (!localStorage.getItem(FT_KEY)) {
        localStorage.setItem(FT_KEY, JSON.stringify(next));
      }
    } catch (_e) {}
    return next;
  }

  var currentAttr = captureAttribution();

  window.tlxGetAttribution = function () {
    return Object.assign({}, currentAttr);
  };

  function sendFirstParty(eventName, props) {
    var payload = JSON.stringify({
      event: eventName,
      path: (props && props.path) || window.location.pathname || '/',
      utm_source: currentAttr.utm_source || 'direct',
      utm_campaign: currentAttr.utm_campaign || '',
      value_vnd: Number((props && props.value) || 0) || 0
    });
    try {
      if (navigator.sendBeacon) {
        var blob = new Blob([payload], { type: 'application/json' });
        if (navigator.sendBeacon('/api/track', blob)) return;
      }
      fetch('/api/track', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: payload,
        keepalive: true
      }).catch(function () {});
    } catch (_e) {}
  }

  window.tlxTrack = function (eventName, props) {
    var p = props || {};
    sendFirstParty(eventName, p);

    // Forward to GA4
    try {
      if (typeof window.gtag === 'function') {
        var gaMap = {
          product_view: 'view_item',
          calc_interact: 'customize_product',
          upsell_click: 'select_promotion',
          zalo_click: 'contact_zalo',
          quote_submit: 'generate_lead',
          demo_submit: 'generate_lead',
          pdf_download: 'download_quote_pdf',
          mockup_export: 'mockup_export'
        };
        var gaEv = gaMap[eventName];
        if (gaEv) {
          var gaParams = {
            page_path: window.location.pathname,
            utm_source: currentAttr.utm_source || 'direct'
          };
          if (p.value) { gaParams.value = Number(p.value); gaParams.currency = 'VND'; }
          if (p.category) gaParams.item_category = String(p.category);
          if (p.label) gaParams.event_label = String(p.label);
          window.gtag('event', gaEv, gaParams);
        }
      }
    } catch (_e) {}

    // Forward to Meta Pixel
    try {
      if (typeof window.fbq === 'function') {
        if (eventName === 'product_view') {
          window.fbq('track', 'ViewContent', { content_category: p.category || 'lanyard' });
        } else if (eventName === 'calc_interact') {
          window.fbq('track', 'InitiateCheckout', { content_category: p.category || 'lanyard', value: Number(p.value || 0), currency: 'VND' });
        } else if (eventName === 'zalo_click') {
          window.fbq('track', 'Contact', { content_name: p.label || 'zalo' });
        } else if (eventName === 'quote_submit' || eventName === 'demo_submit') {
          window.fbq('track', 'Lead', { content_category: p.category || 'lanyard', value: Number(p.value || 0), currency: 'VND' });
        }
      }
    } catch (_e) {}
  };

  // Auto-fire page_view + auto-track Zalo clicks & PDF downloads
  sendFirstParty('page_view', { path: window.location.pathname });

  document.addEventListener('click', function (ev) {
    var link = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (!link) return;
    var href = link.getAttribute('href') || '';
    if (href.indexOf('zalo.me/') !== -1) {
      window.tlxTrack('zalo_click', { label: href.slice(0, 60) });
    } else if (href.indexOf('/pdf') !== -1 && href.indexOf('/api/quote/') !== -1) {
      window.tlxTrack('pdf_download', { label: 'quote_pdf' });
    }
  }, { passive: true });
})();
