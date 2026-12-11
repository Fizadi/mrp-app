/**
 * Global navigation-link behaviour.
 *
 * Browsers already open real <a href="..."> links in a new tab on
 * Ctrl/Cmd+Click (and middle-click).  This helper extends the same
 * behaviour to controls that navigate with JavaScript by marking them
 * with data-nav-url="...".
 *
 * Usage:
 *   <button data-nav-url="/some/page">Open</button>
 *   <a href="#" data-nav-url="/some/page">Open</a>
 *
 * The handler runs in the capture phase so it wins over page-level click
 * handlers (which would otherwise navigate the current tab).
 */
(function () {
    'use strict';

    function isCtrlLeftClick(e) {
        return e.button === 0 && (e.ctrlKey || e.metaKey);
    }

    function isMiddleClick(e) {
        return e.button === 1;
    }

    function isFormControl(el) {
        if (!el || !el.closest) return false;
        return !!el.closest(
            'input, textarea, select, option, label, ' +
            '[contenteditable=""], [contenteditable="true"]'
        );
    }

    function openInNewTab(url) {
        var link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.style.display = 'none';
        document.body.appendChild(link);
        link.click();
        // Remove after the browser has handled the click.
        setTimeout(function () {
            if (link.parentNode) link.parentNode.removeChild(link);
        }, 0);
    }

    function findNavUrl(target) {
        if (!target || !target.closest) return null;

        // Real anchors keep the browser's native Ctrl/Cmd+Click behaviour.
        // Only JS-driven controls need this helper.
        var anchor = target.closest('a[href]');
        if (anchor) {
            var href = anchor.getAttribute('href') || '';
            if (href && href !== '#' &&
                !/^javascript:/i.test(href) &&
                !/^(mailto:|tel:)/i.test(href)) {
                return null;
            }
            if (anchor.hasAttribute('download')) return null;
        }

        var owner = target.closest('[data-nav-url]');
        if (!owner) return null;

        var url = owner.getAttribute('data-nav-url');
        if (!url || url === '#') return null;
        return url;
    }

    function handle(e) {
        if (e.type === 'click' && !isCtrlLeftClick(e)) return;
        if (e.type === 'auxclick' && !isMiddleClick(e)) return;
        if (isFormControl(e.target)) return;

        var url = findNavUrl(e.target);
        if (!url) return;

        // Stop the page's own handler from navigating this tab.
        e.preventDefault();
        e.stopImmediatePropagation();
        openInNewTab(url);
    }

    document.addEventListener('click', handle, true);
    document.addEventListener('auxclick', handle, true);
})();
