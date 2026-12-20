/* NAJAT — theme, language wiring and page boot. */
(function (N) {
  'use strict';
  var root = document.documentElement;
  var SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5 5l1.4 1.4M17.6 17.6L19 19M19 5l-1.4 1.4M6.4 17.6L5 19"/></svg>';
  var MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M20 14.6A8.6 8.6 0 0 1 9.4 4a8.6 8.6 0 1 0 10.6 10.6z"/></svg>';

  function themeLabel(t) {
    var dark = t === 'dark';
    if (N.lang === 'ar') return dark ? 'التبديل إلى الوضع الفاتح' : 'التبديل إلى الوضع الداكن';
    return dark ? 'Switch to light theme' : 'Switch to dark theme';
  }

  function paintThemeButtons() {
    var t = root.getAttribute('data-theme');
    document.querySelectorAll('[data-theme-btn]').forEach(function (b) {
      b.innerHTML = t === 'dark' ? SUN : MOON;
      b.setAttribute('aria-label', themeLabel(t));
      b.setAttribute('title', themeLabel(t));
    });
  }

  function setTheme(t) {
    root.setAttribute('data-theme', t);
    try { localStorage.setItem('najat-theme', t); } catch (e) {}
    paintThemeButtons();
  }

  N.setTheme = setTheme;
  N.toggleTheme = function () {
    setTheme(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
  };

  N.boot = function (opts) {
    opts = opts || {};
    // theme: stored choice wins, otherwise the system preference
    var stored = null;
    try { stored = localStorage.getItem('najat-theme'); } catch (e) {}
    if (!stored) {
      stored = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
      root.setAttribute('data-theme', stored);
    }
    paintThemeButtons();

    if (window.matchMedia) {
      var mq = window.matchMedia('(prefers-color-scheme: dark)');
      var onChange = function (e) {
        var s = null;
        try { s = localStorage.getItem('najat-theme'); } catch (err) {}
        if (!s) { root.setAttribute('data-theme', e.matches ? 'dark' : 'light'); paintThemeButtons(); }
      };
      if (mq.addEventListener) mq.addEventListener('change', onChange);
      else if (mq.addListener) mq.addListener(onChange);
    }

    document.querySelectorAll('[data-theme-btn]').forEach(function (b) {
      b.addEventListener('click', function () { N.toggleTheme(); });
    });

    var lang = 'en';
    try { lang = localStorage.getItem('najat-lang') || 'en'; } catch (e) {}
    N.setLang(lang, { notify: false });

    document.querySelectorAll('[data-lang-btn]').forEach(function (b) {
      b.addEventListener('click', function () { N.setLang(b.getAttribute('data-lang-btn')); });
    });

    N.onChange(function () {
      paintThemeButtons();
      if (N.renderCharts) N.renderCharts();
      if (opts.onLang) opts.onLang(N.lang);
    });
    if (N.renderCharts) N.renderCharts();
    if (opts.onLang) opts.onLang(N.lang);
  };
})(window.NAJAT);
