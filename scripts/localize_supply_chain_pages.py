"""Convert the supply-chain pages from `auto.<hash>` keys to readable
namespaced keys, matching the /crm/opportunities convention.

For every ``get_translation('auto.xxxx', 'Default text')`` in the six
supply-chain templates this rewrites the key to

    global.<slug>           when that global key already exists in Persian
    supply_chain.<slug>     otherwise

where ``<slug>`` is derived from the English default text.  The same text on
several pages maps to the same key, so a label is translated once.

Run this once, then ``python scripts/add_supply_chain_translations.py``.
"""

import os
import re
import sys

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

import pyodbc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_DIR = os.path.join(ROOT, "templates", "supply_chain")
TEMPLATES = [
    "stock_overview.html",
    "stock_movements.html",
    "inventory_valuation.html",
    "receiving.html",
    "shipping.html",
    "warehouses.html",
]

PATTERN = re.compile(
    r"get_translation\(\s*'auto\.([0-9a-f]+)'\s*,\s*"
    r"'((?:[^'\\]|\\.)*)'\s*\)"
)


def slugify(text: str) -> str:
    text = text.strip().lower()
    text = text.replace("+", " ")
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_") or "label"


def build_connection():
    if load_dotenv is not None:
        load_dotenv(os.environ.get("DOTENV_FILE", ".env"))
    server = os.environ.get("DB_SERVER", r".\SQLEXPRESS")
    port = os.environ.get("DB_PORT", "").strip()
    database = os.environ.get("DB_NAME", "MRP_database")
    user = os.environ.get("DB_USER", "mrp_user")
    password = os.environ.get("DB_PASSWORD", "")
    host = f"{server}:{port}" if port else server
    return pyodbc.connect(
        "DRIVER={ODBC Driver 17 for SQL Server};"
        f"SERVER={host};DATABASE={database};UID={user};PWD={password};"
        "TrustServerCertificate=yes;Encrypt=no",
        timeout=10,
    )


def main():
    try:
        conn = build_connection()
    except Exception as exc:
        print(f"ERROR: cannot connect to the database: {exc}")
        return 1

    cur = conn.cursor()
    globals_with_fa = {
        row[0]
        for row in cur.execute(
            "SELECT translation_key FROM t_Translations "
            "WHERE Language = 'fa' AND translation_key LIKE 'global.%'"
        ).fetchall()
        if row[0]
    }
    conn.close()

    # Collect every auto key in order of first appearance.
    occurrences = []  # (file, auto_key, default)
    for name in TEMPLATES:
        path = os.path.join(TEMPLATE_DIR, name)
        text = open(path, encoding="utf-8", errors="ignore").read()
        for auto_key, default in PATTERN.findall(text):
            occurrences.append((name, "auto." + auto_key, default))

    # Resolve one key per English text.
    text_to_key = {}
    used = {}
    for _, _, default in occurrences:
        if default in text_to_key:
            continue
        slug = slugify(default)
        global_key = "global." + slug
        if global_key in globals_with_fa:
            text_to_key[default] = global_key
            continue
        candidate = "supply_chain." + slug
        if candidate in used and used[candidate] != default:
            n = 2
            while f"{candidate}_{n}" in used:
                n += 1
            candidate = f"{candidate}_{n}"
        used[candidate] = default
        text_to_key[default] = candidate

    # Rewrite the templates.
    changed = 0
    for name in TEMPLATES:
        path = os.path.join(TEMPLATE_DIR, name)
        text = open(path, encoding="utf-8", errors="ignore").read()

        def repl(match):
            nonlocal changed
            default = match.group(2)
            new_key = text_to_key.get(default)
            if not new_key:
                return match.group(0)
            changed += 1
            return f"get_translation('{new_key}', '{default}')"

        new_text = PATTERN.sub(repl, text)
        if new_text != text:
            open(path, "w", encoding="utf-8", newline="").write(new_text)
            print(f"rewrote {name}")

    print(f"replaced {changed} get_translation() calls, {len(text_to_key)} unique texts")

    # Emit the key map so the seeder can pick it up if needed.
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "supply_chain_keys.json")
    import json
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(text_to_key, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print(f"key map written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
