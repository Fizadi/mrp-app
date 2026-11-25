/**
 * select-search.js
 * Filter-as-you-type for native <select> elements.
 * No dependencies. Works with Bootstrap 5 and Persian RTL.
 *
 * Usage (after the dropdowns exist in the DOM, e.g. in $(document).ready):
 *
 *     makeSelectSearchable('sharedProductSelector');
 *     makeSelectSearchable('sharedProductSelector', { placeholder: 'Search products…' });
 *     makeSelectSearchable('routingProduct', { placeholder: 'Search products…', debounce: 300 });
 *
 * Call once per <select>. Idempotent — calling twice does nothing.
 *
 * If a page rebuilds the option list later via `select.innerHTML = ...`,
 * call `select._refreshSelectSearch()` afterward to re-snapshot options.
 */
(function (window) {
    'use strict';

    function makeSelectSearchable(selectId, options) {
        var select = document.getElementById(selectId);
        if (!select) {
            if (options && options.verbose) {
                console.warn('makeSelectSearchable: no element with id="' + selectId + '"');
            }
            return;
        }

        // Idempotency guard: if already instrumented, do nothing
        if (select.dataset.searchable === '1') {
            return;
        }
        select.dataset.searchable = '1';

        var opts = options || {};
        var placeholder = opts.placeholder || 'Search…';
        var debounceMs = opts.debounce || 150;
        var wrapperClass = opts.wrapperClass || 'mb-2';
        var inputClass = opts.inputClass || 'form-control form-control-sm';

        // Capture the original options once — used as the unfiltered source
        var originalOptions = [];
        Array.prototype.forEach.call(select.options, function (o) {
            originalOptions.push({
                value: o.value,
                text: o.textContent,
                disabled: o.disabled,
                selected: o.selected
            });
        });

        // Create the search input
        var input = document.createElement('input');
        input.type = 'search';
        input.autocomplete = 'off';
        input.className = inputClass;
        input.placeholder = placeholder;
        input.setAttribute('aria-label', placeholder);
        if (document.documentElement.dir === 'rtl') {
            input.dir = 'rtl';
        }

        // Wrap and insert directly above the select
        var wrapper = document.createElement('div');
        wrapper.className = 'select-search-wrapper ' + wrapperClass;
        wrapper.appendChild(input);
        select.parentNode.insertBefore(wrapper, select);

        // Debounced filter
        var timer = null;
        function applyFilter() {
            var q = input.value.trim().toLowerCase();
            var previousValue = select.value;

            // Rebuild the option list from the original snapshot
            select.innerHTML = '';
            originalOptions.forEach(function (o) {
                if (q && o.text.toLowerCase().indexOf(q) === -1) {
                    return;   // skip — doesn't match
                }
                var opt = document.createElement('option');
                opt.value = o.value;
                opt.textContent = o.text;
                opt.disabled = o.disabled;
                select.appendChild(opt);
            });

            // Preserve the user's prior selection if it still exists
            if (previousValue) {
                var stillThere = Array.prototype.some.call(
                    select.options,
                    function (o) { return o.value === previousValue; }
                );
                if (stillThere) {
                    select.value = previousValue;
                } else if (select.options.length > 0) {
                    // Prior selection was filtered out — fall back to first option
                    // (usually "All" / "Select…") rather than silently changing to
                    // a different product. Avoids accidental state change.
                    select.selectedIndex = 0;
                }
            }

            // Notify listeners (page JS, Bootstrap, etc.) that options changed
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }

        input.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(applyFilter, debounceMs);
        });

        // Enter → jump to first real match (skip empty-value "All" if present)
        input.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                for (var i = 0; i < select.options.length; i++) {
                    if (select.options[i].value !== '') {
                        select.selectedIndex = i;
                        select.dispatchEvent(new Event('change', { bubbles: true }));
                        break;
                    }
                }
            }
            if (e.key === 'Escape') {
                input.value = '';
                applyFilter();
            }
        });

        // Expose a refresh method for callers that re-populate options later
        select._refreshSelectSearch = function () {
            originalOptions = [];
            Array.prototype.forEach.call(select.options, function (o) {
                originalOptions.push({
                    value: o.value,
                    text: o.textContent,
                    disabled: o.disabled,
                    selected: o.selected
                });
            });
            input.value = '';
        };

        // Save a reference so page code can reset/clear the search input
        select._selectSearchInput = input;
    }

    window.makeSelectSearchable = makeSelectSearchable;
})(window);