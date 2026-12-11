/* static/js/ui-standard.js
 * ---------------------------------------------------------------------------
 * Global UI standardization for the MRP app.
 *
 * Runs on every page that extends base.html and applies the shared visual
 * conventions defined in static/css/app.css:
 *
 *   - adds .ui-table to main data tables
 *   - makes table headers sticky inside .table-responsive wrappers
 *   - injects a "row number" column that reflects the *visible* row count
 *     (so filtering / searching keeps numbering 1..N)
 *   - keeps page-title count badges in sync with the visible rows
 *   - auto-tags KPI cards (.ui-kpi-card)
 *   - exports any table to CSV (selected rows only when a selection exists)
 *   - auto-adds an "Export CSV" button to list pages that don't have one
 *
 * Everything is idempotent and safe to run repeatedly; a MutationObserver
 * re-applies the treatment after async table renders / filters.
 *
 * Public API (window.UI):
 *   UI.exportTableCSV(tableOrSelector, filename, {selectedOnly})
 *   UI.refresh()
 * ---------------------------------------------------------------------------
 */
(function () {
    'use strict';

    var UI = window.UI = window.UI || {};

    var observer = null;
    var scheduled = false;
    var processing = false;
    var injectedExport = false;

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------
    function toArray(list) {
        return Array.prototype.slice.call(list || []);
    }

    function isElement(node) {
        return node && node.nodeType === 1;
    }

    function cssEscape(value) {
        if (!value) return '';
        if (window.CSS && typeof window.CSS.escape === 'function') {
            return window.CSS.escape(value);
        }
        return String(value).replace(/([^\w-])/g, '\\$1');
    }

    function isHiddenRow(row) {
        if (!row) return true;
        var style = window.getComputedStyle(row);
        return style.display === 'none' || style.visibility === 'hidden';
    }

    function rowHasColspan(row) {
        return !!(row && row.querySelector && row.querySelector('td[colspan]'));
    }

    function getRowNumberCell(row) {
        if (!row || !row.cells) return null;
        for (var i = 0; i < row.cells.length; i++) {
            if (row.cells[i].classList.contains('row-number-cell')) return row.cells[i];
        }
        return null;
    }

    function getRowNumberHeader(row) {
        if (!row || !row.cells) return null;
        for (var i = 0; i < row.cells.length; i++) {
            if (row.cells[i].classList.contains('row-number-header')) return row.cells[i];
        }
        return null;
    }

    // ------------------------------------------------------------------
    // Which tables should receive the shared treatment?
    // ------------------------------------------------------------------
    function isExcludedTable(table) {
        if (!table || table.tagName !== 'TABLE') return true;
        if (table.classList.contains('no-ui-standards')) return true;
        if (table.classList.contains('report-table')) return true;
        if (table.hasAttribute('data-no-rownum')) return true;
        if (table.closest('.modal, .offcanvas, .kanban-column, .gantt-container, .calendar, .no-row-numbers, .report-print, .report-container, .print-only')) {
            return true;
        }
        if (!table.tHead || !table.tBodies || table.tBodies.length === 0) return true;

        // Ignore layout / tiny detail tables (fewer than 3 columns). Two-column
        // key/value detail tables are intentionally left alone. Count both the
        // header and the body so a filtered-to-empty list table still gets its
        // count badge refreshed.
        var maxCells = 0;
        if (table.tHead && table.tHead.rows.length) {
            maxCells = table.tHead.rows[table.tHead.rows.length - 1].cells.length;
        }
        for (var b = 0; b < table.tBodies.length; b++) {
            var rows = table.tBodies[b].rows;
            for (var r = 0; r < rows.length; r++) {
                if (rows[r].cells.length > maxCells) maxCells = rows[r].cells.length;
            }
        }
        if (maxCells < 3) return true;

        return false;
    }

    function mainTables() {
        var main = document.querySelector('.main-content');
        if (!main) return [];
        return toArray(main.querySelectorAll('table')).filter(function (t) {
            return !isExcludedTable(t);
        });
    }

    // ------------------------------------------------------------------
    // Row numbering
    // ------------------------------------------------------------------
    function ensureRowNumberHeader(table) {
        var head = table.tHead;
        if (!head || !head.rows.length) return;
        var row = head.rows[head.rows.length - 1];
        if (getRowNumberHeader(row)) return;
        var th = document.createElement('th');
        th.className = 'row-number-header';
        th.setAttribute('data-ui-generated', '1');
        th.setAttribute('scope', 'col');
        th.setAttribute('aria-label', 'Row number');
        th.textContent = '#';
        row.insertBefore(th, row.firstChild);
    }

    function extendEmptyRowColspan(row, headerCount) {
        var cell = row.querySelector('td[colspan]');
        if (!cell) return false;
        if (cell.getAttribute('data-ui-colspan-fixed') === '1') return true;
        var span = parseInt(cell.getAttribute('colspan'), 10) || 1;
        if (headerCount && span < headerCount) {
            cell.setAttribute('colspan', String(span + 1));
        }
        cell.setAttribute('data-ui-colspan-fixed', '1');
        return true;
    }

    function findExistingRowNumberColumn(table) {
        if (!table.tHead || !table.tHead.rows.length) return -1;
        var row = table.tHead.rows[table.tHead.rows.length - 1];
        var labels = ['#', 'no', 'no.', 'nr', 'nr.', 'row', 'row#', 'ردیف', 'شماره', 'شماره.'];
        var limit = Math.min(2, row.cells.length);
        for (var i = 0; i < limit; i++) {
            var th = row.cells[i];
            if (!th) continue;
            if (th.getAttribute('data-ui-generated') === '1') continue;
            if (th.classList.contains('row-number-header') ||
                th.classList.contains('row-number') ||
                th.classList.contains('row-index')) {
                return i;
            }
            var text = cellTextRaw(th).toLowerCase().replace(/\s+/g, '');
            if (labels.indexOf(text) !== -1) return i;
        }
        return -1;
    }

    function numberTable(table) {
        if (!table.tHead || !table.tHead.rows.length) return 0;

        var existingColumn = findExistingRowNumberColumn(table);
        if (existingColumn >= 0) {
            // The page already renders a "#" column (often pagination-aware).
            // Keep its values; just mark it for shared styling and CSV export.
            var existingHeader = table.tHead.rows[table.tHead.rows.length - 1].cells[existingColumn];
            if (existingHeader) existingHeader.classList.add('row-number-header');
            table.setAttribute('data-ui-rownum', '1');
            return visibleRowCount(table);
        }

        ensureRowNumberHeader(table);

        var headRow = table.tHead.rows[table.tHead.rows.length - 1];
        var headerCount = headRow.cells.length;
        var counter = 0;

        for (var b = 0; b < table.tBodies.length; b++) {
            var rows = table.tBodies[b].rows;
            for (var r = 0; r < rows.length; r++) {
                var row = rows[r];
                if (!row.cells || row.cells.length === 0) continue;

                // Empty-state / loading rows keep their colspan and get no number.
                if (extendEmptyRowColspan(row, headerCount)) continue;
                if (row.classList.contains('no-row-number')) continue;

                var cell = getRowNumberCell(row);

                if (isHiddenRow(row)) {
                    if (cell) cell.textContent = '';
                    continue;
                }

                if (!cell) {
                    cell = row.insertCell(0);
                    cell.className = 'row-number-cell';
                }
                counter += 1;
                cell.textContent = String(counter);
                cell.setAttribute('data-ui-row-index', String(counter));
            }
        }

        table.setAttribute('data-ui-rownum', '1');
        return counter;
    }

    // ------------------------------------------------------------------
    // Counts (row numbers / page-title badges)
    // ------------------------------------------------------------------
    function visibleRowCount(table) {
        if (!table || !table.tBodies) return 0;
        var count = 0;
        for (var b = 0; b < table.tBodies.length; b++) {
            var rows = table.tBodies[b].rows;
            for (var r = 0; r < rows.length; r++) {
                var row = rows[r];
                if (rowHasColspan(row)) continue;
                if (row.classList.contains('no-row-number')) continue;
                if (isHiddenRow(row)) continue;
                count += 1;
            }
        }
        return count;
    }

    function updateCounts(table, index) {
        var count = visibleRowCount(table);

        // Explicit bindings: <span data-count-for="#tableId"></span>
        if (table.id) {
            var selector = '[data-count-for="#' + cssEscape(table.id) + '"]';
            toArray(document.querySelectorAll(selector)).forEach(function (el) {
                el.textContent = String(count);
            });
        }

        // First/main table drives the page-title count badge.
        if (index === 0) {
            toArray(document.querySelectorAll('.page-title .badge')).forEach(function (badge) {
                if (badge.hasAttribute('data-count-static')) return;
                if (badge.hasAttribute('data-count-for')) return; // handled above
                badge.textContent = String(count);
            });
        }
    }

    // ------------------------------------------------------------------
    // Sticky wrappers + KPI/header tagging
    // ------------------------------------------------------------------
    function ensureStickyWrappers(main) {
        toArray(main.querySelectorAll('.table-responsive')).forEach(function (wrapper) {
            var table = wrapper.querySelector('table');
            if (!table || !table.tHead || isExcludedTable(table)) return;
            wrapper.classList.add('sticky-wrapper');
        });
    }

    var KPI_BG_ACCENTS = {
        'bg-primary': '#0d6efd',
        'bg-secondary': '#6c757d',
        'bg-success': '#198754',
        'bg-info': '#0dcaf0',
        'bg-warning': '#ffc107',
        'bg-danger': '#dc3545',
        'bg-dark': '#212529',
        'bg-light': '#adb5bd'
    };

    function hasBgUtility(el) {
        if (!el || !el.classList) return false;
        for (var key in KPI_BG_ACCENTS) {
            if (el.classList.contains(key)) return true;
        }
        return false;
    }

    function isWhiteColor(value) {
        if (!value) return false;
        value = String(value).replace(/\s+/g, '').toLowerCase();
        return value === '#fff' || value === '#ffffff' || value === 'white' ||
            value === 'rgb(255,255,255)' || value === 'rgba(255,255,255,1)';
    }

    // Many legacy KPI cards are authored as `card text-white bg-primary`.
    // The shared white card background would leave that white text invisible
    // (and tenant themes can make some `bg-*` colors very light). Re-home the
    // original color into the left accent and drop the conflicting utilities
    // so the text is always readable.
    function normalizeKpiCard(card) {
        var accent = null;
        for (var key in KPI_BG_ACCENTS) {
            if (card.classList.contains(key)) {
                accent = KPI_BG_ACCENTS[key];
                break;
            }
        }

        var hasBorderAccent = /(^|\s)border-(primary|secondary|success|info|warning|danger|dark)(\s|$)/.test(card.className || '');
        if (accent && !hasBorderAccent) {
            card.style.setProperty('--ui-kpi-accent', accent);
        }

        // Remove the background utilities from the card itself.
        for (var bg in KPI_BG_ACCENTS) {
            card.classList.remove(bg);
        }
        card.classList.remove('text-white');
        card.classList.remove('text-light');

        // Strip white text from descendants, but keep it when the element has
        // its own colored background (e.g. a status badge inside the card).
        toArray(card.querySelectorAll('.text-white, .text-light')).forEach(function (el) {
            if (hasBgUtility(el)) return;
            el.classList.remove('text-white');
            el.classList.remove('text-light');
            if (isWhiteColor(el.style && el.style.color)) {
                el.style.removeProperty('color');
            }
        });

        // Inline colours/backgrounds would otherwise beat the shared styling.
        if (card.style) {
            if (isWhiteColor(card.style.color)) card.style.removeProperty('color');
            if (card.style.background) card.style.removeProperty('background');
            if (card.style.backgroundColor) card.style.removeProperty('background-color');
        }
    }

    function tagKpiCards(main) {
        toArray(main.querySelectorAll('.card')).forEach(function (card) {
            if (card.classList.contains('ui-kpi-card')) return;
            if (card.closest('.modal, .offcanvas')) return;
            if (card.querySelector('table, form, input, select, textarea')) return;

            var bigValue = card.querySelector('.display-6');
            var hasBigValue = !!bigValue;
            var looksLikeKpi = card.classList.contains('kpi-card') ||
                card.classList.contains('stat-card') ||
                card.classList.contains('stat_card');

            // Generic stat card: a single heading value plus a label, inside a row.
            var valueEls = toArray(card.querySelectorAll('h1, h2, h3, h4'));
            var hasStatPair = !!card.closest('.row') && valueEls.length === 1 &&
                !!card.querySelector('h5, h6, .card-title, .card-subtitle, small');

            // Compact stat cards (e.g. `h6` label + `h2` value) are common on
            // module dashboards. Treat a short, number-bearing heading as the
            // value so those cards get the same readable treatment.
            if (!hasBigValue && !looksLikeKpi && !hasStatPair) {
                var candidates = toArray(card.querySelectorAll('h1, h2, h3, h4, p.h4, .h4'));
                var numeric = candidates.filter(function (el) {
                    var text = (el.textContent || '').trim();
                    return text.length > 0 && text.length <= 24 && /\d/.test(text);
                });
                var hasLabel = !!card.querySelector('h5, h6, .card-title, .card-subtitle, small, p');
                // Only a single compact value qualifies — breakdown cards that
                // list several sub-stats must stay content cards.
                if (numeric.length === 1 && hasLabel &&
                    (card.textContent || '').replace(/\s+/g, ' ').trim().length <= 40) {
                    hasStatPair = true;
                }
            }

            if (hasBigValue || looksLikeKpi || hasStatPair) {
                normalizeKpiCard(card);
                card.classList.add('ui-kpi-card');
            }
        });

        // Any other legacy coloured card (e.g. the "Value by Warehouse"
        // breakdown panel next to a real KPI) is white-on-brand markup. Give it
        // the same readable white/accent treatment and strip the conflicting
        // utilities so the final look matches the KPI tiles beside it.
        toArray(main.querySelectorAll('.card')).forEach(function (card) {
            if (card.classList.contains('ui-kpi-card')) return;
            if (card.closest('.modal, .offcanvas')) return;
            if (!hasBgUtility(card)) return;
            if (!card.classList.contains('text-white') && !card.classList.contains('text-light')) return;
            if (card.querySelector('canvas, svg, table, form, input, select, textarea, .chart, .progress')) return;
            normalizeKpiCard(card);
            card.classList.add('ui-kpi-card');
        });

        // Keep mixed stat rows visually uniform: if any card in a row is a KPI,
        // give its siblings the same treatment (e.g. a Value card next to
        // non-numeric Stage/Status cards). Skip rows that hold real content.
        toArray(main.querySelectorAll('.row')).forEach(function (row) {
            var cards = toArray(row.querySelectorAll('.card'));
            if (!cards.length) return;
            var isKpiRow = cards.some(function (c) {
                return c.classList.contains('ui-kpi-card');
            });
            if (!isKpiRow) return;
            if (row.querySelector('canvas, svg, table, form, input, select, textarea, .chart, .progress')) return;

            cards.forEach(function (card) {
                if (card.classList.contains('ui-kpi-card')) return;
                if (card.closest('.modal, .offcanvas')) return;
                if (card.querySelector('canvas, svg, table, form, input, select, textarea, .chart, .progress')) return;
                if (!card.querySelector('.display-6, h1, h2, h3, h4, p.h4, .h4')) return;
                if ((card.textContent || '').replace(/\s+/g, ' ').trim().length > 40) return;
                normalizeKpiCard(card);
                card.classList.add('ui-kpi-card');
            });
        });
    }

    function tagPageHeader(main) {
        var title = main.querySelector('.page-title');
        if (!title) return;

        // Only treat the parent as a header bar when it is actually a flex
        // row (title + actions). Never turn a page's content container into a
        // header just because it holds the title.
        var header = title.closest('.page-header');
        if (!header) {
            var parent = title.parentElement;
            if (parent && parent !== main && parent.children.length <= 4) {
                var display = window.getComputedStyle(parent).display;
                if (display.indexOf('flex') !== -1) header = parent;
            }
        }
        if (header && header !== main) header.classList.add('ui-page-header');
    }

    function findPageHeading(main) {
        var headings = main.querySelectorAll('h1, h2, h3');
        var mainTop = main.getBoundingClientRect().top;
        for (var i = 0; i < headings.length; i++) {
            var heading = headings[i];
            if (heading.closest('.card, .modal, .offcanvas, table, nav, .breadcrumb, .sidebar, .toast')) {
                continue;
            }
            if (heading.classList.contains('card-title') ||
                heading.classList.contains('modal-title') ||
                heading.classList.contains('section-title')) {
                continue;
            }
            var text = (heading.textContent || '').trim();
            if (!text || text.length > 120) continue;
            if (heading.getBoundingClientRect().top - mainTop > 350) continue;
            return heading;
        }
        return null;
    }

    function enhancePageTitle(main) {
        var tables = mainTables();
        if (!tables.length) return;

        var heading = findPageHeading(main);
        if (!heading) return;

        // Only promote a generic heading to a page title on list pages: an
        // explicit .page-title, or a page that exposes a filter/search control.
        // Filter ids are not always prefixed (`cp-filter-status`,
        // `ms-filter-status`), so match anywhere in the id/class list.
        var hasFilter = !!main.querySelector('.ui-filter-card') ||
            !!main.querySelector('[id*="filter" i], [class*="filter" i], input[type="search"], ' +
                'input[id*="search" i], input[placeholder*="Search" i]');
        if (!heading.classList.contains('page-title') && !hasFilter) return;

        heading.classList.add('page-title');

        var table = tables[0];
        if (!table.id) {
            table.id = 'ui-main-table';
        }

        // Add the count box once, next to the title — unless the page already
        // exposes its own count/total indicator or the heading already has one.
        // KPI cards (e.g. #kpiTotal) are statistics, not a record count, so they
        // must not suppress the title badge.
        var hasExistingCount = toArray(main.querySelectorAll(
            '[id*="count" i], [id*="total" i], .total-count, .record-count'
        )).some(function (el) {
            if (el.closest('.ui-kpi-card, .card-text, .display-6')) return false;
            // Totals inside modals/offcanvas (e.g. labour estimate totals) are
            // edit-form values, not a record count for the list.
            if (el.closest('.modal, .offcanvas')) return false;
            if (/^(INPUT|SELECT|TEXTAREA|OPTION|BUTTON)$/.test(el.tagName)) return false;
            if (el.classList.contains('total-count') || el.classList.contains('record-count')) return true;
            var id = el.id || '';
            if (/^kpi/i.test(id)) return false;
            // Match real count/total names only: no substring hits such as
            // `supCountry` (contains "count" inside "country").
            return /(^|[-_])(count|total)([-_]|$)/i.test(id) ||
                /(count|total)$/i.test(id) ||
                /^(count|total)/i.test(id);
        });
        if (!heading.querySelector('.badge') && !hasExistingCount) {
            var badge = document.createElement('span');
            badge.className = 'badge bg-secondary ms-2 ui-count-badge';
            badge.setAttribute('data-count-for', '#' + table.id);
            badge.textContent = String(visibleRowCount(table));
            heading.appendChild(badge);
        }
    }

    // ------------------------------------------------------------------
    // Filter panels
    // ------------------------------------------------------------------
    function isFilterControl(el) {
        if (!/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName)) return false;
        if (/^(hidden|submit|button|reset|checkbox|radio|file)$/i.test(el.type || '')) {
            return el.tagName === 'SELECT';
        }
        var hay = ((el.id || '') + ' ' + (el.name || '') + ' ' +
            (el.getAttribute('placeholder') || '') + ' ' + (el.className || '')).toLowerCase();
        return /filter|search/.test(hay);
    }

    function tagFilterPanels(main) {
        toArray(main.querySelectorAll('.card, .row')).forEach(function (el) {
            if (el.classList.contains('ui-filter-card')) return;
            if (el.closest('.modal, .offcanvas, .ui-kpi-card, .ui-table, table')) return;
            if (el.querySelector('table')) return;

            var controls = toArray(el.querySelectorAll('input, select, textarea'))
                .filter(isFilterControl);
            if (controls.length < 2) return;

            if (el.classList.contains('row')) {
                // Standalone filter row (not already inside a panel card).
                if (el.closest('.card')) return;
                var wrap = document.createElement('div');
                wrap.className = 'card ui-filter-card';
                var body = document.createElement('div');
                body.className = 'card-body py-3';
                el.parentNode.insertBefore(wrap, el);
                wrap.appendChild(body);
                body.appendChild(el);
                el.classList.remove('mb-3', 'mb-4');
            } else {
                el.classList.add('ui-filter-card');
            }
        });
    }

    // ------------------------------------------------------------------
    // Core pass
    // ------------------------------------------------------------------
    function processAll() {
        if (processing) return;
        var main = document.querySelector('.main-content');
        if (!main) return;

        processing = true;
        try {
            ensureStickyWrappers(main);
            tagFilterPanels(main);

            var tables = mainTables();
            tables.forEach(function (table, index) {
                table.classList.add('ui-table');
                numberTable(table);
                updateCounts(table, index);
            });

            tagKpiCards(main);
            enhancePageTitle(main);
            tagPageHeader(main);
            injectExportButton(main);
        } finally {
            processing = false;
        }
    }

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        window.requestAnimationFrame(function () {
            scheduled = false;
            processAll();
        });
    }

    // ------------------------------------------------------------------
    // CSV export
    // ------------------------------------------------------------------
    function resolveTable(target) {
        if (!target) {
            var first = document.querySelector('.main-content .ui-table');
            if (first) return first;
            return document.querySelector('.main-content table');
        }
        if (typeof target === 'string') return document.querySelector(target);
        return target;
    }

    function cellText(cell) {
        if (!cell) return '';
        return (cell.innerText || cell.textContent || '').replace(/\s+/g, ' ').trim();
    }

    function cellTextRaw(cell) {
        if (!cell) return '';
        return (cell.textContent || '').replace(/\s+/g, ' ').trim();
    }

    function isExportableColumn(th) {
        if (!th) return true;
        if (th.classList.contains('no-export')) return false;
        if (th.classList.contains('row-number-header')) return false;
        if (th.querySelector('input[type="checkbox"], input[type="radio"]')) return false;

        var text = cellText(th).toLowerCase();
        if (text === '' && th.offsetWidth && th.offsetWidth <= 48) return false;
        if (text === 'actions' || text === 'action' || text === 'operations' ||
            text === 'عملیات' || text === 'اقدامات') {
            return false;
        }
        return true;
    }

    function csvEscape(value) {
        if (value === null || value === undefined) return '';
        var text = String(value);
        if (/[",\r\n]/.test(text)) {
            return '"' + text.replace(/"/g, '""') + '"';
        }
        return text;
    }

    function rowIsSelected(row) {
        if (!row) return false;
        if (row.classList.contains('selected') || row.getAttribute('aria-selected') === 'true') {
            return true;
        }
        var boxes = row.querySelectorAll('.row-checkbox, .row-select, input[type="checkbox"]');
        for (var i = 0; i < boxes.length; i++) {
            if (boxes[i].checked) return true;
        }
        return false;
    }

    function downloadCsv(csv, filename) {
        var blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8;' });
        var name = filename || 'export';
        if (!/\.csv$/i.test(name)) name += '.csv';
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = name;
        a.style.display = 'none';
        document.body.appendChild(a);
        a.click();
        window.setTimeout(function () {
            if (a.parentNode) a.parentNode.removeChild(a);
            URL.revokeObjectURL(url);
        }, 0);
    }

    UI.exportTableCSV = function (target, filename, options) {
        options = options || {};
        var table = resolveTable(target);
        if (!table) return false;

        var bodyRows = [];
        for (var b = 0; b < table.tBodies.length; b++) {
            bodyRows = bodyRows.concat(toArray(table.tBodies[b].rows));
        }
        bodyRows = bodyRows.filter(function (row) {
            return row.cells && row.cells.length && !rowHasColspan(row) && !isHiddenRow(row);
        });

        var selectedOnly = options.selectedOnly;
        if (selectedOnly === undefined) {
            selectedOnly = bodyRows.some(rowIsSelected);
        }

        var headRow = table.tHead ? table.tHead.rows[table.tHead.rows.length - 1] : null;
        var headers = headRow ? toArray(headRow.cells) : [];
        var indexes = [];
        headers.forEach(function (th, idx) {
            if (isExportableColumn(th)) indexes.push(idx);
        });

        var rows = [];
        bodyRows.forEach(function (row) {
            if (selectedOnly && !rowIsSelected(row)) return;
            var cells = toArray(row.cells);
            var values = indexes.map(function (idx) {
                return cellText(cells[idx] || null);
            });
            // Skip completely empty rows.
            if (values.some(function (v) { return v !== ''; })) rows.push(values);
        });

        if (!indexes.length) {
            // No usable header: fall back to all cells except the first row-number cell.
            rows = bodyRows.map(function (row) {
                return toArray(row.cells).filter(function (c) {
                    return !c.classList.contains('row-number-cell');
                }).map(cellText);
            });
            rows = rows.filter(function (values) {
                return values.some(function (v) { return v !== ''; });
            });
            if (!rows.length) return false;
            downloadCsv(rows.map(function (r) {
                return r.map(csvEscape).join(',');
            }).join('\r\n'), filename);
            return true;
        }

        var headerValues = indexes.map(function (idx) { return cellTextRaw(headers[idx]); });
        var lines = [headerValues.map(csvEscape).join(',')];
        rows.forEach(function (values) {
            lines.push(values.map(csvEscape).join(','));
        });
        downloadCsv(lines.join('\r\n'), filename);
        return true;
    };

    // ------------------------------------------------------------------
    // Export button injection
    // ------------------------------------------------------------------
    function pageHasExportControl(main) {
        if (main.querySelector('[data-export-csv]')) return true;
        var candidates = main.querySelectorAll('a, button');
        for (var i = 0; i < candidates.length; i++) {
            var text = (candidates[i].innerText || candidates[i].textContent || '').toLowerCase();
            var id = (candidates[i].id || '').toLowerCase();
            if (id.indexOf('export') !== -1 || id.indexOf('csv') !== -1) return true;
            if (/\bexport\b/.test(text) || /\bcsv\b/.test(text)) return true;
        }
        return false;
    }

    function injectExportButton(main) {
        if (injectedExport) return;
        if (main.hasAttribute('data-no-auto-export')) return;
        if (!main.querySelector('table thead')) return;
        if (pageHasExportControl(main)) {
            injectedExport = true;
            return;
        }

        var title = main.querySelector('.page-title');
        if (!title) return;

        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-outline-success btn-sm ui-export-btn';
        btn.setAttribute('data-export-csv', '.main-content .ui-table');
        btn.setAttribute('data-export-filename', (document.title || 'export').split('|')[0].trim());
        btn.innerHTML = '<i class="fas fa-file-csv me-1"></i>Export CSV';
        btn.title = 'Export CSV';

        var parent = title.parentElement;
        var actionBox = parent.querySelector('.ui-page-actions, .page-actions');
        if (actionBox) {
            actionBox.appendChild(btn);
        } else {
            var host = parent.closest('.page-header, .ui-page-header') || parent;
            var flexSibling = toArray(host.querySelectorAll('.d-flex.gap-2, .d-flex.gap-3, .btn-group'))
                .filter(function (el) {
                    return el !== title && !el.closest('table');
                })[0];
            if (!flexSibling) {
                // Common pattern: <div class="d-flex justify-content-between">
                //   <h2 class="page-title">…</h2><div><button>Add</button></div>
                // </div>. Put the export next to those actions instead of on a
                // line of its own under the heading.
                var headerLike = parent.classList.contains('ui-page-header') ||
                    parent.classList.contains('page-header') ||
                    window.getComputedStyle(parent).display.indexOf('flex') !== -1;
                if (headerLike) {
                    flexSibling = toArray(parent.children).filter(function (el) {
                        return el !== title && !el.closest('table') &&
                            el.querySelector('button, a.btn');
                    })[0] || null;
                }
            }
            if (flexSibling && flexSibling !== title) {
                flexSibling.appendChild(btn);
            } else if (window.getComputedStyle(parent).display.indexOf('flex') !== -1) {
                btn.classList.add('ms-auto');
                parent.appendChild(btn);
            } else {
                // No action bar: keep the button on the title line instead of
                // dropping it onto a line of its own under the heading.
                btn.classList.add('ms-2');
                title.appendChild(btn);
            }
        }
        injectedExport = true;
    }

    // Delegate clicks on any export control.
    document.addEventListener('click', function (event) {
        var btn = event.target.closest ? event.target.closest('[data-export-csv]') : null;
        if (!btn) return;
        event.preventDefault();

        var selector = btn.getAttribute('data-export-csv') || '';
        var table = selector ? document.querySelector(selector) : null;
        var scope = btn.getAttribute('data-export-scope') || '';
        var options = {};
        if (scope === 'all') options.selectedOnly = false;
        if (scope === 'selected') options.selectedOnly = true;

        var filename = btn.getAttribute('data-export-filename');
        if (!filename) {
            filename = (document.title || 'export').split('|')[0].trim();
        }
        UI.exportTableCSV(table, filename, options);
    });

    // ------------------------------------------------------------------
    // Mutation observer: keep numbering/counts in sync after async renders
    // ------------------------------------------------------------------
    function startObserver() {
        if (observer) return;
        var main = document.querySelector('.main-content');
        if (!main) return;

        observer = new MutationObserver(function (mutations) {
            if (processing) return;
            for (var i = 0; i < mutations.length; i++) {
                var mutation = mutations[i];
                var target = mutation.target;
                if (!isElement(target)) continue;

                // Only react to structural changes on table / row / section
                // elements, not to every style tweak inside a table cell.
                var tag = target.tagName;
                if (mutation.type === 'childList') {
                    if (tag === 'TABLE' || tag === 'THEAD' || tag === 'TBODY' ||
                        tag === 'TFOOT' || tag === 'TR') {
                        schedule();
                        return;
                    }
                } else if (tag === 'TR' || tag === 'TBODY' || tag === 'THEAD' ||
                           tag === 'TABLE') {
                    schedule();
                    return;
                }
            }
        });

        observer.observe(main, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ['style', 'class', 'hidden']
        });
    }

    // ------------------------------------------------------------------
    // Boot
    // ------------------------------------------------------------------
    UI.refresh = processAll;

    function boot() {
        processAll();
        startObserver();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
