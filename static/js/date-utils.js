/* =========================================================
   Global Date Utilities — Dual Calendar Support
   ---------------------------------------------------------
   English mode → Flatpickr (Gregorian grid)
   Persian mode → mds.MdsPersianDateTimePicker (Jalali grid)
   In BOTH modes the hidden input holds a Gregorian ISO value.
   ========================================================= */

(function () {
    'use strict';

    // ---- DateKey helpers ----
    window.toDateKey = function (dateStr) {
        if (!dateStr) return null;
        return parseInt(String(dateStr).replace(/[-/]/g, ''), 10);
    };

    window.fromDateKey = function (dateKey) {
        if (!dateKey) return '';
        var s = String(dateKey);
        return s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8);
    };

    function isPersian() {
        return window.currentCalendar === 'persian';
    }

    // ---- Destroy any existing picker on an element ----
    function destroyPicker(el) {
        if (el._flatpickr) {
            try { el._flatpickr.destroy(); } catch (e) {}
            el._flatpickr = null;
        }
        if (el._mdsPicker && typeof el._mdsPicker.dispose === 'function') {
            try { el._mdsPicker.dispose(); } catch (e) {}
        }
        el._mdsPicker = null;

        // Remove any sibling visible input we created earlier
        if (el.id) {
            var vis = document.getElementById(el.id + '-visible');
            if (vis && vis.parentNode) vis.parentNode.removeChild(vis);
        }
        el.style.display = '';
        el.removeAttribute('readonly');
    }

    // ---- Gregorian picker (Flatpickr) ----
    function initGregorian(el) {
        flatpickr(el, {
            dateFormat: 'Y-m-d',
            altInput: false,
            allowInput: true
        });
    }

    // ---- Persian picker (MD.BootstrapPersianDateTimePicker) ----
    function initPersian(el) {
        var Ctor =
            (window.mds && typeof window.mds.MdsPersianDateTimePicker === 'function')
                ? window.mds.MdsPersianDateTimePicker
                : null;

        if (!Ctor) {
            console.error('❌ Persian picker constructor not found. window.mds =', window.mds);
            initGregorian(el); // graceful fallback
            return;
        }

        // Give the original input a unique id
        if (!el.id) el.id = 'dt-' + Math.random().toString(36).slice(2, 9);

        // Create a visible sibling text input
        var visibleId = el.id + '-visible';
        var visible = document.getElementById(visibleId);
        if (!visible) {
            visible = document.createElement('input');
            visible.type = 'text';
            visible.id = visibleId;
            visible.className = el.className;
            visible.placeholder = el.placeholder || 'انتخاب تاریخ';
            visible.autocomplete = 'off';
            el.parentNode.insertBefore(visible, el);
        }

        // Copy current value into the visible input (Gregorian → shown as Jalali by lib)
        visible.value = el.value || '';

        // Hide the original
        el.style.display = 'none';

        try {
            var picker = new Ctor(visible, {
                targetTextSelector: '#' + visibleId,
                targetDateSelector: '#' + el.id,
                isGregorian: false,          // Jalali calendar grid
                dateFormat: 'yyyy-MM-dd',    // Gregorian value written into the hidden input
                textFormat: 'yyyy/MM/dd',    // Jalali text shown to the user
                enableTimePicker: false
            });
            el._mdsPicker = picker;

            // Sync: when the hidden input changes, fire a change event so any
            // legacy listeners on the original input still receive it.
            var observer = new MutationObserver(function () {
                el.dispatchEvent(new Event('change', { bubbles: true }));
            });
            observer.observe(el, { attributes: true, attributeFilter: ['value'] });
            el._mdsObserver = observer;

            console.log('✅ Persian picker initialized for', el.id);
        } catch (e) {
            console.error('❌ Persian picker init failed:', e.message);
            el.style.display = '';
            if (visible && visible.parentNode) visible.parentNode.removeChild(visible);
            initGregorian(el);
        }
    }

    // ---- Main entry ----
    window.initDatePickers = function (root) {
        root = root || document;
        var els = root.querySelectorAll(
            'input[type="date"], input.date-picker, .date-picker-hidden'
        );

        els.forEach(function (el) {
            destroyPicker(el);
            if (isPersian()) {
                initPersian(el);
            } else {
                initGregorian(el);
            }
        });

        console.log('📅 Date pickers initialized | calendar =',
                    isPersian() ? 'jalali' : 'gregorian',
                    '| count =', els.length);
    };

    window.reinitDatePickers = function () {
        initDatePickers();
    };

    // ---- Auto-init on DOM ready ----
    document.addEventListener('DOMContentLoaded', function () {
        // Small delay so Bootstrap modals & dynamic content settle
        setTimeout(function () { initDatePickers(); }, 150);
    });

    console.log('✅ date-utils.js loaded | calendar =', window.currentCalendar);
})();

/* =========================================================
   GLOBAL DATE DISPLAY CONVERTER
   ---------------------------------------------------------
   Converts rendered Gregorian/DateKey text into the session
   calendar via /api/utils/format-dates (DimDate-backed).
   Works for static HTML and JS-rendered tables through a
   MutationObserver. Date inputs are never touched.
   ========================================================= */
(function () {
    'use strict';

    var CACHE = Object.create(null);
    var pending = Object.create(null);
    var queueTimer = null;
    var scanTimer = null;

    var SKIP_TAGS = {
        SCRIPT: 1, STYLE: 1, NOSCRIPT: 1,
        TEXTAREA: 1, OPTION: 1, INPUT: 1, SELECT: 1
    };

    var ISO_RE = /\b((?:19|20|21)\d{2})[-/](\d{1,2})[-/](\d{1,2})\b/g;
    var KEY_RE = /\b((?:19|20|21)\d{5})\b/g;
    var DMY_RE = /\b(\d{1,2})\/(\d{1,2})\/((?:19|20|21)\d{2})\b/g;
    var DATE_ANY = /\d{4}[-/]\d{1,2}[-/]\d{1,2}|\b(?:19|20|21)\d{5}\b|\b\d{1,2}\/\d{1,2}\/(?:19|20|21)\d{2}\b/;

    function isPersian() {
        return window.currentCalendar === 'persian';
    }

    function hasCache(key) {
        return Object.prototype.hasOwnProperty.call(CACHE, key);
    }

    function normalizeDigits(s) {
        return String(s)
            .replace(/[\u06F0-\u06F9]/g, function (d) {
                return String.fromCharCode(48 + d.charCodeAt(0) - 0x06F0);
            })
            .replace(/[\u0660-\u0669]/g, function (d) {
                return String.fromCharCode(48 + d.charCodeAt(0) - 0x0660);
            });
    }

    function pad2(n) {
        return String(n).padStart(2, '0');
    }

    function makeKey(y, m, d) {
        y = parseInt(y, 10);
        m = parseInt(m, 10);
        d = parseInt(d, 10);
        if (!y || !m || !d || m < 1 || m > 12 || d < 1 || d > 31) return null;
        return String(y) + pad2(m) + pad2(d);
    }

    function gregorianFallback(key) {
        return key.slice(0, 4) + '-' + key.slice(4, 6) + '-' + key.slice(6, 8);
    }

    function flushQueue() {
        var keys = Object.keys(pending);
        pending = Object.create(null);
        queueTimer = null;
        if (!keys.length) return;

        fetch('/api/utils/format-dates', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ keys: keys })
        })
        .then(function (r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
        })
        .then(function (map) {
            Object.keys(map || {}).forEach(function (k) {
                CACHE[k] = map[k];
            });
            scheduleScan();
        })
        .catch(function () {
            keys.forEach(function (k) {
                if (!hasCache(k)) CACHE[k] = gregorianFallback(k);
            });
            scheduleScan();
        });
    }

    function queueKey(key) {
        if (hasCache(key) || pending[key]) return;
        pending[key] = true;
        if (!queueTimer) queueTimer = setTimeout(flushQueue, 60);
    }

    function convertText(text) {
        var original = String(text);
        var s = normalizeDigits(original);
        var changed = false;

        function useKey(key, fallback) {
            if (!key) return fallback;
            if (hasCache(key)) {
                changed = true;
                return CACHE[key];
            }
            queueKey(key);
            return fallback;
        }

        s = s.replace(ISO_RE, function (full, y, m, d) {
            return useKey(makeKey(y, m, d), full);
        });

        s = s.replace(KEY_RE, function (full, key) {
            return useKey(key, full);
        });

        s = s.replace(DMY_RE, function (full, a, b, y) {
            var mo, day;
            if (parseInt(a, 10) > 12) {
                day = a; mo = b;          // en-GB: DD/MM/YYYY
            } else if (parseInt(b, 10) > 12) {
                mo = a; day = b;          // en-US: MM/DD/YYYY
            } else {
                return full;              // ambiguous — leave untouched
            }
            return useKey(makeKey(y, mo, day), full);
        });

        return changed ? s : original;
    }

    function scan(root) {
        if (!isPersian()) return;
        root = root || document.body;
        if (!root) return;

        var nodes = [];
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
            acceptNode: function (node) {
                var el = node.parentElement;
                if (!el) return NodeFilter.FILTER_REJECT;
                if (SKIP_TAGS[el.tagName]) return NodeFilter.FILTER_REJECT;
                if (el.closest('[data-no-date-convert]')) return NodeFilter.FILTER_REJECT;
                if (!DATE_ANY.test(normalizeDigits(node.nodeValue))) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_ACCEPT;
            }
        });

        var node;
        while ((node = walker.nextNode())) nodes.push(node);

        nodes.forEach(function (n) {
            var out = convertText(n.nodeValue);
            if (out !== n.nodeValue) n.nodeValue = out;
        });
    }

    function scheduleScan() {
        if (scanTimer) clearTimeout(scanTimer);
        scanTimer = setTimeout(function () {
            scanTimer = null;
            scan();
        }, 40);
    }

    document.addEventListener('DOMContentLoaded', scheduleScan);
    if (document.readyState !== 'loading') scheduleScan();

    var observer = new MutationObserver(function () {
        scheduleScan();
    });
    observer.observe(document.documentElement, {
        childList: true,
        subtree: true,
        characterData: true
    });

    window.formatDisplayDate = function (value) {
        return isPersian() ? convertText(value) : String(value || '');
    };
})();