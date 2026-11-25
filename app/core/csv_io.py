# app/core/csv_io.py
"""
Shared CSV Import/Export helpers (Project Context v53 §12).

Public API:
    read_csv_upload(file)                                  -> (DictReader, encoding, delimiter)
    upsert_row(conn, table, key_dict, data, tenant_id=None) -> 'inserted' | 'updated'
    write_csv_response(rows, fieldnames, filename)          -> flask.Response

Deviation from v53 §12 (approved): upsert_row accepts `key_dict` (dict of
column -> value) instead of a single key_col/key_val, so it supports composite
natural keys (e.g. {'CategoryCode': ..., 'ParameterCode': ...}) and tables
whose PK is a generated GUID that cannot come from a CSV.
"""

import csv
import io
from flask import Response
from sqlalchemy import text

ENCODING_FALLBACKS = ('utf-8-sig', 'utf-8', 'cp1256', 'cp1252', 'latin-1')


def read_csv_upload(file):
    """
    Decode an uploaded CSV with the project's encoding fallback chain, sniff
    the delimiter, return (DictReader, encoding, delimiter).

    Raises ValueError on missing/empty/undecodable input.
    """
    if file is None:
        raise ValueError('No file uploaded.')

    raw = file.stream.read()
    if not raw:
        raise ValueError('Uploaded file is empty.')

    text_content = None
    used_encoding = None
    for enc in ENCODING_FALLBACKS:
        try:
            text_content = raw.decode(enc)
            used_encoding = enc
            break
        except (UnicodeDecodeError, LookupError):
            continue

    if text_content is None:
        raise ValueError('Could not decode file. Please save it as UTF-8 CSV.')

    try:
        dialect = csv.Sniffer().sniff(text_content[:2048], delimiters=',\t;')
        delimiter = dialect.delimiter
    except csv.Error:
        first_line = text_content.split('\n', 1)[0]
        delimiter = '\t' if '\t' in first_line else (';' if ';' in first_line else ',')

    stream = io.StringIO(text_content, newline=None)
    reader = csv.DictReader(stream, delimiter=delimiter)
    if reader.fieldnames:
        reader.fieldnames = [h.strip().replace('\ufeff', '') for h in reader.fieldnames]

    return reader, used_encoding, delimiter


def upsert_row(conn, table, key_dict, data, tenant_id=None):
    """
    Insert-or-update a single row identified by key_dict.

    - Builds "WHERE k1 = :k0 AND k2 = :k1 ..." from key_dict (composite keys OK).
    - If tenant_id is not None, appends "AND TenantID = :tenant_id" to the
      WHERE for the UPDATE (prevents cross-tenant overwrite) and injects
      TenantID into the INSERT payload.
    - `data` must NOT include key columns (they are merged into INSERT only).
    - `data` may include a pre-set PK column (e.g. DefinitionID) for INSERT;
      it is ignored on UPDATE, preserving the existing GUID.

    Returns 'inserted' or 'updated'.
    """
    if not key_dict:
        raise ValueError('upsert_row requires a non-empty key_dict.')
    if not table or not table.isidentifier():
        raise ValueError(f'Invalid table name: {table!r}')

    where_parts, where_params = [], {}
    for i, (col, val) in enumerate(key_dict.items()):
        if not col.isidentifier():
            raise ValueError(f'Invalid key column: {col!r}')
        pname = f'k{i}'
        where_parts.append(f'{col} = :{pname}')
        where_params[pname] = val
    where_sql = ' AND '.join(where_parts)

    tenant_sql = ''
    if tenant_id is not None:
        tenant_sql = ' AND TenantID = :tenant_id'
        where_params['tenant_id'] = tenant_id

    exists = conn.execute(
        text(f'SELECT COUNT(*) FROM {table} WHERE {where_sql}{tenant_sql}'),
        where_params
    ).scalar() or 0

    if exists:
        # Update: strip key columns and the PK from `data` so we never
        # rewrite them on an existing row.
        upd = {k: v for k, v in data.items() if k not in key_dict}
        if not upd:
            return 'updated'
        set_parts, upd_params = [], dict(where_params)
        for i, (col, val) in enumerate(upd.items()):
            if not col.isidentifier():
                raise ValueError(f'Invalid column: {col!r}')
            pname = f'v{i}'
            set_parts.append(f'{col} = :{pname}')
            upd_params[pname] = val
        conn.execute(
            text(f'UPDATE {table} SET {", ".join(set_parts)} WHERE {where_sql}{tenant_sql}'),
            upd_params
        )
        return 'updated'

    # Insert: merge keys + data + tenant
    ins = dict(data)
    ins.update(key_dict)
    if tenant_id is not None:
        ins['TenantID'] = tenant_id

    cols, phs, ins_params = [], [], {}
    for i, (col, val) in enumerate(ins.items()):
        if not col.isidentifier():
            raise ValueError(f'Invalid column: {col!r}')
        pname = f'v{i}'
        cols.append(col)
        phs.append(f':{pname}')
        ins_params[pname] = val
    conn.execute(
        text(f'INSERT INTO {table} ({", ".join(cols)}) VALUES ({", ".join(phs)})'),
        ins_params
    )
    return 'inserted'


def write_csv_response(rows, fieldnames, filename):
    """Build a CSV Flask Response with Content-Disposition header."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(fieldnames)
    for r in rows:
        writer.writerow(list(r))
    resp = Response(output.getvalue(), mimetype='text/csv')
    resp.headers['Content-Disposition'] = f'attachment; filename={filename}'
    return resp