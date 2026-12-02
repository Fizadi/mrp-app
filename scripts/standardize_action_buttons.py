"""Normalize action buttons across templates.

Convention (from ``templates/quality/supplier_quality_plans.html``):

    <button class="btn btn-sm btn-info">
        <i class="fas fa-edit me-1"></i> Edit
    </button>

Row/list action buttons become small rectangles with an icon **and** a
translated label.  Colours follow one palette:

    view / details ......... secondary   fa-eye
    edit ................... info        fa-edit
    delete / remove ........ danger      fa-trash
    add / create ........... primary     fa-plus
    save / apply ........... primary     fa-save
    approve / activate ..... success     fa-check
    complete ............... success     fa-check
    reject / deactivate .... danger      fa-times / fa-ban
    refresh ................ success     fa-sync-alt
    print / export / import  secondary  fa-print/fa-download/fa-upload
    duplicate / copy ....... secondary   fa-copy
    reset .................. warning     fa-undo

Labels are rendered through ``get_translation()`` so they follow the active
language (Persian in ``fa`` sessions).

Only buttons that are *missing* an icon or a label are rewritten; buttons that
already show both are left exactly as they are, as are navigation controls
(pagination, tabs, chart toggles) and link-style buttons.

Usage::

    python scripts/standardize_action_buttons.py           # dry run
    python scripts/standardize_action_buttons.py --apply   # write files
"""

import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(ROOT, "templates")

# action -> (translation key, English label, icon, colour)
SPEC = {
    "view": ("global.view", "View", "fa-eye", "secondary"),
    "details": ("global.details", "Details", "fa-eye", "secondary"),
    "preview": ("global.preview", "Preview", "fa-eye", "secondary"),
    "edit": ("global.edit", "Edit", "fa-edit", "info"),
    "delete": ("global.delete", "Delete", "fa-trash", "danger"),
    "remove": ("global.remove", "Remove", "fa-trash", "danger"),
    "archive": ("global.archive", "Archive", "fa-archive", "danger"),
    "add": ("global.add", "Add", "fa-plus", "primary"),
    "create": ("global.create", "Create", "fa-plus", "primary"),
    "save": ("global.save", "Save", "fa-save", "primary"),
    "apply": ("global.apply", "Apply", "fa-check", "primary"),
    "submit": ("global.submit", "Submit", "fa-paper-plane", "primary"),
    "approve": ("global.approve", "Approve", "fa-check", "success"),
    "activate": ("global.activate", "Activate", "fa-check", "success"),
    "complete": ("global.complete", "Complete", "fa-check", "success"),
    "start": ("global.start", "Start", "fa-play", "success"),
    "refresh": ("global.refresh", "Refresh", "fa-sync-alt", "success"),
    "reject": ("global.reject", "Reject", "fa-times", "danger"),
    "deactivate": ("global.deactivate", "Deactivate", "fa-ban", "danger"),
    "cancel": ("global.cancel", "Cancel", "fa-times", "secondary"),
    "close": ("global.close", "Close", "fa-times", "secondary"),
    "duplicate": ("global.duplicate", "Duplicate", "fa-copy", "secondary"),
    "copy": ("global.copy", "Copy", "fa-copy", "secondary"),
    "print": ("global.print", "Print", "fa-print", "secondary"),
    "export": ("global.export", "Export", "fa-download", "secondary"),
    "download": ("global.download", "Download", "fa-download", "secondary"),
    "import": ("global.import", "Import", "fa-upload", "secondary"),
    "upload": ("global.upload", "Upload", "fa-upload", "secondary"),
    "reset": ("global.reset", "Reset", "fa-undo", "warning"),
    "reset_password": ("global.reset_password", "Reset Password", "fa-key", "warning"),
    "sessions": ("global.sessions", "Sessions", "fa-wifi", "secondary"),
    "audit_log": ("global.audit_log", "Audit Log", "fa-history", "secondary"),
    "share": ("global.share", "Share", "fa-share-alt", "secondary"),
    "unlink": ("global.unlink", "Unlink", "fa-unlink", "danger"),
    "link": ("global.link", "Link", "fa-link", "info"),
    "open_link": ("global.open_link", "Open", "fa-external-link-alt", "secondary"),
    "check_in": ("global.check_in", "Check In", "fa-upload", "secondary"),
    "check_out": ("global.check_out", "Check Out", "fa-download", "secondary"),
    "move_up": ("global.move_up", "Move Up", "fa-arrow-up", "secondary"),
    "move_down": ("global.move_down", "Move Down", "fa-arrow-down", "secondary"),
    "steps": ("global.steps", "Steps", "fa-list-ol", "secondary"),
    "assign": ("global.assign", "Assign", "fa-user-check", "primary"),
    "release": ("global.release", "Release", "fa-play", "primary"),
    "inspect": ("global.inspect", "Inspect", "fa-search", "primary"),
    "downtime": ("global.downtime", "Log Downtime", "fa-exclamation-triangle", "danger"),
    "implement": ("global.implement", "Implement", "fa-play", "primary"),
    "revise": ("crm.quote.revise", "Revise", "fa-code-branch", "secondary"),
    "convert": ("global.convert", "Convert", "fa-exchange-alt", "secondary"),
    "log_activity": ("crm.opportunities.log_activity", "Log Activity", "fa-clock", "secondary"),
    "sign": ("global.sign", "Sign", "fa-signature", "warning"),
    "conduct": ("global.conduct", "Conduct", "fa-clipboard-check", "info"),
    "calibrate": ("global.calibrate", "Record Calibration", "fa-tachometer-alt", "info"),
    "view_eco": ("global.view_eco", "View ECO", "fa-code-branch", "secondary"),
    "view_routing": ("global.view_routing", "View Routing", "fa-route", "secondary"),
    "report_qty": ("manufacturing.shop_floor.report_qty", "Report Quantity", "fa-clipboard-check", "primary"),
}

# action detection: class tokens, checked in order
MATCHERS = [
    ("reset_password", r"reset[-_]?pwd|reset[-_]?password"),
    ("audit_log", r"audit[-_]?log"),
    ("sessions", r"sessions?[-_](view|btn)|\bsessions\b"),
    ("view_routing", r"view[-_]routing"),
    ("view_eco", r"view[-_]eco|eco[-_]btn"),
    ("downtime", r"downtime"),
    ("report_qty", r"report[-_]qty"),
    ("log_activity", r"row[-_]log|log[-_]activity|kb[-_]log"),
    ("remove", r"remove[-_]?(detail|condition|applicable|line|item)"),
    ("delete", r"\bdelete|del[-_]"),
    ("archive", r"archive"),
    ("deactivate", r"deactivate"),
    ("activate", r"activate"),
    ("approve", r"approve"),
    ("reject", r"reject"),
    ("check_in", r"checkin|check[-_]in"),
    ("check_out", r"checkout|check[-_]out"),
    ("move_up", r"move[-_]up"),
    ("move_down", r"move[-_]down"),
    ("edit", r"\bedit|edit[-_]"),
    ("assign", r"assign"),
    ("calibrate", r"calibrat"),
    ("conduct", r"conduct"),
    ("sign", r"\bsign\b|sign[-_]"),
    ("submit", r"submit"),
    ("complete", r"complete"),
    ("start", r"\bstart|start[-_]"),
    ("refresh", r"refresh|sync[-_]"),
    ("duplicate", r"duplicat|row[-_]duplicate|copy[-_]template"),
    ("copy", r"copy[-_]|copy\b"),
    ("print", r"print"),
    ("export", r"export|download"),
    ("import", r"import"),
    ("preview", r"preview"),
    ("share", r"share"),
    ("unlink", r"unlink"),
    ("link", r"link[-_]task|link[-_]product"),
    ("steps", r"steps[-_]workflow|\bsteps\b"),
    ("reset", r"\breset\b"),
    ("release", r"release"),
    ("implement", r"implement"),
    ("revise", r"revise"),
    ("convert", r"convert"),
    ("inspect", r"inspect"),
    ("save", r"\bsave\b"),
    ("apply", r"\bapply\b"),
    ("cancel", r"\bcancel\b"),
    ("close", r"close[-_]|close\b"),
    ("view", r"\bview|view[-_]|detail"),
    ("add", r"\badd\b|add[-_]"),
    ("create", r"\bcreate\b|create[-_]"),
]

# icon-name fallback for icon-only buttons without a telling class
ICON_ACTIONS = [
    ("fa-external-link-alt", "open_link"),
    ("fa-eye", "view"),
    ("fa-edit", "edit"),
    ("fa-pen", "edit"),
    ("fa-trash", "delete"),
    ("fa-print", "print"),
    ("fa-sync-alt", "refresh"),
    ("fa-download", "export"),
    ("fa-upload", "import"),
    ("fa-history", "audit_log"),
    ("fa-list-ol", "steps"),
    ("fa-plus", "add"),
]

# label -> (key, en, icon, colour); resolves hard-coded labels and lets
# text-only buttons be classified without an action class.
LABEL_SPEC = {
    "terminate": ("global.terminate", "Terminate", "fa-user-slash", "danger"),
    "load sample": ("global.load_sample", "Load Sample", "fa-file-import", "secondary"),
    "parse with ai": ("global.parse_with_ai", "Parse with AI", "fa-robot", "primary"),
    "create product": ("global.create_product", "Create Product", "fa-plus", "primary"),
    "link existing": ("global.link_existing", "Link Existing", "fa-link", "info"),
    "create bom": ("global.create_bom", "Create BOM", "fa-sitemap", "primary"),
    "release to manufacturing": ("global.release_to_manufacturing", "Release to Manufacturing", "fa-play", "primary"),
    "+ add product line": ("global.add_product_line", "Add Product Line", "fa-plus", "primary"),
    "+ add service line": ("global.add_service_line", "Add Service Line", "fa-plus", "primary"),
    "+ add product": ("global.add_product", "Add Product", "fa-plus", "primary"),
    "+ add service": ("global.add_service", "Add Service", "fa-plus", "primary"),
    "out of tolerance": ("global.out_of_tolerance", "Out of Tolerance", "fa-exclamation-triangle", "danger"),
    "record calibration": ("global.calibrate", "Record Calibration", "fa-tachometer-alt", "info"),
    "result": ("global.result", "Result", "fa-clipboard-check", "info"),
    "defect": ("global.defect", "Defect", "fa-bug", "warning"),
    "sign off": ("global.sign_off", "Sign Off", "fa-signature", "success"),
    "retry": ("global.retry", "Retry", "fa-redo", "primary"),
    "select": ("global.choose", "Select", "fa-check", "primary"),
    "files": ("global.files", "Files", "fa-paperclip", "secondary"),
    # plain labels that appear hard-coded in templates
    "edit": ("global.edit", "Edit", "fa-edit", "info"),
    "delete": ("global.delete", "Delete", "fa-trash", "danger"),
    "remove": ("global.remove", "Remove", "fa-trash", "danger"),
    "view": ("global.view", "View", "fa-eye", "secondary"),
    "copy": ("global.copy", "Copy", "fa-copy", "secondary"),
    "print": ("global.print", "Print", "fa-print", "secondary"),
    "submit": ("global.submit", "Submit", "fa-paper-plane", "primary"),
    "approve": ("global.approve", "Approve", "fa-check", "success"),
    "reject": ("global.reject", "Reject", "fa-times", "danger"),
    "close": ("global.close", "Close", "fa-times", "secondary"),
    "receive": ("global.receive", "Receive", "fa-download", "primary"),
    "unlink": ("global.unlink", "Unlink", "fa-unlink", "danger"),
    "link": ("global.link", "Link", "fa-link", "info"),
    "sign": ("global.sign", "Sign", "fa-signature", "warning"),
    "conduct": ("global.conduct", "Conduct", "fa-clipboard-check", "info"),
    "save": ("global.save", "Save", "fa-save", "primary"),
    "refresh": ("global.refresh", "Refresh", "fa-sync-alt", "success"),
    "export": ("global.export", "Export", "fa-download", "secondary"),
    "import": ("global.import", "Import", "fa-upload", "secondary"),
    "add": ("global.add", "Add", "fa-plus", "primary"),
    "create": ("global.create", "Create", "fa-plus", "primary"),
    "apply": ("global.apply", "Apply", "fa-check", "primary"),
    "cancel": ("global.cancel", "Cancel", "fa-times", "secondary"),
    "complete": ("global.complete", "Complete", "fa-check", "success"),
    "start": ("global.start", "Start", "fa-play", "success"),
    "assign": ("global.assign", "Assign", "fa-user-check", "primary"),
    "release": ("global.release", "Release", "fa-play", "primary"),
    "share": ("global.share", "Share", "fa-share-alt", "secondary"),
    "archive": ("global.archive", "Archive", "fa-archive", "danger"),
}

CORE_COLOR = {
    "view", "details", "preview", "edit", "delete", "remove", "archive",
    "add", "create", "save", "apply", "submit", "approve", "activate",
    "complete", "start", "refresh", "reject", "deactivate", "duplicate",
    "copy", "print", "export", "download", "import", "upload", "reset",
    "reset_password",
}

# never touch these
SKIP_IDS = {"prevPageBtn", "nextPageBtn", "toggleChartsBtn"}
SKIP_CLASSES = {"btn-close", "dropdown-toggle", "kb-move", "btn-link"}
SKIP_ATTRS = ('data-bs-toggle="tab"', 'data-bs-toggle="pill"', 'role="tab"')

ELEM = re.compile(r"<(button|a)\b([^>]*)>(.*?)</\1>", re.S | re.I)
ICON_TAG = re.compile(r"<i\b[^>]*>\s*</i>", re.S | re.I)
COLOR_TOKEN = re.compile(
    r"^btn-(?:outline-)?(?:primary|secondary|success|danger|warning|info|light|dark)$"
)
CLS_ATTR = re.compile(r'class="([^"]*)"')
ID_ATTR = re.compile(r'id="([^"]*)"')
ICON_CLASS = re.compile(r'class="([^"]*)"')
FA_NAME = re.compile(r"fa[srb]?-([a-z0-9-]+)")
DYNAMIC = re.compile(r"\{\{|\$\{|'\s*\+|\+\s*'|get_translation|trans\.|escapeHtml|\bt\(")
LATIN = re.compile(r"[A-Za-z]")


def pick_action(cls, ident, icon_html, use_id=True):
    hay = cls.lower()
    for action, pat in MATCHERS:
        if re.search(pat, hay):
            return action
    fa = FA_NAME.search(icon_html) if icon_html else None
    if fa:
        name = "fa-" + fa.group(1)
        for icon_name, action in ICON_ACTIONS:
            if name == icon_name:
                return action
    # ids are only trusted for icon-only buttons (avoids modal "saveFooBtn")
    if use_id and not icon_html:
        iid = ident.lower()
        for action, pat in MATCHERS:
            if re.search(pat, iid):
                return action
    return None


def tr_expr(key, english):
    return "{{ get_translation('%s', '%s') }}" % (key, english.replace("'", "\\'"))


def with_margin(icon_html):
    if "me-1" in icon_html or "me-2" in icon_html:
        return icon_html
    m = ICON_CLASS.search(icon_html)
    if m:
        return icon_html.replace(m.group(0), 'class="%s me-1"' % m.group(1).strip(), 1)
    return icon_html


def set_color(attrs, color):
    m = CLS_ATTR.search(attrs)
    if not m:
        return attrs
    tokens = [t for t in m.group(1).split() if not COLOR_TOKEN.match(t)]
    try:
        idx = tokens.index("btn") + 1
    except ValueError:
        idx = 0
    tokens.insert(idx, "btn-" + color)
    return attrs[: m.start()] + 'class="%s"' % " ".join(tokens) + attrs[m.end():]


def recolor_pass(path, rel, text):
    """Force the palette colour on every identifiable action button."""
    changed = []

    def repl(m):
        tag, attrs, inner = m.group(1), m.group(2), m.group(3)
        if not re.search(r"\bbtn\b", attrs):
            return m.group(0)
        cls_m = CLS_ATTR.search(attrs)
        cls = cls_m.group(1) if cls_m else ""
        if any(c in cls.split() for c in SKIP_CLASSES):
            return m.group(0)
        if any(a in attrs for a in SKIP_ATTRS):
            return m.group(0)

        plain = re.sub(r"\s+", " ", ICON_TAG.sub("", inner)).strip()
        low = plain.lower()
        action = None
        if not DYNAMIC.search(plain) and low in LABEL_SPEC:
            action = next((a for a, s in SPEC.items() if s == LABEL_SPEC[low]), None)
            color = LABEL_SPEC[low][3]
        else:
            action = pick_action(cls, "", "", use_id=False)
            color = SPEC[action][3] if action else None
        if not action or not color:
            return m.group(0)

        new_attrs = set_color(attrs, color)
        if new_attrs == attrs:
            return m.group(0)
        changed.append((text[: m.start()].count("\n") + 1, action, cls))
        return f"<{tag}{new_attrs}>{inner}</{tag}>"

    new_text = ELEM.sub(repl, text)
    return new_text, changed


def main():
    apply_changes = "--apply" in sys.argv
    recolor_only = "--recolor" in sys.argv
    total = 0
    skipped_all = []

    if recolor_only:
        for dirpath, _, names in os.walk(TEMPLATES):
            for name in sorted(names):
                if not name.endswith(".html"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, TEMPLATES).replace("\\", "/")
                text = open(path, encoding="utf-8", newline="", errors="ignore").read()
                new_text, changed = recolor_pass(path, rel, text)
                if changed:
                    print(f"\n{rel}  ({len(changed)})")
                    for line, action, cls in changed:
                        print(f"   {line}: {action:14s} [was {cls}]")
                    total += len(changed)
                    if apply_changes and new_text != text:
                        open(path, "w", encoding="utf-8", newline="").write(new_text)
        print(f"\n{total} button(s) {'recoloured' if apply_changes else 'would be recoloured'}")
        return

    for dirpath, _, names in os.walk(TEMPLATES):
        for name in sorted(names):
            if not name.endswith(".html"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, TEMPLATES).replace("\\", "/")
            text = open(path, encoding="utf-8", newline="", errors="ignore").read()
            changes = []

            def repl(m, text=text, rel=rel):
                tag, attrs, inner = m.group(1), m.group(2), m.group(3)
                if not re.search(r"\bbtn\b", attrs):
                    return m.group(0)
                cls_m = CLS_ATTR.search(attrs)
                cls = cls_m.group(1) if cls_m else ""
                id_m = ID_ATTR.search(attrs)
                ident = id_m.group(1) if id_m else ""
                if ident in SKIP_IDS or any(c in cls.split() for c in SKIP_CLASSES):
                    return m.group(0)
                if any(a in attrs for a in SKIP_ATTRS):
                    return m.group(0)

                icons = ICON_TAG.findall(inner)
                icon_html = icons[0] if icons else ""
                text_part = ICON_TAG.sub("", inner).strip()

                # already complete (icon + visible text) or a bare icon we
                # cannot classify: leave untouched
                if icon_html and text_part:
                    return m.group(0)

                line = text[: m.start()].count("\n") + 1
                plain = re.sub(r"\s+", " ", text_part).strip()
                low = plain.lower()

                spec = None
                force_color = False
                is_dynamic = bool(plain) and bool(DYNAMIC.search(plain))

                if not plain:
                    # ---- icon-only: classify from class / id / icon ------
                    action = pick_action(cls, ident, icon_html)
                    if not action:
                        skipped_all.append((rel, line, cls, "icon-only, unknown action"))
                        return m.group(0)
                    spec = SPEC[action]
                    force_color = action in CORE_COLOR
                    label = tr_expr(spec[0], spec[1])
                    new_icon = with_margin(icon_html) if icon_html else '<i class="fas %s me-1"></i>' % spec[2]
                elif is_dynamic:
                    # ---- dynamic label (already translated at runtime) ---
                    action = pick_action(cls, ident, "", use_id=False)
                    if not action:
                        return m.group(0)
                    spec = SPEC[action]
                    force_color = action in CORE_COLOR
                    label = plain
                    new_icon = '<i class="fas %s me-1"></i>' % spec[2]
                else:
                    # ---- static text-only label --------------------------
                    entry = LABEL_SPEC.get(low)
                    if entry:
                        spec = entry
                        force_color = True
                    else:
                        action = pick_action(cls, "", "", use_id=False)
                        if action:
                            spec = SPEC[action]
                            force_color = action in CORE_COLOR
                    if not spec:
                        if LATIN.search(plain):
                            skipped_all.append((rel, line, cls, f"hard-coded '{plain[:40]}'"))
                        return m.group(0)
                    if not LATIN.search(plain):
                        label = tr_expr(spec[0], spec[1])  # symbol like ✖
                    elif entry:
                        label = tr_expr(spec[0], spec[1])
                    elif low == spec[1].lower():
                        label = tr_expr(spec[0], spec[1])
                    else:
                        skipped_all.append((rel, line, cls, f"kept label '{plain[:40]}'"))
                        label = plain
                    new_icon = '<i class="fas %s me-1"></i>' % spec[2]

                key, en, icon, color = spec
                action_name = next((a for a, s in SPEC.items() if s is spec), "custom")
                new_attrs = attrs
                if force_color and color:
                    new_attrs = set_color(attrs, color)

                new_inner = f"{new_icon} {label}".strip()
                changes.append((line, action_name, cls, plain[:34] or "(icon)"))
                return f"<{tag}{new_attrs}>{new_inner}</{tag}>"

            new_text = ELEM.sub(repl, text)
            if changes:
                print(f"\n{rel}  ({len(changes)} button(s))")
                for line, action, cls, label in changes:
                    print(f"   {line}: {action:14s} -> {label}")
                total += len(changes)
            if apply_changes and new_text != text:
                open(path, "w", encoding="utf-8", newline="").write(new_text)

    if skipped_all:
        print("\n--- skipped ---")
        for rel, line, cls, why in skipped_all:
            print(f"   {rel}:{line} [{cls}] {why}")
    print(f"\n{total} button(s) {'updated' if apply_changes else 'would be updated'}")


if __name__ == "__main__":
    main()
