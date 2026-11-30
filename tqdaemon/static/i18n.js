(function() {
  var _catalog = {};
  var _en = {};
  var _locale = 'en';

  function fetchCatalog(locale) {
    if (!/^[a-z]{2,3}(-[A-Za-z0-9]+)?$/.test(locale)) return Promise.resolve({});
    return fetch('/static/locales/' + locale + '.json')
      .then(function(r) { return r.ok ? r.json() : {}; })
      .catch(function() { return {}; });
  }

  // Short labels from docs/errors.md (built into error_labels.json). Merged as errlabel.<code>
  // so the queue/drawer never show a bare tq.* code when a label exists.
  function fetchErrorLabels() {
    return fetch('/static/error_labels.json')
      .then(function(r) { return r.ok ? r.json() : {}; })
      .then(function(map) {
        var out = {};
        if (map && typeof map === 'object') {
          Object.keys(map).forEach(function(code) {
            out['errlabel.' + code] = map[code];
          });
        }
        return out;
      })
      .catch(function() { return {}; });
  }

  // English is always loaded first so a missing locale (or a missing key) falls back to English, never to the raw key.
  function load(locale) {
    return Promise.all([fetchCatalog('en'), fetchErrorLabels()]).then(function(pair) {
      var en = pair[0] || {};
      var labels = pair[1] || {};
      // Locale catalogue wins over error_labels for the same key; English fills gaps.
      _en = Object.assign({}, labels, en);
      if (locale === 'en') return _en;
      return fetchCatalog(locale).then(function(data) {
        return Object.assign({}, labels, data);
      });
    }).then(function(data) {
      var found = data && Object.keys(data).length > 0;
      _catalog = found ? data : _en;
      _locale = found ? locale : 'en';
      applyDOM();
    });
  }

  function t(key, vars) {
    var s = _catalog[key] || _en[key] || key;
    if (vars) Object.keys(vars).forEach(function(k) {
      var v = String(vars[k]);
      s = s.replace(new RegExp('\\{' + k + '\\}', 'g'), function() { return v; });
    });
    return s;
  }

  function applyDOM() {
    if (typeof window.tqUpdatePageTitle === 'function') {
      window.tqUpdatePageTitle();
    } else if (document.title) {
      document.title = t('app.title');
    }
    document.documentElement.lang = _locale || 'en';
    document.documentElement.dir = (_locale === 'ar') ? 'rtl' : 'ltr';
    document.querySelectorAll('[data-i18n]').forEach(function(el) {
      var key = el.getAttribute('data-i18n');
      if (el.getAttribute('data-i18n-attr')) {
        el.setAttribute(el.getAttribute('data-i18n-attr'), t(key));
      } else {
        el.textContent = t(key);
      }
    });
    document.querySelectorAll('[data-i18n-title]').forEach(function(/** @type {HTMLElement} */ el) {
      el.title = t(el.getAttribute('data-i18n-title'));
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach(function(/** @type {HTMLInputElement} */ el) {
      el.placeholder = t(el.getAttribute('data-i18n-placeholder'));
    });
    document.querySelectorAll('[data-i18n-aria-label]').forEach(function(el) {
      el.setAttribute('aria-label', t(el.getAttribute('data-i18n-aria-label')));
    });
    document.querySelectorAll('#side-nav button[data-tab]').forEach(function(btn) {
      var label = btn.querySelector('.side-label');
      var text = label && (label.textContent || '').trim();
      if (text) btn.setAttribute('aria-label', text);
    });
  }

  var stored = 'en';
  try { stored = localStorage.getItem('tq_lang') || navigator.language.split('-')[0] || 'en'; } catch(e) {}

  window.i18n = { t: t, load: load, applyDOM: applyDOM, get locale() { return _locale; } };

  // Boot awaits this: strings built in JS before the catalog arrived stayed as raw keys
  // (applyDOM only fixes data-i18n elements, and change detection skipped the redraw).
  window.i18n.ready = load(stored);
})();
